"""Bounded, read-only history of locally recorded Binance margin balances."""

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import Numeric, String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.database.models.live_trade import LiveAccountSnapshot
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot

BUCKETS = 720


def history(db: Session, environment: Literal["paper", "live"], start: datetime | None, end: datetime | None):
    model = {"paper": PaperAccountSnapshot, "live": LiveAccountSnapshot}[environment]
    order = (model.observed_at, model.id)
    # One incomplete exchange payload must not break the numeric sort for the entire account.
    raw = func.trim(cast(model.payload["account"]["totalMarginBalance"].as_string(), String))
    decimal = r"^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]{1,3})?$"
    query = select(
        model.observed_at.label("time"),
        case((raw.regexp_match(decimal), raw)).label("equity"),
        func.row_number().over(order_by=order).label("seq"),
        func.ntile(BUCKETS).over(order_by=order).label("bucket"),
        func.count().over().label("total"),
    )
    if start is not None:
        query = query.where(model.observed_at >= start.astimezone(UTC))
    if end is not None:
        query = query.where(model.observed_at < end.astimezone(UTC))

    # Reduce in SQL before transferring history. Keep original timestamps, never average away a drawdown.
    points = query.subquery()
    p = points.c
    amount = cast(p.equity, Numeric)
    ranked = select(
        points,
        func.row_number().over(partition_by=p.bucket, order_by=(amount.asc().nulls_last(), p.seq)).label("low"),
        func.row_number().over(partition_by=p.bucket, order_by=(amount.desc().nulls_last(), p.seq)).label("high"),
        func.min(p.seq).filter(amount.is_not(None)).over(partition_by=p.bucket).label("first_seq"),
        func.max(p.seq).filter(amount.is_not(None)).over(partition_by=p.bucket).label("last_seq"),
        func.min(p.seq).filter(amount.is_(None)).over(partition_by=p.bucket).label("gap"),
    ).subquery().c
    statement = (
        select(ranked.time, ranked.equity, ranked.total)
        .where(
            or_(
                ranked.total <= 4 * BUCKETS,
                ranked.seq == ranked.first_seq,
                ranked.seq == ranked.last_seq,
                ranked.low == 1,
                ranked.high == 1,
                ranked.seq == ranked.gap,
            )
        )
        .order_by(ranked.seq)
    )
    rows = db.execute(statement).all()
    return {
        "total": rows[0].total if rows else 0,
        "points": [{"time": coerce_aware_utc(row.time), "equity": row.equity} for row in rows],
    }
