import asyncio
import json
from decimal import Decimal
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finance_analysis.intraday_options import opportunity_alert
from finance_analysis.intraday_options.opportunity_tracking import alert_candidates
from finance_analysis.intraday_options.runtime import Publisher, read_snapshot
from finance_analysis.intraday_options.rules import policy
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from tests.intraday_options.test_scoring import START
from tests.intraday_options.test_simulation import quote
from tests.intraday_options.test_structure import oscillation, prices
from tests.market_stream.fakes import FakeRedis


@pytest.mark.parametrize("session,offset", [("pre", -180), ("post", 400), ("overnight", 800)])
def test_confirmed_rolling_shape_visible_outside_regular_hours(session, offset):
    async def check():
        shift = timedelta(minutes=offset)
        bars = [replace(b, trade_session=session, bar_time=b.bar_time + shift, received_at=b.received_at + shift)
                for b in prices(oscillation() + [101.3, 101.4])]
        now = bars[-1].bar_time + timedelta(minutes=1, seconds=2)
        repo = RealtimeStateRepository(FakeRedis())
        await Publisher(repo).publish("SPY.US", bars, now)
        await repo.write_quote(replace(quote(now, 101.4), trade_session=session))
        row = (await read_snapshot(repo, {}, now, symbols=["SPY.US"]))["items"][0]
        assert row["data_status"] == "ready" and row["result"]["state"]
        assert row["simulation"] is None and row["opportunity_eligible"]
        assert row["ranked_opportunity"]["kind"] in {"box_breakout", "midday_wave_breakout", "pivot_breakout"}
        assert "opening_breakout" not in {b["kind"] for b in row["result"]["opportunities"]["branches"]}

    asyncio.run(check())


def test_enabled_symbols_with_quotes_but_no_closed_minutes_produce_no_alert(monkeypatch):
    from finance_analysis.contracts.analysis import summarize
    from finance_analysis.market_stream.service import MarketStreamService

    service = Mock()
    monkeypatch.setattr(opportunity_alert, "record_observations", service)

    async def check():
        redis = FakeRedis()
        symbol = "SPY.US"
        owner = SimpleNamespace(bars_1m={}, pending_trends={}, quotes={symbol: quote(START)},
                                repository=RealtimeStateRepository(redis), lease_lost=False)
        await MarketStreamService._update_trend_state(owner, symbol, "US", as_of=START)
        now_ms = int(START.timestamp() * 1000)
        assert summarize("BTCUSDT", [{"closed": False}], now_ms, include_alerts=True) is None
        await opportunity_alert.dispatch_minute(redis, START + timedelta(minutes=1), asyncio.Queue())
        service.assert_not_called()

    asyncio.run(check())


def test_rolling_policy(monkeypatch):
    monkeypatch.setenv("INTRADAY_OPENING_MIN_EFFICIENCY", "invalid-retired-setting")
    policy.cache_clear()
    cfg = policy()
    assert all((cfg.pivot_enabled, cfg.midday_wave_enabled, cfg.box_enabled, cfg.continuation_enabled, cfg.recovery_enabled))
    assert not cfg.opening_enabled


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("tail,expected", [
    ([101.29, 101.30, 101.46, 101.7, 101.72], [None, None, "守位续推", "已延伸", None]),
    ([101.47, 101.49, 101.75], ["强突破", None, "已延伸"]),
    ([101.70, 101.72], ["已延伸", None]),
    ([101.29, 101.24, 101.42], [None, None, None]),
])
def test_pivot_alerts_replay_closed_bars_on_both_feeds(side, tail, expected):
    from finance_analysis.contracts.analysis import summarize
    from finance_analysis.intraday_options.opportunities import calculate_opportunities

    background = [100] * 48 + [100 + .08 * i for i in range(16)] + [101.1, 101.03, 101.08]
    background[40] = 101.2
    bars = prices([100 + side * (v - 100) for v in background + tail])
    bars = [replace(b, volume=3000) if i >= len(background) else b for i, b in enumerate(bars)]
    for n, reason in enumerate(expected, len(background) + 1):
        window = bars[:n]
        opportunities = calculate_opportunities(window)
        equity = alert_candidates(opportunities)
        rows = [dict(timestamp=int(b.bar_time.timestamp() * 1000), closed=True, open=b.open, high=b.high,
                     low=b.low, close=b.close, volume=b.volume, turnover=b.turnover or 0) for b in window]
        summary = summarize("TESTUSDT", rows, rows[-1]["timestamp"] + 60_000, include_alerts=True)
        if n == len(background) + 1 and reason is None:
            assert opportunities["primary"]["kind"] == "pivot_breakout"
            assert summary["opportunity"] is None
        sample = summary["alert_observation"]
        assert [b["structure_id"] for b in equity] == [s["structure_id"] for s in sample["signals"]]
        qualified = [b for b in opportunities["branches"] if b["kind"] == "pivot_breakout"
                     and b.get("breakout_alert_score", 0) >= 95
                     and max(b["breakout_alert_at"], b.get("extended_at", "")) == opportunities["as_of"]]
        assert ["已延伸" if b["status"] == "extended" else b["breakout_alert_reason"]
                for b in qualified] == ([reason] if reason else [])


