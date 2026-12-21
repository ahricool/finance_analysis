"""Comprehensive parity, P1 regression, migration, and recovery tests for fa_dual_alpha_beta_1x (S1_DualAlphaBeta_50_50)."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import copy
from datetime import timedelta
from decimal import Decimal
import math

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import dual_alpha_beta as dab, execution, simulation
from finance_analysis.crypto_strategy.catalog import DUAL_ALPHA_BETA, config
from finance_analysis.crypto_strategy.simulation import INITIAL_EQUITY, advance_portfolio, publish_allocation
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade, SimulationFunding
from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState, CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import LiveTradeControl
from finance_analysis.database.models.paper_trade import PaperExchangeRecord, PaperTradeControl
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


def _make_funding_series(
    end_ms: int,
    rate: float = 0.0001,
    interval_hours: int = 8,
    n_points: int = 40,
    mark_price: float | None = None,
) -> list[dict]:
    step = interval_hours * HOUR
    first = end_ms - n_points * step
    rows = []
    for i in range(1, n_points + 1):
        row = {"timestamp": first + i * step, "rate": rate}
        if mark_price is not None:
            row["mark_price"] = mark_price
        rows.append(row)
    return rows


def _make_1m_bar(ts_ms: int, o: float, h: float, lo: float, c: float, turnover: float = 100_000.0, closed: bool = True) -> dict:
    return {
        "timestamp": ts_ms,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "volume": turnover / max(c, 1e-9),
        "turnover": turnover,
        "closed": closed,
    }


def _assert_ledger_conserved(session, account: SimulationAccount, valid_quotes: dict[str, dict]) -> None:
    open_trades = list(session.scalars(
        select(SimulationTrade).where(SimulationTrade.strategy == account.strategy, SimulationTrade.closed.is_(None))
    ))
    floating = Decimal(0)
    for t in open_trades:
        m_px = Decimal(valid_quotes[t.symbol]["price"]) if t.symbol in valid_quotes else Decimal(t.profile["mark_price"])
        floating += t.quantity * (m_px - t.entry)
    net_eq = INITIAL_EQUITY + account.realized + floating
    sleeves = account.signal_state["sleeves"]
    sleeve_eq = dab._sleeve_equity(sleeves["alpha"], valid_quotes) + dab._sleeve_equity(sleeves["beta"], valid_quotes)
    assert abs(net_eq - sleeve_eq) < Decimal("1e-7"), f"Ledger drift: net={net_eq}, sleeves={sleeve_eq}"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for table in (
        SimulationAccount,
        SimulationTrade, SimulationFunding,
        ContractExecution,
        ContractRiskState,
        CryptoStrategyPeriod,
        LiveTradeControl,
        PaperTradeControl, PaperExchangeRecord,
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


def test_declared_macro_pool_and_frozen_clusters():
    assert dab.RESEARCH_FILL_ORDER == (
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XAUUSDT", "XAGUSDT", "CLUSDT",
        "QQQUSDT", "SPYUSDT", "EWYUSDT",
    )
    end = 1_796_000_000_000 // HOUR * HOUR
    rows_bull = _make_hourly_series(end, n_bars=800, drift=0.0012, vol=0.0025, buy_ratio=0.68)
    base = dab.compute_asset_snapshot("NVDAUSDT", rows_bull, _make_funding_series(end, rate=0.00005), end)
    assert base is not None

    feats = {s: {**base, "symbol": s} for s in ("QQQUSDT", "SPYUSDT", "EWYUSDT", "XAUUSDT", "NVDAUSDT", "SOXLUSDT", "DOGEUSDT")}
    targets, _ = dab.select_sleeve_targets(feats, dab.ALPHA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    assert set(targets) <= set(dab.RESEARCH_FILL_ORDER)
    assert len([s for s in targets if dab.SYMBOL_CLUSTER[s] == 3]) == 2
    assert "XAUUSDT" in targets
    assert sum(abs(w) for w in targets.values()) <= 1.000001


def test_sortino_semivol_funding_causality_and_trailing_quiet_bar():
    """Verify Sortino semi-vol, 60% funding gate, strict hourly funding bucket causality, and trailing zero-volume hour."""
    end = 1_796_000_000_000 // HOUR * HOUR
    rows = _make_hourly_series(end, n_bars=800, drift=0.001, asymmetric_up=True, buy_ratio=0.64)

    # Funding settlement at `end` belongs to bar `[end, end+1h)` and must NOT leak into `compute_asset_snapshot(..., end)`!
    fund_before = _make_funding_series(end - 8 * HOUR, rate=0.0001)
    fund_with_boundary = [*fund_before, {"timestamp": end, "rate": 0.05}]
    f_no_b = dab.compute_asset_snapshot("BTCUSDT", rows, fund_before, end)
    f_with_b = dab.compute_asset_snapshot("BTCUSDT", rows, fund_with_boundary, end)
    assert f_no_b is not None and f_with_b is not None
    assert f_no_b["ann_fr"] == pytest.approx(f_with_b["ann_fr"], abs=1e-9), "Settlement at `end` must not leak causally"
    assert f_no_b["r_down"] < f_no_b["r_up"]

    # Extreme crowded funding before `end` blocks new Alpha entry while preserving hold_score
    f_crowded = dab.compute_asset_snapshot("BTCUSDT", rows, _make_funding_series(end - HOUR, rate=0.0007), end)
    assert f_crowded is not None and f_crowded["ann_fr"] > 0.60
    e_blk, h_blk = dab.sleeve_score(f_crowded, dab.ALPHA_SPEC)
    assert e_blk == 0.0 and h_blk > 0.0

    # The frozen engine leaves risk undefined for untraded closed hours.
    rows_weekend = list(rows[:-1]) + [{**rows[-1], "turnover": 0.0, "volume": 0.0, "taker_buy_turnover": 0.0}]
    f_wk = dab.compute_asset_snapshot("NVDAUSDT", rows_weekend, fund_before, end)
    assert f_wk is None
    assert dab.compute_asset_snapshot("NVDAUSDT", rows[-36:], [], end) is not None
    assert dab.compute_asset_snapshot("NVDAUSDT", rows[-35:], [], end) is None


def test_reopened_contract_exits_when_preceding_hour_has_no_risk_observation(db):
    factory, _ = db
    base = (1_796_000_000_000 // DAY) * DAY
    symbol = "QQQUSDT"
    with factory.begin() as session:
        session.add(FuturesContract(symbol=symbol, category="EQUITY"))
    for hour in (8, 16):
        end = base + hour * HOUR
        hourly = _make_hourly_series(end, drift=0.001, buy_ratio=0.7)
        if hour == 16:
            hourly[-1].update(volume=0, turnover=0, taker_buy_turnover=0)
        px = hourly[-1]["close"]
        quote = {"price": str(px), "timestamp": end + 1000}
        snap = {
            "quote": quote, "bars": [], "hourly": hourly, "hourly_synced_at": end,
            "current_bar": _make_1m_bar(end, px, px, px, px, closed=False),
        }
        with factory.begin() as session:
            advance_portfolio(session, DUAL_ALPHA_BETA, {symbol: snap}, end + 2000)
            acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
            assert (symbol in acct.signal_state["sleeves"]["alpha"]["positions"]) == (hour == 8)
            if hour == 16:
                closed = session.scalar(select(SimulationTrade).where(SimulationTrade.closed.is_not(None)))
                assert closed.reason == "TREND_EXIT"


def test_causal_split_normalization():
    end = 1_796_000_000_000 // HOUR * HOUR
    clean = _make_hourly_series(end, n_bars=400, drift=0.0008, vol=0.003, start_px=100.0)
    split = _make_hourly_series(end, n_bars=400, drift=0.0008, vol=0.003, start_px=12.5, split_at=250, split_mult=8.0)

    f_clean = dab.compute_asset_snapshot("SNDKUSDT", clean, [], end)
    f_split = dab.compute_asset_snapshot("SNDKUSDT", split, [], end)
    assert f_clean is not None and f_split is not None
    assert abs(f_clean["tsmom"] - f_split["tsmom"]) < 0.02
    assert abs(f_clean["r_yz"] - f_split["r_yz"]) < 0.005


def test_p1_1_intrabar_rally_no_retroactive_false_stop_and_latest_hourly_ext_atr(db):
    """P1-1: Mid-minute 5s rally must NOT cause retroactive stop when bar closes; ext_atr updates every closed 1h."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_open = base_day + 10 * HOUR
    m5 = t_open + 5 * MINUTE  # Minute [10:05, 10:06)

    # Seed an open Alpha long at 100.0 with r_px = 5.0 (initial stop = 85.0, T1 trigger = 116.0 -> lock = 101.75)
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        acct = SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=t_open,
            evaluated=t_open,
            realized=Decimal("-0.2"),
            status="RUNNING",
            decision=t_open,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500",
                        "realized": "-0.2",
                        "peak_equity": "500",
                        "decision": t_open,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0",
                                "entry": "100.0",
                                "opened": t_open,
                                "r_px": "5.0",
                                "peak_px": "100.0",
                                "bar_peak_px": "100.0",
                                "live_peak_px": "100.0",
                                "peak_bar": m5 - MINUTE,
                                "stop_px": "85.0",
                                "bar_stop_px": "85.0",
                                "live_stop_px": "85.0",
                                "stage": 0,
                                "bar_stage": 0,
                                "live_stage": 0,
                                "live_quote_time": m5,
                                "last_funding_ts": t_open,
                                "ext_atr": 0.5,
                                "ext_atr_hour": t_open,
                                "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {},
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        )
        session.add(acct)
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA,
            symbol="BTCUSDT",
            opened=t_open,
            entry=Decimal("100.0"),
            quantity=Decimal("2.0"),
            profile={"mark_price": "100.0", "mark_time": t_open, "stop_price": "85.0"},
            stage=0,
        ))

    recent_bar = _make_1m_bar(m5 - MINUTE, 100.0, 100.5, 99.5, 100.0, turnover=50_000.0)
    forming_m5 = _make_1m_bar(m5, 100.0, 120.0, 99.0, 120.0, turnover=80_000.0, closed=False)

    # Tick A (10:05:40): intrabar live 5s quote rallies to 120.0 -> live_stop raises to 101.75 (bar_stop MUST stay 85.0!)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "120.0", "timestamp": m5 + 40_000},
                "bars": [recent_bar],
                "current_bar": forming_m5,
                "daily": [],
                "hourly": [],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, m5 + 40_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        pos = acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]
        assert Decimal(pos["live_stop_px"]) == Decimal("101.75")
        assert Decimal(pos["bar_stop_px"]) == Decimal("85.0")

    # Tick B (10:06:05): minute m5 closes with earlier low=99.0 (< live_stop 101.75, > bar_stop 85.0) and close=118.0!
    # MUST NOT retroactively stop out!
    bar_m5 = _make_1m_bar(m5, 100.0, 120.0, 99.0, 118.0, turnover=100_000.0)
    forming_m6 = _make_1m_bar(m5 + MINUTE, 118.0, 118.5, 117.5, 118.0, turnover=50_000.0, closed=False)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "118.0", "timestamp": m5 + MINUTE + 4_000},
                "bars": [recent_bar, bar_m5],
                "current_bar": forming_m6,
                "daily": [],
                "hourly": [],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, m5 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"], "Retroactive false stop occurred!"
        pos = acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]
        assert Decimal(pos["bar_stop_px"]) == Decimal("101.75")
        assert pos["bar_stage"] == 1

    # Tick C (10:06:08): stale quote timestamp inside m5 (10:05:58) at 100.5 must NOT retroactively trigger new bar_stop!
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "100.5", "timestamp": m5 + MINUTE - 2_000},
                "bars": [recent_bar, bar_m5],
                "current_bar": forming_m6,
                "daily": [],
                "hourly": [],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, m5 + MINUTE + 8_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"]

    # Tick D (11:05:00 — NOT an 8h/12h boundary!): latest closed 1h bars surge parabolically -> ext_atr > 3.2 -> climax trail!
    t_11 = base_day + 11 * HOUR
    calm_h = _make_hourly_series(t_11 - 6 * HOUR, n_bars=200, drift=0.0001, vol=0.001, start_px=100.0)
    px_s = calm_h[-1]["close"]
    surge_bars = []
    for k in range(6):
        ts_h = t_11 - (6 - k) * HOUR
        o_h = px_s
        c_h = px_s * 1.035
        surge_bars.append({
            "timestamp": ts_h,
            "open": o_h,
            "high": c_h * 1.002,
            "low": o_h * 0.998,
            "close": c_h,
            "volume": 50_000.0,
            "turnover": 5_000_000.0,
            "taker_buy_turnover": 4_000_000.0,
        })
        px_s = c_h
    ext_map = dab.latest_closed_ext_atr_map([*calm_h, *surge_bars], t_11)
    assert ext_map[t_11] > 3.2, f"Expected parabolic ext_atr > 3.2, got {ext_map.get(t_11)}"

    bar_11 = _make_1m_bar(t_11 + 4 * MINUTE, 125.0, 130.0, 124.0, 128.0, turnover=100_000.0)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "128.0", "timestamp": t_11 + 5 * MINUTE - 1_000},
                "bars": [bar_11],
                "daily": [],
                "hourly": [*calm_h, *surge_bars],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_11 + 5 * MINUTE)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        pos = acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]
        assert pos["ext_atr"] > 3.2
        # Peak 130 -> gain = 6R >= 4.8R -> climax trail = 130 - 0.70 * 2.40 * 5.0 = 130 - 8.4 = 121.6!
        assert abs(Decimal(pos["bar_stop_px"]) - Decimal("121.6")) < Decimal("1e-9")

    # Tick E (11:05:10): forward live quote drops to 121.0 <= 121.6 on active minute -> legitimate RATCHET_TRAIL stop!
    forming_11_5 = _make_1m_bar(t_11 + 5 * MINUTE, 128.0, 128.0, 121.0, 121.0, turnover=50_000.0, closed=False)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "121.0", "timestamp": t_11 + 5 * MINUTE + 9_000},
                "bars": [bar_11],
                "current_bar": forming_11_5,
                "daily": [],
                "hourly": [*calm_h, *surge_bars],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_11 + 5 * MINUTE + 10_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]
        closed = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None))))
        assert sorted(t.reason for t in closed) == ["PARTIAL_TP1","RATCHET_TRAIL"]
        _assert_ledger_conserved(session, acct, {"BTCUSDT": {"price": "121.0", "timestamp": t_11 + 5 * MINUTE + 9_000}})


