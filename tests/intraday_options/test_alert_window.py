"""Alert history must not affect the market table, cross missing minutes or include a forming bar."""

import json
import math
from base64 import b64encode
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import zlib

import pytest

from finance_analysis.contracts import service
from finance_analysis.contracts.analysis import summarize
from finance_analysis.intraday_options.alert_window import (
    MINUTES, context_24h, contract_minutes, pack_history, replay_candles, stock_minutes,
)
from finance_analysis.intraday_options.opportunity_alert import minute_key
from finance_analysis.intraday_options.opportunity_tracking import transition
from finance_analysis.market_stream.service import _session_alert_minutes
from tests.intraday_options.test_scoring import candles
from tests.intraday_options.test_structure import oscillation
from tests.market_stream.fakes import FakeRedis

NOW = datetime(2026, 11, 24, 0, 22, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)
END = MS // 60_000


def row(ago, price=100):
    return dict(timestamp=MS - ago * 60_000, open=price, close=price, low=price - .05, high=price + .05,
                volume=1, turnover=price, closed=True)


def test_window_uses_native_only_closed_unique_available_minutes():
    bars = candles([0] * (MINUTES + 2), start=NOW - timedelta(minutes=MINUTES + 1))
    # A forming minute, revised minute received after evaluation, invalidation and a source gap.
    bars[0] = replace(bars[0], low=Decimal(1))
    bars[1] = replace(bars[1], low=Decimal(50))
    bars[2] = replace(bars[2], sampled=True)
    bars[3] = replace(bars[3], partial=True)
    bars[4] = replace(bars[4], source="intraday_flat_fill")
    bars[5] = replace(bars[5], confirmed=False)
    bars[6] = replace(bars[6], symbol="OFF.US")
    bars.extend([replace(bars[7], low=Decimal(10), received_at=NOW + timedelta(seconds=2)),
                 replace(bars[8], high=Decimal(150), received_at=NOW)])
    minutes = stock_minutes("SPY.US", bars, NOW)
    assert len(minutes) == MINUTES - 5 and minutes[0][0] == END - MINUTES + 1 and minutes[-1][0] == END
    assert context_24h(minutes) == dict(bars=1435, adjacent_pairs=1433, realized_volatility_pct=0, range_position_pct=50)
    source = [row(1441), row(1440), row(15), row(10), row(1), row(0), dict(row(12), closed=False),
              dict(row(15, 20), received_at_ms=MS + 1), dict(row(10, 200), received_at_ms=MS)]
    assert [minute[-1] for minute in contract_minutes(source, MS)] == [100, 100, 200, 100]


@pytest.mark.parametrize("market, symbol", [("CN", "600519.SH"), ("HK", "700.HK")])
def test_session_rollover_includes_available_prior_day_but_does_not_bridge_overnight_or_splice_snapshots(market, symbol):
    opening = NOW.replace(hour=1, minute=30)
    previous = candles([0] * 40, symbol=symbol, start=opening - timedelta(days=1))
    prior = stock_minutes(symbol, previous, opening)
    bars = candles([.001] * 15, symbol=symbol, start=opening, base=200)
    now = opening + timedelta(minutes=15)
    minutes = _session_alert_minutes(symbol, market, bars, now, prior)
    info = context_24h(minutes)
    assert info["bars"] == 40 and info["adjacent_pairs"] == 38
    assert info["realized_volatility_pct"] == pytest.approx(0.1 * math.sqrt(14))
    revised = _session_alert_minutes(symbol, market, bars[1:], now, minutes)
    assert len(revised) == 39
    assert _session_alert_minutes(symbol, market, bars, now + timedelta(days=1), revised) == []


