"""Offline unit tests for FA-core multi-scale strategies, Paper/Live integration and edge cases."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import math
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.crypto_strategy.catalog import CATALOG, config, decision_period_ms
from finance_analysis.crypto_strategy.service import overview, switch
from finance_analysis.database.models.crypto_strategy import (
    ContractExecution,
    ContractRiskState,
    CryptoStrategyPeriod,
)
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperExchangeRecord,
    PaperTradeControl,
)
from finance_analysis.database.repositories import paper_trade as repo
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core
from tests.market_stream.fakes import FakeRedis

D = Decimal


def _series_bars(n: int, step_ret: float, start_ts: int = 0, step_ms: int = 3_600_000):
    bars = []
    px = 100.0
    for i in range(n):
        nxt = px * (1.0 + step_ret * (1.0 if i % 3 != 1 else -0.35))
        hi = max(px, nxt) * 1.003
        lo = min(px, nxt) * 0.997
        bars.append((start_ts + i * step_ms, px, hi, lo, nxt, 100.0, 100.0 * nxt))
        px = nxt
    return bars


def test_all_presets_share_unlevered_allocations():
    assert set(CATALOG) == {
        "perp_gk_exp_ccgk_early_8h_1x",
        "perp_crypto5_ofi_carry_12h_1x",
        "perp_lead15_xs_rv_24h_1x",
        "perp_macro_squeeze_8h_1x",
        "perp_vchan_semivol_8h_1x",
        "fa_corr_swing_12h_1x",
        "turtle_border_pyramid_1x",
        "fa_dual_alpha_beta_1x",
        "tradfi_trend_recovery_4h_1x",
        "soxl_sqbox_3h_s2_1x",
    }
    for key in CATALOG:
        cfg = config(key)
        assert cfg["strategy_type"] == key and cfg["portfolio"]
        assert cfg.get("max_gross_weight", 1) <= 1
        assert "leverage_limit" not in cfg and "notional" not in cfg
        assert decision_period_ms(key) >= 60_000


def test_sqrt_n_scaled_window_q_and_split_normalization():
    bull = _series_bars(48, 0.008)
    bear = _series_bars(48, -0.008)
    q_bull = fa_core.scaled_window_q(bull, 48, ref_n=12.0)
    q_bear = fa_core.scaled_window_q(bear, 48, ref_n=12.0)
    assert q_bull is not None and q_bull[0] > 45.0
    assert q_bear is not None and q_bear[0] < -45.0

    # Simulate an 8:1 forward stock split jump on SNDKUSDT (price drops from 800 -> 101 on split bar)
    raw_split = [
        (0, 780.0, 795.0, 775.0, 790.0, 10.0, 7900.0),
        (3_600_000, 790.0, 805.0, 788.0, 800.0, 10.0, 8000.0),
        (7_200_000, 100.5, 103.0, 100.0, 102.5, 80.0, 8200.0),
        (10_800_000, 102.5, 105.0, 102.0, 104.5, 80.0, 8360.0),
    ]
    norm = fa_core.normalize_splits(raw_split)
    assert math.isclose(norm[1][4], 100.5, rel_tol=1e-6)
    q_post = fa_core.scaled_window_q(norm, 4, ref_n=4.0)
    assert q_post is not None and q_post[0] > 50.0


def test_trend_gated_funding_blocks_crash_long_trap():
    end = 25_000 * 12 * fa_core.HOUR
    # Build downtrending contract with positive retail funding rate
    bars_down = []
    start = end - 1440 * fa_core.MINUTE
    for i in range(1440):
        p0 = 200.0 * (1.0 - 0.00012 * i)
        p1 = 200.0 * (1.0 - 0.00012 * (i + 1))
        bars_down.append({
            "timestamp": start + i * fa_core.MINUTE,
            "open": p0, "high": p0 * 1.0006, "low": p1 * 0.9994, "close": p1,
            "volume": 20.0, "turnover": 20.0 * p1, "closed": True,
        })
    daily_down = [
        {
            "timestamp": end - (d + 1) * fa_core.DAY,
            "open": 200.0 * (1.0 + 0.025 * (d + 1)),
            "high": 200.0 * (1.0 + 0.028 * (d + 1)),
            "low": 200.0 * (1.0 + 0.020 * d),
            "close": 200.0 * (1.0 + 0.025 * d),
            "volume": 500.0, "turnover": 100_000.0,
        }
        for d in range(10, 0, -1)
    ]
    feat_pos_fr = fa_core.contract_features(
        "XRPUSDT", bars_down, daily_down, end, buy_share=0.45, funding_rate=0.0009,
    )
    feat_zero_fr = fa_core.contract_features(
        "XRPUSDT", bars_down, daily_down, end, buy_share=0.45, funding_rate=0.0,
    )
    cfg = config("fa_corr_swing_12h_1x")
    sc_pos = fa_core.score_universe([feat_pos_fr], cfg)["XRPUSDT"]
    sc_zero = fa_core.score_universe([feat_zero_fr], cfg)["XRPUSDT"]
    # Positive funding during strong macro downtrend is gated to 0, so it cannot weaken the bearish score
    assert sc_pos["hold_score"] < -0.20
    assert math.isclose(sc_pos["hold_score"], sc_zero["hold_score"], abs_tol=1e-6)



@pytest.mark.asyncio
async def test_paper_switch_and_live_observe(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (
        PaperExchangeRecord, PaperAccountSnapshot,
        PaperTradeControl, LiveAccountSnapshot, LiveTradeControl, CryptoStrategyPeriod, ContractExecution,
        ContractRiskState,
    ):
        model.__table__.create(engine)
    factory = sessionmaker(engine)

    @contextmanager
    def session():
        with factory.begin() as s:
            yield s

    monkeypatch.setattr(repo, "session_scope", session)

    view = {
        "complete": True,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "account": {"totalMarginBalance": "500.00", "availableBalance": "500.00"},
        "configuration": {"dualSidePosition": False, "canTrade": True},
        "shared_symbols": ["XRPUSDT", "BTCUSDT"],
        "demo_symbols": ["XRPUSDT", "BTCUSDT"],
        "positions": [],
        "open_orders": [],
        "open_algos": [],
        "symbol_config": [{"symbol": "XRPUSDT", "leverage": 2}],
    }
    repo.save_snapshot(view)
    with repo.session_scope() as s:
        s.add(LiveAccountSnapshot(payload=view, observed_at=datetime.now(timezone.utc)))

    switch("paper", "perp_gk_exp_ccgk_early_8h_1x", 1)
    switch("live", "tradfi_trend_recovery_4h_1x", 1)
    cat = overview()
    assert cat["selected"] == {"paper": "perp_gk_exp_ccgk_early_8h_1x", "live": "tradfi_trend_recovery_4h_1x"}

    end = (int(datetime.now(timezone.utc).timestamp() * 1000) // (240 * 60_000) + 2) * (240 * 60_000)
    stamp = end + 30_000

    bars_up = []
    start = end - 1440 * 60_000
    px = 2000.0
    for i in range(1440):
        step = 0.00006 * (0.3 if i >= 1350 and i % 3 == 0 else (1.0 if i % 7 != 5 else -0.4))
        nxt = px * (1.0 + step)
        bars_up.append({
            "timestamp": start + i * 60_000,
            "open": px, "high": max(px, nxt) * 1.0022, "low": min(px, nxt) * 0.9978, "close": nxt,
            "volume": 15.0, "turnover": 15.0 * nxt, "closed": True,
        })
        px = nxt
    daily_up = [
        {
            "timestamp": end - (d + 1) * fa_core.DAY,
            "open": 2000.0 * (1.0 - 0.02 * (d + 1)),
            "high": 2000.0 * (1.0 - 0.018 * d),
            "low": 2000.0 * (1.0 - 0.022 * (d + 1)),
            "close": 2000.0 * (1.0 - 0.02 * d),
            "volume": 500.0, "turnover": 1_000_000.0,
        }
        for d in range(10, 0, -1)
    ]
    # Verify portfolio scoring produces bullish target for uptrending XRPUSDT
    feat = fa_core.contract_features("XRPUSDT", bars_up, daily_up, end, now=stamp, buy_share=0.57, funding_rate=0.0001)
    assert feat is not None
    scored = fa_core.score_universe([feat], config("fa_corr_swing_12h_1x"))
    assert scored["XRPUSDT"]["hold_score"] > 0.14
    assert scored["XRPUSDT"]["entry_score"] > 0.0
    engine.dispose()


def test_unconfirmed_bars_rejected_and_malformed_peer_quotes_isolated():
    end = 25_000 * 12 * fa_core.HOUR
    start = end - 300 * fa_core.MINUTE
    unconfirmed = [
        {
            "timestamp": start + i * fa_core.MINUTE,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
            "volume": 5.0, "turnover": 500.0,
        }
        for i in range(300)
    ]
    # Legacy candles missing `closed=True` must never produce trading features
    assert fa_core.contract_features("XRPUSDT", unconfirmed, [], end) is None

    engine = create_engine("sqlite://")
    from finance_analysis.crypto_strategy import simulation as sim
    from finance_analysis.database.models.contracts import FuturesContract
    from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

    FuturesContract.__table__.create(engine)
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)
    now = end + 20_000
    snaps = {
        "BADUSDT": {"symbol": "BADUSDT", "quote": {"price": "not-a-number", "timestamp": now}, "bars": [], "daily": []},
        "XRPUSDT": {"symbol": "XRPUSDT", "quote": {"price": 2000.0, "timestamp": now}, "bars": [], "daily": []},
    }
    with sessionmaker(engine, autoflush=False).begin() as s:
        sim.advance_portfolio(s, "fa_corr_swing_12h_1x", snaps, now)
        acct = s.get(SimulationAccount, "fa_corr_swing_12h_1x")
        assert acct is not None and acct.status == "WAITING_BARS"
    engine.dispose()


def test_rolling_24h_synthesis_at_0400_and_non_overlapping_daily_history():
    """Review #1: at 04:00 UTC, synthesize true `[end - 24h, end)` (all 1440m) and drop overlapping UTC daily bar."""
    day0 = 20_500 * fa_core.DAY
    end = day0 + 4 * fa_core.HOUR  # 04:00 UTC -> only 240m in [00:00, 04:00), 1200m in [yesterday 04:00, 00:00)
    start = end - fa_core.DAY
    minutes = []
    for i in range(1440):
        ts = start + i * fa_core.MINUTE
        if i == 0:
            o, h, lo, c = 80.0, 82.0, 79.0, 81.0
        elif i == 600:  # yesterday 14:00 UTC extreme high/low outside [00:00, 04:00)
            o, h, lo, c = 95.0, 250.0, 75.0, 96.0
        else:
            o, h, lo, c = 100.0, 101.0, 99.0, 100.5
        minutes.append({
            "timestamp": ts, "open": o, "high": h, "low": lo, "close": c,
            "volume": 10.0, "turnover": 1000.0, "closed": True,
        })

    daily_rows = [
        # day0 - 3d .. day0 - 2d: strictly non-overlapping (`ts + DAY <= end - DAY = day0 - 20h`)
        {"timestamp": day0 - 3 * fa_core.DAY, "open": 70.0, "high": 74.0, "low": 68.0, "close": 72.0, "volume": 100.0, "turnover": 7200.0},
        {"timestamp": day0 - 2 * fa_core.DAY, "open": 72.0, "high": 78.0, "low": 71.0, "close": 76.0, "volume": 100.0, "turnover": 7600.0},
        # day0 - 1d (`[yesterday 00:00, today 00:00)`): overlaps `[yesterday 04:00, today 04:00)` by 20h -> MUST be excluded!
        {"timestamp": day0 - 1 * fa_core.DAY, "open": 76.0, "high": 190.0, "low": 74.0, "close": 99.0, "volume": 100.0, "turnover": 9900.0},
    ]
    series = fa_core.build_daily_series(daily_rows, minutes, end)
    assert [row[0] for row in series] == [day0 - 3 * fa_core.DAY, day0 - 2 * fa_core.DAY, end - fa_core.DAY]
    synth = series[-1]
    assert math.isclose(synth[1], 80.0, rel_tol=1e-6)
    assert math.isclose(synth[2], 250.0, rel_tol=1e-6)
    assert math.isclose(synth[3], 75.0, rel_tol=1e-6)
    assert math.isclose(synth[4], 100.5, rel_tol=1e-6)