@pytest.mark.parametrize("defect", [
    "low_volume", "wick", "inside_hour", "gap", "sampled", "short_history", "lost_level", "single_test", "ordinary_volume",
])
def test_extended_breakout_requires_complete_high_quality_evidence(defect):
    from decimal import Decimal
    from finance_analysis.intraday_options.opportunities import calculate_opportunities

    values = [100] * 48 + [100 + .08 * i for i in range(16)] + [101.1, 101.03, 101.08, 101.7]
    values[40] = 101.2
    bars = prices(values)
    bars[-1] = replace(bars[-1], volume=3000)
    if defect == "low_volume":
        bars[-1] = replace(bars[-1], volume=1000)
    elif defect == "wick":
        bars[-1] = replace(bars[-1], high=Decimal("103"))
    elif defect == "inside_hour":
        bars[20] = replace(bars[20], high=Decimal("102"))
    elif defect == "gap":
        bars.pop(20)
    elif defect == "sampled":
        bars[20] = replace(bars[20], sampled=True)
    elif defect == "short_history":
        bars = bars[20:]
    elif defect == "single_test":
        bars[40:42] = prices([100] * 42)[40:42]
    elif defect == "ordinary_volume":
        bars[19:22] = [replace(b, volume=2000) for b in bars[19:22]]
    else:
        bars = bars[:-1] + prices(values[:-1] + [101.47, 101.24, 101.72])[-3:]
        bars[-3:] = [replace(b, volume=10000) for b in bars[-3:]]
        assert any(b.get("breakout_alert_score") for b in calculate_opportunities(bars[:-2])["branches"])
    opportunities = calculate_opportunities(bars)
    assert any(b["kind"] == "pivot_breakout" and b["status"] == "extended" for b in opportunities["branches"])
    assert not [b for b in opportunities["branches"] if b["kind"] == "pivot_breakout" and b.get("breakout_alert_score")]


@pytest.mark.parametrize("kind", ["pivot_breakout", "box_breakout", "midday_wave_breakout"])
def test_table_breakout_distance_and_alternative_ranking(kind):
    from finance_analysis.intraday_options.opportunities import table_opportunities

    main = dict(kind=kind, status="confirmed", distance_atr=0.49, quality_score=89)
    other = dict(kind="box_retest", status="confirmed", distance_atr=0.25, quality_score=76)
    opportunities = dict(primary=main, branches=[main, other], reasons=[])
    display = table_opportunities(opportunities)
    assert display["primary"] == other and display["branches"] == [other]
    assert opportunities["primary"] == main and len(opportunities["branches"]) == 2
    main["distance_atr"] = 0.5
    assert table_opportunities(opportunities)["primary"] == main
    opportunities["primary"] = None  # Reference-only results have no actionable primary.
    assert table_opportunities(opportunities)["primary"] is None


@pytest.mark.parametrize("market,symbol", [("CN", "600000.SH"), ("US", "SPY.US")])
def test_stock_stream_table_matches_contract_and_options_for_identical_closed_bars(monkeypatch, market, symbol):
    from finance_analysis.contracts.analysis import summarize
    from finance_analysis.interfaces.api.v1.endpoints.market_data import TrackedStock, _quote_payload
    from finance_analysis.market_stream import service as stream

    async def check():
        shift = timedelta(hours=-13 if market == "CN" else 0)
        bars = [replace(b, symbol=symbol, bar_time=b.bar_time + shift, received_at=b.received_at + shift)
                for b in prices(oscillation() + [101.3, 101.4])]
        now = bars[-1].bar_time + timedelta(seconds=61)
        monkeypatch.setattr(stream, "utc_now", lambda: now)
        repo = RealtimeStateRepository(FakeRedis())
        q = replace(quote(now), symbol=symbol, pre_close=Decimal("100"))
        owner = SimpleNamespace(bars_1m={symbol: bars}, alert_history={}, awaiting_quote={}, pending_trends={}, repository=repo,
                                quotes={symbol: q}, lease_lost=False)
        await stream.MarketStreamService._update_trend_state(owner, symbol, market, as_of=now)
        trend = await repo.get_trend_state(symbol)
        key = opportunity_alert.minute_key(int(now.timestamp()) // 60)
        equity = json.loads(next(iter(repo.redis.hashes[key].values())))
        assert equity["price"] == 100.5 and equity["change_pct"] == pytest.approx(.5)
        assert equity["signals"] and equity["structure"]["kind"]
        assert [w["minutes"] for w in equity["windows"]] == [5, 15, 30, 60]

        owner.lease_lost = True
        writes = repo.redis.pipeline_executes
        await stream.MarketStreamService._update_trend_state(owner, symbol, market, as_of=now)
        assert repo.redis.pipeline_executes == writes
        assert not owner.pending_trends

        stock = TrackedStock(symbol, market, symbol)
        displayed = _quote_payload(stock, q, trend, None, now=now)["opportunity"]
        rows = [dict(timestamp=int(b.bar_time.timestamp() * 1000), closed=True, open=b.open, high=b.high,
                     low=b.low, close=b.close, volume=b.volume, turnover=0) for b in bars]
        contract = summarize("TESTUSDT", rows, int(now.timestamp() * 1000), include_alerts=True)
        for field in ("summary", "windows", "structure", "signals", "context_24h"):
            assert equity[field] == contract["alert_observation"][field]
        await Publisher(repo).publish(symbol, bars, now, active_symbols={symbol})
        await repo.write_quote(q)
        options = (await read_snapshot(repo, {}, now, symbols=[symbol]))["items"][0]["ranked_opportunity"]
        assert displayed and displayed == contract["opportunity"] == {k: options[k] for k in displayed}
        assert _quote_payload(stock, q, trend, None, now=now + timedelta(minutes=2))["opportunity"] is None

    asyncio.run(check())
