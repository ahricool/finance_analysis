"""Comprehensive mathematical parity, dual-sleeve simulation, and Paper Trade execution tests for fa_dual_alpha_beta_1x."""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import math
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands, dual_alpha_beta as dab, execution, service
from finance_analysis.crypto_strategy.catalog import CATALOG, DUAL_ALPHA_BETA, strategy_metadata, strategy_rules
from finance_analysis.crypto_strategy.simulation import INITIAL_EQUITY, advance_portfolio, publish_allocation
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState, CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import LiveTradeControl
from finance_analysis.database.models.paper_trade import PaperTradeControl
from finance_analysis.database.repositories import live_trade, paper_trade
from finance_analysis.integrations.crypto.binance import BinanceClient


def _make_hourly_series(
    end_ms: int,
    n_bars: int = 800,
    *,
    drift: float = 0.0009,
    vol: float = 0.004,
    buy_ratio: float = 0.62,
    start_px: float = 100.0,
    split_at: int | None = None,
    split_mult: float = 1.0,
    asymmetric_up: bool = False,
) -> list[dict]:
    """Build deterministic valid closed 1h kline rows ending at `end_ms` (last bar open = end_ms - HOUR)."""
    rows = []
    px = start_px
    first_open = end_ms - n_bars * HOUR
    for i in range(n_bars):
        ts = first_open + i * HOUR
        if split_at is not None and i == split_at:
            px *= split_mult
        cyc = math.sin(i * 0.37)
        if asymmetric_up:
            # Strong upside bursts with shallow pullbacks -> r_down < r_up
            ret = (0.014 if cyc > 0.2 else -0.0025) + drift
        else:
            ret = drift + vol * cyc
        o = px
        c = max(0.01, o * math.exp(ret))
        h = max(o, c) * (1.0 + abs(vol) * 0.6)
        lo = min(o, c) * (1.0 - abs(vol) * 0.6)
        q = 5_000_000.0 * (1.0 + 0.15 * math.cos(i * 0.13))
        rows.append({
            "timestamp": ts,
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": q / c,
            "turnover": q,
            "taker_buy_turnover": q * buy_ratio,
        })
        px = c
    return rows


def _make_funding_series(end_ms: int, rate: float = 0.0001, interval_hours: int = 8, n_points: int = 40) -> list[dict]:
    step = interval_hours * HOUR
    first = end_ms - n_points * step
    return [{"timestamp": first + i * step, "rate": rate} for i in range(1, n_points + 1)]


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for table in (
        SimulationAccount,
        SimulationTrade,
        ContractExecution,
        ContractRiskState,
        CryptoStrategyPeriod,
        LiveTradeControl,
        PaperTradeControl,
        FuturesContract,
    ):
        table.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def scope():
        with factory.begin() as session:
            yield session

    monkeypatch.setattr(live_trade, "session_scope", scope)
    monkeypatch.setattr(paper_trade, "session_scope", scope)
    yield factory, scope
    engine.dispose()


def test_sortino_semivol_and_funding_carry_gate_parity():
    end = 1_796_000_000_000 // HOUR * HOUR
    rows = _make_hourly_series(end, n_bars=800, drift=0.001, asymmetric_up=True, buy_ratio=0.64)

    # Normal funding (8h 0.0001 -> ~10.96% annualized): allowed & bullish
    f_ok = dab.compute_asset_snapshot("BTCUSDT", rows, _make_funding_series(end, rate=0.0001), end)
    assert f_ok is not None
    assert f_ok["r_down"] < f_ok["r_up"], "Upside convex trend must have smaller downside semi-vol than upside semi-vol"
    e_ok, h_ok = dab.sleeve_score(f_ok, dab.ALPHA_SPEC)
    assert e_ok > dab.ALPHA_SPEC.entry_th and h_ok == e_ok

    # Extreme crowded positive funding (8h 0.0007 -> ~76.7% annualized > 60% gate): blocks NEW long entry, keeps hold_score!
    f_crowded = dab.compute_asset_snapshot("BTCUSDT", rows, _make_funding_series(end, rate=0.0007), end)
    assert f_crowded is not None
    assert f_crowded["ann_fr"] > 0.60
    e_blk, h_blk = dab.sleeve_score(f_crowded, dab.ALPHA_SPEC)
    assert e_blk == 0.0, "Adverse funding > 60% must block new Alpha long entries"
    assert h_blk > 0.0, "Hard entry gate must NOT zero out hold_score for incumbents"

    # Negative funding (longs RECEIVE carry) boosts net carry score relative to positive funding
    f_recv = dab.compute_asset_snapshot("BTCUSDT", rows, _make_funding_series(end, rate=-0.0003), end)
    assert f_recv is not None
    assert f_recv["carry_net"] > f_ok["carry_net"]


