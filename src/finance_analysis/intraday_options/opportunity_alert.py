"""Track closed minutes continuously and publish one shared report per quarter-hour."""
import asyncio
from datetime import datetime, timedelta
import json
import logging

from finance_analysis.core.shutdown import join_thread
from finance_analysis.core.time import utc_now
from finance_analysis.database.repositories.opportunity_alert import enabled_symbols, record_observations, save_digest
from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.notification.service import get_notification_service

logger = logging.getLogger(__name__)


async def queue_observation(redis, symbol, sample, quote_at, now):
    if not sample:
        return
    at = datetime.fromisoformat(sample["at"])
    if at > now:
        return
    # Delayed closes can still reveal a protection breach, including the last bar of a session.
    quote_fresh = quote_at and timedelta(0) <= now - quote_at <= timedelta(seconds=60)
    if now - at >= timedelta(minutes=1) or not quote_fresh:
        sample = {**sample, "signals": []}
    key = minute_key(int(now.timestamp()) // 60)
    pipe = redis.pipeline(transaction=True)
    # Keep both variants if a quote arrives after the first risk-only observation.
    variant = "signal" if sample["signals"] else "risk"
    field = f"{sample['at']}|{variant}|{symbol}"
    pipe.hsetnx(key, field, json.dumps(sample, allow_nan=False))
    pipe.expire(key, 180)
    await pipe.execute()


def minute_key(minute):
    return f"rt:opportunity-tracking:minute:{minute}"


def push(message):
    ident, title, content, severity = message
    key = f"rolling-opportunity:{ident}"
    get_notification_service().push_existing(
        content, notification_id=ident, title=title, topic=TelegramTopic.OPPORTUNITIES,
        route_type="alert", severity=severity, dedup_key=key, cooldown_key=key,
    )


async def dispatch_minute(redis, now):
    minute = int(now.timestamp()) // 60
    for bucket in (minute - 2, minute - 1, minute):
        key = minute_key(bucket)
        rows = await redis.hgetall(key)
        if rows:
            # Replay late closes in order. For the same close prefer a signal-bearing observation.
            by_close = {}
            for field in sorted(rows):
                at, _, symbol = field.split("|", 2)
                by_close.setdefault(at, {})[symbol] = rows[field]
            for samples in by_close.values():
                await join_thread(record_observations, samples, now)
            await redis.hdel(key, *rows)


def due_boundary(now):
    """Give the last closed candle time to reach both table publishers."""
    boundary = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    if timedelta(seconds=20) <= now - boundary < timedelta(minutes=1):
        return boundary
    return None


async def dispatch_digest(redis, boundary, now):
    from finance_analysis.contracts.service import live_snapshot
    from finance_analysis.database.repositories.intraday_simulation import load_universe_symbols
    from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
    from finance_analysis.intraday_options.runtime import read_snapshot

    enabled = set(await asyncio.to_thread(enabled_symbols, boundary))
    if not enabled:
        return None
    contracts = (await live_snapshot(redis, symbols=enabled))["items"]
    rows = {row["symbol"]: {**row, "source": "contract", "observed_at": now} for row in contracts}
    stocks = sorted(enabled - rows.keys())
    if stocks:
        universe = set(await asyncio.to_thread(load_universe_symbols))
        fallback = set(stocks) - universe
        snapshot = await read_snapshot(
            RealtimeStateRepository(redis), {}, now, symbols=stocks, compute_symbols=fallback,
        )
        for row in snapshot["items"]:
            rows[row["symbol"]] = {**row, "source": "stock" if row["symbol"] in fallback else "options"}
    return await join_thread(save_digest, boundary, rows)


async def dispatch_loop(redis):
    # External delivery latency must not delay protection or the next minute's decisions.
    pending = asyncio.Queue()

    async def deliver():
        while True:
            message = await pending.get()
            try:
                await join_thread(push, message)
            except Exception:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("短线机会外部推送失败: %s", message[0])

    async def summarize():
        completed = None
        while True:
            now = utc_now()
            boundary = due_boundary(now)
            if boundary is not None and boundary != completed:
                try:
                    message = await dispatch_digest(redis, boundary, now)
                    if message:
                        pending.put_nowait(message)
                    completed = boundary
                except Exception:
                    if asyncio.current_task().cancelling():
                        raise
                    logger.exception("短线机会汇总失败: %s", boundary)
            await asyncio.sleep(1)

    async with asyncio.TaskGroup() as group:
        group.create_task(deliver())
        group.create_task(summarize())
        while True:
            try:
                await dispatch_minute(redis, utc_now())
            except Exception:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("短线机会状态处理失败")
            await asyncio.sleep(1)
