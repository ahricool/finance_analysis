"""Longbridge 4.x async streaming client adapter."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from finance_analysis.core.shutdown import join_thread
from finance_analysis.integrations.market_data.providers.longbridge.market import build_longbridge_config
from finance_analysis.integrations.market_data.providers.longbridge.normalizer import (
    MarketEvent,
    normalize_candlestick,
    normalize_quote,
    normalize_quote_reference,
    normalize_quote_snapshot,
)

EventSink = Callable[[MarketEvent], None]
logger = logging.getLogger(__name__)


class LongbridgeStreamingClient:
    """Small adapter that keeps all SDK-specific signatures in one module."""

    def __init__(self) -> None:
        self._stopping = False
        self.context: Any | None = None
        self.generation = 0
        self.event_sink: EventSink | None = None
        self.prepared_symbols: set[str] = set()

    def request_stop(self) -> None:
        self._stopping = True

    async def connect(self, generation: int, event_sink: EventSink) -> None:
        from longbridge.openapi import AsyncQuoteContext

        loop = asyncio.get_running_loop()
        self.generation = generation
        self.event_sink = event_sink
        config = await join_thread(build_longbridge_config)
        if self._stopping:
            return

        # Keep ownership even if shutdown cancels the await during native creation.
        def create_context():
            self.context = AsyncQuoteContext.create(config, loop)

        await join_thread(create_context)
        if self._stopping:
            return
        self.context.set_on_quote(
            lambda symbol, event: None if self._stopping else loop.call_soon_threadsafe(
                event_sink, normalize_quote(symbol, event, generation=generation)
            )
        )

        def on_candlestick(symbol: str, push: Any) -> None:
            if self._stopping:
                return
            event = normalize_candlestick(symbol, push, generation=generation)
            if event is not None:
                loop.call_soon_threadsafe(event_sink, event)

        self.context.set_on_candlestick(on_candlestick)

    async def subscribe(self, symbols: set[str]) -> None:
        if not symbols:
            return
        if self.context is None:
            raise RuntimeError("Longbridge streaming context is disconnected")
        from longbridge.openapi import Period, TradeSessions

        ordered = sorted(symbols)
        await self.prepare_quotes(symbols - self.prepared_symbols)
        for symbol in ordered:
            if self._stopping:
                return
            sessions = TradeSessions.All if symbol.endswith(".US") else TradeSessions.Intraday
            await self.context.subscribe_candlesticks(symbol, Period.Min_1, sessions)

    async def prepare_quotes(self, symbols: set[str]) -> None:
        """Batch snapshot and quote subscription; only the SDK's candle API is per symbol."""
        from longbridge.openapi import SubType

        ordered = sorted(symbols - self.prepared_symbols)
        for offset in range(0, len(ordered), 100):
            batch = ordered[offset : offset + 100]
            await self.refresh_quotes(set(batch), reference_only=False)
            if self._stopping:
                return
            await self.context.subscribe(batch, [SubType.Quote])
            self.prepared_symbols.update(batch)

    async def refresh_quotes(
        self,
        symbols: set[str],
        *,
        reference_only: bool = True,
    ) -> set[str]:
        """Fetch quote snapshots, optionally emitting only push-missing reference fields."""
        if not symbols:
            return set()
        if self.context is None:
            raise RuntimeError("Longbridge streaming context is disconnected")
        ordered = sorted(symbols)
        snapshots = []
        for offset in range(0, len(ordered), 100):
            if self._stopping:
                return set()
            batch = ordered[offset:offset + 100]
            try:
                snapshots.extend(await self.context.quote(batch))
            except Exception as exc:
                logger.warning("长桥行情快照失败: symbols=%s error=%s", batch, exc)
        if self.event_sink is None:
            raise RuntimeError("Longbridge streaming event sink is unavailable")
        refreshed: set[str] = set()
        for snapshot in snapshots:
            symbol = str(getattr(snapshot, "symbol", "") or "")
            if not symbol:
                logger.warning("长桥行情快照缺少证券代码，已忽略")
                continue
            normalizer = normalize_quote_reference if reference_only else normalize_quote_snapshot
            self.event_sink(normalizer(symbol, snapshot, generation=self.generation))
            refreshed.add(symbol)
        return refreshed

    async def unsubscribe(self, symbols: set[str]) -> None:
        if not symbols or self.context is None:
            return
        from longbridge.openapi import Period, SubType

        ordered = sorted(symbols)
        for symbol in ordered:
            await self.context.unsubscribe_candlesticks(symbol, Period.Min_1)
        await self.context.unsubscribe(ordered, [SubType.Quote])
        self.prepared_symbols.difference_update(symbols)

    async def health_check(self) -> None:
        if self.context is None:
            raise RuntimeError("Longbridge streaming context is disconnected")
        await self.context.subscriptions()

    async def close(self) -> None:
        # AsyncQuoteContext has no explicit join. Keep any synchronous destructor
        # off the renewal loop, and wait for our reference drop to finish.
        self.request_stop()
        self.event_sink = None
        self.prepared_symbols.clear()
        if self.context is not None:
            await join_thread(self._drop_context)

    def _drop_context(self):
        self.context = None