def test_causal_split_normalization_and_wrapper_exclusion():
    end = 1_796_000_000_000 // HOUR * HOUR
    clean = _make_hourly_series(end, n_bars=400, drift=0.0008, vol=0.003, start_px=100.0)
    # 8:1 reverse split in the middle (like SNXXUSDT 2026-12-08)
    split = _make_hourly_series(end, n_bars=400, drift=0.0008, vol=0.003, start_px=12.5, split_at=250, split_mult=8.0)

    f_clean = dab.compute_asset_snapshot("SNDKUSDT", clean, [], end)
    f_split = dab.compute_asset_snapshot("SNDKUSDT", split, [], end)
    assert f_clean is not None and f_split is not None
    assert abs(f_clean["tsmom"] - f_split["tsmom"]) < 0.02
    assert abs(f_clean["r_yz"] - f_split["r_yz"]) < 0.005

    # Wrappers are strictly excluded even with strong scores
    feats = {"SOXLUSDT": f_clean, "SNXXUSDT": f_clean, "BTCUSDT": f_clean}
    targets, _ = dab.select_sleeve_targets(feats, dab.ALPHA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    assert "SOXLUSDT" not in targets and "SNXXUSDT" not in targets
    assert "BTCUSDT" in targets


def test_cluster_cap_and_unleveraged_gross_ceiling():
    end = 1_796_000_000_000 // HOUR * HOUR
    rows_bull = _make_hourly_series(end, n_bars=800, drift=0.0012, vol=0.0025, buy_ratio=0.68)
    feats = {}
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XAUUSDT", "NVDAUSDT"):
        feats[sym] = dab.compute_asset_snapshot(sym, rows_bull, _make_funding_series(end, rate=0.00005), end)

    targets, _ = dab.select_sleeve_targets(feats, dab.ALPHA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    assert len(targets) <= dab.ALPHA_SPEC.top_k
    crypto_selected = [s for s in targets if dab.CLUSTER_MAP[s] == 0]
    assert len(crypto_selected) <= dab.ALPHA_SPEC.cluster_cap, "Same cluster must be capped at 2 slots"
    assert sum(abs(w) for w in targets.values()) <= 1.000001
    assert all(abs(w) <= dab.ALPHA_SPEC.max_slot_lev + 1e-6 for w in targets.values())


def test_dual_sleeve_cadence_separation_partial_stop_and_no_op_stability(db):
    factory, _ = db
    # Pick exact 08:00 UTC (Alpha-only) and 12:00 UTC (Beta-only) timestamps
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    t_12 = base_day + 12 * HOUR
    t_16 = base_day + 16 * HOUR

    rows_08 = _make_hourly_series(t_08, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px_08 = rows_08[-1]["close"]

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="XAUUSDT", category="COMMODITY"))

    def make_snap(sym, rows, px, ts_now):
        return {
            "symbol": sym,
            "quote": {"price": str(px), "timestamp": ts_now - 1000},
            "bars": [],
            "daily": [],
            "hourly": rows,
            "funding_history": _make_funding_series(ts_now, rate=0.00005),
            "funding_rate": 0.00005,
        }

    # 1) At 08:00:20 UTC -> ONLY Alpha evaluates; Beta remains at decision=0
    with factory.begin() as session:
        snaps = {"BTCUSDT": make_snap("BTCUSDT", rows_08, px_08, t_08 + 20_000)}
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_08 + 20_000)
        publish_allocation(session, DUAL_ALPHA_BETA, t_08 + 20_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == t_08
        assert acct.signal_state["sleeves"]["beta"]["decision"] == 0
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"]
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["beta"]["positions"]
        alpha_qty = Decimal(acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]["qty"])
        rev_08 = acct.allocation["revision"]
        assert acct.allocation["targets"]["BTCUSDT"]["deadband"] == dab.DEADBAND_RATIO

    # 2) At 12:00:20 UTC -> ONLY Beta evaluates and joins Long BTCUSDT, netting quantity = alpha + beta
    rows_12 = _make_hourly_series(t_12, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px_12 = rows_12[-1]["close"]
    with factory.begin() as session:
        snaps = {"BTCUSDT": make_snap("BTCUSDT", rows_12, px_12, t_12 + 20_000)}
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_12 + 20_000)
        publish_allocation(session, DUAL_ALPHA_BETA, t_12 + 20_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["beta"]["decision"] == t_12
        assert "BTCUSDT" in acct.signal_state["sleeves"]["beta"]["positions"]
        beta_qty = Decimal(acct.signal_state["sleeves"]["beta"]["positions"]["BTCUSDT"]["qty"])
        open_t = session.scalar(select(SimulationTrade).where(SimulationTrade.closed.is_(None)))
        assert abs(open_t.quantity - (alpha_qty + beta_qty)) < Decimal("1e-9")
        rev_12 = acct.allocation["revision"]
        assert rev_12 > rev_08

    # 3) At 16:00:20 UTC -> Alpha evaluates again; still bullish & open_close_only -> quantities UNCHANGED -> revision MUST NOT bump!
    rows_16 = _make_hourly_series(t_16, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px_16 = rows_16[-1]["close"]
    with factory.begin() as session:
        snaps = {"BTCUSDT": make_snap("BTCUSDT", rows_16, px_16, t_16 + 20_000)}
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_16 + 20_000)
        publish_allocation(session, DUAL_ALPHA_BETA, t_16 + 20_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == t_16
        assert acct.allocation["revision"] == rev_12, "Unchanged open_close_only holdings must not bump revision!"

    # 4) Partial sleeve stop isolation: tighten Alpha stop above Beta stop and drop price between them
    with factory.begin() as session:
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        st = dict(acct.signal_state)
        st["sleeves"]["alpha"]["positions"]["BTCUSDT"]["stop_px"] = str(Decimal(str(px_16)) * Decimal("0.98"))
        st["sleeves"]["beta"]["positions"]["BTCUSDT"]["stop_px"] = str(Decimal(str(px_16)) * Decimal("0.90"))
        acct.signal_state = st
    drop_px = Decimal(str(px_16)) * Decimal("0.95")
    with factory.begin() as session:
        snaps = {"BTCUSDT": make_snap("BTCUSDT", rows_16, float(drop_px), t_16 + 30_000)}
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_16 + 30_000)
        publish_allocation(session, DUAL_ALPHA_BETA, t_16 + 30_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["cooldowns"]
        assert "BTCUSDT" in acct.signal_state["sleeves"]["beta"]["positions"]
        open_t = session.scalar(select(SimulationTrade).where(SimulationTrade.closed.is_(None)))
        assert abs(open_t.quantity - beta_qty) < Decimal("1e-9"), "Beta leg must remain intact after Alpha stop!"
        # Protective exchange stop must now equal Beta's exact stop
        assert Decimal(acct.allocation["targets"]["BTCUSDT"]["stop_price"]) == Decimal(
            acct.signal_state["sleeves"]["beta"]["positions"]["BTCUSDT"]["stop_px"]
        )


def test_paper_trade_execution_and_deadband_anti_churn(db):
    """Verify full Paper Trade pipeline: switch -> execute target -> protect stop -> suppress <3% micro-drift."""
    import asyncio

    factory, scope = db
    now_ms = execution.millis()
    # 1) Seed flat fresh paper snapshot & enable Paper Trade control
    with scope() as session:
        session.add(PaperTradeControl(id=1, enabled=True, updated_at=utc_now()))
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="ETHUSDT", category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=now_ms - 10_000,
            evaluated=now_ms,
            realized=Decimal(0),
            status="RUNNING",
            decision=now_ms - 1000,
            allocation={
                "revision": now_ms + 5000,  # Strictly after switch activation
                "decision": now_ms - 1000,
                "quantities": {"BTCUSDT": "2.5"},
                "targets": {
                    "BTCUSDT": {"weight": "0.25", "price": "100", "stop_price": "92", "deadband": "0.03"},
                },
            },
        ))
        session.add(CryptoStrategyPeriod(
            environment="paper",
            strategy=DUAL_ALPHA_BETA,
            actor_id=1,
            started_at=utc_now(),
            start_equity=Decimal("1000"),
        ))

    rules = [
        {"symbol": sym, "quoteAsset": "USDT", "marginAsset": "USDT", "contractType": "PERPETUAL",
         "status": "TRADING", "underlyingType": "COIN", "orderTypes": ["MARKET"],
         "filters": [
             {"filterType": "LOT_SIZE", "minQty": ".001", "maxQty": "1000", "stepSize": ".001"},
             {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
             {"filterType": "MIN_NOTIONAL", "notional": "5"},
         ]}
        for sym in ("BTCUSDT", "ETHUSDT")
    ]

    class FakePaperClient:
        def __init__(self):
            self.held = {}
            self.orders = []
            self.algos = []
            self.by_id = {}

        async def positions(self):
            return [
                {"symbol": k, "positionAmt": str(v), "positionSide": "BOTH", "markPrice": "100"}
                for k, v in self.held.items() if v
            ]

        async def open_orders(self, algo=False):
            return list(self.algos) if algo else []

        async def quote(self, symbol):
            return {"price": "100", "time": execution.millis()}

        async def submit(self, order):
            self.orders.append(order)
            sym = order["symbol"]
            qty = Decimal(order["quantity"])
            self.held[sym] = self.held.get(sym, Decimal(0)) + (qty if order["side"] == "BUY" else -qty)
            row = {"clientOrderId": order["newClientOrderId"], "orderId": len(self.orders), "symbol": sym,
                   "status": "FILLED", "executedQty": str(qty)}
            self.by_id[row["clientOrderId"]] = row
            return row

        async def protect(self, order):
            algo_row = {
                "symbol": order["symbol"],
                "algoId": 900 + len(self.algos),
                "clientAlgoId": order["clientAlgoId"],
                "algoStatus": "NEW",
                "side": order["side"],
                "quantity": order["quantity"],
                "triggerPrice": order["triggerPrice"],
            }
            self.algos.append(algo_row)
            return algo_row

        async def cancel_stop(self, algo_id):
            for a in self.algos:
                if str(a["algoId"]) == str(algo_id):
                    a["algoStatus"] = "CANCELED"
            self.algos = [a for a in self.algos if str(a["algoId"]) != str(algo_id)]
            return {"algoId": algo_id, "algoStatus": "CANCELED"}

        async def query(self, symbol, cid, algo=False):
            if algo:
                found = next((a for a in self.algos if a["clientAlgoId"] == cid), None)
                if found:
                    return found
                return {"symbol": symbol, "clientAlgoId": cid, "algoId": 900, "algoStatus": "CANCELED"}
            return self.by_id[cid]

        async def view(self):
            return {
                "sync_started": execution.millis(),
                "configuration": {"dualSidePosition": False, "canTrade": True},
                "account": {"totalMarginBalance": "1000"},
                "positions": await self.positions(),
                "open_orders": [],
                "open_algos": list(self.algos),
                "symbol_config": [{"symbol": "BTCUSDT", "leverage": 1}, {"symbol": "ETHUSDT", "leverage": 1}],
            }

    class FakeLeader:
        async def renew(self):
            return True

    async def scenario():
        client = FakePaperClient()
        leader = FakeLeader()
        # Step 1: Open BTCUSDT on Paper Trade (25% of 1000 @ 100 = 2.500 BTC)
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert client.held["BTCUSDT"] == Decimal("2.500")
        assert len(client.orders) == 1

        # Step 2: Place protective STOP_MARKET algo order at 92.00
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert len(client.algos) == 1
        assert Decimal(client.algos[0]["triggerPrice"]) == Decimal("92.00")

        # Step 3: Reconcile WORKING stop
        await execution.run_cycle("paper", client, leader, await client.view(), rules)

        # Step 4: New revision opens ETHUSDT (+20%) while BTCUSDT weight drifts slightly 0.25 -> 0.262 (+1.2% < 3% deadband!)
        rev2 = execution.millis()
        with scope() as session:
            acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
            acct.evaluated = rev2
            acct.allocation = {
                "revision": rev2,
                "decision": rev2,
                "quantities": {"BTCUSDT": "2.62", "ETHUSDT": "2.0"},
                "targets": {
                    "BTCUSDT": {"weight": "0.262", "price": "100", "stop_price": "92", "deadband": "0.03"},
                    "ETHUSDT": {"weight": "0.20", "price": "100", "stop_price": "93", "deadband": "0.03"},
                },
            }
        # Must open ETHUSDT cleanly while skipping the +1.2% BTCUSDT micro-drift fragment!
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert client.held.get("ETHUSDT") == Decimal("2.000")
        assert client.held["BTCUSDT"] == Decimal("2.500"), "BTCUSDT <3% drift must NOT trigger fragment churn!"
        assert len(client.orders) == 2

        # Step 5: Full exit of BTCUSDT (weight -> 0) MUST execute immediately (never blocked by deadband!)
        rev3 = execution.millis()
        with scope() as session:
            acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
            acct.evaluated = rev3
            acct.allocation = {
                "revision": rev3,
                "decision": rev3,
                "quantities": {"ETHUSDT": "2.0"},
                "targets": {
                    "ETHUSDT": {"weight": "0.20", "price": "100", "stop_price": "93", "deadband": "0.03"},
                },
            }
        # Run cycles (one exchange write per cycle): place ETH stop, close BTCUSDT, cancel BTC stop
        for _ in range(4):
            await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert client.held["BTCUSDT"] == Decimal("0")
        assert all(a["symbol"] != "BTCUSDT" for a in client.algos)
        assert any(a["symbol"] == "ETHUSDT" for a in client.algos)

    asyncio.run(scenario())


def test_binance_client_hourly_klines_and_funding_history():
    import asyncio

    client = BinanceClient()
    start = 1_796_000_000_000 // HOUR * HOUR
    sample_kline = [
        start, "100.0", "105.0", "99.0", "104.0", "500.0", start + HOUR - 1,
        "51000.0", 120, "300.0", "31000.0", "0",
    ]
    sample_fund = [
        {"symbol": "BTCUSDT", "fundingTime": start + HOUR, "fundingRate": "0.00010000"},
        {"symbol": "BTCUSDT", "fundingTime": start - 7 * HOUR, "fundingRate": "-0.00005000"},
    ]

    async def fake_get(path, params=None):
        if path == "/fapi/v1/klines":
            assert params["interval"] == "1h"
            return [sample_kline]
        if path == "/fapi/v1/fundingRate":
            return sample_fund
        raise AssertionError(path)

    client._get = fake_get

    async def run_check():
        bars = await client.hourly_klines("BTCUSDT", start, limit=10)
        assert len(bars) == 1
        assert bars[0]["timestamp"] == start
        assert bars[0]["taker_buy_turnover"] == 31000.0
        fund = await client.funding_history("BTCUSDT")
        assert len(fund) == 2
        assert fund[0]["timestamp"] < fund[1]["timestamp"]
        assert fund[1]["rate"] == pytest.approx(0.0001)
        await client.close()

    asyncio.run(run_check())


def test_review_fixes_directional_ext_climax_gap_stop_and_sync_barrier(db):
    """Verify Code Review Round 1 & 2 fixes: directional ext gate, climax ratchet, gap stop fill & sync barrier."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR

    # 1) Directional ext_atr gate: oversold long (ext_atr = -3.0) is ALLOWED; overextended long (+3.0) is BLOCKED
    base_feat = {
        "symbol": "BTCUSDT", "close": 100.0, "r_yz": 0.03, "r_down": 0.025, "r_up": 0.035,
        "st_score": 1.0, "ewmac": 0.8, "tsmom": 0.8, "ofi": 0.6, "carry_net": 0.2,
        "ann_fr": 0.05, "ext_atr": -3.0, "z_ret": {},
    }
    w_oversold, _ = dab.select_sleeve_targets({"BTCUSDT": base_feat}, dab.ALPHA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    assert "BTCUSDT" in w_oversold and w_oversold["BTCUSDT"] > 0

    overbought = {**base_feat, "ext_atr": 3.0}
    w_overbought, _ = dab.select_sleeve_targets({"BTCUSDT": overbought}, dab.ALPHA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    assert "BTCUSDT" not in w_overbought

    # 2) Directional climax ratchet tightening: Long +3.5 ATR tightens trail_r by 30%, -3.5 ATR does NOT
    s_norm, stg = dab._update_stop_from_peak(
        1, Decimal("100"), Decimal("150"), Decimal("10"), -3.5, dab.ALPHA_SPEC, Decimal("70"), 0,
    )
    assert stg == 2 and s_norm == Decimal("150") - Decimal("24.0")  # 2.40 * 10
    s_climax, stg2 = dab._update_stop_from_peak(
        1, Decimal("100"), Decimal("150"), Decimal("10"), 3.5, dab.ALPHA_SPEC, Decimal("70"), 0,
    )
    assert stg2 == 2 and s_climax == Decimal("150") - Decimal("16.8")  # 0.70 * 2.40 * 10

    # 3) Hourly sync barrier: at 08:00:20 if one symbol has hourly_synced_at < t_08, wait until synced
    rows = _make_hourly_series(t_08, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    # Remove 3 interior hours to verify dense 1h calendar gap-fill works without crashing or shifting windows
    gapped = [r for idx, r in enumerate(rows) if idx not in (200, 201, 202)]
    px = gapped[-1]["close"]
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        snaps_wait = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": str(px), "timestamp": t_08 + 19_000},
                "bars": [], "daily": [], "hourly": gapped, "hourly_synced_at": t_08 - HOUR,
                "funding_history": [], "funding_rate": 0.0,
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_wait, t_08 + 20_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == 0, "Must wait while hourly_synced_at < end_s"

        snaps_ready = {
            "BTCUSDT": {**snaps_wait["BTCUSDT"], "hourly_synced_at": t_08, "quote": {"price": str(px), "timestamp": t_08 + 25_000}}
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_ready, t_08 + 26_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == t_08
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"]