@pytest.mark.asyncio
async def test_strict_1440_prefix_merge_preserves_head_extremes_and_rejects_1439_or_gaps(monkeypatch):
    """Reviews #1 & #7: reject 1439/sparse/gappy/stale inputs; collector 4m prefix + 1440 cache succeeds at 15s/175s/180s."""
    import json
    from finance_analysis.contracts import service as contract_svc
    from finance_analysis.crypto_strategy import simulation as sim

    end = 26_000 * fa_core.HOUR
    daily = [
        {
            "timestamp": end - (d + 2) * fa_core.DAY,
            "open": 100.0, "high": 102.0, "low": 98.0, "close": 101.0, "volume": 100.0, "turnover": 10000.0,
        }
        for d in range(10, 0, -1)
    ]

    # 1. Scattered 180 bars across 24h ending 4m late -> rejected
    sparse = [
        {
            "timestamp": end - fa_core.DAY + i * 8 * fa_core.MINUTE,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
            "volume": 5.0, "turnover": 500.0, "closed": True,
        }
        for i in range(179)
    ] + [{
        "timestamp": end - 5 * fa_core.MINUTE,
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
        "volume": 5.0, "turnover": 500.0, "closed": True,
    }]
    assert fa_core.contract_features("ETHUSDT", sparse, daily, end, now=end + 15_000) is None

    # 2. Cold-start / missing prefix (only 1439 closed bars `[end - 1439m, ..., end - 1m]`, missing `end - 1440m`) -> MUST wait!
    only_1439 = [
        {
            "timestamp": end - (1439 - i) * fa_core.MINUTE,
            "open": 100.0 + 0.01 * i, "high": 100.3 + 0.01 * i,
            "low": 99.7 + 0.01 * i, "close": 100.01 + 0.01 * i,
            "volume": 10.0, "turnover": 1000.0, "closed": True,
        }
        for i in range(1439)
    ]
    assert fa_core.contract_features("ETHUSDT", only_1439, daily, end, now=end + 15_000) is None
    assert fa_core.build_daily_series(daily, only_1439, end) == []

    # 3. Build ground-truth klines `[end - 1444m, ..., end + 3m]` with distinctive earliest open/high/low/volume at `end - 1440m`
    # and extreme post-boundary values on `end .. end + 3m` that MUST NOT leak into `[end - 24h, end)`.
    all_klines = []
    for ts in range(end - 1444 * fa_core.MINUTE, end + 4 * fa_core.MINUTE, fa_core.MINUTE):
        if ts == end - fa_core.DAY:
            o, h, lo, c, vol = 77.5, 260.0, 71.0, 100.0, 999.0
        elif ts >= end:
            o, h, lo, c, vol = 150.0, 999.0, 50.0, 180.0, 88888.0
        else:
            step = (ts - (end - fa_core.DAY)) // fa_core.MINUTE
            base = 100.0 + 0.01 * step
            o, h, lo, c, vol = base, base + 0.3, base - 0.3, base + 0.01, 10.0
        all_klines.append({
            "timestamp": ts, "open": o, "high": h, "low": lo, "close": c,
            "volume": vol, "turnover": vol * c,
        })
    expected_24h_vol = 999.0 + 1439 * 10.0
    expected_end_close = next(b["close"] for b in all_klines if b["timestamp"] == end - fa_core.MINUTE)

    # Verify full collector -> Redis (:minute-prefix + :minute) -> Simulation at 15s, 175s, and 180s!
    monkeypatch.setattr(sim, "_daily_bars_cached", AsyncMock(return_value={"ETHUSDT": daily}))

    for offset_ms in (15_000, 175_000, 180_000):
        now_val = end + offset_ms
        fake_redis = FakeRedis()
        monkeypatch.setattr(contract_svc, "now_ms", lambda n=now_val: n)
        p_start = contract_svc.prefix_start(now_val)
        cur_min = contract_svc.minute_start(now_val)
        rest_slice = [dict(b) for b in all_klines if p_start <= b["timestamp"] <= cur_min]
        client = Mock(klines=AsyncMock(return_value=rest_slice))
        collector = contract_svc.ContractCollector(fake_redis, client)
        await collector.load({"ETHUSDT"})
        await collector.repair_minutes("ETHUSDT")
        await collector.flush()

        # Public `:minute` contract stays strictly 1440 bars, `:minute-prefix` holds 4 closed prefix bars
        raw_minute_list = json.loads(await fake_redis.get(contract_svc.key("ETHUSDT", "minute")))
        raw_prefix_list = json.loads(await fake_redis.get(contract_svc.key("ETHUSDT", "minute-prefix")))
        assert len(raw_minute_list) == 1440
        assert len(raw_prefix_list) == 4

        sim_snaps = await sim.load_market_snapshots(fake_redis, ["ETHUSDT"], now_val, include_daily=True)
        for bars_merged in (sim_snaps["ETHUSDT"]["bars"],):
            feat = fa_core.contract_features("ETHUSDT", bars_merged, daily, end, now=now_val)
            assert feat is not None
            assert math.isclose(feat["raw_close"], expected_end_close, rel_tol=1e-9)
            assert len(fa_core.aggregate_buckets(bars_merged, end, fa_core.STEP_15M, 96)) == 96
            assert len(fa_core.aggregate_buckets(bars_merged, end, fa_core.HOUR, 24)) == 24
            d_series = fa_core.build_daily_series(daily, bars_merged, end)
            synth_24h = d_series[-1]
            # Earliest bar (`end - 1440m`) open/high/low/volume preserved; post-boundary (`>= end`) 999.0/88888.0 excluded!
            assert math.isclose(synth_24h[1], 77.5, rel_tol=1e-6)
            assert math.isclose(synth_24h[2], 260.0, rel_tol=1e-6)
            assert math.isclose(synth_24h[3], 71.0, rel_tol=1e-6)
            assert math.isclose(synth_24h[4], expected_end_close, rel_tol=1e-6)
            assert math.isclose(synth_24h[5], expected_24h_vol, rel_tol=1e-6)

    # 4. Internal gap or stale tail on otherwise complete 1440+ input -> rejected (`None`)
    complete_15s = [{**b, "closed": b["timestamp"] < end} for b in all_klines if end - fa_core.DAY <= b["timestamp"] <= end]
    gappy = [b for b in complete_15s if b["timestamp"] != end - 30 * fa_core.MINUTE]
    assert fa_core.contract_features("ETHUSDT", gappy, daily, end, now=end + 15_000) is None
    assert fa_core.contract_features("ETHUSDT", complete_15s, daily, end, now=end + 125_000) is None


