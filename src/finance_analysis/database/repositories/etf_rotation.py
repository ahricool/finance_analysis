"""PostgreSQL repository boundary for ETF rotation bars and snapshots."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from finance_analysis.core.time import utc_now
from finance_analysis.database.models.etf_rotation import ETFMarketRotationSnapshot, ETFMomentumSnapshot
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.database.repositories.stock import StockRepository
from finance_analysis.etf_rotation.universe import normalize_etf_market

SORT_FIELDS = {
    "composite_score": ETFMomentumSnapshot.composite_score,
    "entry_score": ETFMomentumSnapshot.entry_score,
    "momentum_score": ETFMomentumSnapshot.momentum_score,
    "trend_duration_days": ETFMomentumSnapshot.trend_duration_days,
    "ret_1d": ETFMomentumSnapshot.ret_1d,
    "ret_3d": ETFMomentumSnapshot.ret_3d,
    "ret_5d": ETFMomentumSnapshot.ret_5d,
    "ret_10d": ETFMomentumSnapshot.ret_10d,
    "ret_20d": ETFMomentumSnapshot.ret_20d,
}


class ETFRotationRepository:
    def __init__(self, market: str = "CN", db_manager=None):
        # Preserve the original ETFRotationRepository(db_manager) call style.
        if not isinstance(market, str):
            if db_manager is not None:
                raise TypeError("db_manager was provided twice")
            db_manager = market
            market = "CN"
        self.market = normalize_etf_market(market)
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def latest_daily_dates(self, codes: Iterable[str]) -> dict[str, date]:
        selected = sorted(set(codes))
        if not selected:
            return {}
        with self.db.get_session() as session:
            rows = session.execute(
                select(Instrument.code, func.max(StockDaily.date))
                .join(StockDaily, StockDaily.instrument_id == Instrument.id)
                .where(Instrument.market == self.market, Instrument.code.in_(selected))
                .group_by(Instrument.code)
            ).all()
        return {str(code): latest for code, latest in rows if latest is not None}

    def daily_codes_on_date(self, codes: Iterable[str], trade_date: date) -> set[str]:
        return StockRepository(self.db).daily_codes_on_date(self.market, codes, trade_date)

    def load_daily_history(
        self,
        codes: Iterable[str],
        trade_date: date,
        *,
        calendar_lookback_days: int = 180,
    ) -> list[Mapping[str, Any]]:
        selected = sorted(set(codes))
        if not selected:
            return []
        start = trade_date - timedelta(days=calendar_lookback_days)
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(
                        Instrument.id.label("instrument_id"),
                        Instrument.code,
                        StockDaily.date.label("trade_date"),
                        StockDaily.close,
                        StockDaily.volume,
                        StockDaily.amount,
                    )
                    .join(StockDaily, StockDaily.instrument_id == Instrument.id)
                    .where(
                        Instrument.market == self.market,
                        Instrument.code.in_(selected),
                        StockDaily.date.between(start, trade_date),
                    )
                    .order_by(Instrument.code, StockDaily.date)
                ).mappings()
            )

    def historical_composite_ranks(self, trade_date: date, codes: Iterable[str]) -> dict[str, dict[int, int]]:
        selected = sorted(set(codes))
        if not selected:
            return {}
        with self.db.get_session() as session:
            dates = list(
                session.execute(
                    select(ETFMomentumSnapshot.trade_date)
                    .where(
                        ETFMomentumSnapshot.market == self.market,
                        ETFMomentumSnapshot.trade_date < trade_date,
                    )
                    .distinct()
                    .order_by(desc(ETFMomentumSnapshot.trade_date))
                    .limit(5)
                ).scalars()
            )
            if not dates:
                return {}
            rows = session.execute(
                select(Instrument.code, ETFMomentumSnapshot.trade_date, ETFMomentumSnapshot.rank)
                .join(Instrument, Instrument.id == ETFMomentumSnapshot.instrument_id)
                .where(
                    ETFMomentumSnapshot.market == self.market,
                    Instrument.market == self.market,
                    Instrument.code.in_(selected),
                    ETFMomentumSnapshot.trade_date.in_(dates),
                    ETFMomentumSnapshot.rank.is_not(None),
                )
            ).all()
        offsets = {snapshot_date: index + 1 for index, snapshot_date in enumerate(dates)}
        result: dict[str, dict[int, int]] = {}
        for code, snapshot_date, rank in rows:
            offset = offsets[snapshot_date]
            if offset in {1, 3, 5}:
                result.setdefault(str(code), {})[offset] = int(rank)
        return result

    def previous_candidate_codes(self, trade_date: date) -> set[str]:
        with self.db.get_session() as session:
            previous_date = session.execute(
                select(func.max(ETFMomentumSnapshot.trade_date)).where(
                    ETFMomentumSnapshot.market == self.market,
                    ETFMomentumSnapshot.trade_date < trade_date,
                )
            ).scalar_one()
            if previous_date is None:
                return set()
            return set(
                session.execute(
                    select(Instrument.code)
                    .join(ETFMomentumSnapshot, ETFMomentumSnapshot.instrument_id == Instrument.id)
                    .where(
                        ETFMomentumSnapshot.market == self.market,
                        ETFMomentumSnapshot.trade_date == previous_date,
                        ETFMomentumSnapshot.is_candidate.is_(True),
                    )
                ).scalars()
            )

    def _write_market_snapshot(
        self, session: Session, trade_date: date, snapshot: Mapping[str, Any] | None, generated_at: datetime
    ) -> None:
        if snapshot is None:
            # A rerun with an explicitly optional benchmark must not expose the previous regime.
            session.execute(
                delete(ETFMarketRotationSnapshot).where(
                    ETFMarketRotationSnapshot.market == self.market,
                    ETFMarketRotationSnapshot.trade_date == trade_date,
                )
            )
            return
        record = {**snapshot, "market": self.market, "trade_date": trade_date, "generated_at": generated_at}
        record.setdefault("diagnostics", {})
        stmt = pg_insert(ETFMarketRotationSnapshot).values(record)
        session.execute(
            stmt.on_conflict_do_update(
                constraint="uix_etf_market_rotation_date_market",
                set_={
                    column.name: getattr(stmt.excluded, column.name)
                    for column in ETFMarketRotationSnapshot.__table__.columns
                    if column.name not in {"id", "trade_date", "market"}
                },
            )
        )

    def _invalidate_ranking_cache(self) -> None:
        from finance_analysis.etf_rotation.ranking_cache import invalidate_market

        invalidate_market(self.market)

    def market_snapshot_by_date(self, trade_date: date) -> dict[str, Any] | None:
        with self.db.get_session() as session:
            snapshot = session.execute(
                select(ETFMarketRotationSnapshot).where(
                    ETFMarketRotationSnapshot.market == self.market,
                    ETFMarketRotationSnapshot.trade_date == trade_date,
                )
            ).scalar_one_or_none()
        if snapshot is None:
            return None
        return {column.name: getattr(snapshot, column.name) for column in ETFMarketRotationSnapshot.__table__.columns}

    def upsert_snapshots(
        self, snapshots: list[dict[str, Any]], *, market_snapshot: Mapping[str, Any] | None
    ) -> int:
        """Commit one market's ranking and regime for the same session together."""
        if not snapshots:
            return 0
        trade_date = snapshots[0]["trade_date"]
        if any(item["trade_date"] != trade_date for item in snapshots):
            raise ValueError("ETF rotation snapshots must share a trade date")
        if market_snapshot is not None and (
            market_snapshot["trade_date"] != trade_date or market_snapshot["market"] != self.market
        ):
            raise ValueError("ETF rotation market snapshot does not match the ranking")
        codes = sorted({str(item["code"]) for item in snapshots})
        with self.db.session_scope() as session:
            symbol_ids = dict(
                session.execute(
                    select(Instrument.code, Instrument.id).where(
                        Instrument.market == self.market,
                        Instrument.code.in_(codes),
                    )
                ).all()
            )
            missing = sorted(set(codes) - set(symbol_ids))
            if missing:
                raise ValueError(f"ETF Rotation symbols are not registered: {', '.join(missing)}")
            generated_at = utc_now()
            metadata_keys = {"code", "market", "name", "category", "theme", "risk_group"}
            column_names = {column.name for column in ETFMomentumSnapshot.__table__.columns}
            records = [
                {
                    **{key: value for key, value in item.items() if key not in metadata_keys and key in column_names},
                    "market": self.market,
                    "instrument_id": symbol_ids[str(item["code"])],
                    "generated_at": generated_at,
                }
                for item in snapshots
            ]
            stmt = pg_insert(ETFMomentumSnapshot).values(records)
            excluded = stmt.excluded
            immutable = {"id", "trade_date", "instrument_id"}
            updates = {
                column.name: getattr(excluded, column.name)
                for column in ETFMomentumSnapshot.__table__.columns
                if column.name not in immutable
            }
            session.execute(
                stmt.on_conflict_do_update(
                    constraint="uix_etf_momentum_snapshot_date_symbol",
                    set_=updates,
                )
            )
            session.execute(
                delete(ETFMomentumSnapshot).where(
                    ETFMomentumSnapshot.market == self.market,
                    ETFMomentumSnapshot.trade_date == records[0]["trade_date"],
                    ETFMomentumSnapshot.instrument_id.not_in(set(symbol_ids[code] for code in codes)),
                )
            )
            self._write_market_snapshot(session, trade_date, market_snapshot, generated_at)
        self._invalidate_ranking_cache()
        return len(records)

    def latest_trade_date(self) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(ETFMomentumSnapshot.trade_date)).where(ETFMomentumSnapshot.market == self.market)
            ).scalar_one()

    def available_trade_dates(self) -> list[date]:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(ETFMomentumSnapshot.trade_date)
                    .where(ETFMomentumSnapshot.market == self.market)
                    .distinct()
                    .order_by(desc(ETFMomentumSnapshot.trade_date))
                ).scalars()
            )

    def rank_history(self, codes: Iterable[str], *, days: int, as_of: date) -> list[dict[str, Any]]:
        """One statement: select sessions before filtering the current universe.

        The outer join preserves sessions containing only former universe members.
        No rank or score is recomputed, including legacy NULL ranks.
        """
        snapshot = ETFMomentumSnapshot
        sessions = (
            select(snapshot.trade_date, func.count().filter(snapshot.rank > 0).label("rank_total"))
            .where(snapshot.market == self.market, snapshot.trade_date <= as_of)
            .group_by(snapshot.trade_date).order_by(snapshot.trade_date.desc()).limit(days).subquery()
        )
        ranks = (
            select(snapshot.trade_date, Instrument.code, snapshot.rank, snapshot.generated_at)
            .join(Instrument, Instrument.id == snapshot.instrument_id)
            .where(snapshot.market == self.market, Instrument.market == self.market, Instrument.code.in_(list(codes)))
            .subquery()
        )
        query = (
            select(sessions.c.trade_date, sessions.c.rank_total, ranks.c.code, ranks.c.rank, ranks.c.generated_at)
            .outerjoin(ranks, ranks.c.trade_date == sessions.c.trade_date)
            .order_by(sessions.c.trade_date, ranks.c.code)
        )
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(query).mappings()]

    @staticmethod
    def _payload(snapshot: ETFMomentumSnapshot, code: str) -> dict[str, Any]:
        return {
            **{column.name: getattr(snapshot, column.name) for column in ETFMomentumSnapshot.__table__.columns},
            "code": code,
        }

    def snapshots_by_date(
        self,
        trade_date: date,
        *,
        sort_by: str = "composite_score",
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sort_column = SORT_FIELDS.get(sort_by)
        if sort_column is None:
            raise ValueError(f"Unsupported ETF Rotation sort field: {sort_by}")
        query = (
            select(ETFMomentumSnapshot, Instrument.code)
            .join(Instrument, Instrument.id == ETFMomentumSnapshot.instrument_id)
            .where(
                ETFMomentumSnapshot.market == self.market,
                Instrument.market == self.market,
                ETFMomentumSnapshot.trade_date == trade_date,
            )
            .order_by(desc(sort_column).nulls_last(), desc(ETFMomentumSnapshot.momentum_score), Instrument.code)
        )
        if limit is not None:
            query = query.limit(limit)
        with self.db.get_session() as session:
            rows = session.execute(query).all()
            return [self._payload(snapshot, str(code)) for snapshot, code in rows]

    def latest_snapshots(self, *, sort_by: str = "composite_score", limit: int | None = None) -> list[dict[str, Any]]:
        latest = self.latest_trade_date()
        return [] if latest is None else self.snapshots_by_date(latest, sort_by=sort_by, limit=limit)

    def candidates_by_date(self, trade_date: date, *, limit: int = 5) -> list[dict[str, Any]]:
        with self.db.get_session() as session:
            rows = session.execute(
                select(ETFMomentumSnapshot, Instrument.code)
                .join(Instrument, Instrument.id == ETFMomentumSnapshot.instrument_id)
                .where(
                    ETFMomentumSnapshot.market == self.market,
                    Instrument.market == self.market,
                    ETFMomentumSnapshot.trade_date == trade_date,
                    ETFMomentumSnapshot.action.in_(("BUY", "HOLD")),
                )
                .order_by(
                    ETFMomentumSnapshot.candidate_rank.asc().nulls_last(),
                    desc(ETFMomentumSnapshot.composite_score),
                    Instrument.code,
                )
                .limit(limit)
            ).all()
            return [self._payload(snapshot, str(code)) for snapshot, code in rows]

    def exits_by_date(self, trade_date: date) -> list[dict[str, Any]]:
        """Return every exit for the day; candidate display limits must never hide exits."""
        with self.db.get_session() as session:
            rows = session.execute(
                select(ETFMomentumSnapshot, Instrument.code)
                .join(Instrument, Instrument.id == ETFMomentumSnapshot.instrument_id)
                .where(
                    ETFMomentumSnapshot.market == self.market,
                    Instrument.market == self.market,
                    ETFMomentumSnapshot.trade_date == trade_date,
                    ETFMomentumSnapshot.action == "EXIT",
                )
                .order_by(
                    ETFMomentumSnapshot.candidate_rank.asc().nulls_last(),
                    desc(ETFMomentumSnapshot.composite_score),
                    Instrument.code,
                )
            ).all()
            return [self._payload(snapshot, str(code)) for snapshot, code in rows]

    def change_rows(self, trade_date: date) -> list[dict]:
        snapshot = ETFMomentumSnapshot
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(Instrument.code, snapshot.state, snapshot.action, snapshot.rank, snapshot.composite_score)
                .join(Instrument, Instrument.id == snapshot.instrument_id)
                .where(snapshot.market == self.market, snapshot.trade_date == trade_date)
            ).mappings()]

    def previous_trade_date(self, trade_date: date) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(ETFMomentumSnapshot.trade_date)).where(
                    ETFMomentumSnapshot.market == self.market,
                    ETFMomentumSnapshot.trade_date < trade_date,
                )
            ).scalar_one()

    def snapshot_history(
        self, code: str, *, limit: int = 60, as_of: date | None = None,
        before_trade_date: date | None = None,
    ) -> list[dict[str, Any]]:
        canonical = str(code).strip().upper()
        with self.db.get_session() as session:
            rows = session.execute(
                select(ETFMomentumSnapshot, Instrument.code)
                .join(Instrument, Instrument.id == ETFMomentumSnapshot.instrument_id)
                .where(
                    ETFMomentumSnapshot.market == self.market,
                    Instrument.market == self.market,
                    Instrument.code == canonical,
                    *([ETFMomentumSnapshot.trade_date <= as_of] if as_of is not None else []),
                    *([ETFMomentumSnapshot.trade_date < before_trade_date] if before_trade_date is not None else []),
                )
                .order_by(desc(ETFMomentumSnapshot.trade_date))
                .limit(limit)
            ).all()
            totals = dict(session.execute(
                select(ETFMomentumSnapshot.trade_date, func.count()).where(
                    ETFMomentumSnapshot.market == self.market,
                    ETFMomentumSnapshot.trade_date.in_([row.trade_date for row, _ in rows]),
                    ETFMomentumSnapshot.rank > 0,
                ).group_by(ETFMomentumSnapshot.trade_date)
            ).all()) if rows else {}
            return [{**self._payload(snapshot, str(row_code)), "rank_total": totals.get(snapshot.trade_date)}
                    for snapshot, row_code in rows]


__all__ = ["ETFRotationRepository", "SORT_FIELDS"]
