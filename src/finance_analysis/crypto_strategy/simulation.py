"""Forward-only contract simulations. Every preset owns a separate transactional ledger."""
import asyncio
import logging
import time
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select

from finance_analysis.contracts.service import key, read_json
from finance_analysis.crypto_strategy.catalog import CATALOG, INTERVAL_SECONDS, SYMBOL, config
from finance_analysis.database import DatabaseManager
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.repositories import contracts
from finance_analysis.paper_trade.strategies import perpetual_drive as drive
from finance_analysis.paper_trade.strategy import D, MINUTE, PERIOD, STRATEGIES, closed_closes

logger = logging.getLogger(__name__)
INITIAL_EQUITY = D(1000)
MAX_QUOTE_AGE = 15_000


@dataclass(frozen=True)
class MarketTick:
    now: int
    price: Decimal
    bars: list
    benchmark: list


def confirmed(rows, now):
    end = now // MINUTE * MINUTE
    return [row for row in rows if row.get("closed") is True and row["timestamp"] < end]


def evaluate_tick(strategy, settings, tick, previous_decision):
    # Both current presets aggregate minute candles into 5m signals.
    # Keep their decision cadence local to the adapter, independent of the scheduler.
    end = tick.now // PERIOD * PERIOD
    if not tick.bars or tick.bars[-1]["timestamp"] != tick.now // MINUTE * MINUTE - MINUTE:
        return "WAITING_BARS", None
    if not 15_000 <= tick.now - end <= 90_000 or previous_decision == end:
        return "RUNNING", None
    signal = decision(strategy, settings, tick)
    return ("RUNNING" if signal else "WAITING_BARS"), signal


def decision(strategy, settings, tick):
    bars, benchmark, now = tick.bars, tick.benchmark, tick.now
    if strategy == drive.TYPE:
        return drive.evaluate(bars, benchmark, contracts.daily(settings["symbol"], 17), now, settings,
                              require_forming=False)
    closed = closed_closes(bars, now, settings["slow"] * 3 + 1, require_forming=False)
    if closed:
        stamp, closes = closed
        direction, evidence = STRATEGIES[strategy](closes, settings)
        return stamp, direction, evidence
    return None


def protective_exit(trade, price, floating, realized, settings):
    if min(floating, realized + floating) <= -D(settings["max_loss"]):
        return "MAX_LOSS"
    if floating <= -abs(trade.quantity) * trade.entry * D(settings["stop_pct"]) / 100:
        return "STOP_LOSS"
    if trade.profile:
        trade.stage, triggered = drive.ratchet(trade.profile, trade.stage, trade.entry, price, trade.quantity)
        if triggered:
            return "DRIVE_STOP"
    return None


def advance(session, strategy, bars, benchmark, quote, now):
    account = session.get(SimulationAccount, strategy, with_for_update=True)
    if account is None:
        account = SimulationAccount(strategy=strategy, started=now, evaluated=0, realized=D(0))
        session.add(account)
    if now <= account.evaluated:
        return
    account.evaluated = now
    if (not quote or not 0 <= now - quote["timestamp"] <= MAX_QUOTE_AGE
            or (account.quote_time and quote["timestamp"] < account.quote_time) or D(quote["price"]) <= 0):
        account.status = "WAITING_QUOTE"
        return
    settings = config(strategy)
    price = account.price = D(quote["price"])
    account.quote_time = quote["timestamp"]
    account.status = "RUNNING"
    trade = session.scalar(select(SimulationTrade).where(
        SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None)))
    floating = trade.quantity * (price - trade.entry) if trade else D(0)
    reason = protective_exit(trade, price, floating, account.realized, settings) if trade else None
    direction, evidence = None, {}
    if reason:
        # A protective exit consumes this decision window even after a restart.
        account.decision = now // PERIOD * PERIOD
    else:
        tick = MarketTick(now, price, bars, benchmark)
        account.status, signal = evaluate_tick(strategy, settings, tick, account.decision)
        if signal:
            account.decision, direction, evidence = signal
    if trade:
        if not reason and direction and strategy != drive.TYPE and (trade.quantity > 0) != (direction == "LONG"):
            reason = "OPPOSITE_SIGNAL"
        if reason:
            trade.closed, trade.exit, trade.reason, trade.profit = now, price, reason, floating
            account.realized += floating
    elif direction and account.realized > -D(settings["max_loss"]):
        quantity = D(settings["notional"]) / price
        session.add(SimulationTrade(strategy=strategy, symbol=settings["symbol"], opened=now, entry=price,
                                    quantity=quantity if direction == "LONG" else -quantity,
                                    profile=evidence.get("exit_profile"), stage=0))
    if account.realized <= -D(settings["max_loss"]):
        account.status = "MAX_LOSS"


def settle(strategy, bars, benchmark, quote, now):
    with DatabaseManager.get_instance().session_scope() as session:
        advance(session, strategy, bars, benchmark, quote, now)


async def run(redis, stop):
    while not stop.is_set():
        start = time.monotonic()
        quote, rows, btc = await asyncio.gather(
            read_json(redis, key(SYMBOL, "quote"), None), read_json(redis, key(SYMBOL, "minute"), []),
            read_json(redis, key(drive.BENCHMARK, "minute"), []),
        )
        now = time.time_ns() // 1_000_000
        bars, benchmark = confirmed(rows, now), confirmed(btc, now)
        results = await asyncio.gather(*(asyncio.to_thread(settle, strategy, bars, benchmark, quote, now)
                                         for strategy in CATALOG), return_exceptions=True)
        for strategy, result in zip(CATALOG, results):
            if isinstance(result, Exception):
                logger.error("Contract simulation %s failed", strategy, exc_info=result)
        try:
            await asyncio.wait_for(stop.wait(), max(0, INTERVAL_SECONDS - (time.monotonic() - start)))
        except TimeoutError:
            pass


def overview():
    items = []
    now = time.time_ns() // 1_000_000
    with DatabaseManager.get_instance().get_session() as session:
        for strategy, preset in CATALOG.items():
            # One statement keeps the mark, realized P&L and ledger on the same snapshot.
            rows = session.execute(select(SimulationAccount, SimulationTrade).outerjoin(SimulationTrade)
                                   .where(SimulationAccount.strategy == strategy)
                                   .order_by(SimulationTrade.id.desc()).limit(20)).all()
            account = rows[0][0] if rows else None
            trades = [trade for _, trade in rows if trade is not None]
            position = trades[0] if trades and trades[0].closed is None else None
            floating = position.quantity * (account.price - position.entry) if position and account else D(0)
            items.append({
                "strategy": strategy, "name": preset["name"], "symbol": config(strategy)["symbol"],
                "status": ("WAITING" if not account else "STALE" if now - account.evaluated > MAX_QUOTE_AGE
                           else account.status),
                "started": account.started if account else None, "evaluated": account.evaluated if account else None,
                "quote_time": account.quote_time if account else None, "price": account.price if account else None,
                "realized": account.realized if account else None, "unrealized": floating if account else None,
                "equity": INITIAL_EQUITY + account.realized + floating if account else None,
                "trades": [{k: getattr(t, k) for k in ("opened", "closed", "quantity", "entry", "exit",
                                                       "reason", "profit")} for t in trades],
            })
    return {"initial_equity": INITIAL_EQUITY, "items": items}