def test_p1_2_unified_event_ledger_dual_sleeve_stops_and_exact_conservation(db):
    """P1-2: Replay stops at distinct prices must NOT be overwritten by live quote; dual-sleeve same-tick stops conserve PnL."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t0 = base_day + 10 * HOUR

    # Alpha holds 2.0 BTC @ 100 (bar_stop=95), Beta holds 3.0 BTC @ 102 (bar_stop=90).
    # Net open trade: 5.0 BTC @ weighted avg entry = (2*100 + 3*102)/5 = 101.2.
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        acct = SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=t0,
            evaluated=t0,
            realized=Decimal("0"),
            status="RUNNING",
            decision=t0,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t0,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t0, "r_px": "5.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t0, "stop_px": "95.0", "bar_stop_px": "95.0", "live_stop_px": "95.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t0, "last_funding_ts": t0, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {},
                    },
                    "beta": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t0,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "3.0", "entry": "102.0", "opened": t0, "r_px": "5.0",
                                "peak_px": "102.0", "bar_peak_px": "102.0", "live_peak_px": "102.0",
                                "peak_bar": t0, "stop_px": "90.0", "bar_stop_px": "90.0", "live_stop_px": "90.0",
                                "stage": 1, "bar_stage": 1, "live_stage": 1,
                                "live_quote_time": t0, "last_funding_ts": t0, "ext_atr": 0.0, "mark_px": "102.0",
                            }
                        },
                        "cooldowns": {},
                    },
                }
            },
        )
        session.add(acct)
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA,
            symbol="BTCUSDT",
            opened=t0,
            entry=Decimal("101.2"),
            quantity=Decimal("5.0"),
            profile={"mark_price": "101.2", "mark_time": t0, "stop_price": "90.0"},
            stage=1,
        ))

    # Two missed 1m bars replay in a single tick:
    # Minute 1 (t0+1m): dips to 94 (stops Alpha at 95.0 -> exec = 95*(1-1.5bp)), Beta survives (>90).
    # Minute 2 (t0+2m): gaps open at 89.0 (stops Beta at gap open 89.0 -> exec = 89*(1-1.5bp)!).
    # Meanwhile current live quote has bounced back to 99.0!
    b1 = _make_1m_bar(t0 + MINUTE, 98.0, 99.0, 94.0, 96.0, turnover=100_000.0)
    b2 = _make_1m_bar(t0 + 2 * MINUTE, 89.0, 99.0, 88.5, 99.0, turnover=100_000.0)
    now_t = t0 + 3 * MINUTE + 5_000
    valid_q = {"BTCUSDT": {"price": "99.0", "timestamp": now_t - 1_000}}

    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": valid_q["BTCUSDT"],
                "bars": [b1, b2], "daily": [], "hourly": [], "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, now_t)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert not acct.signal_state["sleeves"]["alpha"]["positions"]
        assert not acct.signal_state["sleeves"]["beta"]["positions"]
        open_rem = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))
        assert not open_rem

        closed = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None)).order_by(SimulationTrade.id)))
        assert len(closed) == 2
        exits = sorted((t.exit, t.reason, t.quantity) for t in closed)
        expected_beta_px = dab.exec_price_with_slip(Decimal("89.0"), -1)
        expected_alpha_px = dab.exec_price_with_slip(Decimal("95.0"), -1)
        assert exits[0][0] == expected_beta_px and exits[0][1] == "RATCHET_LOCK" and exits[0][2] == Decimal("3.0")
        assert exits[1][0] == expected_alpha_px and exits[1][1] == "INITIAL_STOP" and exits[1][2] == Decimal("2.0")
        # Live quote 99.0 must NEVER overwrite replay fill prices!
        assert all(t.exit != Decimal("99.0") for t in closed)
        _assert_ledger_conserved(session, acct, valid_q)


def test_p1_3_paper_trade_follows_2pct_single_sleeve_exit_without_drifting_untouched_symbols(db):
    """P1-3: Single-sleeve 2% NAV exit MUST execute; untouched 4.5% drifted symbol & pre-activation symbol MUST NOT trade."""
    factory, scope = db
    now_dt = utc_now()
    activated_dt = now_dt - timedelta(seconds=30)
    now_ms = int(now_dt.timestamp() * 1000)
    rev1 = now_ms - 5_000  # Strictly after activated_dt and <= now_ms
    pre_act_rev = now_ms - 60_000

    with scope() as session:
        session.add(PaperTradeControl(id=1, enabled=True, updated_at=activated_dt))
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
            session.add(FuturesContract(symbol=sym, category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=now_ms - 120_000,
            evaluated=now_ms,
            realized=Decimal(0),
            status="RUNNING",
            decision=now_ms - 1_000,
            allocation={
                "revision": rev1,
                "decision": now_ms - 1_000,
                "quantities": {"BTCUSDT": "2.5", "SOLUSDT": "1.0"},
                "targets": {
                    "BTCUSDT": {"weight": "0.25", "price": "100", "stop_price": "92", "qty_revision": rev1},
                    # Pre-activation legacy holding (qty_revision < activated) must NOT be chased!
                    "SOLUSDT": {"weight": "0.10", "price": "100", "stop_price": "92", "qty_revision": pre_act_rev},
                },
            },
        ))
        session.add(CryptoStrategyPeriod(
            environment="paper",
            strategy=DUAL_ALPHA_BETA,
            actor_id=1,
            started_at=activated_dt,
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
        for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    ]

    class FakePaperClient:
        def __init__(self):
            self.held = {}
            self.orders = []
            self.algos = []
            self.by_id = {}

        async def positions(self):
            return [
                {"symbol": k, "positionAmt": str(v), "positionSide": "BOTH", "markPrice": "100",
                 "positionInitialMargin": str(abs(v) * 100)}
                for k, v in self.held.items() if v
            ]

        async def open_orders(self, algo=False):
            return list(self.algos) if algo else []

        async def quote(self, symbol):
            return {"price": "100", "time": execution.millis()}

        async def funding(self, symbol):
            return {"symbol": symbol, "markPrice": "100", "time": execution.millis()}

        async def submit(self, order):
            self.orders.append(order)
            sym = order["symbol"]
            qty = Decimal(order["quantity"])
            self.held[sym] = self.held.get(sym, Decimal(0)) + (qty if order["side"] == "BUY" else -qty)
            row = {"clientOrderId": order["newClientOrderId"], "orderId": len(self.orders), "symbol": sym,
                   "status": "FILLED", "executedQty": str(qty)}
            self.by_id[row["clientOrderId"]] = row
            with scope() as session:
                session.add(PaperExchangeRecord(kind="trade", exchange_id=str(row["orderId"]), symbol=sym,
                            timestamp=execution.millis(), payload=dict(orderId=row["orderId"], qty=str(qty),
                                                                      side=order["side"], price="100")))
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
            self.algos = [a for a in self.algos if str(a["algoId"]) != str(algo_id)]
            return {"algoId": algo_id, "algoStatus": "CANCELED"}

        async def query(self, symbol, cid, algo=False):
            if algo:
                found = next((a for a in self.algos if a["clientAlgoId"] == cid), None)
                return found or {"symbol": symbol, "clientAlgoId": cid, "algoId": 900, "algoStatus": "CANCELED"}
            return self.by_id[cid]

        async def view(self):
            return {
                "sync_started": execution.millis(),
                "configuration": {"dualSidePosition": False, "canTrade": True},
                "account": {"totalMarginBalance": "1000", "availableBalance": "1000"},
                "positions": await self.positions(),
                "open_orders": [],
                "open_algos": list(self.algos),
                "symbol_config": [{"symbol": s, "leverage": 1} for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT")],
            }

    class FakeLeader:
        async def renew(self):
            return True

    async def scenario():
        client = FakePaperClient()
        leader = FakeLeader()

        # 1) Open BTCUSDT (2.500); SOLUSDT (pre-activation qty_revision) MUST NOT open!
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert client.held.get("BTCUSDT") == Decimal("2.500")
        assert "SOLUSDT" not in client.held
        # Place + reconcile BTC protective stop
        await execution.run_cycle("paper", client, leader, await client.view(), rules)
        await execution.run_cycle("paper", client, leader, await client.view(), rules)

        # 2) Rev2: ETHUSDT opens (qty_revision=rev2), while BTCUSDT is UNTOUCHED (qty_revision=rev1)
        # EVEN THOUGH BTCUSDT weight drifted +4.5% (0.25 -> 0.295)!
        rev2 = execution.millis()
        with scope() as session:
            acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
            acct.evaluated = rev2
            acct.allocation = {
                "revision": rev2,
                "decision": rev2,
                "quantities": {"BTCUSDT": "2.5", "ETHUSDT": "2.0", "SOLUSDT": "1.0"},
                "targets": {
                    "BTCUSDT": {"weight": "0.295", "price": "100", "stop_price": "92", "qty_revision": rev1},
                    "ETHUSDT": {"weight": "0.20", "price": "100", "stop_price": "93", "qty_revision": rev2},
                    "SOLUSDT": {"weight": "0.10", "price": "100", "stop_price": "92", "qty_revision": pre_act_rev},
                },
            }
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert client.held.get("ETHUSDT") == Decimal("2.000")
        assert client.held["BTCUSDT"] == Decimal("2.500"), "Untouched BTCUSDT must NOT trade despite 4.5% drift!"
        assert "SOLUSDT" not in client.held, "Pre-activation SOLUSDT must NOT be chased when ETH opens!"
        # Place + reconcile ETH stop, verify another cycle places NO order on BTCUSDT
        await execution.run_cycle("paper", client, leader, await client.view(), rules)
        await execution.run_cycle("paper", client, leader, await client.view(), rules)
        acted_noop = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted_noop is False
        assert len(client.orders) == 2

        # 3) Rev3: Single-sleeve exit reduces BTCUSDT by ONLY 2.0% NAV (0.25 -> 0.23, qty_revision=rev3)!
        # MUST execute immediately (never masked by any deadband!), while ETHUSDT stays untouched!
        rev3 = max(execution.millis(), rev2 + 1)
        with scope() as session:
            acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
            acct.evaluated = min(rev3, execution.millis())
            acct.allocation = {
                "revision": rev3,
                "decision": rev3,
                "quantities": {"BTCUSDT": "2.3", "ETHUSDT": "2.0"},
                "targets": {
                    "BTCUSDT": {"weight": "0.23", "price": "100", "stop_price": "92", "qty_revision": rev3},
                    "ETHUSDT": {"weight": "0.24", "price": "100", "stop_price": "93", "qty_revision": rev2},
                },
            }
        acted = await execution.run_cycle("paper", client, leader, await client.view(), rules)
        assert acted is True
        assert client.held["BTCUSDT"] == Decimal("2.300"), "2% NAV single-sleeve reduction MUST be followed!"
        assert client.held["ETHUSDT"] == Decimal("2.000"), "Untouched ETHUSDT must NOT churn despite 4% drift!"
        assert client.orders[-1]["symbol"] == "BTCUSDT"
        assert client.orders[-1]["side"] == "SELL"
        assert client.orders[-1]["reduceOnly"] == "true"

    asyncio.run(scenario())


def test_p1_5_research_fees_slippage_idempotent_funding_and_beta_dd_sizing(db):
    """P1-5: 4bp / NVDA 2.5bp fee + 1.5bp slip, timestamp-idempotent funding with mark_price, and Beta 5% DD throttling."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    t_16 = base_day + 16 * HOUR

    assert dab.fee_rate_for("BTCUSDT") == Decimal("0.0004")
    assert dab.fee_rate_for("NVDAUSDT") == Decimal("0.00025")
    assert dab.exec_price_with_slip(Decimal("100"), 1) == Decimal("100.015")
    assert dab.exec_price_with_slip(Decimal("100"), -1) == Decimal("99.985")

    rows = _make_hourly_series(t_08, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px0 = rows[-1]["close"]
    b_open = _make_1m_bar(t_08, px0, px0 * 1.001, px0 * 0.999, px0, turnover=500_000.0)

    with factory.begin() as session:
        session.add(FuturesContract(symbol="QQQUSDT", category="STOCK"))
    with factory.begin() as session:
        snaps = {
            "QQQUSDT": {
                "symbol": "QQQUSDT",
                "quote": {"price": str(px0), "timestamp": t_08 + MINUTE + 4_000},
                "bars": [b_open],
                "daily": [],
                "hourly": rows,
                "hourly_synced_at": t_08,
                "funding_history": _make_funding_series(t_08 - 8 * HOUR, rate=0.0001, mark_price=px0),
                "funding_rate": 0.0001,
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_08 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        pos = acct.signal_state["sleeves"]["alpha"]["positions"]["QQQUSDT"]
        qty = Decimal(pos["qty"])
        expected_entry = dab.exec_price_with_slip(Decimal(str(px0)), 1)
        expected_fee = abs(qty) * expected_entry * Decimal("0.0004")
        assert Decimal(pos["entry"]) == expected_entry
        assert abs(acct.realized - (-expected_fee)) < Decimal("1e-9")
        _assert_ledger_conserved(session, acct, {"QQQUSDT": snaps["QQQUSDT"]["quote"]})

    # Settle funding at t_16 with explicit mark_price=200.0, then replay another tick (restart) -> MUST settle ONCE!
    fund_event = {"timestamp": t_16, "rate": 0.001, "mark_price": 200.0}
    bar_16 = _make_1m_bar(t_16, px0, px0 * 1.001, px0 * 0.999, px0, turnover=500_000.0)
    with factory.begin() as session:
        snaps_f1 = {
            "QQQUSDT": {
                "symbol": "QQQUSDT",
                "quote": {"price": str(px0), "timestamp": t_16 + 10_000},
                "bars": [bar_16],
                "daily": [],
                "hourly": rows,
                "hourly_synced_at": t_16 - HOUR,  # Below t_16 so only funding runs
                "funding_history": [fund_event],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_f1, t_16 + 12_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        expected_fpnl = -qty * Decimal("200.0") * Decimal("0.001")
        realized_after_1 = acct.realized
        assert abs(realized_after_1 - (-expected_fee + expected_fpnl)) < Decimal("1e-9")
        _assert_ledger_conserved(session, acct, {"QQQUSDT": snaps_f1["QQQUSDT"]["quote"]})

    # Second tick with identical funding_history (simulating restart/replay) MUST NOT double-settle!
    with factory.begin() as session:
        snaps_f2 = {
            "QQQUSDT": {
                **snaps_f1["QQQUSDT"],
                "quote": {"price": str(px0), "timestamp": t_16 + 20_000},
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_f2, t_16 + 22_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.realized == realized_after_1, "Funding must be strictly timestamp-idempotent!"
        _assert_ledger_conserved(session, acct, {"QQQUSDT": snaps_f2["QQQUSDT"]["quote"]})

    # Verify Beta 5% DD throttling reduces target weight cleanly relative to 0% DD (below 0.52 slot cap)
    f = dab.compute_asset_snapshot("BTCUSDT", rows, [], t_08)
    assert f is not None
    f_high_vol = {**f, "r_yz": 0.08}
    w_no_dd, _ = dab.select_sleeve_targets({"BTCUSDT": f_high_vol}, dab.BETA_SPEC, {}, blocked_new=set(), drawdown=0.0)
    w_mid_dd, _ = dab.select_sleeve_targets({"BTCUSDT": f_high_vol}, dab.BETA_SPEC, {}, blocked_new=set(), drawdown=0.15)
    assert abs(w_mid_dd["BTCUSDT"]) < abs(w_no_dd["BTCUSDT"]) < dab.BETA_SPEC.max_slot_lev


def test_p1_6_traded_minute_proof_zero_volume_blocks_open_close_and_live_stop(db):
    """P1-6: Fresh live quote is NOT proof of trading; zero-volume/closed-market blocks open, close, and 5s stop."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    rows = _make_hourly_series(t_08, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px0 = rows[-1]["close"]

    with factory.begin() as session:
        session.add(FuturesContract(symbol="QQQUSDT", category="STOCK"))
    with factory.begin() as session:
        # Boundary bar has turnover == 0 (closed weekend market) even though live quote is 1s fresh!
        zero_bar = _make_1m_bar(t_08, px0, px0, px0, px0, turnover=0.0, closed=True)
        snaps_closed = {
            "QQQUSDT": {
                "symbol": "QQQUSDT",
                "quote": {"price": str(px0), "timestamp": t_08 + MINUTE + 4_000},
                "bars": [zero_bar],
                "daily": [],
                "hourly": rows,
                "hourly_synced_at": t_08,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_closed, t_08 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "QQQUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"], "Must NOT open on zero-volume minute!"

    # Also verify live 5s stop AND boundary exit are BLOCKED when market has zero turnover (closed/halted)
    with factory.begin() as session:
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        st = copy.deepcopy(acct.signal_state)
        st["sleeves"]["alpha"]["positions"]["QQQUSDT"] = {
            "qty": "2.0", "entry": "100.0", "opened": t_08, "r_px": "5.0",
            "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
            "peak_bar": t_08, "stop_px": "90.0", "bar_stop_px": "90.0", "live_stop_px": "90.0",
            "stage": 0, "bar_stage": 0, "live_stage": 0,
            "live_quote_time": t_08 + MINUTE, "last_funding_ts": t_08, "ext_atr": 0.0, "mark_px": "100.0",
        }
        acct.signal_state = st
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="QQQUSDT", opened=t_08, entry=Decimal("100.0"),
            quantity=Decimal("2.0"), profile={"mark_price": "100.0", "mark_time": t_08, "stop_price": "90.0"}, stage=0,
        ))

    with factory.begin() as session:
        zero_bar_2 = _make_1m_bar(t_08 + 2 * MINUTE, 100.0, 100.0, 100.0, 100.0, turnover=0.0, closed=True)
        snaps_halted = {
            "QQQUSDT": {
                "symbol": "QQQUSDT",
                "quote": {"price": "50.0", "timestamp": t_08 + 3 * MINUTE + 4_000},  # Pierces stop 90, but market closed!
                "bars": [zero_bar_2],
                "daily": [],
                "hourly": rows,
                "hourly_synced_at": t_08,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_halted, t_08 + 3 * MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "QQQUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"], "Closed-market quote must NOT trigger stop!"

    # At next 8h boundary (16:00) with bearish hourly signal but zero-volume boundary bar, incumbent stays FROZEN (no close!)
    t_16 = base_day + 16 * HOUR
    rows_bear = _make_hourly_series(t_16, n_bars=800, drift=-0.0015, vol=0.003, buy_ratio=0.35, start_px=150.0)
    px_bear = rows_bear[-1]["close"]
    with factory.begin() as session:
        zero_bar_16 = _make_1m_bar(t_16, px_bear, px_bear, px_bear, px_bear, turnover=0.0, closed=True)
        snaps_bear_closed = {
            "QQQUSDT": {
                "symbol": "QQQUSDT",
                "quote": {"price": str(px_bear), "timestamp": t_16 + MINUTE + 4_000},
                "bars": [zero_bar_16],
                "daily": [],
                "hourly": rows_bear,
                "hourly_synced_at": t_16,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_bear_closed, t_16 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "QQQUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"], "Zero-volume boundary must NOT close frozen incumbent!"


def test_p1_7_nonblocking_background_hourly_cache_freshness_barrier_and_recovery(db):
    """P1-7: Background HourlyFundingCache refreshes off 5s loop, prunes symbols, backs off errors, enforces strict barrier."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    rows = _make_hourly_series(t_08, n_bars=800, drift=0.0011, vol=0.003, buy_ratio=0.66)
    px0 = rows[-1]["close"]

    # 1) Test HourlyFundingCache bounded refresh, failure backoff, symbol pruning, and mark_price passthrough
    class FakeBinance:
        def __init__(self):
            self.fail_eth = True
            self.calls = []

        async def hourly_klines(self, sym, start, limit=1000, end=None):
            self.calls.append(("hourly", sym))
            if sym == "ETHUSDT" and self.fail_eth:
                raise RuntimeError("transient 503")
            return rows

        async def funding_history(self, sym, start=None, limit=120, end=None):
            self.calls.append(("funding", sym))
            return [{"timestamp": t_08 - 8 * HOUR, "rate": 0.0001, "mark_price": 100.5}]

        async def close(self):
            pass

    async def check_cache():
        fake = FakeBinance()
        cache = dab.HourlyFundingCache(client_factory=lambda: fake)
        cache.set_symbols(["BTCUSDT", "ETHUSDT", "SOXLUSDT", "DOGEUSDT"])
        assert cache._symbols == {"BTCUSDT", "ETHUSDT"}

        # First refresh: BTC succeeds, ETH fails & backs off (synced_at stays 0!)
        n = await cache.refresh_due_once(t_08 + 5_000, client=fake)
        assert n == 1
        btc_sync, btc_h, btc_f = cache.get("BTCUSDT")
        eth_sync, eth_h, _ = cache.get("ETHUSDT")
        assert btc_sync == t_08 and len(btc_h) == 800 and btc_f[0]["mark_price"] == 100.5
        assert eth_sync == 0 and eth_h == []
        assert "ETHUSDT" in cache._failures

        # Immediate second call respects backoff (does NOT hammer ETHUSDT!)
        calls_before = len(fake.calls)
        n2 = await cache.refresh_due_once(t_08 + 6_000, client=fake)
        assert n2 == 0 and len(fake.calls) == calls_before

        # Removing ETHUSDT immediately prunes its cache & failure entry
        cache.set_symbols(["BTCUSDT"])
        assert "ETHUSDT" not in cache._failures and cache.get("ETHUSDT") == (0, [], [])

    asyncio.run(check_cache())

    # 2) Strict freshness barrier: NEVER trade on stale hourly data even past 150s into the window!
    b_open = _make_1m_bar(t_08, px0, px0 * 1.001, px0 * 0.999, px0, turnover=500_000.0)
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="ETHUSDT", category="COIN"))
        snaps_stale = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": str(px0), "timestamp": t_08 + 150_000},
                "bars": [b_open], "daily": [], "hourly": rows, "hourly_synced_at": t_08,
                "funding_history": [],
            },
            "ETHUSDT": {
                "symbol": "ETHUSDT", "quote": {"price": str(px0), "timestamp": t_08 + 150_000},
                "bars": [b_open], "daily": [], "hourly": rows, "hourly_synced_at": t_08 - HOUR,  # STALE!
                "funding_history": [],
            },
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_stale, t_08 + 155_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == 0, "Must NEVER trade on stale hourly signals!"

        # Once ETH catches up within the window, evaluation proceeds cleanly
        snaps_fresh = {
            "BTCUSDT": {**snaps_stale["BTCUSDT"], "quote": {"price": str(px0), "timestamp": t_08 + 165_000}},
            "ETHUSDT": {**snaps_stale["ETHUSDT"], "hourly_synced_at": t_08, "quote": {"price": str(px0), "timestamp": t_08 + 165_000}},
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_fresh, t_08 + 170_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == t_08
        assert len(acct.signal_state["sleeves"]["alpha"]["positions"]) >= 1


def test_legacy_pr586_state_migration_and_max_loss_cleanup(db):
    """Upgrade from legacy PR #586 state: no crash, no retroactive funding shock, deadband stripped, MAX_LOSS clears sleeves."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_opened = base_day - 2 * DAY
    t_now = base_day + 2 * HOUR + 5_000
    t_prev_min = (t_now // MINUTE - 1) * MINUTE

    # Seed legacy PR #586 state (NO bar_stop_px/live_stop_px/last_funding_ts; legacy deadband in allocation)
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=t_opened,
            evaluated=t_now - 10_000,
            realized=Decimal("10.0"),
            status="RUNNING",
            decision=t_opened,
            allocation={
                "revision": t_opened,
                "decision": t_opened,
                "quantities": {"BTCUSDT": "2.0"},
                "targets": {"BTCUSDT": {"weight": "0.20", "price": "100", "stop_price": "90", "deadband": "0.03"}},
            },
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "10.0", "peak_equity": "510", "decision": t_opened,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t_opened, "r_px": "5.0",
                                "peak_px": "105.0", "peak_bar": t_prev_min, "stop_px": "90.0",
                                "stage": 0, "ext_atr": 0.2, "mark_px": "102.0",
                            }
                        },
                        "cooldowns": {},
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="BTCUSDT", opened=t_opened, entry=Decimal("100.0"),
            quantity=Decimal("2.0"),
            profile={"mark_price": "102.0", "mark_time": t_now - 10_000, "stop_price": "90.0", "deadband": "0.03"},
            stage=0,
        ))

    # Historical funding from 1 day BEFORE upgrade must NOT retroactively charge the legacy account!
    old_funding = [{"timestamp": base_day - DAY, "rate": 0.05, "mark_price": 100.0}]
    bar_ok = _make_1m_bar(t_prev_min, 102.0, 103.0, 101.0, 102.5, turnover=100_000.0)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "102.5", "timestamp": t_now - 1_000},
                "bars": [bar_ok],
                "daily": [],
                "hourly": [],
                "funding_history": old_funding,
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_now)
        publish_allocation(session, DUAL_ALPHA_BETA, t_now)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.realized == Decimal("10.0"), "Legacy upgrade must NOT retroactively settle historical funding!"
        pos = acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]
        assert pos["bar_stop_px"] == "90.0" and pos["live_stop_px"] == "90.0"
        assert pos["last_funding_min"] == (t_now // MINUTE) * MINUTE
        trade = session.scalar(select(SimulationTrade).where(SimulationTrade.closed.is_(None)))
        assert "deadband" not in (trade.profile or {})

    # Verify catalog no longer advertises rebalance_deadband
    assert "rebalance_deadband" not in config(DUAL_ALPHA_BETA)

    # Verify MAX_LOSS clears sleeve positions cleanly
    with factory.begin() as session:
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        acct.realized = Decimal("-1001")
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": "102.5", "timestamp": t_now + 4_000},
                "bars": [bar_ok],
                "daily": [],
                "hourly": [],
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_now + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.status == "MAX_LOSS"
        assert acct.signal_state["sleeves"]["alpha"]["positions"] == {}
        assert acct.signal_state["sleeves"]["beta"]["positions"] == {}


def test_binance_client_hourly_klines_and_funding_history_with_mark_price():
    client = BinanceClient()
    start = 1_796_000_000_000 // HOUR * HOUR
    sample_kline = [
        start, "100.0", "105.0", "99.0", "104.0", "500.0", start + HOUR - 1,
        "51000.0", 120, "300.0", "31000.0", "0",
    ]
    sample_fund = [
        {"symbol": "BTCUSDT", "fundingTime": start + HOUR, "fundingRate": "0.00010000", "markPrice": "104.25"},
        {"symbol": "BTCUSDT", "fundingTime": start - 7 * HOUR, "fundingRate": "-0.00005000", "markPrice": ""},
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
        assert len(bars) == 1 and bars[0]["taker_buy_turnover"] == 31000.0
        fund = await client.funding_history("BTCUSDT")
        assert len(fund) == 2
        assert fund[0]["mark_price"] is None
        assert fund[1]["mark_price"] == pytest.approx(104.25)
        await client.close()

    asyncio.run(run_check())


def test_p1_2_same_tick_alpha_stop_and_beta_reversal_conservation(db):
    """P1-2: Alpha 1m stop + Beta boundary reversal on the same symbol in one tick preserves exact fills & conservation."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_00 = base_day
    t_12 = base_day + 12 * HOUR

    # Alpha long 2.0 @ 100 (stop=95), Beta long 2.0 @ 100 (stop=80). Net = +4.0 @ 100.
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA,
            started=t_00,
            evaluated=t_12 - 2 * MINUTE,
            realized=Decimal("0"),
            status="RUNNING",
            decision=t_00,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t_12 - 4 * HOUR,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t_00, "r_px": "5.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t_12 - 2 * MINUTE, "stop_px": "95.0", "bar_stop_px": "95.0", "live_stop_px": "95.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t_12 - 2 * MINUTE, "last_funding_ts": t_12 - 2 * MINUTE, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {},
                    },
                    "beta": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t_00,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t_00, "r_px": "5.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t_12 - 2 * MINUTE, "stop_px": "80.0", "bar_stop_px": "80.0", "live_stop_px": "80.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t_12 - 2 * MINUTE, "last_funding_ts": t_12 - 2 * MINUTE, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {},
                    },
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="BTCUSDT", opened=t_00, entry=Decimal("100.0"),
            quantity=Decimal("4.0"), profile={"mark_price": "100.0", "mark_time": t_12 - 2 * MINUTE, "stop_price": "80.0"}, stage=0,
        ))

    # Bearish 1h series ending at t_12 -> Beta (12h boundary) flips LONG -> SHORT at O[t_12]=96.0!
    # Meanwhile minute t_12 - 1m dips to 94.0 -> stops Alpha at 95.0 BEFORE Beta's boundary reversal!
    rows_bear = _make_hourly_series(t_12, n_bars=800, drift=-0.0014, vol=0.003, buy_ratio=0.32, start_px=250.0)
    bar_stop = _make_1m_bar(t_12 - MINUTE, 97.0, 97.5, 94.0, 96.0, turnover=200_000.0)
    bar_bound = _make_1m_bar(t_12, 96.0, 96.5, 95.5, 96.2, turnover=200_000.0)
    now_t = t_12 + MINUTE + 5_000
    valid_q = {"BTCUSDT": {"price": "96.2", "timestamp": now_t - 1_000}}

    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": valid_q["BTCUSDT"],
                "bars": [bar_stop, bar_bound], "daily": [], "hourly": rows_bear, "hourly_synced_at": t_12,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, now_t)
        publish_allocation(session, DUAL_ALPHA_BETA, now_t)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]
        assert "BTCUSDT" in acct.signal_state["sleeves"]["beta"]["positions"]
        beta_q = Decimal(acct.signal_state["sleeves"]["beta"]["positions"]["BTCUSDT"]["qty"])
        assert beta_q < 0, "Beta must reverse to SHORT on bearish 12h boundary"

        open_trades = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))
        assert len(open_trades) == 1 and abs(open_trades[0].quantity - beta_q) < Decimal("1e-9")
        closed_trades = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None))))
        assert len(closed_trades) == 2  # Alpha stop (2.0 @ 95-slip) + Beta close (2.0 @ 96-slip)
        reasons = {t.reason for t in closed_trades}
        assert "INITIAL_STOP" in reasons and "OPPOSITE_SIGNAL" in reasons
        _assert_ledger_conserved(session, acct, valid_q)


