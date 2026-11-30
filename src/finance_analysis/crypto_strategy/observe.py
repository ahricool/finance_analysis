"""Evaluate the selected Live preset on public closed bars independently of account reconciliation."""
import asyncio
import json
import logging
import time

from finance_analysis.contracts.service import key, read_strategy_minutes
from finance_analysis.crypto_strategy.catalog import INTERVAL_SECONDS, SYMBOL, config, decision_period_ms
from finance_analysis.crypto_strategy.service import active
from finance_analysis.database.repositories import contracts, paper_trade
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core
from finance_analysis.paper_trade.strategy import MINUTE

logger = logging.getLogger(__name__)
OBSERVATION_KEY = "futures:live:v1:strategy-observation"


def selection():
    with paper_trade.session_scope() as session:
        period = active(session, "live")
        return (period.id, period.strategy) if period else None


def _safe_json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def load_fa_peer_inputs(redis, symbols, now=None):
    eff_now = int(time.time() * 1000) if now is None else int(now)
    cutoff = eff_now // MINUTE * MINUTE
    ordered = sorted(set(symbols) | {SYMBOL})
    pipe = redis.pipeline(transaction=False)
    for sym in ordered:
        pipe.get(key(sym, "quote"))
        pipe.get(key(sym, "metrics"))
        pipe.get(key(sym, "book"))
    raw = await pipe.execute()
    minute_lists = await asyncio.gather(*(read_strategy_minutes(redis, sym, eff_now) for sym in ordered))
    daily_lists = await asyncio.gather(*(asyncio.to_thread(contracts.daily, sym, 20) for sym in ordered))
    peers = []
    for idx, sym in enumerate(ordered):
        quote = _safe_json(raw[3 * idx])
        metrics = _safe_json(raw[3 * idx + 1])
        book = _safe_json(raw[3 * idx + 2])
        buy_share = ((metrics or {}).get("list_metrics", {}).get("buy_share") or {}).get("value")
        if buy_share is None and isinstance(metrics, dict):
            buy_share = metrics.get("buy_share")
        closed_bars = []
        for row in minute_lists[idx]:
            if not isinstance(row, dict) or row.get("closed") is not True:
                continue
            try:
                ts = int(row["timestamp"])
            except (KeyError, TypeError, ValueError):
                continue
            if ts < cutoff:
                closed_bars.append(row)
        peers.append({
            "symbol": sym,
            "bars": closed_bars,
            "daily": daily_lists[idx],
            "buy_share": buy_share,
            "funding_rate": quote.get("funding_rate") if isinstance(quote, dict) else None,
            "spread_bps": book.get("spread_bps") if isinstance(book, dict) else None,
        })
    return peers


async def observe(redis, strategy, now):
    settings = config(strategy)
    period_ms = decision_period_ms(settings)
    if not 15_000 <= now % period_ms <= 180_000:
        return None
    shared = [row["symbol"] for row in await asyncio.to_thread(contracts.contracts)] or [SYMBOL]
    peers = await load_fa_peer_inputs(redis, shared, now)
    return fa_core.evaluate_single_contract(SYMBOL, peers, now, settings)


async def run(redis):
    while True:
        start = time.monotonic()
        try:
            current = await asyncio.to_thread(selection)
            if current:
                period, strategy = current
                now = int(time.time() * 1000)
                signal = await observe(redis, strategy, now)
                await redis.set(OBSERVATION_KEY, json.dumps({
                    "period": period, "strategy": strategy, "evaluated_at": now,
                    "bar": signal[0] if signal else None, "direction": signal[1] if signal else None,
                }), ex=30)
        except Exception:
            logger.exception("Live strategy observation failed")
        await asyncio.sleep(max(0, INTERVAL_SECONDS - (time.monotonic() - start)))