@pytest.mark.asyncio
async def test_collector_recovers_oldest_closed_minute_from_prefix_and_replays_protection(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setattr(service, "now_ms", lambda: MS)
    redis = FakeRedis()
    symbol = "TESTUSDT"
    collector = service.ContractCollector(redis, None)
    collector.minutes[symbol] = {}
    values = [100] * (MINUTES - 42) + oscillation() + [101.3, 101.4]
    rows = [row(MINUTES - i, val) for i, val in enumerate(values)]
    rows[0]["low"] = 60
    rows[0]["high"] = 142.8
    for r in [dict(row(1441), low=5), *rows, dict(row(0, 300), closed=False)]:
        collector.update_minute(symbol, r, MS)
    collector.quotes[symbol] = dict(price=101.4, change_pct=0.5, timestamp=MS)
    await collector.flush()
    payload, = (await redis.hgetall(minute_key(END))).values()
    sample = json.loads(payload)
    assert sample["context_24h"]["bars"] == 1440
    assert sample["context_24h"]["range_position_pct"] == pytest.approx(50)
    assert len(payload) < 20_000
    assert len(list(replay_candles(sample, ""))) == 1440
    previous = {
        "as_of": (NOW - timedelta(days=1)).isoformat(),
        "position": dict(direction="bullish", stop=70, entry=100, risk=30, structures={}, opened_at="start"),
    }
    _, event = transition(previous, sample)
    assert "触及保护位" in event["exit"]["reason"]
    assert event["exit"]["at"] == (NOW - timedelta(minutes=1439)).isoformat()
    # Including the oldest close for alerts does not affect the table or strategy view.
    regular = summarize(symbol, rows[1:], MS)
    extended = summarize(symbol, rows[1:], MS, include_alerts=True, alert_prefix=rows[:1])
    assert extended.pop("alert_observation")["context_24h"]["bars"] == MINUTES
    assert extended == regular


def test_compact_history_is_lossless_bounded_and_lazy():
    minute = (END - 1, 9.932112343, 10.1031312, 10.05)
    at = NOW.isoformat()
    prior = (NOW - timedelta(minutes=1)).isoformat()
    sample = dict(at=at, candles=[[at, 9, 12, 10]], history_24h=pack_history([minute, (END, 9, 12, 10)]))
    assert list(replay_candles(sample, ""))[0] == (prior, *minute[1:])
    assert list(replay_candles(sample, None))[0] == (prior, *minute[1:])
    sample["history_24h"] = b64encode(zlib.compress(b"x" * 100_000)).decode("ascii")
    assert list(replay_candles(sample, prior)) == sample["candles"]
    with pytest.raises(ValueError):
        list(replay_candles(sample, ""))


@pytest.mark.parametrize("side", [1, -1])
def test_sparse_recovery_scan_matches_full_day_and_stops_at_gap(side):
    from finance_analysis.intraday_options.alert_window import recovery_history
    from finance_analysis.intraday_options.opportunities import recoveries
    from finance_analysis.intraday_options.rules import RULES
    from tests.intraday_options.test_structure import prices

    wave = [100 + i * 0.1 for i in range(40)] + [103.05, 103.1, 103.15, 103.2, 103.3]
    bars = prices([100 + side * (p - 100) for p in wave * 32])
    minutes = stock_minutes("SPY.US", bars, bars[-1].bar_time + timedelta(minutes=1))
    assert len(minutes) == MINUTES
    visible = bars[-RULES["trend_recovery"].lifetime].bar_time
    expected = recoveries(bars, visible, bars[0].bar_time)
    assert expected and recovery_history(minutes) == expected
    assert not recovery_history(minutes[:-12] + minutes[-11:])


def test_recovery_never_uses_flat_fills_regardless_of_earlier_session_history():
    from finance_analysis.intraday_options.opportunities import calculate_opportunities
    from finance_analysis.intraday_options.opportunity_tracking import observation
    from tests.intraday_options.test_structure import prices

    bars = prices([100 + i * .1 for i in range(40)] + [103.05, 103.1, 103.15, 103.2, 103.3])
    del bars[29]
    minutes = stock_minutes("SPY.US", bars, bars[-1].bar_time + timedelta(minutes=1))
    earlier = (minutes[0][0] - 300, 100, 100, 100)
    for history in (minutes, [earlier, *minutes]):
        sample = observation(calculate_opportunities(bars), bars, {"direction": "neutral"}, [], minutes=history)
        assert not any(signal["kind"] == "trend_recovery" for signal in sample["signals"])
