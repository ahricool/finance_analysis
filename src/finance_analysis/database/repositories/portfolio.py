# -*- coding: utf-8 -*-
"""Repositories for DB-authoritative portfolio accounts, positions, lots, and operations."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from finance_analysis.core.time import utc_now  # pragma: allowlist secret
from finance_analysis.database.models.portfolio import (  # pragma: allowlist secret
    CashOperation,
    PortfolioAccount,
    PortfolioMutation,
    PortfolioPosition,
    PositionLot,
    TradeOperation,
)
from finance_analysis.database.models.stock import Instrument  # pragma: allowlist secret
from finance_analysis.database.session import DatabaseManager  # pragma: allowlist secret

DEFAULT_ACCOUNT_NAMES = {"CN": "A股账户", "US": "美股账户"}


def _dec(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


class PortfolioRepository:
    def __init__(self, db: Optional[DatabaseManager] = None) -> None:
        self.db = db or DatabaseManager.get_instance()

    def run_write(self, name: str, operation):
        return self.db._run_write_transaction(name, operation)

    def run_idempotent_write(self, name, uid, operation_id, request_hash, operation):
        from finance_analysis.portfolio.errors import OperationConflictError
        from finance_analysis.portfolio.receipts import encode_receipt, decode_receipt

        def write(session):
            if session.bind.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            # The unique insert waits for a concurrent owner to commit/rollback.
            # Receipt and business changes always share this transaction.
            session.execute(
                insert(PortfolioMutation)
                .values(
                    uid=uid,
                    operation_id=operation_id,
                    request_hash=request_hash,
                )
                .on_conflict_do_nothing(index_elements=["uid", "operation_id"])
            )
            receipt = session.get(PortfolioMutation, (uid, operation_id))
            if receipt.request_hash != request_hash:
                raise OperationConflictError()
            if receipt.response_json is not None:
                return decode_receipt(receipt.response_json)
            result = operation(session)
            receipt.response_json = encode_receipt(result)
            session.flush()
            return result

        return self.run_write(name, write)

    def lock_account(self, session: Session, *, uid: int, account_id: int) -> PortfolioAccount | None:
        return session.execute(
            select(PortfolioAccount)
            .where(PortfolioAccount.id == account_id, PortfolioAccount.uid == uid)
            .with_for_update()
        ).scalar_one_or_none()

    def lock_position(self, session: Session, *, uid: int, position_id: int) -> PortfolioPosition | None:
        return session.execute(
            select(PortfolioPosition)
            .where(PortfolioPosition.id == position_id, PortfolioPosition.uid == uid)
            .with_for_update()
        ).scalar_one_or_none()

    def position_account_id(self, session: Session, *, uid: int, position_id: int) -> int | None:
        return session.scalar(select(PortfolioPosition.account_id).where(
            PortfolioPosition.id == position_id, PortfolioPosition.uid == uid,
        ))

    def get_account(self, session: Session, *, uid: int, account_id: int) -> PortfolioAccount | None:
        row = session.get(PortfolioAccount, account_id)
        if row is None or row.uid != uid:
            return None
        return row

    def get_account_by_market(self, session: Session, *, uid: int, market: str) -> PortfolioAccount | None:
        return session.execute(
            select(PortfolioAccount).where(
                PortfolioAccount.uid == uid,
                PortfolioAccount.market == market,
                PortfolioAccount.name == DEFAULT_ACCOUNT_NAMES[market],
            )
        ).scalar_one_or_none()

    def ensure_default_accounts(self, session: Session, uid: int) -> list[PortfolioAccount]:
        accounts: list[PortfolioAccount] = []
        now = utc_now()
        for market, name in DEFAULT_ACCOUNT_NAMES.items():
            row = self.get_account_by_market(session, uid=uid, market=market)
            if row is None:
                row = PortfolioAccount(
                    uid=uid, name=name, market=market, cash=Decimal("0"), created_at=now, updated_at=now
                )
                session.add(row)
                session.flush()
            accounts.append(row)
        return accounts

    def list_accounts(self, session: Session, *, uid: int, market: str | None = None) -> list[PortfolioAccount]:
        query = select(PortfolioAccount).where(PortfolioAccount.uid == uid)
        if market:
            query = query.where(PortfolioAccount.market == market)
        return list(session.execute(query.order_by(PortfolioAccount.market, PortfolioAccount.id)).scalars())

    def get_instrument(self, session: Session, *, symbol: str) -> Instrument | None:
        return session.execute(select(Instrument).where(Instrument.code == symbol)).scalar_one_or_none()

    def lock_open_position(self, session: Session, *, account_id: int, symbol: str) -> PortfolioPosition | None:
        return session.execute(
            select(PortfolioPosition).where(
                PortfolioPosition.account_id == account_id,
                PortfolioPosition.symbol == symbol,
                PortfolioPosition.closed_at.is_(None),
            ).with_for_update()
        ).scalar_one_or_none()

    def open_symbols(self, *, uid: int, market: str) -> list[str]:
        with self.db.get_session() as session:
            return list(session.scalars(select(PortfolioPosition.symbol).where(
                PortfolioPosition.uid == uid, PortfolioPosition.market == market,
                PortfolioPosition.closed_at.is_(None), PortfolioPosition.quantity > 0,
            ).distinct().order_by(PortfolioPosition.symbol)))

    def list_open_positions(
        self,
        session: Session,
        *,
        uid: int,
        market: str | None = None,
        account_id: int | None = None,
    ) -> list[PortfolioPosition]:
        query = select(PortfolioPosition).where(
            PortfolioPosition.uid == uid,
            PortfolioPosition.closed_at.is_(None),
            PortfolioPosition.quantity > 0,
        )
        if market:
            query = query.where(PortfolioPosition.market == market)
        if account_id is not None:
            query = query.where(PortfolioPosition.account_id == account_id)
        return list(session.execute(query.order_by(PortfolioPosition.symbol, PortfolioPosition.id)).scalars())

    def list_uids_with_open_positions(self, session: Session, *, market: str | None = None) -> list[int]:
        query = select(PortfolioPosition.uid).where(
            PortfolioPosition.closed_at.is_(None),
            PortfolioPosition.quantity > 0,
        )
        if market:
            query = query.where(PortfolioPosition.market == market)
        return list(session.execute(query.distinct()).scalars())

    def monitored_symbols(self) -> list[tuple[str, str]]:
        """Distinct open holdings across users, for the shared ingestion pool only."""
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(PortfolioPosition.symbol, PortfolioPosition.market)
                    .where(
                        PortfolioPosition.closed_at.is_(None),
                        PortfolioPosition.quantity > 0,
                    )
                    .distinct()
                ).all()
            )

    def get_position(self, session: Session, *, uid: int, position_id: int) -> PortfolioPosition | None:
        row = session.get(PortfolioPosition, position_id)
        if row is None or row.uid != uid:
            return None
        return row

    def list_lots(self, session: Session, *, position_ids: Iterable[int]) -> dict[int, list[PositionLot]]:
        ids = sorted(set(position_ids))
        if not ids:
            return {}
        rows = list(session.execute(select(PositionLot).where(PositionLot.position_id.in_(ids))).scalars())
        grouped: dict[int, list[PositionLot]] = {item: [] for item in ids}
        for row in rows:
            grouped.setdefault(row.position_id, []).append(row)
        for lots in grouped.values():
            lots.sort(key=lambda item: (item.entry_time, item.id))
        return grouped

    def list_operations(
        self,
        session: Session,
        *,
        uid: int,
        position_id: int,
        limit: int = 200,
    ) -> list[TradeOperation]:
        return list(
            session.execute(
                select(TradeOperation)
                .where(TradeOperation.uid == uid, TradeOperation.position_id == position_id)
                .order_by(TradeOperation.executed_at.desc(), TradeOperation.id.desc())
                .limit(limit)
            ).scalars()
        )

    def list_operations_for_symbols(
        self,
        session: Session,
        *,
        uid: int,
        symbols: Iterable[str],
    ) -> list[TradeOperation]:
        codes = sorted({item for item in symbols if item})
        if not codes:
            return []
        return list(
            session.execute(
                select(TradeOperation)
                .where(TradeOperation.uid == uid, TradeOperation.symbol.in_(codes))
                .order_by(TradeOperation.executed_at.asc(), TradeOperation.id.asc())
            ).scalars()
        )

    def operations_in_window(self, session, *, uid, position_ids, start, end):
        if not position_ids:
            return []
        return list(
            session.execute(
                select(TradeOperation).where(
                    TradeOperation.uid == uid,
                    TradeOperation.position_id.in_(position_ids),
                    TradeOperation.executed_at >= start,
                    TradeOperation.executed_at < end,
                )
            ).scalars()
        )

    def add_position(self, session: Session, **payload: Any) -> PortfolioPosition:
        row = PortfolioPosition(**payload)
        session.add(row)
        session.flush()
        return row

    def add_lot(self, session: Session, **payload: Any) -> PositionLot:
        row = PositionLot(**payload)
        session.add(row)
        session.flush()
        return row

    def add_trade(self, session: Session, **payload: Any) -> TradeOperation:
        row = TradeOperation(**payload)
        session.add(row)
        session.flush()
        return row

    def add_cash(self, session: Session, **payload: Any) -> CashOperation:
        row = CashOperation(**payload)
        session.add(row)
        session.flush()
        return row


__all__ = ["DEFAULT_ACCOUNT_NAMES", "PortfolioRepository", "_dec"]