def test_p1_7_load_market_snapshots_nonblocking(monkeypatch):
    """P1-7: load_market_snapshots(..., include_hourly=True) reads HourlyFundingCache O(1) without blocking on REST."""
    import json

    class FakePipe:
        def get(self, k):
            return self

        async def execute(self):
            return [json.dumps({"price": "100", "timestamp": 1_796_000_000_000}), None, None]

    class FakeRedis:
        def pipeline(self, transaction=False):
            return FakePipe()

    async def fake_read_minutes(redis, sym, now):
        return []

    cache = dab.HourlyFundingCache(client_factory=lambda: (_ for _ in ()).throw(AssertionError("Must NOT call REST!")))
    cache.set_symbols(["BTCUSDT"])
    t_h = 1_796_000_000_000 // HOUR * HOUR
    cache._data["BTCUSDT"] = (t_h, [{"timestamp": t_h - HOUR, "close": 100.0}], [{"timestamp": t_h - HOUR, "rate": 0.0001}])
    monkeypatch.setattr(simulation, "_HOURLY_CACHE", cache)
    monkeypatch.setattr(simulation, "read_strategy_minutes", fake_read_minutes)

    snaps = asyncio.run(
        simulation.load_market_snapshots(FakeRedis(), ["BTCUSDT"], t_h + 10_000, include_daily=False, include_hourly=True)
    )
    assert snaps["BTCUSDT"]["hourly_synced_at"] == t_h
    assert len(snaps["BTCUSDT"]["hourly"]) == 1
    assert len(snaps["BTCUSDT"]["funding_history"]) == 1


