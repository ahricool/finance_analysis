"""Explicit transactional state changes for Paper Trade; exchange payloads are immutable identifiers."""

from datetime import timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.core.time import utc_now
from finance_analysis.database import DatabaseManager
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperExchangeRecord,
    PaperTradeControl,
)
from finance_analysis.integrations.crypto.account_records import equity_history_point, normalize_ids


def session_scope():
    return DatabaseManager.get_instance().session_scope()


def trade_control_dict(row):
    return {
        "enabled": bool(row and row.enabled),
        "updated_at": row.updated_at.replace(tzinfo=timezone.utc).isoformat() if row else None,
    }


def trade_control():
    with session_scope() as s:
        return trade_control_dict(s.get(PaperTradeControl, 1))


def locked_trade_control(s):
    s.execute(
        insert(PaperTradeControl)
        .values(id=1, enabled=False, updated_at=utc_now())
        .on_conflict_do_nothing(index_elements=["id"])
    )
    return s.get(PaperTradeControl, 1, with_for_update=True)


def bind_account(alias):
    """Bind before storing private facts; a partial first sync cannot mix accounts."""
    if not alias:
        raise ValueError("DEMO_ACCOUNT_ID_UNAVAILABLE")
    with session_scope() as s:
        row = locked_trade_control(s)
        previous = s.scalar(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1))
        old_alias = row.account_alias or (previous.payload.get("account_alias") if previous else None)
        if old_alias and old_alias != alias:
            raise ValueError("DEMO_ACCOUNT_CHANGED")
        row.account_alias = alias


def put_records(kind, rows):
    id_key = {"order": "orderId", "algo": "algoId", "trade": "id", "income": "tranId"}[kind]
    with session_scope() as s:
        for source in rows:
            row = normalize_ids(source)
            stamp = int(row.get("updateTime", row.get("time", row.get("createTime", 0))))
            exchange_id = str(row[id_key])
            if kind == "income":
                exchange_id = f"{row['incomeType']}:{exchange_id}"
            old = s.get(
                PaperExchangeRecord,
                (kind, row.get("symbol") or "", exchange_id),
                with_for_update=True,
                populate_existing=True,
            )
            if old:
                if stamp < old.timestamp:
                    continue
                state_field = "status" if kind == "order" else "algoStatus"
                terminal = {"FILLED", "CANCELED", "EXPIRED", "FINISHED", "REJECTED", "EXPIRED_IN_MATCH"}
                if (
                    kind in {"order", "algo"}
                    and old.payload.get(state_field) in terminal
                    and row.get(state_field) not in terminal
                ):
                    continue
                row = {**old.payload, **row}
            statement = insert(PaperExchangeRecord).values(
                kind=kind,
                symbol=row.get("symbol") or "",
                exchange_id=exchange_id,
                timestamp=stamp,
                payload=row,
            )
            s.execute(
                statement.on_conflict_do_update(
                    index_elements=["kind", "symbol", "exchange_id"],
                    set_={"timestamp": statement.excluded.timestamp, "payload": statement.excluded.payload},
                    where=statement.excluded.timestamp >= PaperExchangeRecord.timestamp,
                )
            )


def records(kind):
    with session_scope() as s:
        return [
            row.payload
            for row in s.scalars(
                select(PaperExchangeRecord)
                .where(PaperExchangeRecord.kind == kind)
                .order_by(PaperExchangeRecord.timestamp, PaperExchangeRecord.exchange_id)
            )
        ]


def save_snapshot(payload):
    with session_scope() as s:
        latest = s.scalar(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1))
        # Persist bounded cadence of equity points; latest view always advances.
        now = utc_now()
        if latest and (now - latest.observed_at.replace(tzinfo=timezone.utc)).total_seconds() < 60:
            latest.payload = payload
        else:
            if latest:
                latest.payload = equity_history_point(latest.payload)
            s.add(PaperAccountSnapshot(payload=payload, observed_at=now))


def snapshots():
    with session_scope() as s:
        rows = list(s.scalars(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1440)))
        return (
            rows[0].payload if rows else None,
            [
                {
                    "time": row.observed_at.replace(tzinfo=timezone.utc).isoformat(),
                    "equity": row.payload.get("account", {}).get("totalMarginBalance"),
                }
                for row in reversed(rows)
            ],
        )
