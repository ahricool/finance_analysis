"""Offline unit tests for FA-core multi-scale strategies, Paper/Live integration and edge cases."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import math
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.crypto_strategy import observe as observe_mod
from finance_analysis.crypto_strategy.catalog import CATALOG, config, decision_period_ms
from finance_analysis.crypto_strategy.service import overview, switch
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperExchangeRecord,
    PaperIntent,
    PaperStrategy,
    PaperTradeControl,
)
from finance_analysis.database.repositories import paper_trade as repo
from finance_analysis.interfaces.api.v1.schemas.paper_trade import StrategyConfig
from finance_analysis.paper_trade.runtime import PaperRuntime
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core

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


def test_catalog_configs_pass_pydantic_schema():
    assert {"fa_core_elite_1x", "fa_core_growth_155x", "fa_strict_trigger_1h"}.issubset(CATALOG)
    for key in CATALOG:
        cfg = config(key)
        parsed = StrategyConfig.model_validate(cfg)
        assert parsed.strategy_type == key
        assert decision_period_ms(key) >= 300_000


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


def test_trend_gated_funding_blocks_crash_long_trap_and_strict_trigger():
    end = 25_000 * fa_core.HOUR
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
        "ETHUSDT", bars_down, daily_down, end, buy_share=0.45, funding_rate=0.0009,
    )
    feat_zero_fr = fa_core.contract_features(
        "ETHUSDT", bars_down, daily_down, end, buy_share=0.45, funding_rate=0.0,
    )
    cfg_elite = config("fa_core_elite_1x")
    sc_pos = fa_core.score_universe([feat_pos_fr], cfg_elite)["ETHUSDT"]
    sc_zero = fa_core.score_universe([feat_zero_fr], cfg_elite)["ETHUSDT"]
    # Positive funding during strong macro downtrend is gated to 0, so it cannot weaken the bearish score
    assert sc_pos["hold_score"] < -0.20
    assert math.isclose(sc_pos["hold_score"], sc_zero["hold_score"], abs_tol=1e-6)

    # Strict trigger preset blocks pure smooth drift when neither pullback-resume nor compression breakout fired
    cfg_strict = config("fa_strict_trigger_1h")
    sc_strict = fa_core.score_universe([feat_zero_fr], cfg_strict)["ETHUSDT"]
    assert sc_strict["allow_entry"] is False


@pytest.mark.asyncio
async def test_paper_switch_runtime_ratchet_and_live_observe(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (
        PaperStrategy, PaperIntent, PaperExchangeRecord, PaperAccountSnapshot,
        PaperTradeControl, LiveAccountSnapshot, LiveTradeControl, CryptoStrategyPeriod,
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
        "account": {"totalMarginBalance": "500.00", "availableBalance": "500.00"},
        "configuration": {"dualSidePosition": False, "canTrade": True},
        "shared_symbols": ["ETHUSDT", "BTCUSDT"],
        "demo_symbols": ["ETHUSDT", "BTCUSDT"],
        "demo_coin_symbols": ["ETHUSDT", "BTCUSDT"],
        "positions": [],
        "open_orders": [],
        "open_algos": [],
        "symbol_config": [{"symbol": "ETHUSDT", "leverage": 2}],
    }
    repo.save_snapshot(view)
    with repo.session_scope() as s:
        s.add(LiveAccountSnapshot(payload=view, observed_at=datetime.now(timezone.utc)))

    switch("paper", "fa_core_elite_1x", 1)
    switch("live", "fa_strict_trigger_1h", 1)
    cat = overview()
    assert cat["selected"] == {"paper": "fa_core_elite_1x", "live": "fa_strict_trigger_1h"}

    # Verify PaperRuntime evaluates FA-core signal and persists 2-tier ATR ratchet exit
    from finance_analysis.paper_trade import runtime as rt_mod

    end = (int(datetime.now(timezone.utc).timestamp() * 1000) // (240 * 60_000) + 2) * (240 * 60_000)
    stamp = end + 30_000
    monkeypatch.setattr(rt_mod, "now_ms", lambda: stamp)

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
    peer_data = [{"symbol": "ETHUSDT", "bars": bars_up, "daily": daily_up, "buy_share": 0.57, "funding_rate": 0.0001}]
    monkeypatch.setattr(observe_mod, "load_fa_peer_inputs", AsyncMock(return_value=peer_data))
    monkeypatch.setattr(observe_mod.contracts, "contracts", lambda: [{"symbol": "ETHUSDT"}])

    repo.set_trade_control(True)
    # Set cursor prior to `end` so the upcoming boundary evaluates cleanly
    with repo.session_scope() as s:
        st_row = s.get(PaperStrategy, "ETHUSDT")
        st_row.cursor = end - 240 * 60_000

    rule = {
        "symbol": "ETHUSDT", "status": "TRADING", "contractType": "PERPETUAL", "underlyingType": "COIN",
        "marginAsset": "USDT", "quoteAsset": "USDT",
        "filters": [
            {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "100", "stepSize": "0.001"},
            {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "maxQty": "50", "stepSize": "0.001"},
            {"filterType": "PRICE_FILTER", "minPrice": "0.1", "maxPrice": "1000000", "tickSize": "0.1"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ],
    }
    last_px = str(round(bars_up[-1]["close"], 2))
    fake = Mock(
        quote=AsyncMock(return_value={"price": last_px, "time": stamp}),
        positions=AsyncMock(return_value=[]),
        open_orders=AsyncMock(return_value=[]),
        account=AsyncMock(return_value={"availableBalance": "500.00"}),
        submit=AsyncMock(return_value={"symbol": "ETHUSDT", "orderId": 88, "status": "NEW"}),
    )
    runtime = PaperRuntime(Mock(), fake, Mock(renew=AsyncMock(return_value=True)))
    runtime.rules = [rule]
    runtime.view = {**view, "sync_started": stamp}
    await runtime.evaluate_strategy(repo.strategies()[0], [], [])

    intents = repo.intents()
    assert len(intents) == 1
    entry = intents[0]
    assert entry["status"] == "QUEUED" and entry["payload"]["direction"] == "LONG"
    entry["created_at"] = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
    await runtime.submit(entry, [])
    assert repo.get_intent(entry["id"])["status"] == "SUBMITTED"

    # Simulate filled position, closed-1m peak advance to Tier 2, then mark retrace triggering close
    entry_num = D(last_px)
    peak_bar_px = str((entry_num * D("1.18")).quantize(D("0.01")))
    retrace_mark = str((entry_num * D("1.03")).quantize(D("0.01")))
    monkeypatch.setattr(rt_mod, "now_ms", lambda: end + 120_000)
    monkeypatch.setattr(rt_mod, "read_json", AsyncMock(return_value=[{
        "timestamp": end + 60_000, "open": float(entry_num), "high": float(peak_bar_px),
        "low": float(entry_num), "close": float(peak_bar_px), "volume": 10.0, "turnover": 20_000.0, "closed": True,
    }]))
    trades = [{
        "symbol": "ETHUSDT", "strategy": "ETHUSDT", "intent_action": "SIGNAL", "intent_id": entry["id"],
        "time": stamp, "id": "1", "qty": "0.04", "side": "BUY", "commissionAsset": "USDT",
        "commission": "0", "realizedPnl": "0",
    }]
    pos = {
        "symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "0.04",
        "entryPrice": last_px, "markPrice": retrace_mark, "unRealizedProfit": "2.0",
    }
    runtime.view = {**view, "positions": [pos]}
    await runtime.evaluate_strategy(repo.strategies()[0], trades, [])
    updated = repo.get_intent(entry["id"])["payload"]
    assert updated["ratchet_stage"] == 2 and updated["ratchet_triggered"] is True
    closes = [i for i in repo.intents() if i["action"] == "CLOSE"]
    assert len(closes) == 1 and closes[0]["payload"]["exit_reason"] == "RATCHET_TRAIL"

    # Verify healthy same-direction hold returns direction=None so no spurious BLOCKED intent is created
    same_hold = fa_core.evaluate_single_contract("ETHUSDT", peer_data, stamp, config("fa_core_elite_1x"), current_side=1)
    assert same_hold is not None and same_hold[1] is None and same_hold[2]["trend_exit"] is False

    # Live observation path
    obs = await observe_mod.observe(Mock(), "fa_core_elite_1x", stamp)
    assert obs is not None and obs[0] == end and obs[1] == "LONG"
    engine.dispose()


def test_unconfirmed_bars_rejected_and_malformed_peer_quotes_isolated():
    end = 25_000 * fa_core.HOUR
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
    assert fa_core.contract_features("ETHUSDT", unconfirmed, [], end) is None

    engine = create_engine("sqlite://")
    from finance_analysis.crypto_strategy import simulation as sim
    from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)
    now = end + 20_000
    snaps = {
        "BADUSDT": {"symbol": "BADUSDT", "quote": {"price": "not-a-number", "timestamp": now}, "bars": [], "daily": []},
        "ETHUSDT": {"symbol": "ETHUSDT", "quote": {"price": 2000.0, "timestamp": now}, "bars": [], "daily": []},
    }
    with sessionmaker(engine).begin() as s:
        sim.advance_portfolio(s, "fa_core_elite_1x", snaps, now)
        acct = s.get(SimulationAccount, "fa_core_elite_1x")
        assert acct is not None and acct.status == "WAITING_BARS"
    engine.dispose()

