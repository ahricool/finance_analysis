"""Read only. All windows half-open. Never load raw Binance account snapshots into a response."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import BigInteger, String, cast, or_, select, tuple_
from sqlalchemy.orm import aliased

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.database.models.crypto_strategy import (
    ContractExecution as Command,
    CryptoStrategyPeriod as Period,
)
from finance_analysis.database.models.crypto_simulation import SimulationTrade, SimulationAccount, SimulationFunding
from finance_analysis.database.models.live_trade import LiveExchangeRecord, LiveAccountSnapshot
from finance_analysis.database.models.paper_trade import PaperExchangeRecord, PaperAccountSnapshot
from finance_analysis.database.models.intraday_simulation import IntradaySimulationTrade as Option
from finance_analysis.database.models.stock_strategies import StockStrategyDay as Day
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.database.models.contracts import FuturesDailyBar

VENUES = {"paper": (PaperExchangeRecord, PaperAccountSnapshot), "live": (LiveExchangeRecord, LiveAccountSnapshot)}


def ms(t):
    return int(t.timestamp() * 1000)


def bounded(db, query, limit=20000):
    rows = db.scalars(query.limit(limit + 1)).all()
    if len(rows) > limit:
        raise ValueError("明细过多，请缩小日期范围或指定标的")
    return rows


def _spanning_orders(commands, until):
    for cmd in commands:
        if coerce_aware_utc(cmd.updated_at) < until or cmd.payload.get("reconcile_only"):
            continue
        order_id = cmd.payload.get("child_id" if cmd.action == "STOP" else "exchange_id")
        try:
            filled = Decimal(str(cmd.payload.get("filled", 0)))
        except ArithmeticError:
            # Invalid receipts are rejected during ownership replay.
            continue
        if order_id and filled.is_finite() and filled > 0:
            yield cmd.symbol, str(order_id)


def _fill_window(record, symbols, since, until, period_end, commands):
    """Reconcile only related fills across the cutoff, including split manual reductions."""
    before = record.timestamp < ms(until)
    if period_end is not None and until == period_end:
        return before
    prior = aliased(record)
    seen = select(prior.symbol, cast(prior.payload["orderId"].as_string(), String)).where(
        prior.symbol.in_(symbols),
        prior.kind == "trade",
        prior.timestamp >= ms(since),
        prior.timestamp < ms(until),
    )
    order = tuple_(record.symbol, cast(record.payload["orderId"].as_string(), String))
    linked = order.in_(seen)
    # A previously placed stop can have its first fill after the cutoff.
    spanning = set(_spanning_orders(commands, until))
    if spanning:
        linked |= order.in_(spanning)
    related = (record.kind == "trade") & linked
    if period_end is not None:
        related &= record.timestamp < ms(period_end)
    return before | related


def simulation(db, key, start, end, symbol):
    t = SimulationTrade
    query = select(t).where(t.strategy == key, t.closed >= ms(start), t.closed < ms(end))
    if symbol:
        query = query.where(t.symbol == symbol)
    return db.get(SimulationAccount, key), bounded(db, query.order_by(t.closed, t.id))


def funding(db, key, rows):
    f = SimulationFunding
    return bounded(
        db,
        select(f).where(
            f.strategy == key,
            f.timestamp >= min(t.opened for t in rows),
            f.timestamp <= max(t.closed for t in rows),
            f.symbol.in_({t.symbol for t in rows}),
        ),
    )


def exchange(db, env, key, start, end, symbol):
    """Period starts are certified flat. Replay only periods with possible reductions in the requested window."""
    record, snapshot = VENUES[env]
    periods = select(Period).where(
        Period.strategy == key,
        Period.environment == env,
        Period.started_at < end,
        or_(Period.ended_at.is_(None), Period.ended_at > start),
    )
    for period in db.scalars(periods.order_by(Period.started_at.desc())):
        since = coerce_aware_utc(period.started_at)
        period_end = coerce_aware_utc(period.ended_at)
        until = min(period_end or end, end)
        # Restart from the last complete flat sync before the filter, including the sync interval.
        if since < start:
            flat = cast(snapshot.payload["flat_since_sync"].as_string(), BigInteger)
            checkpoint = db.scalar(
                select(flat)
                .where(
                    snapshot.observed_at >= since,
                    snapshot.observed_at < start - timedelta(minutes=1),
                    flat.is_not(None),
                )
                .order_by(snapshot.observed_at.desc())
                .limit(1)
            )
            if checkpoint and ms(since) < checkpoint < ms(start):
                since = datetime.fromtimestamp(checkpoint / 1000, UTC)
        filters = [
            Command.environment == env,
            Command.period_id == period.id,
            Command.payload["strategy"].as_string() == key,
            Command.action.in_(("MARKET", "STOP")),
            Command.created_at < until,
            Command.updated_at >= since,
        ]
        if symbol:
            filters.append(Command.symbol == symbol)
        # Manual exits have no reduce-only command. Include opening instructions on carry-in symbols.
        commands = bounded(db, select(Command).where(*filters))
        if not commands:
            continue
        symbols = {c.symbol for c in commands}
        # A command's cumulative filled quantity can include later matches. Reconcile the
        # whole linked order, then apply the report boundary to its last match after merging.
        query = select(record).where(
            record.symbol.in_(symbols),
            record.timestamp >= ms(since),
            _fill_window(record, symbols, since, until, period_end, commands),
            or_(
                record.kind == "trade",
                (record.kind == "income") & (record.payload["incomeType"].as_string() == "FUNDING_FEE"),
            ),
        )
        records = bounded(db, query.order_by(record.timestamp), 50000)
        if not records:
            continue
        # Keep mark samples streaming and project only the compact observations.
        marks = (
            select(snapshot.payload["synced_at"].as_string(), snapshot.payload["marks"])
            .where(
                snapshot.observed_at >= since - timedelta(minutes=1),
                snapshot.observed_at < until,
                snapshot.payload["marks"].as_string().is_not(None),
                snapshot.payload["marks"].as_string() != "{}",
            )
            .order_by(snapshot.observed_at)
        )
        with db.execute(marks.execution_options(yield_per=1000)) as cursor:
            yield period, commands, records, cursor


def stock(db, key, market, start, end):
    filters = [Day.market == market, Day.strategy_key == key]
    first = start.date() - timedelta(days=1)
    last = end.date() + timedelta(days=1)
    versions = db.scalars(select(Day.version).where(*filters, Day.trade_date.between(first, last)).distinct()).all()
    for version in versions:
        scope = [*filters, Day.version == version]
        # Include carry-in positions. The previous empty book is a safe replay boundary.
        flat = db.scalar(
            select(Day.trade_date)
            .where(*scope, Day.trade_date < first, Day.payload["positions"].as_string() == "{}")
            .order_by(Day.trade_date.desc())
            .limit(1)
        )
        q = select(Day.trade_date, Day.payload["fills"], Day.payload["positions"]).where(*scope, Day.trade_date <= last)
        if flat is not None:
            q = q.where(Day.trade_date > flat)
        days = db.execute(q.order_by(Day.trade_date)).all()
        if days:
            yield version, days


def options(db, start, end, symbol):
    query = select(Option).where(
        Option.status == "closed",
        Option.trading_date >= start.date() - timedelta(days=1),
        Option.trading_date <= end.date(),
    )
    if symbol:
        query = query.where(Option.symbol == symbol)
    return bounded(db, query)


def names(db, codes):
    return dict(db.execute(select(Instrument.code, Instrument.name).where(Instrument.code.in_(codes))).all())


def benchmark(db, market, start, end):
    if market == "contract":
        b = FuturesDailyBar
        return db.execute(
            select(b.timestamp, b.close)
            .where(b.symbol == "BTCUSDT", b.timestamp >= ms(start), b.timestamp < ms(end))
            .order_by(b.timestamp)
        )
    code = "510300.SH" if market == "CN" else "SPY.US"
    return db.execute(
        select(StockDaily.date, StockDaily.close)
        .join(Instrument, Instrument.id == StockDaily.instrument_id)
        .where(Instrument.code == code, StockDaily.date >= start.date(), StockDaily.date <= end.date())
        .order_by(StockDaily.date)
    )