def test_chronology_opening_minute_stop_boundary_exit_and_forming_open(db):
    """Verify strict causality: opening-minute stop catches flash crash; boundary exit precedes minute-end dip; forming open works."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    t_16 = base_day + 16 * HOUR
    rows_bull = _make_hourly_series(t_08, n_bars=800, drift=0.0012, vol=0.003, buy_ratio=0.66)
    px0 = rows_bull[-1]["close"]

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))

    # 1) Delayed boundary open at 100 with opening-minute dip to low=50 and recovery to close=100 -> MUST hit INITIAL_STOP!
    crash_bar = _make_1m_bar(t_08, px0, px0 * 1.01, px0 * 0.50, px0, turnover=500_000.0, closed=True)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px0), "timestamp": t_08 + MINUTE + 4_000},
                "bars": [crash_bar],
                "daily": [],
                "hourly": rows_bull,
                "hourly_synced_at": t_08,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_08 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"], "Opening-minute stop was missed!"
        closed = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None))))
        assert len(closed) == 1 and closed[0].reason == "INITIAL_STOP"
        _assert_ledger_conserved(session, acct, {"BTCUSDT": snaps["BTCUSDT"]["quote"]})

    # 2) Immediate forming-bar boundary open inside `end_s` minute (`now = t_16 + 5s`), then old incumbent exit beats minute-end dip!
    rows_bull_16 = _make_hourly_series(t_16, n_bars=800, drift=0.0012, vol=0.003, buy_ratio=0.66)
    px16 = rows_bull_16[-1]["close"]
    forming_16 = _make_1m_bar(t_16, px16, px16 * 1.002, px16 * 0.999, px16, turnover=200_000.0, closed=False)
    with factory.begin() as session:
        snaps_form = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px16), "timestamp": t_16 + 4_000},
                "bars": [],
                "current_bar": forming_16,
                "daily": [],
                "hourly": rows_bull_16,
                "hourly_synced_at": t_16,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_form, t_16 + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"], "Forming bar with turnover>0 should open immediately"

    # 3) At next 8h boundary (t_24), hourly signal flips bearish -> old incumbent MUST exit at O[t_24] (NOT get stopped by dip later in minute t_24!)
    t_24 = base_day + 24 * HOUR
    rows_bear_24 = _make_hourly_series(t_24, n_bars=800, drift=-0.0015, vol=0.003, buy_ratio=0.32, start_px=200.0)
    px24 = rows_bear_24[-1]["close"]
    bar_24_dip = _make_1m_bar(t_24, px24, px24, px24 * 0.50, px24 * 0.99, turnover=200_000.0, closed=True)
    with factory.begin() as session:
        snaps_go = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px24 * 0.99), "timestamp": t_24 + MINUTE + 4_000},
                "bars": [bar_24_dip],
                "daily": [],
                "hourly": rows_bear_24,
                "hourly_synced_at": t_24,
                "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_go, t_24 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        closed = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None)).order_by(SimulationTrade.id)))
        assert any(t.reason == "PARTIAL_TP1" for t in closed)
        closed = [t for t in closed if t.reason != "PARTIAL_TP1"]
        assert closed[-1].reason in ("OPPOSITE_SIGNAL", "TREND_EXIT")
        assert abs(closed[-1].exit - dab.exec_price_with_slip(Decimal(str(px24)), -1)) < Decimal("1e-9")
        _assert_ledger_conserved(session, acct, {"BTCUSDT": snaps_go["BTCUSDT"]["quote"]})


def test_active_trading_requires_current_minute_not_previous_bars(db):
    """Previous two minutes having volume must NOT allow 5s live stop when current minute has zero turnover."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t0 = base_day + 10 * HOUR
    m5 = t0 + 5 * MINUTE

    with factory.begin() as session:
        session.add(FuturesContract(symbol="NVDAUSDT", category="STOCK"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA, started=t0, evaluated=m5 - 1_000, realized=Decimal(0),
            status="RUNNING", decision=t0,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t0,
                        "positions": {
                            "NVDAUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t0, "r_px": "5.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": m5 - MINUTE, "stop_px": "90.0", "bar_stop_px": "90.0", "live_stop_px": "90.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": m5 - 1, "last_funding_min": t0, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {}, "pending_funding": [],
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="NVDAUSDT", opened=t0, entry=Decimal("100.0"),
            quantity=Decimal("2.0"), profile={"mark_price": "100.0", "mark_time": m5 - 1_000, "stop_price": "90.0"}, stage=0,
        ))

    prev_bars = [
        _make_1m_bar(m5 - 2 * MINUTE, 100.0, 101.0, 99.0, 100.0, turnover=1_000_000.0, closed=True),
        _make_1m_bar(m5 - MINUTE, 100.0, 101.0, 99.0, 100.0, turnover=1_000_000.0, closed=True),
    ]
    # Current minute m5 has zero turnover (market just closed/halted!) -> quote piercing 90 MUST NOT trigger stop!
    with factory.begin() as session:
        snaps_halted = {
            "NVDAUSDT": {
                "symbol": "NVDAUSDT",
                "quote": {"price": "80.0", "timestamp": m5 + 10_000},
                "bars": prev_bars,
                "current_bar": _make_1m_bar(m5, 100.0, 100.0, 100.0, 100.0, turnover=0.0, closed=False),
                "daily": [], "hourly": [], "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_halted, m5 + 12_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "NVDAUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"]

    # Once current minute m5 prints real turnover > 0, live 5s stop DOES trigger!
    with factory.begin() as session:
        snaps_active = {
            "NVDAUSDT": {
                "symbol": "NVDAUSDT",
                "quote": {"price": "80.0", "timestamp": m5 + 20_000},
                "bars": prev_bars,
                "current_bar": _make_1m_bar(m5, 100.0, 100.0, 80.0, 80.0, turnover=50_000.0, closed=False),
                "daily": [], "hourly": [], "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_active, m5 + 22_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "NVDAUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]


def test_funding_floored_minute_pre_open_delayed_post_close_claim_and_pagination(db):
    """Delayed HH:00:00.005 funding settles for old closed position via pending claim, never charges new same-minute open, and paginates."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_00 = base_day
    t_08 = base_day + 8 * HOUR

    # 1) Pagination test on BinanceClient.funding_history
    client = BinanceClient()
    pages_seen = []
    all_rows = [
        {"symbol": "BTCUSDT", "fundingTime": t_00 + i * HOUR, "fundingRate": "0.0001", "markPrice": str(100 + i)}
        for i in range(5)
    ]

    async def fake_get(path, params=None):
        assert path == "/fapi/v1/fundingRate"
        pages_seen.append(dict(params))
        st = params.get("startTime", 0)
        en = params.get("endTime", 10**18)
        lim = params["limit"]
        return [r for r in all_rows if st <= r["fundingTime"] <= en][:lim]

    client._get = fake_get
    paginated = asyncio.run(client.funding_history("BTCUSDT", start=t_00, limit=2, end=t_00 + 4 * HOUR))
    asyncio.run(client.close())
    assert len(paginated) == 5 and len(pages_seen) == 3

    # 2) Old Alpha long BTCUSDT closes at t_08 (OPPOSITE_SIGNAL) & new Alpha short BTCUSDT opens at t_08 BEFORE 08:00:00.005 funding arrives!
    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA, started=t_00, evaluated=t_08 - MINUTE, realized=Decimal(0),
            status="RUNNING", decision=t_00,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t_00,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t_00, "r_px": "5.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t_08 - MINUTE, "stop_px": "85.0", "bar_stop_px": "85.0", "live_stop_px": "85.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t_08 - 1, "last_funding_min": t_00, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {}, "pending_funding": [],
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="BTCUSDT", opened=t_00, entry=Decimal("100.0"),
            quantity=Decimal("2.0"), profile={"mark_price": "100.0", "mark_time": t_08 - MINUTE, "stop_price": "85.0"}, stage=0,
        ))

    rows_bear = _make_hourly_series(t_08, n_bars=800, drift=-0.0015, vol=0.003, buy_ratio=0.32, start_px=250.0)
    px8 = rows_bear[-1]["close"]
    forming_8 = _make_1m_bar(t_08, px8, px8 * 1.001, px8 * 0.999, px8, turnover=200_000.0, closed=False)
    with factory.begin() as session:
        snaps_pre = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px8), "timestamp": t_08 + 4_000},
                "bars": [], "current_bar": forming_8, "daily": [],
                "hourly": rows_bear, "hourly_synced_at": t_08, "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_pre, t_08 + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert Decimal(acct.signal_state["sleeves"]["alpha"]["positions"]["BTCUSDT"]["qty"]) < 0
        assert len(acct.signal_state["sleeves"]["alpha"]["pending_funding"]) == 1
        realized_before_late_fund = acct.realized

    # Late funding stamped `t_08 + 5` (08:00:00.005, floored to `t_08`) arrives at t_08 + 35s:
    # MUST settle ONLY for old closed +2.0 long (`-2.0 * 105.0 * 0.001 = -0.21`), NOT for new short opened at t_08!
    late_fund = [{"timestamp": t_08 + 5, "rate": 0.001, "mark_price": 105.0}]
    with factory.begin() as session:
        snaps_late = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px8), "timestamp": t_08 + 34_000},
                "bars": [], "current_bar": forming_8, "daily": [],
                "hourly": rows_bear, "hourly_synced_at": t_08, "funding_history": late_fund,
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_late, t_08 + 35_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        expected_old_fpnl = -Decimal("2.0") * Decimal("105.0") * Decimal("0.001")
        assert abs((acct.realized - realized_before_late_fund) - expected_old_fpnl) < Decimal("1e-9")
        assert acct.signal_state["sleeves"]["alpha"]["pending_funding"] == []
        _assert_ledger_conserved(session, acct, {"BTCUSDT": snaps_late["BTCUSDT"]["quote"]})

    # Replaying another tick (restart) settles ZERO additional funding!
    with factory.begin() as session:
        snaps_replay = {
            "BTCUSDT": {
                "symbol": "BTCUSDT",
                "quote": {"price": str(px8), "timestamp": t_08 + 44_000},
                "bars": [], "current_bar": forming_8, "daily": [],
                "hourly": rows_bear, "hourly_synced_at": t_08, "funding_history": late_fund,
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_replay, t_08 + 45_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert abs((acct.realized - realized_before_late_fund) - expected_old_fpnl) < Decimal("1e-9")


def test_cache_rejects_empty_or_stale_http200_and_caches_ext_atr_per_hour(monkeypatch):
    """Empty/stale HTTP 200 must NOT advance synced_hour; ext_atr computes once per (symbol, hour)."""
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    rows_full = _make_hourly_series(t_08, n_bars=200, drift=0.001, vol=0.003)
    rows_stale = rows_full[:-1]  # Missing `t_08 - HOUR` bar!

    class StaleThenFreshClient:
        def __init__(self):
            self.mode = "empty"
            self.fund_calls = 0

        async def hourly_klines(self, sym, start, limit=1000, end=None):
            if self.mode == "empty":
                return []
            if self.mode == "stale":
                return rows_stale
            return rows_full

        async def funding_history(self, sym, start=None, limit=1000, end=None):
            self.fund_calls += 1
            if self.fund_calls < 4:
                return [{"timestamp": t_08 - 8 * HOUR, "rate": 0.0001, "mark_price": 100.0}]
            return [
                {"timestamp": t_08 - 8 * HOUR, "rate": 0.0001, "mark_price": 100.0},
                {"timestamp": t_08 + 4, "rate": 0.0002, "mark_price": 101.0},
            ]

        async def close(self):
            pass

    async def check():
        cli = StaleThenFreshClient()
        cache = dab.HourlyFundingCache(client_factory=lambda: cli)
        cache.set_symbols(["BTCUSDT"])

        # Empty HTTP 200 -> synced_hour stays 0!
        n0 = await cache.refresh_due_once(t_08 + 5_000, client=cli)
        assert n0 == 0 and cache.get("BTCUSDT")[0] == 0

        # Stale HTTP 200 missing `t_08 - HOUR` -> synced_hour still < t_08!
        cache._failures.clear()
        cli.mode = "stale"
        n1 = await cache.refresh_due_once(t_08 + 6_000, client=cli)
        assert n1 == 0 and cache.get("BTCUSDT")[0] < t_08

        # Fresh bar arrives -> synced_hour == t_08, and funding follow-up scheduled because t_08 funding not published yet!
        cache._failures.clear()
        cli.mode = "fresh"
        n2 = await cache.refresh_due_once(t_08 + 7_000, client=cli)
        assert n2 == 1 and cache.get("BTCUSDT")[0] == t_08
        assert "BTCUSDT" in cache._funding_followups

        # Trigger follow-up -> late `t_08 + 4` funding merged and follow-up cleared!
        cache._funding_followups["BTCUSDT"] = (t_08, 1, 0.0)
        n3 = await cache.refresh_due_once(t_08 + 38_000, client=cli)
        assert n3 == 1 and "BTCUSDT" not in cache._funding_followups
        assert any(r["timestamp"] == t_08 + 4 for r in cache.get("BTCUSDT")[2])

    asyncio.run(check())

    # Verify `_cached_ext_atr_map` computes ONCE per `(symbol, hour_now)` across repeated 5s ticks
    dab._EXT_ATR_CACHE.clear()
    calls = 0
    orig = dab.latest_closed_ext_atr_map

    def counted(hourly_rows, end):
        nonlocal calls
        calls += 1
        return orig(hourly_rows, end)

    monkeypatch.setattr(dab, "latest_closed_ext_atr_map", counted)
    for _ in range(5):
        m1 = dab._cached_ext_atr_map("BTCUSDT", rows_full, t_08)
        assert t_08 in m1
    assert calls == 1
    # Advancing to next hour triggers exactly one recomputation
    dab._cached_ext_atr_map("BTCUSDT", rows_full, t_08 + HOUR)
    assert calls == 2


def test_unfilled_qty_revision_retains_retry_within_window(db):
    """If a previous revision failed or partially filled (not FILLED), untouched symbol retains retry capability within 180s."""
    from finance_analysis.crypto_strategy import commands

    _, scope = db
    now_dt = utc_now()
    now_ms = int(now_dt.timestamp() * 1000)
    rev1 = now_ms - 20_000
    rev2 = now_ms - 5_000

    with scope() as session:
        session.add(PaperTradeControl(id=1, enabled=True, updated_at=now_dt - timedelta(seconds=60)))
        period = CryptoStrategyPeriod(
            environment="paper", strategy=DUAL_ALPHA_BETA, actor_id=1,
            started_at=now_dt - timedelta(seconds=60), start_equity=Decimal("1000"),
        )
        session.add(period)
        session.flush()
        pid = period.id
        # Rev1 fully filled BTCUSDT -> counts in filled_revisions
        session.add(ContractExecution(
            id="cmd-btc-r1", environment="paper", period_id=pid, revision=rev1,
            symbol="BTCUSDT", action="MARKET", status="FILLED",
            payload={"filled": "2.0", "order": {"side": "BUY"}, "strategy": DUAL_ALPHA_BETA},
            created_at=now_dt, updated_at=now_dt,
        ))
        # Rev2 FAILED / partial EXPIRED on BTCUSDT -> MUST NOT advance filled_revisions!
        session.add(ContractExecution(
            id="cmd-btc-r2", environment="paper", period_id=pid, revision=rev2,
            symbol="BTCUSDT", action="MARKET", status="EXPIRED",
            payload={"filled": "0.1", "order": {"side": "BUY"}, "strategy": DUAL_ALPHA_BETA},
            created_at=now_dt, updated_at=now_dt,
        ))

    filled_rev = commands.filled_revisions("paper", pid)
    assert filled_rev.get("BTCUSDT") == rev1
    assert filled_rev.get("BTCUSDT", 0) < rev2


def test_wait_for_signal_never_delays_protection_and_blocks_rewind(db):
    """Stale hourly on another symbol must NEVER delay 5s stop protection; post-boundary stop blocks rewind/double-exit."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    rows_bull = _make_hourly_series(t_08, n_bars=800, drift=0.0012, vol=0.003, buy_ratio=0.66)

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="ETHUSDT", category="COIN"))
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA, started=t_08 - HOUR, evaluated=t_08 - 1_000, realized=Decimal(0),
            status="RUNNING", decision=t_08 - 8 * HOUR,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t_08 - 8 * HOUR,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "2.0", "entry": "100.0", "opened": t_08 - HOUR, "r_px": "2.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t_08 - MINUTE, "stop_px": "94.0", "bar_stop_px": "94.0", "live_stop_px": "94.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t_08 - 1, "last_funding_min": t_08 - HOUR, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {}, "pending_funding": [],
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="BTCUSDT", opened=t_08 - HOUR, entry=Decimal("100.0"),
            quantity=Decimal("2.0"), profile={"mark_price": "100.0", "mark_time": t_08 - 1_000, "stop_price": "94.0"}, stage=0,
        ))

    # Tick 1 (t_08 + 10s): ETHUSDT hourly is stale, while BTCUSDT live traded quote drops to 90 <= 94 stop!
    # BTCUSDT MUST stop out immediately (zero delay!), and Alpha boundary `t_08` is marked skipped (no rewind!).
    cur_btc = _make_1m_bar(t_08, 100.0, 100.0, 90.0, 90.0, turnover=50_000.0, closed=False)
    cur_eth = _make_1m_bar(t_08, 100.0, 100.0, 99.0, 100.0, turnover=50_000.0, closed=False)
    with factory.begin() as session:
        snaps_1 = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": "90.0", "timestamp": t_08 + 9_000},
                "bars": [], "current_bar": cur_btc, "daily": [],
                "hourly": rows_bull, "hourly_synced_at": t_08, "funding_history": [],
            },
            "ETHUSDT": {
                "symbol": "ETHUSDT", "quote": {"price": "100.0", "timestamp": t_08 + 9_000},
                "bars": [], "current_bar": cur_eth, "daily": [],
                "hourly": rows_bull[:-1], "hourly_synced_at": t_08 - HOUR, "funding_history": [],
            },
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_1, t_08 + 10_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]
        assert acct.signal_state["sleeves"]["alpha"]["decision"] == t_08
        assert acct.signal_state["last_decision"]["alpha"]["skipped"] == "POST_BOUNDARY_PROTECTIVE_FILL"
        _assert_ledger_conserved(session, acct, {s: snaps_1[s]["quote"] for s in snaps_1})

    # Tick 2 (t_08 + 20s): ETHUSDT catches up -> Alpha must NOT rewind to `t_08` open or double-trade!
    with factory.begin() as session:
        snaps_2 = {
            "BTCUSDT": {**snaps_1["BTCUSDT"], "quote": {"price": "90.0", "timestamp": t_08 + 19_000}},
            "ETHUSDT": {**snaps_1["ETHUSDT"], "hourly": rows_bull, "hourly_synced_at": t_08,
                        "quote": {"price": "100.0", "timestamp": t_08 + 19_000}},
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_2, t_08 + 20_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["positions"] == {}


def test_closed_market_symbol_does_not_block_active_symbols(db):
    """A proven zero-turnover closed symbol must not stall active symbols and must never be traded with stale data."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    rows_bull = _make_hourly_series(t_08, n_bars=800, drift=0.0012, vol=0.003, buy_ratio=0.66)
    px0 = rows_bull[-1]["close"]

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="NVDAUSDT", category="STOCK"))

    btc_bar = _make_1m_bar(t_08, px0, px0 * 1.001, px0 * 0.999, px0, turnover=500_000.0, closed=True)
    nvda_closed_bar = _make_1m_bar(t_08, px0, px0, px0, px0, turnover=0.0, closed=True)
    with factory.begin() as session:
        snaps = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": str(px0), "timestamp": t_08 + MINUTE + 4_000},
                "bars": [btc_bar], "daily": [], "hourly": rows_bull, "hourly_synced_at": t_08, "funding_history": [],
            },
            # Closed weekend NVDAUSDT with stale hourly -> excluded cleanly without stalling BTCUSDT!
            "NVDAUSDT": {
                "symbol": "NVDAUSDT", "quote": {"price": str(px0), "timestamp": t_08 + MINUTE + 4_000},
                "bars": [nvda_closed_bar], "daily": [], "hourly": rows_bull[:-1], "hourly_synced_at": t_08 - HOUR, "funding_history": [],
            },
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_08 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert "BTCUSDT" in acct.signal_state["sleeves"]["alpha"]["positions"]
        assert "NVDAUSDT" not in acct.signal_state["sleeves"]["alpha"]["positions"]


def test_scaled_min_fill_threshold_and_research_fill_order(db, monkeypatch):
    """Small residual fills >= 0.005% of sleeve initial_cap execute (matching 5/100k), in RESEARCH_FILL_ORDER."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.add(FuturesContract(symbol="ETHUSDT", category="COIN"))
        session.add(FuturesContract(symbol="QQQUSDT", category="ETF"))
        # Seed Alpha already using 495.35 of 500 USDT (~99.07%), leaving ~4.65 USDT (below old 10 USDT floor, above 0.025 scaled floor!)
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA, started=t_08 - HOUR, evaluated=t_08 - 1_000, realized=Decimal(0),
            status="RUNNING", decision=t_08 - 8 * HOUR,
            signal_state={
                "sleeves": {
                    "alpha": {
                        "initial_cap": "500", "realized": "0", "peak_equity": "500", "decision": t_08 - 8 * HOUR,
                        "positions": {
                            "BTCUSDT": {
                                "qty": "4.9535", "entry": "100.0", "opened": t_08 - HOUR, "r_px": "2.0",
                                "peak_px": "100.0", "bar_peak_px": "100.0", "live_peak_px": "100.0",
                                "peak_bar": t_08 - MINUTE, "stop_px": "80.0", "bar_stop_px": "80.0", "live_stop_px": "80.0",
                                "stage": 0, "bar_stage": 0, "live_stage": 0,
                                "live_quote_time": t_08 - 1, "last_funding_min": t_08 - HOUR, "ext_atr": 0.0, "mark_px": "100.0",
                            }
                        },
                        "cooldowns": {}, "pending_funding": [],
                    },
                    "beta": dab._init_sleeve_state(Decimal("500")),
                }
            },
        ))
        session.add(SimulationTrade(
            strategy=DUAL_ALPHA_BETA, symbol="BTCUSDT", opened=t_08 - HOUR, entry=Decimal("100.0"),
            quantity=Decimal("4.9535"), profile={"mark_price": "100.0", "mark_time": t_08 - 1_000, "stop_price": "80.0"}, stage=0,
        ))

    # Make QQQUSDT rank HIGHER than ETHUSDT in targets, while RESEARCH_FILL_ORDER puts ETHUSDT BEFORE QQQUSDT!
    # With only ~4.65 USDT remaining gross budget, ETHUSDT (earlier in RESEARCH_FILL_ORDER) must get filled first!
    def fake_snap(sym, *a, **kw):
        mult = 1.2 if sym == "QQQUSDT" else 0.8
        return {
            "symbol": sym, "close": 100.0, "r_yz": 0.02, "r_down": 0.02, "r_up": 0.02,
            "st_score": 1.0, "ewmac": 0.8 * mult, "tsmom": 0.8 * mult, "ofi": 0.5, "carry_net": 0.0,
            "ann_fr": 0.0, "ext_atr": 0.0, "z_ret": {}, "recent_z": [0.] * 24,
        }

    monkeypatch.setattr(dab, "compute_asset_snapshot", fake_snap)
    bar = _make_1m_bar(t_08, 100.0, 100.1, 99.9, 100.0, turnover=500_000.0, closed=True)
    with factory.begin() as session:
        snaps = {
            sym: {
                "symbol": sym, "quote": {"price": "100.0", "timestamp": t_08 + MINUTE + 4_000},
                "bars": [bar], "daily": [], "hourly": [], "hourly_synced_at": t_08, "funding_history": [],
            }
            for sym in ("BTCUSDT", "ETHUSDT", "QQQUSDT")
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps, t_08 + MINUTE + 5_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        alpha_pos = acct.signal_state["sleeves"]["alpha"]["positions"]
        assert "ETHUSDT" in alpha_pos, "4.65 USDT residual fill must NOT be skipped & ETH precedes QQQ in RESEARCH_FILL_ORDER!"
        assert "QQQUSDT" not in alpha_pos, "Tight residual gross budget must be consumed in RESEARCH_FILL_ORDER (ETH before QQQ)!"


def test_pending_funding_claim_survives_over_2h_restart_until_cache_covers_window(db):
    """After >2h restart with cold cache on tick 1, unpaid pending_funding claim must survive and settle once cache warms."""
    factory, _ = db
    base_day = (1_796_000_000_000 // DAY) * DAY
    t_08 = base_day + 8 * HOUR
    t_restart = t_08 + 3 * HOUR + 10_000  # 3h later (> 2h expiry!)

    with factory.begin() as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        alpha = dab._init_sleeve_state(Decimal("500"))
        alpha["decision"] = t_08
        alpha["pending_funding"] = [{
            "sym": "BTCUSDT", "qty": "2.0", "start_min": t_08 - 8 * HOUR, "end_min": t_08,
            "fallback_px": "100.0", "expires": t_08 + 2 * HOUR,
        }]
        session.add(SimulationAccount(
            strategy=DUAL_ALPHA_BETA, started=t_08 - 8 * HOUR, evaluated=t_08 + 5_000, realized=Decimal(0),
            status="RUNNING", decision=t_08,
            signal_state={"sleeves": {"alpha": alpha, "beta": dab._init_sleeve_state(Decimal("500"))}},
        ))

    # Tick 1 after 3h restart: cold cache (`hourly_synced_at=0`, `funding_history=[]`) -> MUST NOT drop pending claim!
    with factory.begin() as session:
        snaps_cold = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": "100.0", "timestamp": t_restart - 1_000},
                "bars": [], "daily": [], "hourly": [], "hourly_synced_at": 0, "funding_history": [],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_cold, t_restart)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert len(acct.signal_state["sleeves"]["alpha"]["pending_funding"]) == 1
        assert acct.realized == Decimal(0)

    # Tick 2: cache warms up covering `t_08` -> settles `-2.0 * 120.0 * 0.001 = -0.24` ONCE and clears claim!
    with factory.begin() as session:
        snaps_warm = {
            "BTCUSDT": {
                "symbol": "BTCUSDT", "quote": {"price": "100.0", "timestamp": t_restart + 9_000},
                "bars": [], "daily": [], "hourly": [], "hourly_synced_at": t_08 + 3 * HOUR,
                "funding_history": [{"timestamp": t_08 + 3, "rate": 0.001, "mark_price": 120.0}],
            }
        }
        advance_portfolio(session, DUAL_ALPHA_BETA, snaps_warm, t_restart + 10_000)
        acct = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert acct.signal_state["sleeves"]["alpha"]["pending_funding"] == []
        assert abs(acct.realized - Decimal("-0.24")) < Decimal("1e-9")
        _assert_ledger_conserved(session, acct, {"BTCUSDT": snaps_warm["BTCUSDT"]["quote"]})


def test_shared_leverage_observes_both_sleeves_before_opening_minute_stop(db, monkeypatch):
    factory, _ = db
    end = (1_796_000_000_000 // DAY) * DAY
    now = end + MINUTE + 5000
    symbol = "BTCUSDT"
    rows = _make_hourly_series(end, drift=.0012, vol=.003, buy_ratio=.66)
    opening = rows[-1]["close"]
    snap = {"symbol": symbol, "quote": {"price": str(opening), "timestamp": now},
            "bars": [_make_1m_bar(end, opening, opening, opening * .5, opening)],
            "hourly": rows, "hourly_synced_at": end, "daily": [], "funding_history": []}
    peer_units = []
    original = dab._adjust_sleeve
    def observe(sleeves, sleeve_key, sym, *args):
        if sleeve_key == "beta":
            peer = sleeves["alpha"]["positions"].get(sym)
            peer_units.append(Decimal(peer["flex_units"]) if peer else Decimal(0))
        return original(sleeves, sleeve_key, sym, *args)
    monkeypatch.setattr(dab, "_adjust_sleeve", observe)
    with factory.begin() as session:
        session.add(FuturesContract(symbol=symbol, category="COIN"))
        session.flush()
        advance_portfolio(session, DUAL_ALPHA_BETA, {symbol: snap}, now)
        account = session.get(SimulationAccount, DUAL_ALPHA_BETA)
        assert len(peer_units) == 1 and peer_units[0] > 0
        assert all(symbol not in sleeve["positions"] for sleeve in account.signal_state["sleeves"].values())
