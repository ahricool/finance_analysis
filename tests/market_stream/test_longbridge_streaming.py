from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finance_analysis.integrations.market_data.providers.longbridge.normalizer import (
    event_to_candle,
    normalize_candlestick,
)
from finance_analysis.integrations.market_data.providers.longbridge.streaming import (
    LongbridgeStreamingClient,
)


class FakeQuoteContext:
    def __init__(self, *, snapshot_error: Exception | None = None) -> None:
        self.snapshot_error = snapshot_error
        self.operations: list[tuple[str, object]] = []

    async def quote(self, symbols):
        self.operations.append(("quote", list(symbols)))
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return [
            SimpleNamespace(
                symbol=symbol,
                last_done="102.50",
                prev_close="100.00",
                open="101.00",
                high="103.00",
                low="99.50",
                volume=123,
                turnover="12345.67",
                timestamp=datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc),
            )
            for symbol in symbols
        ]

    async def subscribe(self, symbols, sub_types):
        self.operations.append(("subscribe", list(symbols)))

    async def subscribe_candlesticks(self, symbol, period, trade_sessions):
        self.operations.append(("subscribe_candlesticks", symbol))


@pytest.mark.asyncio
async def test_prepares_one_quote_batch_and_does_not_refetch_per_symbol():
    context = FakeQuoteContext()
    client = LongbridgeStreamingClient()
    client.context = context
    client.event_sink = lambda event: None
    await client.prepare_quotes({"AAPL.US", "MSFT.US"})
    await client.subscribe({"AAPL.US"})
    await client.subscribe({"MSFT.US"})
    assert context.operations == [
        ("quote", ["AAPL.US", "MSFT.US"]),
        ("subscribe", ["AAPL.US", "MSFT.US"]),
        ("subscribe_candlesticks", "AAPL.US"),
        ("subscribe_candlesticks", "MSFT.US"),
    ]


@pytest.mark.asyncio
async def test_subscribe_seeds_prev_close_before_starting_pushes() -> None:
    context = FakeQuoteContext()
    events = []
    client = LongbridgeStreamingClient()
    client.context = context
    client.generation = 7
    client.event_sink = events.append

    await client.subscribe({"AAPL.US"})

    assert [operation[0] for operation in context.operations] == [
        "quote",
        "subscribe",
        "subscribe_candlesticks",
    ]
    assert len(events) == 1
    assert events[0].symbol == "AAPL.US"
    assert events[0].connection_generation == 7
    assert events[0].event_type == "quote_snapshot"
    assert events[0].payload["last_price"] == "102.50"
    assert events[0].payload["pre_close"] == "100.00"


@pytest.mark.asyncio
async def test_cn_snapshot_normalizes_volume_from_lots_to_shares() -> None:
    context = FakeQuoteContext()
    events = []
    client = LongbridgeStreamingClient()
    client.context = context
    client.generation = 7
    client.event_sink = events.append

    await client.subscribe({"600519.SH"})

    assert events[0].payload["volume"] == 12_300


def test_cn_candlestick_push_normalizes_volume_from_lots_to_shares() -> None:
    candle = SimpleNamespace(
        timestamp=datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc),
        open="100",
        high="103",
        low="99",
        close="102",
        volume=456,
        turnover="4560000",
        trade_session="Intraday",
    )

    event = normalize_candlestick("600519.SH", candle, generation=3)

    assert event.payload["volume"] == 45_600


@pytest.mark.asyncio
async def test_daily_refresh_only_emits_reference_price() -> None:
    context = FakeQuoteContext()
    events = []
    client = LongbridgeStreamingClient()
    client.context = context
    client.generation = 8
    client.event_sink = events.append

    assert await client.refresh_quotes({"AAPL.US"}) == {"AAPL.US"}

    assert len(events) == 1
    assert events[0].event_type == "quote_reference"
    assert events[0].payload == {"pre_close": "100.00"}


@pytest.mark.asyncio
async def test_daily_full_refresh_emits_complete_quote_snapshot() -> None:
    context = FakeQuoteContext()
    events = []
    client = LongbridgeStreamingClient()
    client.context = context
    client.generation = 8
    client.event_sink = events.append

    assert await client.refresh_quotes({"AAPL.US"}, reference_only=False) == {"AAPL.US"}

    assert len(events) == 1
    assert events[0].event_type == "quote_snapshot"
    assert events[0].payload["last_price"] == "102.50"
    assert events[0].payload["pre_close"] == "100.00"
    assert events[0].payload["open"] == "101.00"


@pytest.mark.asyncio
async def test_snapshot_failure_does_not_block_realtime_subscription(caplog) -> None:
    context = FakeQuoteContext(snapshot_error=RuntimeError("snapshot unavailable"))
    client = LongbridgeStreamingClient()
    client.context = context
    client.generation = 3
    client.event_sink = lambda event: None

    await client.subscribe({"AAPL.US"})

    assert [operation[0] for operation in context.operations] == [
        "quote",
        "subscribe",
        "subscribe_candlesticks",
    ]
    assert "长桥行情快照失败" in caplog.text


@pytest.mark.asyncio
async def test_stream_discards_bad_candle_timestamps_without_blocking_real_pushes(monkeypatch):
    import longbridge.openapi
    from finance_analysis.integrations.market_data.providers.longbridge import streaming

    context = Mock()
    monkeypatch.setattr(longbridge.openapi, "AsyncQuoteContext", SimpleNamespace(create=lambda *_: context))
    monkeypatch.setattr(streaming, "build_longbridge_config", lambda: object())
    events = []
    client = LongbridgeStreamingClient()
    await client.connect(3, events.append)
    callback = context.set_on_candlestick.call_args.args[0]
    stamp = datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc)
    for value in (None, "", "bad", float("inf"), stamp):
        callback("AAPL.US", SimpleNamespace(timestamp=value, open=1, high=2, low=1, close=2, is_confirmed=True))
    await asyncio.sleep(0)
    assert len(events) == 1
    assert events[0].event_time == events[0].payload["bar_time"] == stamp
    assert events[0].payload["confirmed"] is True


@pytest.mark.parametrize("field", ["open", "high", "low", "close"])
@pytest.mark.parametrize("value", ["Infinity", "NaN"])
def test_invalid_ohlc_is_rejected_without_raising(field, value):
    candle = SimpleNamespace(
        timestamp=datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc),
        open=1, high=2, low=1, close=2, is_confirmed=True,
    )
    setattr(candle, field, Decimal(value))
    event = normalize_candlestick("AAPL.US", candle, generation=3)
    assert not event_to_candle(event).is_valid()
