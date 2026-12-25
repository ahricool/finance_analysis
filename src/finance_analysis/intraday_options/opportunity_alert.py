"""Process closed minutes and publish each triggered symbol immediately."""
import asyncio
from datetime import datetime, timedelta
import json
import logging

from finance_analysis.core.shutdown import join_thread
from finance_analysis.core.time import utc_now
from finance_analysis.database.repositories.opportunity_alert import record_observations
from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.notification.service import get_notification_service

logger = logging.getLogger(__name__)


async def queue_observation(redis, symbol, sample, quote_at, now, *, waiting=None):
    if not sample:
        return
    at = datetime.fromisoformat(sample["at"])
    if at > now:
        return
    # Delayed closes can still reveal a protection breach, including the last bar of a session.
    quote_fresh = quote_at and timedelta(0) <= now - quote_at <= timedelta(seconds=60)
    expired = now - at >= timedelta(minutes=1)
    if waiting is not None:
        # A close can arrive before the first fresh ticker. Retain at most one
        # candidate per symbol, replacing it on corrections or the next close.
        if not expired and sample["signals"]:
            waiting[symbol] = sample
        else:
            waiting.pop(symbol, None)
    if expired or not quote_fresh:
        sample = {**sample, "signals": []}
    key = minute_key(int(now.timestamp()) // 60)
    pipe = redis.pipeline(transaction=True)
    # Keep both variants if a quote arrives after the first risk-only observation.
    variant = "signal" if sample["signals"] else "risk"
    field = f"{sample['at']}|{variant}|{symbol}"
    pipe.hsetnx(key, field, json.dumps(sample, allow_nan=False))
    pipe.expire(key, 180)
    await pipe.execute()
    if waiting is not None and variant == "signal" and waiting.get(symbol) is sample:
        waiting.pop(symbol)


def minute_key(minute):
    return f"rt:opportunity-tracking:minute:{minute}"


def push(message):
    ident, title, content, severity = message
    key = f"rolling-opportunity:{ident}"
    get_notification_service().push_existing(
        content, notification_id=ident, title=title, topic=TelegramTopic.OPPORTUNITIES,
        route_type="alert", severity=severity, dedup_key=key, cooldown_key=key,
    )


async def dispatch_minute(redis, now, pending):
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
                messages = await join_thread(record_observations, samples, now)
                # Queue committed notifications before Redis acknowledgement. A replay has no new events.
                for message in messages:
                    pending.put_nowait(message)
            await redis.hdel(key, *rows)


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

    async def drain_pending():
        while not pending.empty():
            message = pending.get_nowait()
            try:
                await join_thread(push, message)
            except Exception:
                logger.exception("停机补发短线机会外部推送失败: %s", message[0])

    deliver_task = asyncio.create_task(deliver())
    try:
        while True:
            try:
                await dispatch_minute(redis, utc_now(), pending)
            except Exception:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("短线机会状态处理失败")
            await asyncio.sleep(1)
    finally:
        deliver_task.cancel()
        await asyncio.gather(deliver_task, return_exceptions=True)
        if not pending.empty():
            try:
                await asyncio.wait_for(drain_pending(), timeout=5.0)
            except TimeoutError:
                logger.warning("停机前未能在 5 秒内补发完剩余 %d 条短线机会推送", pending.qsize())
