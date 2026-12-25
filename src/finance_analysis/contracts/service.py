"""Single elected streamer publishes real-time USD-M contract data to Redis."""
import asyncio
from datetime import UTC, datetime, timedelta
from itertools import batched
import json
import logging
import time

import websockets
from redis.exceptions import RedisError

from finance_analysis.core.shutdown import bounded_io, pause
from finance_analysis.intraday_options.opportunity_alert import queue_observation
from finance_analysis.contracts.analysis import summarize
from finance_analysis.contracts.cache import (
    DAY,
    MINUTE,
    QUOTE_TTL,
    WINDOW,
    key,
    merge_minutes,
    merge_prefix_minutes,
    minute_start,
    now_ms,
    prefix_start,
    read_json,
    window_start,
)
from finance_analysis.database.repositories import contracts as repository
from finance_analysis.integrations.crypto.binance import BinanceClient, number, parse_bar


def _default_alert_symbols():
    from finance_analysis.database.repositories.opportunity_alert import subscribed_contracts

    return subscribed_contracts()

logger = logging.getLogger(__name__)
WS_MARKET = "wss://fstream.binance.com/market/stream"
# Four streams per symbol. Bound both the subscription count and the handshake URL length.
WS_SYMBOLS_PER_CONNECTION = 32
MINUTE_TTL = WINDOW // 1000


def missing_minutes(bars, now, *, start=None):
    """Check the actual natural-minute grid, not just the number of records."""
    indexed = {b["timestamp"]: b for b in bars}
    current = minute_start(now)
    lo = window_start(now) if start is None else start
    return [
        stamp for stamp in range(lo, current + MINUTE, MINUTE)
        if stamp not in indexed or (stamp != current and not indexed[stamp].get("closed", True))
    ]


def complete_minutes(bars, now):
    return not missing_minutes(bars, now)


def stream_url(symbols):
    streams = [
        f"{symbol.lower()}@{kind}" for symbol in sorted(symbols)
        for kind in ("ticker", "markPrice@1s", "kline_1m", "kline_1d")
    ]
    return WS_MARKET + "?streams=" + "/".join(streams)


def ws_bar(event):
    k = event["k"]
    interval = k["i"]
    period = {"1m": MINUTE, "1d": DAY}[interval]
    stamp = int(k["t"])
    if stamp % period or int(k["T"]) != stamp + period - 1 or not isinstance(k["x"], bool):
        raise ValueError("Invalid Binance stream candle boundary")
    row = parse_bar([stamp, k["o"], k["h"], k["l"], k["c"], k["v"], k["T"], k["q"]])
    return {**row, "closed": k["x"], "event_time": int(event["E"])}


class UniverseChanged(Exception):
    """Reconnect to the new shared contract subscriptions."""


