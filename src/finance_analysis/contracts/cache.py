"""Shared USD-M Redis keys, UTC candle windows and read-only projections."""

import asyncio
import json
import time

from redis.exceptions import RedisError

from finance_analysis.contracts.metrics import LIST_METRIC_MAX_AGE, aligned, summary_readings
from finance_analysis.database.repositories import contracts as repository

MINUTE = 60_000
DAY = 86_400_000
WINDOW = 1440 * MINUTE
STRATEGY_PREFIX = 4 * MINUTE
PREFIX = "futures:market:v1"
QUOTE_TTL = 60


def minute_start(now):
    return now // MINUTE * MINUTE


def window_start(now):
    return minute_start(now) - WINDOW + MINUTE


def prefix_start(now):
    return window_start(now) - STRATEGY_PREFIX


def merge_minutes(previous, fresh, now):
    bars = {bar["timestamp"]: bar for bar in (*previous, *fresh)
            if window_start(now) <= bar["timestamp"] <= minute_start(now)}
    return [bars[key] for key in sorted(bars)]


def merge_prefix_minutes(previous, fresh, now):
    lo, hi = prefix_start(now), window_start(now)
    bars = {
        bar["timestamp"]: {**bar, "closed": True}
        for bar in (*previous, *fresh)
        if isinstance(bar, dict) and bar.get("closed") is True and lo <= bar["timestamp"] < hi
    }
    return [bars[stamp] for stamp in sorted(bars)]


def merge_strategy_minutes(prefix_rows, minute_rows, now):
    lo, cur = prefix_start(now), minute_start(now)
    bars = {}
    for bar in prefix_rows:
        if isinstance(bar, dict) and bar.get("closed") is True and lo <= bar["timestamp"] < window_start(now):
            bars[bar["timestamp"]] = bar
    for bar in minute_rows:
        if isinstance(bar, dict) and window_start(now) <= bar["timestamp"] <= cur:
            if bar.get("closed") is not False or bar["timestamp"] == cur:
                bars[bar["timestamp"]] = bar
    return [bars[stamp] for stamp in sorted(bars)]


def key(symbol, kind):
    return f"{PREFIX}:{symbol}:{kind}"


async def read_json(redis, name, default, *, include_pending_minutes=False):
    raw = await redis.get(name)
    if not raw:
        return default
    value = json.loads(raw)
    if name.endswith(":minute") and not include_pending_minutes:
        # Consumers must not mistake a missing WS close frame for a finalized
        # historical candle. Keep only the current forming minute.
        minute = minute_start(now_ms())
        return [bar for bar in value if bar.get("closed") is not False or bar["timestamp"] == minute]
    if name.endswith(":minute-prefix"):
        return [bar for bar in value if isinstance(bar, dict) and bar.get("closed") is True]
    return value


async def read_strategy_minutes(redis, symbol, now=None):
    eff_now = now_ms() if now is None else int(now)
    prefix_rows, minute_rows = await asyncio.gather(
        read_json(redis, key(symbol, "minute-prefix"), []),
        read_json(redis, key(symbol, "minute"), [], include_pending_minutes=True),
    )
    return merge_strategy_minutes(prefix_rows, minute_rows, eff_now)


def now_ms():
    return int(time.time() * 1000)


async def cached_candles(redis, symbol, interval, *, include_pending_minutes=False):
    """Read just the requested symbol's UTC candle window from the stream cache."""
    bars = None
    current_daily = None
    try:
        if interval != "1d":
            rows = await read_json(redis, key(symbol, "minute"), [], include_pending_minutes=include_pending_minutes)
            bars = merge_minutes([], rows, now_ms())
        if interval != "1m":
            current_daily = await read_json(redis, key(symbol, "daily-current"), None)
            if current_daily and current_daily["timestamp"] != now_ms() // DAY * DAY:
                current_daily = None
    except RedisError:
        # Keep the editable universe and persisted daily chart available.
        bars = [] if interval != "1d" else None
        current_daily = None
    return bars, current_daily


async def live_snapshot(redis, symbol=None, interval=None, *, symbols=None):
    contracts = await asyncio.to_thread(repository.contracts)
    if symbols is not None:
        contracts = [row for row in contracts if row["symbol"] in symbols]
    kinds = ("quote", "analysis", "metrics", "mark", "book")
    keys = [key(row["symbol"], kind) for row in contracts for kind in kinds]
    try:
        cached = iter(await redis.mget(keys) if keys else [])
    except RedisError:
        cached = iter(())
    now = now_ms()
    rows = []
    for contract in contracts:
        row = dict(contract)
        for kind in kinds:
            raw = next(cached, None)
            value = json.loads(raw) if raw else None
            if value and kind in ("quote", "mark", "book") and abs(now - value["timestamp"]) >= QUOTE_TTL * 1000:
                value = None
            if value and kind == "metrics":
                readings = value.pop("list_metrics", None)
                if readings is None:
                    readings = summary_readings(value)
                if readings:
                    row["list_metrics"] = {field: reading for field, reading in readings.items()
                                           if 0 <= now - reading["timestamp"] <= LIST_METRIC_MAX_AGE}
                if value["timestamp"] != aligned(now):
                    value = None
            row[kind] = value
        quote = row["quote"]
        if quote and row["mark"]:
            quote["funding_rate"] = row["mark"]["funding_rate"]
            quote["funding_timestamp"] = row["mark"]["timestamp"]
        elif quote and "funding_timestamp" in quote:
            quote["funding_rate"] = quote["funding_timestamp"] = None
        rows.append(row)
    bars = None
    current_daily = None
    if symbol and symbol in {row["symbol"] for row in rows}:
        bars, current_daily = await cached_candles(redis, symbol, interval)
    return {"items": rows, "symbol": symbol, "minutes": bars, "daily_current": current_daily}