@pytest.mark.parametrize("first,last", [(100.0, 200.0), (200.0, 100.0)])
def test_rolling_day_preserves_a_gradual_twofold_move_after_split_adjustment(first, last):
    minutes = []
    for i in range(1440):
        opening = first + (last - first) * i / 1440
        closing = first + (last - first) * (i + 1) / 1440
        minutes.append({
            "timestamp": i * fa_core.MINUTE, "closed": True, "open": opening, "close": closing,
            "low": min(opening, closing), "high": max(opening, closing), "volume": 1,
        })
    before_split = {
        "timestamp": -fa_core.DAY, "open": 8 * first, "close": 8 * first,
        "low": 8 * first, "high": 8 * first,
    }
    previous, rolling = fa_core.build_daily_series([before_split], minutes, fa_core.DAY)
    assert previous[4] == first
    assert rolling[1:6] == (first, max(first, last), min(first, last), last, 1440)


def test_intrabucket_split_normalized_on_minutes_before_aggregation_keeps_raw_close():
    """Review #13: 8:1 split mid-hour (`:30`) rescales minute OHLC before bucket aggregation while keeping raw_close."""
    end = 27_000 * fa_core.HOUR
    start = end - 1440 * fa_core.MINUTE
    split_ts = end - 30 * fa_core.MINUTE  # halfway inside the final `[end - 1h, end)` bucket!
    bars = []
    for i in range(1440):
        ts = start + i * fa_core.MINUTE
        post_px = 100.0 * (1.0 + 0.00004 * i)
        mult = 8.0 if ts < split_ts else 1.0
        o = post_px * mult
        c = post_px * (1.0 + 0.00004) * mult
        bars.append({
            "timestamp": ts,
            "open": o,
            "high": max(o, c) * 1.001,
            "low": min(o, c) * 0.999,
            "close": c,
            "volume": 10.0,
            "turnover": 10.0 * c,
            "closed": True,
        })
    b60 = fa_core.aggregate_buckets(bars, end, fa_core.HOUR, 24)
    assert len(b60) == 24
    last_hour = b60[-1]
    # Without pre-bucket minute normalization, `last_hour` had high > 800 and low ~ 105!
    assert last_hour[2] < 115.0 and last_hour[3] > 98.0

    daily_pre_split = [
        {
            "timestamp": end - (d + 1) * fa_core.DAY,
            "open": 760.0, "high": 780.0, "low": 750.0, "close": 770.0, "volume": 200.0, "turnover": 154000.0,
        }
        for d in range(10, 0, -1)
    ]
    feat = fa_core.contract_features("SNDKUSDT", bars, daily_pre_split, end, now=end + 20_000)
    assert feat is not None
    assert math.isclose(feat["raw_close"], bars[-1]["close"], rel_tol=1e-9)
    assert feat["macro_raw"] > 20.0