class ContractCollector:
    def __init__(self, redis, client, connect=None, *, can_write=None, alert_symbols_loader=None):
        self.can_write = can_write
        self.redis = redis
        self.client = client
        self.connect = connect or websockets.connect
        self._alert_symbols_loader = alert_symbols_loader or _default_alert_symbols
        self._alert_symbols_lock = asyncio.Lock()
        self._alert_symbols_loaded = False
        self.alert_symbols: frozenset[str] | None = None
        self._alert_symbols_at: float = 0.0
        self.minute_slots = asyncio.Semaphore(4)
        self.analysis_slots = asyncio.Semaphore(8)
        self.minutes = {}
        self.prefix = {}
        self.quotes = {}
        self.awaiting_quote = {}
        self.funding = {}
        self.daily_current = {}
        self.dirty = set()

    async def symbols(self):
        return {row["symbol"] for row in await asyncio.to_thread(repository.contracts)}

    async def refresh_alert_symbols(self, *, min_interval: float = 0.0):
        async with self._alert_symbols_lock:
            if min_interval > 0 and time.monotonic() - self._alert_symbols_at < min_interval:
                return
            try:
                subscribed = frozenset(await asyncio.to_thread(self._alert_symbols_loader))
            except Exception:
                self._alert_symbols_at = time.monotonic()
                logger.warning("Failed to refresh subscribed contract alert symbols", exc_info=True)
                return
            self.alert_symbols = subscribed
            self._alert_symbols_at = time.monotonic()
            for symbol in list(self.awaiting_quote):
                if symbol not in subscribed:
                    self.awaiting_quote.pop(symbol, None)

    async def load(self, symbols):
        self.minutes = {}
        self.prefix = {}
        self.quotes, self.funding, self.daily_current = {}, {}, {}
        self.dirty.clear()
        self.awaiting_quote.clear()
        self._alert_symbols_loaded = True
        await self.refresh_alert_symbols()
        now = now_ms()
        for symbol in symbols:
            mark = await read_json(self.redis, key(symbol, "mark"), None)
            if mark:
                self.funding[symbol] = mark
            prefix_rows = await read_json(self.redis, key(symbol, "minute-prefix"), [])
            rows = await read_json(self.redis, key(symbol, "minute"), [])
            cached = merge_minutes([], rows, now)
            # Legacy snapshots have no close flag. Their final historical bar
            # may have been forming at disconnect, so force REST reconciliation.
            self.minutes[symbol] = {
                b["timestamp"]: {
                    **b,
                    "closed": b.get("closed", b["timestamp"] < minute_start(now) and b is not cached[-1]),
                }
                for b in cached
            }
            kept_prefix = merge_prefix_minutes(prefix_rows, rows, now)
            self.prefix[symbol] = {b["timestamp"]: b for b in kept_prefix}
            if cached:
                self.dirty.add((symbol, "analysis"))
            if cached and any("closed" not in b for b in cached):
                self.dirty.add((symbol, "minute"))

    def update_minute(self, symbol, row, now):
        stamp = row["timestamp"]
        if prefix_start(now) <= stamp < window_start(now):
            if row.get("closed") is not True:
                return
            p_rows = self.prefix.setdefault(symbol, {})
            previous = p_rows.get(stamp)
            if previous and all(previous.get(k) == value for k, value in row.items()):
                return
            p_rows[stamp] = {**row, "received_at_ms": now}
            self.dirty.add((symbol, "minute"))
            return
        if not window_start(now) <= stamp <= minute_start(now):
            return
        rows = self.minutes[symbol]
        previous = rows.get(stamp)
        if previous:
            if previous.get("closed") is True and not row.get("closed"):
                return
            if (previous.get("closed") == row.get("closed")
                    and previous.get("event_time", 0) > row.get("event_time", 0)):
                return
        if previous and all(previous.get(k) == value for k, value in row.items()):
            return
        if row.get("closed"):
            self.dirty.add((symbol, "analysis"))
        rows[stamp] = {**row, "received_at_ms": now}
        self.dirty.add((symbol, "minute"))

    async def repair_minutes(self, symbol):
        async with self.minute_slots:
            now = now_ms()
            combined = (*self.prefix.get(symbol, {}).values(), *self.minutes[symbol].values())
            missing = missing_minutes(combined, now, start=prefix_start(now))
            if not missing:
                return
            # Start at the earliest gap; do not refetch a full day for a short
            # disconnect. Incoming WS events continue meanwhile.
            start = missing[0]
            count = (minute_start(now) - start) // MINUTE + 1
            fresh = await self.client.klines(symbol, "1m", start, limit=1500 if count >= 1440 else count)
            for bar in fresh:
                stamp = bar["timestamp"]
                # A REST snapshot begun before live updates must not overwrite
                # a newer WS forming candle or a confirmed close.
                if stamp >= minute_start(now) and stamp in self.minutes[symbol]:
                    continue
                self.update_minute(symbol, {**bar, "closed": stamp < minute_start(now)}, now_ms())

    def accept_event(self, event, symbols, now):
        symbol, kind = event["s"], event["e"]
        if symbol not in symbols:
            return
        event_time = int(event["E"])
        if event_time > now + MINUTE:
            raise ValueError("Future Binance event")
        if kind == "24hrTicker":
            previous = self.quotes.get(symbol)
            if previous and previous["timestamp"] >= event_time:
                return
            quote = {
                "price": number(event["c"]), "change_pct": number(event["P"]),
                "turnover": number(event["q"]), "timestamp": event_time,
            }
            if quote["price"] <= 0 or quote["turnover"] < 0:
                raise ValueError("Invalid Binance ticker")
            self.quotes[symbol] = quote
            self.dirty.add((symbol, "quote"))
        elif kind == "markPriceUpdate":
            previous = self.funding.get(symbol)
            if not previous or previous["timestamp"] < event_time:
                mark = number(event["p"]) if event.get("p") else None
                index = number(event["i"]) if event.get("i") else None
                self.funding[symbol] = {
                    "timestamp": event_time, "mark_price": mark, "index_price": index,
                    "basis": mark / index - 1 if mark and index else None,
                    "funding_rate": number(event["r"]), "next_funding": int(event["T"]) if event.get("T") else None,
                }
                self.dirty.add((symbol, "mark"))
                if symbol in self.quotes:
                    self.dirty.add((symbol, "quote"))
        elif kind == "kline":
            row = ws_bar(event)
            if event["k"]["i"] == "1m":
                self.update_minute(symbol, row, now)
            elif row["timestamp"] == now // DAY * DAY:
                previous = self.daily_current.get(symbol)
                if not previous or row["event_time"] > previous["event_time"]:
                    self.daily_current[symbol] = row
                    self.dirty.add((symbol, "daily-current"))

    async def flush(self):
        """Coalesce updates: never serialize a 1440-bar array for each WS frame."""
        dirty, self.dirty = self.dirty, set()
        if not dirty:
            return
        now = now_ms()
        pipe = self.redis.pipeline(transaction=True)
        writes = 0
        analyses = {}
        for symbol, kind in dirty:
            if kind == "analysis":
                # The display cache includes the forming minute. Recover the oldest closed slot
                # from the existing prefix without changing display or strategy cache boundaries.
                bars = sorted(self.minutes[symbol].values(), key=lambda b: b["timestamp"])
                analyses[symbol] = bars, tuple(self.prefix.get(symbol, {}).values())
            elif kind == "minute":
                rows = self.minutes[symbol]
                p_rows = self.prefix.setdefault(symbol, {})
                prefix_merged = merge_prefix_minutes(p_rows.values(), rows.values(), now)
                self.prefix[symbol] = {row["timestamp"]: row for row in prefix_merged}
                merged = merge_minutes([], rows.values(), now)
                self.minutes[symbol] = {row["timestamp"]: row for row in merged}
                if merged:
                    pipe.set(key(symbol, kind), json.dumps(merged), ex=MINUTE_TTL)
                    writes += 1
                if prefix_merged:
                    pipe.set(key(symbol, "minute-prefix"), json.dumps(prefix_merged), ex=MINUTE_TTL)
                    writes += 1
            elif kind == "mark":
                mark = self.funding[symbol]
                ttl = QUOTE_TTL - max(0, (now - mark["timestamp"]) // 1000)
                if ttl > 0:
                    pipe.set(key(symbol, kind), json.dumps(mark), ex=ttl)
                    writes += 1
            elif kind == "quote":
                quote = self.quotes[symbol]
                age = max(0, (now - quote["timestamp"]) // 1000)
                if age >= QUOTE_TTL:
                    continue
                funding = self.funding.get(symbol)
                rate = funding["funding_rate"] if funding and now - funding["timestamp"] < QUOTE_TTL * 1000 else None
                pipe.set(key(symbol, kind), json.dumps({**quote, "funding_rate": rate,
                                                       "funding_timestamp": funding["timestamp"] if funding else None}), ex=QUOTE_TTL - age)
                writes += 1
            elif kind == "daily-current":
                row = self.daily_current[symbol]
                if row["timestamp"] == now // DAY * DAY:
                    pipe.set(key(symbol, kind), json.dumps(row), ex=180)
                    writes += 1
        # Refresh subscribed contract alerts before minute-close fanout if cache is older than 2s,
        # so newly enabled alerts take effect on the very next closed minute even during warmup/repair.
        if analyses and (self._alert_symbols_loaded or self.alert_symbols is not None) and time.monotonic() - self._alert_symbols_at >= 2.0:
            await self.refresh_alert_symbols(min_interval=2.0)
            now = now_ms()
        # Freeze all mutable market inputs before yielding to live WS updates.
        alert_symbols = self.alert_symbols
        quotes_snapshot = {symbol: dict(self.quotes[symbol]) for symbol in analyses if symbol in self.quotes}
        now_dt = datetime.fromtimestamp(now / 1000, UTC)

        async def run_analysis(symbol, bars, prefix):
            nonlocal writes
            include_alerts = alert_symbols is None or symbol in alert_symbols
            try:
                async with self.analysis_slots:
                    summary = await asyncio.to_thread(
                        summarize, symbol, bars, now, include_alerts=include_alerts, alert_prefix=prefix
                    )
                sample = summary.pop("alert_observation", None) if summary else None
                encoded = json.dumps(summary)
            except Exception:
                logger.warning("USD-M analysis failed for %s", symbol, exc_info=True)
                return
            pipe.set(key(symbol, "analysis"), encoded, ex=120)
            writes += 1
            if sample:
                quote = quotes_snapshot.get(symbol) or {}
                sample.update(contract=True, price=quote.get("price"), change_pct=quote.get("change_pct"))
                await self.queue_alert(symbol, sample, quote.get("timestamp"))

        async with asyncio.TaskGroup() as group:
            for symbol, kind in dirty:
                if kind != "quote" or symbol in analyses or symbol not in self.awaiting_quote:
                    continue
                if alert_symbols is not None and symbol not in alert_symbols:
                    self.awaiting_quote.pop(symbol, None)
                    continue
                pending_sample = self.awaiting_quote[symbol]
                if now_dt - datetime.fromisoformat(pending_sample["at"]) >= timedelta(minutes=1):
                    self.awaiting_quote.pop(symbol, None)
                    continue
                quote = self.quotes[symbol]
                if 0 <= now - quote["timestamp"] <= MINUTE:
                    sample = dict(pending_sample, price=quote["price"], change_pct=quote["change_pct"])
                    group.create_task(self.queue_alert(symbol, sample, quote["timestamp"]))
            for symbol, (bars, prefix) in analyses.items():
                group.create_task(run_analysis(symbol, bars, prefix))
        if self.can_write and not await self.can_write():
            return
        if writes:
            await pipe.execute()

    async def queue_alert(self, symbol, sample, quote_at):
        if self.can_write and not await self.can_write():
            return
        try:
            when = datetime.fromtimestamp(quote_at / 1000, UTC) if quote_at is not None else None
            await queue_observation(self.redis, symbol, sample, when, datetime.now(UTC), waiting=self.awaiting_quote)
        except RedisError:
            self.dirty.add((symbol, "analysis"))
            logger.warning("USD-M opportunity observation will retry for %s", symbol, exc_info=True)

    async def receive(self, socket, symbols):
        while True:
            raw = await asyncio.wait_for(socket.recv(), timeout=60)
            try:
                event = json.loads(raw)["data"]
                self.accept_event(event, symbols, now_ms())
            except (ValueError, TypeError, KeyError, ArithmeticError):
                logger.debug("Invalid USD-M market stream frame")

    async def repair_all(self, symbols):
        async def one(symbol):
            try:
                await self.repair_minutes(symbol)
            except Exception:
                logger.warning("USD-M minute backfill failed for %s", symbol, exc_info=True)

        await asyncio.gather(*(one(symbol) for symbol in symbols))

    async def maintain(self, symbols, warmup=None):
        if warmup is not None:
            await asyncio.shield(warmup)
        last_repair = -60.0
        while True:
            if await self.symbols() != symbols:
                raise UniverseChanged
            await self.refresh_alert_symbols()
            if time.monotonic() - last_repair >= 60:
                await self.repair_all(symbols)
                last_repair = time.monotonic()
            await asyncio.sleep(10)

    async def flush_loop(self, finishing):
        while not await pause(finishing, 1):
            await self.flush()

    async def receive_group(self, group, connected):
        async with self.connect(stream_url(group), open_timeout=15, ping_interval=30, ping_timeout=20) as socket:
            connected.set()
            await self.receive(socket, group)

    async def run_session(self, symbols):
        await self.load(symbols)
        # Start history and the live subscription independently: REST failure
        # must not prevent quotes or live candles from arriving over WS.
        warmup = asyncio.create_task(self.repair_all(symbols))
        connected = asyncio.Event()
        tasks = [
            asyncio.create_task(self.receive_group(frozenset(group), connected))
            for group in batched(sorted(symbols), WS_SYMBOLS_PER_CONNECTION)
        ]
        tasks.append(asyncio.create_task(self.maintain(symbols, warmup)))
        finishing = asyncio.Event()
        writer = asyncio.create_task(self.flush_loop(finishing), name="contract-flush")

        async def finish_session():
            # The writer may have swapped out dirty and be awaiting EXEC. Do
            # not cancel or replay that batch. Flush only newly dirtied keys.
            finishing.set()
            for task in tasks:
                task.cancel()
            if connected.is_set() or stopping:
                warmup.cancel()
            results = await asyncio.gather(*tasks, warmup, return_exceptions=True)
            await writer
            if self.dirty:
                await self.flush()
                if self.dirty:
                    raise RuntimeError("Contract final flush incomplete")
            if stopping:
                for task, result in zip([*tasks, warmup], results, strict=True):
                    # A disconnect already observed by wait() started this cleanup.
                    # Only new failures during shutdown should override cancellation.
                    if task in done:
                        continue
                    if isinstance(result, Exception) and not isinstance(result, UniverseChanged):
                        raise result

        stopping = False
        done = set()
        try:
            done, _ = await asyncio.wait([*tasks, writer], return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except asyncio.CancelledError:
            stopping = True
            raise
        finally:
            # A stop can also arrive during ordinary disconnect cleanup.
            cleanup = asyncio.create_task(finish_session(), name="contract-session-drain")
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                stopping = True
                warmup.cancel()
                await cleanup
                raise

    async def run(self):
        delay = 1
        while True:
            started = time.monotonic()
            try:
                symbols = await self.symbols()
                if not symbols:
                    await asyncio.sleep(10)
                    continue
                await self.run_session(symbols)
                delay = 1
            except UniverseChanged:
                delay = 1
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                if asyncio.current_task().cancelling():
                    raise
                logger.warning("USD-M market stream disconnected; reconnecting", exc_info=True)
                if time.monotonic() - started >= 60:
                    delay = 1
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)


async def run_collector(redis, *, can_write=None):
    client = BinanceClient()
    try:
        from finance_analysis.contracts.metric_sync import liquidity_loop, metric_loop

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(ContractCollector(redis, client, can_write=can_write).run())
            tasks.create_task(metric_loop(redis, client))
            tasks.create_task(liquidity_loop(redis, client))
    finally:
        await bounded_io(client.close())
