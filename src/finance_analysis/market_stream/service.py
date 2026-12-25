"""Shared realtime calculations with independent Longbridge and CN polling feeds."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable

from finance_analysis.core.shutdown import Shutdown, bounded_io, pause
from finance_analysis.core.time import utc_now
from finance_analysis.intraday_options.config import SYMBOLS as INTRADAY_OPTION_SYMBOLS
from finance_analysis.integrations.market_data.providers.longbridge.normalizer import MarketEvent, event_to_candle
from finance_analysis.integrations.market_data.providers.longbridge.streaming import LongbridgeStreamingClient
from finance_analysis.integrations.market_data.realtime_state.models import CandleState, QuoteState, TrendState
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.market_stream.config import (
    MarketStreamConfig,
    is_regular_trade_session,
    market_trading_date,
    market_timezone,
    us_minute_cutoff,
)
from finance_analysis.market_stream.leader_lock import ElectedRedis, LeaderLock, service_redis
from finance_analysis.market_stream.patterns.detector import calculate_pattern_state
from finance_analysis.market_stream.patterns.features import quote_updates_preview_bar
from finance_analysis.market_stream.patterns.models import PatternState
from finance_analysis.market_stream.session import previous_session_date, session_bounds, us_minute_session
from finance_analysis.market_stream.subscription_manager import (
    SubscriptionManager,
    WarmupFinalizer,
    WarmupTaskKey,
)
from finance_analysis.market_stream.symbol_state import (
    ConnectionStatus,
    SubscriptionTarget,
    SymbolRuntimeState,
    SymbolStatus,
)
from finance_analysis.intraday_options.scoring import rolling_bars, trend_summary
from finance_analysis.intraday_options.opportunities import calculate_opportunities, table_summary
from finance_analysis.intraday_options.opportunity_alert import queue_observation, dispatch_loop
from finance_analysis.intraday_options.alert_window import Minute, stock_minutes
from finance_analysis.intraday_options.opportunity_tracking import observation
from finance_analysis.market_stream.trend import calculate_ma_trend
from finance_analysis.market_stream.warmup import LongbridgeHistoryLoader, merge_warmup_bars, warmup_bar_starts
from finance_analysis.market_stream.watchlist_monitor import WatchListMonitor, load_stream_targets
from finance_analysis.stocks.markets import MarketType

logger = logging.getLogger(__name__)
QUOTE_SNAPSHOT_RETRY_SECONDS = 60
FULL_QUOTE_SNAPSHOT_FIELDS = ("last_price", "pre_close", "open", "high", "low")


def _has_complete_quote_snapshot(payload: dict[str, Any]) -> bool:
    fields = FULL_QUOTE_SNAPSHOT_FIELDS
    if not is_regular_trade_session(payload.get("trade_session")):
        fields = tuple(name for name in fields if name != "open")
    for name in fields:
        value = payload.get(name)
        if value is None:
            return False
        try:
            if name != "pre_close" and Decimal(str(value)) <= 0:
                return False
        except (ArithmeticError, TypeError, ValueError):
            return False
    return True


@dataclass(slots=True)
class WarmupResult:
    symbol: str
    market_type: MarketType
    cached: list[CandleState]
    historical: list[CandleState]
    elapsed_seconds: float
    history_error: Exception | None = None


def _session_alert_minutes(symbol, market, bars, now, previous):
    # CN/HK replace the entire display window each day. Only merge observations from earlier days.
    local = bars[-1].bar_time.astimezone(market_timezone(market))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return stock_minutes(symbol, bars, now, previous, int(midnight.timestamp()) // 60)


async def _queue_stock_alert(owner, symbol, sample, *, retry=False):
    if owner.lease_lost or not sample:
        return
    now = utc_now()
    quote = owner.quotes.get(symbol)
    quote_at = None
    if (quote and quote.last_price and quote.last_price > 0 and quote.timestamp_kind != "received"
            and quote.received_at and timedelta(0) <= now - quote.received_at <= timedelta(seconds=30)):
        quote_at = quote.event_time
    if retry and now - datetime.fromisoformat(sample["at"]) >= timedelta(minutes=1):
        owner.awaiting_quote.pop(symbol, None)
        return
    if retry and (not quote_at or not timedelta(0) <= now - quote_at <= timedelta(minutes=1)):
        return
    if quote_at:
        change = None
        if quote.pre_close and quote.pre_close > 0:
            change = (float(quote.last_price / quote.pre_close) - 1) * 100
        sample = dict(sample, price=float(quote.last_price), change_pct=change)
    await queue_observation(owner.repository.redis, symbol, sample, quote_at, now, waiting=owner.awaiting_quote)


class MarketStreamService:
    def __init__(
        self,
        *,
        config: MarketStreamConfig | None = None,
        repository: RealtimeStateRepository | None = None,
        watchlist_monitor: WatchListMonitor | None = None,
        client_factory: Any = LongbridgeStreamingClient,
        history_loader: Any | None = None,
    ) -> None:
        self.config = config or MarketStreamConfig.from_env()
        self.repository = repository or RealtimeStateRepository(
            service_redis(self.config.redis_url),
            bar_limit=self.config.bar_limit,
            removed_ttl_seconds=self.config.removed_symbol_cache_ttl_seconds,
            retain_session=True,
            clock=utc_now,
        )
        self.watchlist_monitor = watchlist_monitor or WatchListMonitor()
        self.history_loader = history_loader or LongbridgeHistoryLoader()
        self.event_queue: asyncio.Queue[MarketEvent] = asyncio.Queue(maxsize=self.config.event_queue_size)
        self.quotes: dict[str, QuoteState] = {}
        self.bars_1m: dict[str, deque[CandleState]] = {}
        self.awaiting_quote: dict[str, dict] = {}
        self.alert_history: dict[str, list[Minute]] = {}
        self.alert_symbols: frozenset[str] | None = None
        self._alert_symbols_at: float = 0.0
        self._alert_symbols_lock: asyncio.Lock = asyncio.Lock()
        self._stock_alerts_enabled = self.watchlist_monitor.loader is load_stream_targets
        self.current_candles: dict[str, CandleState] = {}
        self.warming_buffers: dict[
            WarmupTaskKey,
            dict[datetime, CandleState],
        ] = {}
        self.symbol_locks: dict[str, asyncio.Lock] = {}
        self.pending_quotes: dict[str, QuoteState] = {}
        self.pending_candles: dict[str, CandleState] = {}
        self.pending_bars: dict[str, dict[datetime, CandleState]] = {}
        self.pending_trends: dict[str, TrendState] = {}
        self.pending_patterns: dict[str, PatternState] = {}
        self.pattern_states: dict[str, PatternState] = {}
        self.pending_unconfirmed_candle_events: dict[str, MarketEvent] = {}
        self.pattern_preview_calculated_at: dict[str, float] = {}
        self.pattern_preview_tasks: dict[str, asyncio.Task[None]] = {}
        self.quote_snapshot_dates: dict[str, date] = {}
        self.quote_snapshot_attempts: dict[str, datetime] = {}
        self.regular_session_closes: dict[str, dict[date, Decimal]] = {}
        self.last_event_at: datetime | None = None
        self.redis_degraded = False
        self.subscription_reconcile_task = None
        self.shutdown = Shutdown("Streamer")
        self.stop_event = self.shutdown.stop
        self.lease_lost = False
        self.background = []
        self._background_stopped = False
        self.instance_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.warmup_semaphore = asyncio.Semaphore(self.config.warmup_concurrency)
        self.manager = SubscriptionManager(
            client_factory=client_factory,
            event_sink=self._enqueue_event,
            warmup_loader=self._load_warmup,
            warmup_apply=self._apply_warmup,
            state_callback=self._write_symbol_state,
            removal_callback=self._remove_symbol_state,
            desired_loader=self._reload_desired_targets,
            connection_cleanup_callback=self._cleanup_connection_buffers,
            minimum_history_bars=self.config.minimum_history_bars,
            isolated_symbols=frozenset(INTRADAY_OPTION_SYMBOLS),
        )
        from finance_analysis.market_stream.cn_feed import CnQuoteFeed

        self.cn_feed = CnQuoteFeed(self)
        self.leader_lock = LeaderLock(
            self.repository.redis,
            ttl_seconds=self.config.leader_lock_ttl_seconds,
            on_failure=self._fence,
        )

    def _fence(self):
        self.lease_lost = self.shutdown.failed = True
        self.request_stop()

    def _state(self, symbol):
        return self.cn_feed.states.get(symbol) or self.manager.symbol_states.get(symbol)

    def _tracked(self, symbol):
        return symbol in self.cn_feed.targets or symbol in self.manager.desired_targets

    def _symbol_lock(self, symbol: str) -> asyncio.Lock:
        return self.symbol_locks.setdefault(symbol, asyncio.Lock())

    def request_stop(self) -> None:
        if not self._background_stopped:
            self._background_stopped = True
            for task in self.background:
                task.cancel()
        self.shutdown.request()
        self.manager.request_stop()

    async def _sync_isolated_symbols(self) -> None:
        from finance_analysis.database.repositories.intraday_simulation import load_universe_symbols

        try:
            symbols = await asyncio.to_thread(load_universe_symbols)
            if symbols:
                self.manager.isolated_symbols = frozenset(symbols)
        except Exception as exc:
            logger.debug("刷新日内期权隔离标的集合失败，沿用现有配置: %s", exc)

    async def run(self) -> bool:
        # Bootstrap once before any concurrent simulation/watchlist worker uses the singleton.
        from finance_analysis.database.session import DatabaseManager
        self.repository.redis = ElectedRedis(self.leader_lock)
        watcher = asyncio.create_task(self.shutdown.watch(), name="streamer-shutdown")
        renewer = None
        producers = []
        try:
            await asyncio.to_thread(DatabaseManager.get_instance)
            if not self.stop_event.is_set():
                if await self.leader_lock.acquire():
                    renewer = asyncio.create_task(self._renew_leader_lock(), name="market-stream-lock")
                    if not self.stop_event.is_set():
                        await self._serve(producers, self.background)
                else:
                    logger.error("Leader Lock 获取失败，已有 streamer 实例运行")
                    self.shutdown.failed = True
        except Exception:
            self.shutdown.failed = True
            logger.exception("%s service failed", self.shutdown.name)
        finally:
            self.request_stop()
            if renewer is not None:
                await self._drain(producers, self.background)
            await self.shutdown.finish(renewer, self.leader_lock, self.repository, watcher)
        return not self.shutdown.failed

    async def _serve(self, tasks, background):
        from finance_analysis.contracts.service import run_collector

        background.extend([
            asyncio.create_task(dispatch_loop(self.repository.redis), name="rolling-opportunity-notifications"),
            asyncio.create_task(
                run_collector(self.repository.redis, can_write=self._can_publish), name="contract-market",
            ),
        ])
        tasks.extend([
            asyncio.create_task(self._consume_events(), name="market-stream-events"),
            asyncio.create_task(self._flush_unconfirmed_candle_events(), name="market-stream-candle-merge"),
            asyncio.create_task(self._flush_redis(), name="market-stream-redis"),
            asyncio.create_task(self._heartbeat(), name="market-stream-heartbeat"),
            asyncio.create_task(self._prune_us_minute_history(), name="market-stream-us-minute-retention"),
            asyncio.create_task(self._refresh_quote_snapshots(), name="market-stream-quote-snapshots"),
        ])
        await self._sync_isolated_symbols()
        if self.stop_event.is_set():
            return
        snapshot = await self.watchlist_monitor.poll()
        if self.stop_event.is_set():
            return
        self.manager.desired_targets = {s: t for s, t in snapshot.targets.items() if t.market_type != "CN"}
        await self.cn_feed.reconcile({s: t for s, t in snapshot.targets.items() if t.market_type == "CN"})
        if self.stop_event.is_set():
            return
        startup = asyncio.create_task(self.manager.start(), name="market-stream-connect")
        tasks.extend(
            [
                startup,
                asyncio.create_task(self._poll_watchlist(), name="market-stream-watchlist"),
                asyncio.create_task(self.cn_feed.run(), name="market-stream-cn"),
                asyncio.create_task(self.cn_feed.run_minutes(), name="market-stream-cn-minutes"),
                asyncio.create_task(self._check_connection(), name="market-stream-health"),
            ]
        )
        stop = asyncio.create_task(self.stop_event.wait(), name="streamer-stop")
        try:
            watching = {stop, *tasks, *background}
            while not self.stop_event.is_set():
                done, watching = await asyncio.wait(watching, return_when=asyncio.FIRST_COMPLETED)
                if startup in done and not startup.cancelled() and startup.exception() is None:
                    done.remove(startup)  # Successful startup is a one-shot operation.
                if done and not self.stop_event.is_set():
                    self.shutdown.failed = True
                    logger.error("Streamer task stopped unexpectedly: %s", [t.get_name() for t in done])
                    return
        finally:
            stop.cancel()
            await asyncio.gather(stop, return_exceptions=True)

    async def _drain(self, producers, background):
        await self.shutdown.step("subscriptions", self.manager.quiesce())
        await self.shutdown.join("feed and periodic flush", producers)
        if self.subscription_reconcile_task is not None:
            await self.shutdown.join("reconcile", [self.subscription_reconcile_task])
        await self.shutdown.join("previews", list(self.pattern_preview_tasks.values()), cancel=True)
        await self.shutdown.join("contracts and alerts", background, cancelled_ok=True)
        if not self.lease_lost and await self._check_lease():
            await self.shutdown.step("events", self._drain_events())
        if not self.lease_lost and await self._check_lease():
            await self.shutdown.step("final flush", self._flush_pending_redis())
        await self.shutdown.step("close SDK", self.manager.stop())

    async def _drain_events(self):
        # Do not push merged candles into a possibly full bounded queue.
        while not self.event_queue.empty() and not self.lease_lost:
            await self._process_event(self.event_queue.get_nowait())
        pending, self.pending_unconfirmed_candle_events = self.pending_unconfirmed_candle_events, {}
        for event in pending.values():
            if self.lease_lost:
                return False
            try:
                await self._handle_event(event)
            except Exception:
                self.shutdown.failed = True
                logger.exception("Failed to drain candle %s", event.symbol)
        # Preserve live bars received while historical warmup was still outstanding.
        for key, buffer in self.warming_buffers.items():
            state = self._state(key.symbol)
            if (state and state.generation == key.symbol_generation and self._tracked(key.symbol)
                    and key.connection_generation == self.manager.connection_generation and buffer):
                self._queue_pending_bars(key.symbol, buffer.values())
                self.pending_candles[key.symbol] = max(buffer.values(), key=lambda bar: bar.bar_time)

    def _enqueue_event(self, event: MarketEvent) -> None:
        if self.stop_event.is_set() or event.connection_generation < self.manager.connection_generation:
            return
        if event.event_type == "candle_1m":
            if not bool(event.payload.get("confirmed")):
                previous = self.pending_unconfirmed_candle_events.get(event.symbol)
                if previous is None or (event.event_time, event.received_at) >= (
                    previous.event_time,
                    previous.received_at,
                ):
                    self.pending_unconfirmed_candle_events[event.symbol] = event
                return
            pending = self.pending_unconfirmed_candle_events.get(event.symbol)
            if pending is not None and pending.event_time <= event.event_time:
                self.pending_unconfirmed_candle_events.pop(event.symbol, None)
        self._put_event_nowait(event)

    def _put_event_nowait(self, event: MarketEvent) -> None:
        try:
            self.event_queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("行情事件队列已满，丢弃事件: type=%s symbol=%s", event.event_type, event.symbol)

    async def _flush_unconfirmed_candle_events(self) -> None:
        interval = self.config.unconfirmed_candle_merge_interval_ms / 1000
        while not self.stop_event.is_set():
            if await pause(self.stop_event, interval):
                return
            self._flush_unconfirmed_candle_events_once()

    def _flush_unconfirmed_candle_events_once(self) -> None:
        pending, self.pending_unconfirmed_candle_events = self.pending_unconfirmed_candle_events, {}
        for event in pending.values():
            self._put_event_nowait(event)

    async def _poll_watchlist(self) -> None:
        while not self.stop_event.is_set():
            try:
                await self._sync_isolated_symbols()
                snapshot = await self.watchlist_monitor.poll()
                if self.stop_event.is_set():
                    return
                await self.cn_feed.reconcile({s: t for s, t in snapshot.targets.items() if t.market_type == "CN"})
                previous = self.subscription_reconcile_task
                if self.stop_event.is_set():
                    return
                if previous is None or previous.done():
                    if previous is not None:
                        try:
                            previous.result()
                        except Exception:
                            logger.warning("Longbridge 订阅对账失败", exc_info=True)
                    self.subscription_reconcile_task = asyncio.create_task(
                        self.manager.reconcile({s: t for s, t in snapshot.targets.items() if t.market_type != "CN"})
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("读取或同步 WatchList 失败: %s", exc)
            await pause(self.stop_event, self.config.watchlist_poll_seconds)

    async def _reload_desired_targets(self) -> dict[str, SubscriptionTarget]:
        await self._sync_isolated_symbols()
        targets = (await self.watchlist_monitor.poll()).targets
        return {s: t for s, t in targets.items() if t.market_type != "CN"}

    async def _consume_events(self) -> None:
        while not self.stop_event.is_set():
            try:
                event = await asyncio.wait_for(self.event_queue.get(), timeout=0.25)
            except TimeoutError:
                continue
            await self._process_event(event)

    async def _process_event(self, event):
        try:
            if not self.lease_lost:
                await self._handle_event(event)
        except Exception as exc:
            if self.stop_event.is_set():
                self.shutdown.failed = True
            logger.warning("行情事件处理失败: symbol=%s error=%s", event.symbol, exc)
        finally:
            self.event_queue.task_done()

    async def _handle_event(self, event: MarketEvent) -> None:
        if event.connection_generation != self.manager.connection_generation:
            return
        state = self._state(event.symbol)
        if state is None or not self._tracked(event.symbol):
            return
        if state.status in {SymbolStatus.REMOVING, SymbolStatus.INACTIVE, SymbolStatus.PENDING}:
            return
        if event.event_time > event.received_at + timedelta(seconds=30):
            return
        self.last_event_at = event.received_at
        if event.event_type in {"quote", "quote_snapshot", "quote_reference"}:
            quote = self.quotes.setdefault(event.symbol, QuoteState(symbol=event.symbol))
            payload = dict(event.payload)
            quote_date = market_trading_date(event.event_time, state.market_type)
            previous_close = self._previous_regular_close(event.symbol, state.market_type, quote_date)
            if previous_close is not None:
                payload["pre_close"] = previous_close
            event_time = (
                quote.event_time if event.event_type == "quote_reference" and quote.event_time else event.event_time
            )
            received_at = (
                quote.received_at if event.event_type == "quote_reference" and quote.received_at else event.received_at
            )
            if quote.merge(
                payload,
                event_time=event_time,
                received_at=received_at,
                trading_date=quote_date,
            ):
                if event.event_type == "quote":
                    state.last_quote_at = event.received_at
                    state.last_quote_trading_date = quote_date
                if event.event_type == "quote_snapshot" and _has_complete_quote_snapshot(event.payload):
                    self.quote_snapshot_dates[event.symbol] = quote_date
                    self.quote_snapshot_attempts.pop(event.symbol, None)
                self.pending_quotes[event.symbol] = quote
                waiting = self.awaiting_quote.get(event.symbol)
                if waiting:
                    try:
                        await _queue_stock_alert(self, event.symbol, waiting, retry=True)
                    except Exception:
                        logger.exception("形态提醒报价恢复入队失败: %s", event.symbol)
                await self._schedule_pattern_preview(event.symbol, state.market_type, quote=quote)
        elif event.event_type == "candle_1m":
            candle = event_to_candle(event)
            if state.market_type == "US":
                inferred = us_minute_session(candle.bar_time, candle.trade_session)
                if not candle.trade_session or (inferred != "regular" and is_regular_trade_session(candle.trade_session)):
                    candle.trade_session = inferred
            if candle.is_valid():
                await self._handle_candle(candle, event.connection_generation)
        logger.debug("行情事件: type=%s symbol=%s", event.event_type, event.symbol)

    async def _handle_candle(self, candle: CandleState, connection_generation: int) -> None:
        state: SymbolRuntimeState | None = None
        accepted = False
        count = 0
        async with self._symbol_lock(candle.symbol):
            if connection_generation != self.manager.connection_generation:
                return
            state = self._state(candle.symbol)
            if state is None or not self._tracked(candle.symbol):
                return
            if state.status in {SymbolStatus.REMOVING, SymbolStatus.INACTIVE, SymbolStatus.PENDING}:
                return
            state.last_candle_at = candle.received_at
            if state.status == SymbolStatus.WARMING:
                key = WarmupTaskKey(candle.symbol, state.generation, connection_generation)
                buffer = self.warming_buffers.setdefault(key, {})
                existing = buffer.get(candle.identity)
                if existing is None or (candle.confirmed, candle.received_at) >= (
                    existing.confirmed, existing.received_at
                ):
                    buffer[candle.identity] = candle
                return
            accepted, count = self._update_live_candle_memory(candle, state)

        if not accepted or state is None or self.lease_lost:
            return
        if candle.confirmed:
            try:
                await self.repository.upsert_bars(candle.symbol, [candle])
                self._discard_pending_bars(candle.symbol, [candle])
                self.redis_degraded = False
            except Exception as exc:
                self._queue_pending_bars(candle.symbol, [candle])
                self.redis_degraded = True
                logger.warning("Redis K 线写入失败: symbol=%s error=%s", candle.symbol, exc)
            if state.market_type == "US":
                self._remember_regular_session_closes(candle.symbol, state.market_type, [candle])
            await self._update_trend_state(
                candle.symbol, state.market_type, as_of=max(candle.received_at, candle.bar_time + timedelta(minutes=1)),
            )
            self.pattern_preview_calculated_at.pop(candle.symbol, None)
            self._cancel_pattern_preview_task(candle.symbol)
            await self._update_pattern_state(candle.symbol, state.market_type)
        else:
            await self._schedule_pattern_preview(candle.symbol, state.market_type)
        if (
            state.status in {SymbolStatus.INSUFFICIENT_HISTORY, SymbolStatus.ERROR}
            and count >= self.config.minimum_history_bars
        ):
            if candle.symbol in self.cn_feed.states:
                state.status = SymbolStatus.ACTIVE
                state.bars_count = count
                await self._write_symbol_state(state)
            else:
                await self.manager.bars_updated(candle.symbol, count, symbol_generation=state.generation)

    def _update_live_candle_memory(
        self,
        candle: CandleState,
        state: SymbolRuntimeState,
    ) -> tuple[bool, int]:
        previous_current = self.current_candles.get(candle.symbol)
        candle_date = market_trading_date(candle.bar_time, state.market_type)
        if state.trading_date is not None and candle_date < state.trading_date and state.market_type != "US":
            return False, len(self.bars_1m.get(candle.symbol, ()))
        if state.trading_date is not None and candle_date > state.trading_date:
            self._remember_regular_session_closes(
                candle.symbol,
                state.market_type,
                self.bars_1m.get(candle.symbol, ()),
            )
            if state.market_type != "US":
                prev_bars = self.bars_1m.pop(candle.symbol, None)
                if prev_bars:
                    self.alert_history[candle.symbol] = stock_minutes(
                        candle.symbol, prev_bars, utc_now(), self.alert_history.get(candle.symbol, ()),
                    )
                self.current_candles.pop(candle.symbol, None)
            self.pattern_states.pop(candle.symbol, None)
            self.pending_patterns.pop(candle.symbol, None)
            self.pattern_preview_calculated_at.pop(candle.symbol, None)
            self._cancel_pattern_preview_task(candle.symbol)
        state.trading_date = max(state.trading_date or candle_date, candle_date)

        memory_limit = self.config.bar_limit + (state.market_type == "US")
        bars = self.bars_1m.setdefault(candle.symbol, deque(maxlen=memory_limit))
        existing = {bar.identity: bar for bar in bars}
        previous = existing.get(candle.identity)
        if previous is not None and previous.indicator_input() == candle.indicator_input():
            return False, len(bars)
        if previous is not None and (candle.confirmed, candle.received_at) < (
            previous.confirmed,
            previous.received_at,
        ):
            return False, len(bars)
        existing[candle.identity] = candle
        ordered = sorted(existing.values(), key=lambda item: item.bar_time)
        if state.market_type == "US":
            cutoff = us_minute_cutoff(max(ordered[-1].bar_time, candle.received_at))
            ordered = [bar for bar in ordered if bar.bar_time >= cutoff]
            if not ordered or candle.bar_time < cutoff:
                return False, len(bars)
        updated = deque(ordered[-memory_limit:], maxlen=memory_limit)
        self.bars_1m[candle.symbol] = updated
        current = updated[-1]
        self.current_candles[candle.symbol] = current
        if previous_current is None or previous_current.identity != current.identity:
            self.pattern_preview_calculated_at.pop(candle.symbol, None)
            self._cancel_pattern_preview_task(candle.symbol)
        self.pending_candles[candle.symbol] = current
        return True, len(updated)

    def _previous_regular_close(self, symbol: str, market_type: MarketType, quote_date: date) -> Decimal | None:
        closes = self.regular_session_closes.get(symbol)
        return closes.get(previous_session_date(market_type, quote_date)) if closes else None

    def _remember_regular_session_closes(
        self,
        symbol: str,
        market_type: MarketType,
        bars: Iterable[CandleState],
    ) -> None:
        closes: dict[date, Decimal] = {}
        for bar in bars:
            if not bar.confirmed or bar.partial or bar.sampled or not is_regular_trade_session(bar.trade_session):
                continue
            session_date = market_trading_date(bar.bar_time, market_type)
            bounds = session_bounds(market_type, session_date)
            if bounds and bar.bar_time == bounds[1] - timedelta(minutes=1):
                closes[session_date] = bar.close
        if not closes:
            return
        remembered = self.regular_session_closes.setdefault(symbol, {})
        remembered.update(closes)
        self.regular_session_closes[symbol] = {day: remembered[day] for day in sorted(remembered)[-2:]}
        quote = self.quotes.get(symbol)
        if quote is None or quote.event_time is None:
            return
        quote_date = market_trading_date(quote.event_time, market_type)
        previous_close = self._previous_regular_close(symbol, market_type, quote_date)
        if previous_close is not None:
            quote.pre_close = previous_close
            self.pending_quotes[symbol] = quote

    async def _refresh_stock_alert_symbols(self, *, min_interval: float = 2.0) -> None:
        from finance_analysis.database.repositories.opportunity_alert import subscribed_stocks

        async with self._alert_symbols_lock:
            if self.alert_symbols is not None and time.monotonic() - self._alert_symbols_at < min_interval:
                return
            if self.alert_symbols is None and self._alert_symbols_at > 0 and time.monotonic() - self._alert_symbols_at < min_interval:
                return
            try:
                subscribed = frozenset(await asyncio.to_thread(subscribed_stocks))
            except Exception:
                self._alert_symbols_at = time.monotonic()
                logger.warning("刷新证券形态提醒订阅失败", exc_info=True)
                return
            self.alert_symbols = subscribed
            self._alert_symbols_at = time.monotonic()
            for symbol in list(self.awaiting_quote):
                if symbol not in subscribed:
                    self.awaiting_quote.pop(symbol, None)

    async def _update_trend_state(
        self,
        symbol: str,
        market_type: MarketType,
        *,
        as_of: datetime,
    ) -> None:
        try:
            bars = list(self.bars_1m.get(symbol, ()))
            trend = calculate_ma_trend(
                bars,
                market_type=market_type,
                as_of=as_of,
            )
        except Exception as exc:
            logger.warning("1 分钟趋势计算失败: symbol=%s error=%s", symbol, exc, exc_info=True)
            return
        now = utc_now()
        ordered = rolling_bars(symbol, bars, now)
        if ordered:
            try:
                opportunities = await asyncio.to_thread(calculate_opportunities, ordered)
                if trend.bar_time == ordered[-1].bar_time:
                    trend.opportunity = table_summary(opportunities)
                alert_symbols = getattr(self, "alert_symbols", None)
                if getattr(self, "_stock_alerts_enabled", False):
                    if time.monotonic() - getattr(self, "_alert_symbols_at", 0.0) >= 2.0:
                        await self._refresh_stock_alert_symbols(min_interval=2.0)
                        alert_symbols = self.alert_symbols
                if alert_symbols is None or symbol in alert_symbols:
                    combined, windows = await asyncio.to_thread(trend_summary, ordered, ordered[0].bar_time)
                    if market_type == "US":
                        minutes = await asyncio.to_thread(stock_minutes, symbol, bars, now)
                    else:
                        minutes = _session_alert_minutes(
                            symbol, market_type, bars, now, self.alert_history.get(symbol, ())
                        )
                        self.alert_history[symbol] = minutes
                    sample = await asyncio.to_thread(
                        observation, opportunities, ordered, combined, windows, minutes=minutes
                    )
                    await _queue_stock_alert(self, symbol, sample)
            except Exception:
                logger.exception("短线机会计算或入队失败: %s", symbol)
        try:
            if self.lease_lost:
                return
            await self.repository.write_trend_state(trend)
            self.pending_trends.pop(symbol, None)
        except Exception as exc:
            self.pending_trends[symbol] = trend
            self.redis_degraded = True
            logger.warning("Redis 趋势写入失败: symbol=%s error=%s", symbol, exc)

    async def _update_pattern_state(
        self,
        symbol: str,
        market_type: MarketType,
        *,
        defer_write: bool = False,
    ) -> None:
        try:
            pattern = calculate_pattern_state(
                list(self.bars_1m.get(symbol, ())),
                market_type=market_type,
                include_preview=True,
                quote=self.quotes.get(symbol),
            )
        except Exception as exc:
            logger.warning("1 分钟形态计算失败: symbol=%s error=%s", symbol, exc, exc_info=True)
            return
        if pattern.symbol != symbol:
            pattern = replace(pattern, symbol=symbol)
        self.pattern_states[symbol] = pattern
        if defer_write:
            self.pending_patterns[symbol] = pattern
            return
        try:
            if self.lease_lost:
                return
            await self.repository.write_pattern_state(pattern)
            if self.lease_lost:
                return
            await self.repository.record_pattern_event(pattern, utc_now())
            self.pending_patterns.pop(symbol, None)
        except Exception as exc:
            self.pending_patterns[symbol] = pattern
            self.redis_degraded = True
            logger.warning("Redis 形态写入失败: symbol=%s error=%s", symbol, exc)

    async def _schedule_pattern_preview(
        self,
        symbol: str,
        market_type: MarketType,
        *,
        quote: QuoteState | None = None,
    ) -> None:
        """Calculate an unfinished-bar preview at most once per configured interval."""
        candle = self.current_candles.get(symbol)
        if candle is None or candle.confirmed:
            return
        if quote is not None and not quote_updates_preview_bar(candle, quote, market_type):
            return
        now = time.monotonic()
        interval = self.config.pattern_preview_interval_seconds
        previous = self.pattern_preview_calculated_at.get(symbol)
        if previous is not None and now - previous < interval and not self.stop_event.is_set():
            if symbol not in self.pattern_preview_tasks:
                state = self._state(symbol)
                if state is not None:
                    delay = interval - (now - previous)
                    self.pattern_preview_tasks[symbol] = asyncio.create_task(
                        self._update_pattern_preview_after_delay(
                            symbol,
                            market_type,
                            symbol_generation=state.generation,
                            connection_generation=self.manager.connection_generation,
                            delay=delay,
                        ),
                        name=f"market-stream-pattern-preview-{symbol}",
                    )
            return
        self._cancel_pattern_preview_task(symbol)
        self.pattern_preview_calculated_at[symbol] = now
        await self._update_pattern_state(symbol, market_type, defer_write=True)

    async def _update_pattern_preview_after_delay(
        self,
        symbol: str,
        market_type: MarketType,
        *,
        symbol_generation: int,
        connection_generation: int,
        delay: float,
    ) -> None:
        """Run one trailing preview refresh with the newest in-memory candle and quote."""
        task = asyncio.current_task()
        try:
            await asyncio.sleep(max(0, delay))
            state = self._state(symbol)
            candle = self.current_candles.get(symbol)
            if (
                connection_generation != self.manager.connection_generation
                or state is None
                or state.generation != symbol_generation
                or not self._tracked(symbol)
                or state.status in {SymbolStatus.REMOVING, SymbolStatus.INACTIVE, SymbolStatus.PENDING}
                or candle is None
                or candle.confirmed
            ):
                return
            self.pattern_preview_calculated_at[symbol] = time.monotonic()
            await self._update_pattern_state(symbol, market_type, defer_write=True)
        except asyncio.CancelledError:
            raise
        finally:
            if self.pattern_preview_tasks.get(symbol) is task:
                self.pattern_preview_tasks.pop(symbol, None)

    def _cancel_pattern_preview_task(self, symbol: str) -> None:
        task = self.pattern_preview_tasks.pop(symbol, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _load_warmup(
        self,
        symbol: str,
        market_type: MarketType,
        symbol_generation: int,
        connection_generation: int,
    ) -> WarmupResult:
        started = time.monotonic()
        logger.info(
            "warmup 开始: %s market=%s symbol_generation=%s connection_generation=%s",
            symbol,
            market_type,
            symbol_generation,
            connection_generation,
        )
        async with self.warmup_semaphore:
            cached: list[CandleState] = []
            try:
                cached = await self.repository.get_recent_bars(symbol, self.config.bar_limit)
            except Exception as exc:
                self.redis_degraded = True
                logger.warning("Redis warmup 恢复失败: symbol=%s error=%s", symbol, exc)
            historical: list[CandleState] = []
            history_error = None
            # A complete regular session does not prove extended-hours coverage.
            if not self.stop_event.is_set() and (
                market_type == "US" or not self._cache_has_current_session(cached, market_type)
            ):
                try:
                    historical = await self.history_loader.fetch(symbol, market_type, self.config.bar_limit)
                except Exception as exc:
                    history_error = exc
                    logger.warning("历史分钟回补失败，保留缓存: symbol=%s error=%s", symbol, exc)
            return WarmupResult(
                symbol,
                market_type,
                cached,
                historical,
                time.monotonic() - started,
                history_error,
            )

    def _cache_has_current_session(
        self,
        bars: list[CandleState],
        market_type: MarketType,
        *,
        now: datetime | None = None,
    ) -> bool:
        now = now or utc_now()
        expected = set(warmup_bar_starts(now, market_type))
        available = {
            bar.bar_time
            for bar in bars
            if bar.confirmed
            and bar.is_valid()
            and not bar.partial
            and not bar.sampled
            and is_regular_trade_session(bar.trade_session)
        }
        return expected <= available

    async def _apply_warmup(
        self,
        state: SymbolRuntimeState,
        connection_generation: int,
        result: WarmupResult | None,
        error: Exception | None,
        finalize: WarmupFinalizer,
    ) -> bool:
        key = WarmupTaskKey(state.symbol, state.generation, connection_generation)
        buffered_count = 0
        bars: list[CandleState] = []
        trading_date: date | None = None
        async with self._symbol_lock(state.symbol):
            current = self._state(state.symbol)
            target = self.manager.desired_targets.get(state.symbol)
            if (
                current is not state
                or target is None
                or target.market_type != state.market_type
                or connection_generation != self.manager.connection_generation
                or state.status != SymbolStatus.WARMING
            ):
                return False
            buffered = list(self.warming_buffers.pop(key, {}).values())
            buffered_count = len(buffered)
            base_bars = [] if result is None else result.cached + result.historical
            memory_limit = self.config.bar_limit + (state.market_type == "US")
            bars = merge_warmup_bars(base_bars, buffered, limit=memory_limit)
            self._remember_regular_session_closes(state.symbol, state.market_type, bars)
            if bars:
                trading_date = max(market_trading_date(bar.bar_time, state.market_type) for bar in bars)
                if state.market_type == "US":
                    observed = max(bars[-1].bar_time, max(bar.received_at for bar in bars))
                    if self.repository.clock:
                        observed = max(observed, self.repository.clock())
                    cutoff = us_minute_cutoff(observed)
                    bars = [bar for bar in bars if bar.bar_time >= cutoff]
                else:
                    # Preserve warmup minutes still inside the alert horizon before trimming the display session.
                    self.alert_history[state.symbol] = _session_alert_minutes(
                        state.symbol, state.market_type, bars, utc_now(), self.alert_history.get(state.symbol, ()),
                    )
                    bars = [bar for bar in bars if market_trading_date(bar.bar_time, state.market_type) == trading_date]
            else:
                trading_date = market_trading_date(utc_now(), state.market_type)
            self.bars_1m[state.symbol] = deque(bars, maxlen=memory_limit)
            if bars:
                self.current_candles[state.symbol] = bars[-1]
                self.pending_candles[state.symbol] = bars[-1]
            else:
                self.current_candles.pop(state.symbol, None)
                self.pending_candles.pop(state.symbol, None)
            finalize(len(bars), error or (result.history_error if result else None), trading_date)

        try:
            confirmed_bars = [bar for bar in bars if bar.confirmed]
            if self.lease_lost:
                return False
            await self.repository.upsert_bars(state.symbol, confirmed_bars)
            if bars and not self.lease_lost:
                await self.repository.write_current_candle(bars[-1])
            self._discard_pending_bars(state.symbol, confirmed_bars)
            self.redis_degraded = False
        except Exception as exc:
            self._queue_pending_bars(state.symbol, confirmed_bars)
            self.redis_degraded = True
            logger.warning("Redis warmup 写入失败: symbol=%s error=%s", state.symbol, exc)
        if confirmed_bars:
            await self._update_trend_state(
                state.symbol, state.market_type, as_of=confirmed_bars[-1].bar_time + timedelta(minutes=1),
            )
        await self._update_pattern_state(state.symbol, state.market_type)
        if bars and not bars[-1].confirmed:
            self.pattern_preview_calculated_at[state.symbol] = time.monotonic()
        logger.info(
            "warmup 数据合并: %s cache=%s history=%s realtime=%s final=%s elapsed=%.3fs",
            state.symbol,
            len(result.cached) if result is not None else 0,
            len(result.historical) if result is not None else 0,
            buffered_count,
            len(bars),
            result.elapsed_seconds if result is not None else 0.0,
        )
        return True

    async def _flush_redis(self) -> None:
        interval = self.config.redis_flush_interval_ms / 1000
        while not self.stop_event.is_set():
            if await pause(self.stop_event, interval):
                return
            if not await self._flush_pending_redis() and self.stop_event.is_set():
                self.shutdown.failed = True

    async def _flush_pending_redis(self) -> bool:
        quotes, candles, bars, trends, patterns = (
            self.pending_quotes,
            self.pending_candles,
            self.pending_bars,
            self.pending_trends,
            self.pending_patterns,
        )
        self.pending_quotes, self.pending_candles, self.pending_bars, self.pending_trends, self.pending_patterns = (
            {},
            {},
            {},
            {},
            {},
        )
        if not quotes and not candles and not bars and not trends and not patterns:
            return True
        try:
            if quotes or candles or trends or patterns:
                await bounded_io(self.repository.write_batch(quotes, candles, trends, patterns))
                quotes, candles, trends, patterns = {}, {}, {}, {}
            if self.lease_lost:
                return False
            if bars:
                batch = {symbol: list(items.values()) for symbol, items in bars.items()}
                await bounded_io(self.repository.upsert_bars_batch(batch))
            self.redis_degraded = False
            return True
        except Exception as exc:
            self.redis_degraded = True
            if isinstance(exc, TimeoutError):
                self.leader_lock.fence()
            if self.lease_lost:
                logger.error("Redis batch unresolved or fenced, skipping replay: %s", exc)
                return False
            for symbol, quote in quotes.items():
                self.pending_quotes.setdefault(symbol, quote)
            for symbol, candle in candles.items():
                self.pending_candles.setdefault(symbol, candle)
            for symbol, items in bars.items():
                self._queue_pending_bars(symbol, items.values())
            for symbol, trend in trends.items():
                self.pending_trends.setdefault(symbol, trend)
            for symbol, pattern in patterns.items():
                self.pending_patterns.setdefault(symbol, pattern)
            logger.warning("Redis 批量写入失败，稍后重试: %s", exc)
            return False

    def _queue_pending_bars(self, symbol: str, bars: Iterable[CandleState]) -> None:
        pending = self.pending_bars.setdefault(symbol, {})
        for bar in bars:
            if not bar.confirmed:
                continue
            existing = pending.get(bar.identity)
            if existing is None or (bar.confirmed, bar.received_at) >= (
                existing.confirmed,
                existing.received_at,
            ):
                pending[bar.identity] = bar
        if len(pending) > self.config.bar_limit:
            retained = sorted(pending.items(), key=lambda item: item[0])[-self.config.bar_limit :]
            self.pending_bars[symbol] = dict(retained)
        elif not pending:
            self.pending_bars.pop(symbol, None)

    def _discard_pending_bars(self, symbol: str, bars: Iterable[CandleState]) -> None:
        pending = self.pending_bars.get(symbol)
        if not pending:
            return
        for bar in bars:
            queued = pending.get(bar.identity)
            if queued is not None and queued.received_at <= bar.received_at:
                pending.pop(bar.identity)
        if not pending:
            self.pending_bars.pop(symbol, None)

    async def _write_symbol_state(self, state: SymbolRuntimeState) -> None:
        try:
            if self.lease_lost:
                return
            await self.repository.write_subscription(
                state.symbol,
                state.redis_mapping(utc_now()),
                ttl_seconds=self.config.subscription_state_ttl_seconds,
            )
        except Exception:
            self.redis_degraded = True
            raise

    async def _remove_symbol_state(self, symbol: str) -> None:
        async with self._symbol_lock(symbol):
            self.quotes.pop(symbol, None)
            self.bars_1m.pop(symbol, None)
            self.alert_history.pop(symbol, None)
            self.awaiting_quote.pop(symbol, None)
            self.current_candles.pop(symbol, None)
            for key in [key for key in self.warming_buffers if key.symbol == symbol]:
                self.warming_buffers.pop(key, None)
            self.pending_quotes.pop(symbol, None)
            self.pending_candles.pop(symbol, None)
            self.pending_bars.pop(symbol, None)
            self.pending_trends.pop(symbol, None)
            self.pending_patterns.pop(symbol, None)
            self.pattern_states.pop(symbol, None)
            self.pending_unconfirmed_candle_events.pop(symbol, None)
            self.pattern_preview_calculated_at.pop(symbol, None)
            self._cancel_pattern_preview_task(symbol)
            self.quote_snapshot_dates.pop(symbol, None)
            self.quote_snapshot_attempts.pop(symbol, None)
            self.regular_session_closes.pop(symbol, None)
        try:
            if self.lease_lost:
                return
            await self.repository.expire_symbol_cache(
                symbol,
                ttl_seconds=self.config.removed_symbol_cache_ttl_seconds,
            )
        except Exception as exc:
            self.redis_degraded = True
            logger.warning("设置已删除标的缓存 TTL 失败: symbol=%s error=%s", symbol, exc)

    async def _cleanup_connection_buffers(self, connection_generation: int) -> None:
        if self.stop_event.is_set():
            return
        # Quote sequence values are connection-scoped. Keep the merged fields
        # for partial pushes, but let the new connection establish a baseline.
        for symbol, quote in self.quotes.items():
            if symbol in self.cn_feed.states:
                continue
            quote.sequence = None
            self.pending_quotes.pop(symbol, None)
        self.pattern_preview_calculated_at.clear()
        for task in self.pattern_preview_tasks.values():
            task.cancel()
        self.pattern_preview_tasks.clear()
        self.pending_unconfirmed_candle_events = {
            symbol: event
            for symbol, event in self.pending_unconfirmed_candle_events.items()
            if event.connection_generation > connection_generation
        }
        for symbol, bars in list(self.bars_1m.items()):
            if symbol in self.cn_feed.states:
                continue
            confirmed = deque((bar for bar in bars if bar.confirmed), maxlen=self.config.bar_limit)
            self.bars_1m[symbol] = confirmed
            if confirmed:
                self.current_candles[symbol] = confirmed[-1]
            else:
                self.current_candles.pop(symbol, None)
            self.pending_candles.pop(symbol, None)
            target = self.manager.desired_targets.get(symbol)
            if target is not None:
                pattern = calculate_pattern_state(
                    list(confirmed),
                    market_type=target.market_type,
                    include_preview=True,
                )
                if pattern.symbol != symbol:
                    pattern = replace(pattern, symbol=symbol)
                self.pattern_states[symbol] = pattern
                self.pending_patterns[symbol] = pattern
        symbols = {key.symbol for key in self.warming_buffers if key.connection_generation <= connection_generation}
        for symbol in symbols:
            async with self._symbol_lock(symbol):
                for key in [
                    key
                    for key in self.warming_buffers
                    if key.symbol == symbol and key.connection_generation <= connection_generation
                ]:
                    self.warming_buffers.pop(key, None)

    async def _prune_us_minute_history(self) -> None:
        while not self.stop_event.is_set():
            if await pause(self.stop_event, 60):
                return
            try:
                now = utc_now()
                await self.repository.prune_us_minutes(self.manager.desired_targets, now)
                cutoff = us_minute_cutoff(now)
                for symbol in list(self.bars_1m):
                    if not symbol.endswith(".US"):
                        continue
                    async with self._symbol_lock(symbol):
                        bars = self.bars_1m.get(symbol)
                        if bars is not None:
                            while bars and bars[0].bar_time < cutoff:
                                bars.popleft()
                        current = self.current_candles.get(symbol)
                        if current is not None and current.bar_time < cutoff:
                            self.current_candles.pop(symbol, None)
                            self.pending_candles.pop(symbol, None)
            except Exception as exc:
                logger.warning("美股24小时分钟线清理失败: %s", exc)

    async def _heartbeat(self) -> None:
        renewable_statuses = {
            SymbolStatus.PENDING,
            SymbolStatus.WARMING,
            SymbolStatus.ACTIVE,
            SymbolStatus.INSUFFICIENT_HISTORY,
            SymbolStatus.ERROR,
            SymbolStatus.REMOVING,
        }
        while not self.stop_event.is_set():
            status = ConnectionStatus.DEGRADED if self.redis_degraded else self.manager.connection_status
            try:
                await self.repository.write_heartbeat(
                    {
                        "instance_id": self.instance_id,
                        "lease_token": self.leader_lock.token,
                        "trading_owner": "trader",
                        "status": status,
                        "cn_status": "READY" if self.cn_feed.healthy and self.cn_feed.minute_healthy else "DISCONNECTED",
                        "connection_generation": self.manager.connection_generation,
                        "desired_symbols": ",".join(
                            sorted(set(self.manager.desired_targets) | set(self.cn_feed.targets))
                        ),
                        "active_symbols": ",".join(sorted(set(self.manager.active_symbols) | set(self.cn_feed.states))),
                        "warming_symbols": ",".join(sorted(self.manager.warming_symbols)),
                        "last_event_at": self.last_event_at,
                        "updated_at": utc_now(),
                    },
                    ttl_seconds=self.config.heartbeat_ttl_seconds,
                )
                renewable = [
                    state.symbol
                    for state in [*self.manager.symbol_states.values(), *self.cn_feed.states.values()]
                    if state.status in renewable_statuses
                ]
                if self.lease_lost:
                    return
                await self.repository.refresh_subscription_ttls(
                    renewable,
                    ttl_seconds=self.config.subscription_state_ttl_seconds,
                )
                self.redis_degraded = False
            except Exception as exc:
                self.redis_degraded = True
                logger.warning("streamer 心跳写入失败: %s", exc)
            await pause(self.stop_event, self.config.heartbeat_seconds)

    async def _refresh_quote_snapshots(self) -> None:
        interval = max(1, self.config.heartbeat_seconds)
        while not self.stop_event.is_set():
            if await pause(self.stop_event, interval):
                return
            try:
                await self._refresh_quote_snapshots_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("刷新跨日完整行情快照失败: %s", exc)

    async def _refresh_quote_snapshots_once(self, *, now: datetime | None = None) -> set[str]:
        current = now or utc_now()
        stale: set[str] = set()
        retry_after = timedelta(seconds=QUOTE_SNAPSHOT_RETRY_SECONDS)
        for state in self.manager.symbol_states.values():
            if not state.quote_subscribed or state.status in {
                SymbolStatus.INACTIVE,
                SymbolStatus.REMOVING,
            }:
                continue
            reference_date = market_trading_date(current, state.market_type)
            if state.last_quote_at is None or state.last_quote_trading_date != reference_date:
                # Do not refresh merely because the local calendar rolled over.
                # A successfully merged push from the new market date proves
                # that Longbridge has started publishing that session's state.
                continue
            last_attempt = self.quote_snapshot_attempts.get(state.symbol)
            if self.quote_snapshot_dates.get(state.symbol) != reference_date and (
                last_attempt is None or current - last_attempt >= retry_after
            ):
                stale.add(state.symbol)
        if not stale:
            return set()
        for symbol in stale:
            self.quote_snapshot_attempts[symbol] = current
        # A returned symbol only means Longbridge produced a snapshot event.
        # _handle_event marks completion after a complete snapshot successfully
        # merges into the matching trading date.
        return await self.manager.refresh_quotes(stale, reference_only=False)

    async def _can_publish(self):
        # ElectedRedis checks the token at EXEC. Renewing once per alert
        # here would invalidate concurrent WATCH transactions on the lease.
        return not self.lease_lost

    async def _check_lease(self, *, keepalive=False):
        try:
            if await self.leader_lock.renew(keepalive=keepalive):
                return not self.lease_lost
            logger.error("Leader Lock 已丢失，停止 streamer")
        except Exception:
            logger.exception("Leader Lock 续租失败，停止 streamer")
        self.lease_lost = self.shutdown.failed = True
        self.request_stop()
        return False

    async def _renew_leader_lock(self) -> None:
        interval = max(1, self.config.leader_lock_ttl_seconds // 3)
        while not await pause(self.shutdown.drained, interval):
            await self._check_lease(keepalive=True)
            if not self.leader_lock.acquired:
                return

    async def _check_connection(self) -> None:
        while not self.stop_event.is_set():
            if await pause(self.stop_event, max(self.config.heartbeat_seconds, self.config.watchlist_poll_seconds)):
                return
            if self.manager.connection_status in {ConnectionStatus.READY, ConnectionStatus.DEGRADED}:
                try:
                    healthy = await self.manager.health_check()
                    if not healthy:
                        logger.info("长桥重连和 WatchList 重新订阅已完成")
                except Exception as exc:
                    logger.warning("连接健康检查失败: %s", exc)
