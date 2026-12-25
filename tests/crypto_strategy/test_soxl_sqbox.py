"""Unit and simulation integration tests for SOXLUSDT 3h SqBox S=2 strategy."""

from datetime import UTC, datetime
from decimal import Decimal
import math

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.contracts.metrics import MINUTE
from finance_analysis.crypto_strategy import catalog, simulation, soxl_sqbox
from finance_analysis.crypto_strategy.catalog import SOXL_SQBOX
from finance_analysis.crypto_strategy.flexible_leverage import symbol_cap
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

D = Decimal
# 2026-08-05 16:00:00 UTC is a Wednesday (weekday == 2).
WEEKDAY_END = int(datetime(2026, 8, 5, 16, 0, tzinfo=UTC).timestamp() * 1000)
# 2026-08-08 16:00:00 UTC is a Saturday (weekday == 5).
WEEKEND_END = int(datetime(2026, 8, 8, 16, 0, tzinfo=UTC).timestamp() * 1000)


def _synthetic_sqbox_bars(
    end_ms: int,
    *,
    side: int = 1,
    dist_h: float = 0.11,
    rvol: float = 3.5,
    box_amp: float = 0.40,
    pre_amp: float = 3.0,
) -> list[dict]:
    """Construct 1441 strictly closed 1m bars ending at `end_ms` with a 3h compressed box + breakout."""
    start_ms = end_ms - (soxl_sqbox.RV_MINUTES + 1) * MINUTE
    bars = []
    # 1260m volatile pre-history (moves around 96 for long or 104 for short so VWAP aligns with breakout).
    anchor = 96.0 if side > 0 else 104.0
    for i in range(soxl_sqbox.RV_MINUTES - soxl_sqbox.BOX_MINUTES):
        ts = start_ms + i * MINUTE
        px = anchor + pre_amp * math.sin(i * 0.15)
        hi = px + 0.35
        lo = px - 0.35
        bars.append(
            {
                "timestamp": ts,
                "open": px,
                "high": hi,
                "low": lo,
                "close": px,
                "volume": 100.0,
                "turnover": 100.0 * px,
                "closed": True,
            }
        )
    # 180m tight compressed box centered at 100.0 with upper = 100 + box_amp, lower = 100 - box_amp.
    for j in range(soxl_sqbox.BOX_MINUTES):
        ts = start_ms + (soxl_sqbox.RV_MINUTES - soxl_sqbox.BOX_MINUTES + j) * MINUTE
        wave = (box_amp * 0.6) * math.sin(j * 0.3)
        c = 100.0 + wave
        hi = 100.0 + box_amp if j % 30 == 0 else c + 0.04
        lo = 100.0 - box_amp if j % 30 == 15 else c - 0.04
        bars.append(
            {
                "timestamp": ts,
                "open": c,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 100.0,
                "turnover": 100.0 * c,
                "closed": True,
            }
        )
    upper = 100.0 + box_amp
    lower = 100.0 - box_amp
    box_h = upper - lower
    avg_qt60 = sum(b["turnover"] for b in bars[-soxl_sqbox.RVOL_MINUTES :]) / soxl_sqbox.RVOL_MINUTES
    level = upper if side > 0 else lower
    cl = level + side * dist_h * box_h
    op = level - side * 0.12 * box_h
    hi = max(op, cl) + 0.02 * box_h
    lo = min(op, cl) - 0.02 * box_h
    bars.append(
        {
            "timestamp": end_ms - MINUTE,
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": (avg_qt60 * rvol) / cl,
            "turnover": avg_qt60 * rvol,
            "closed": True,
        }
    )
    return bars


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (FuturesContract, SimulationAccount, SimulationTrade):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(FuturesContract(symbol="SOXLUSDT", category="stock"))
        session.commit()
        yield session
    engine.dispose()


@pytest.mark.parametrize("side", [1, -1])
def test_signal_triggers_on_valid_s2_and_blocks_weekend_and_out_of_band(side):
    bars = _synthetic_sqbox_bars(WEEKDAY_END, side=side, dist_h=0.11, rvol=3.5)
    sig = soxl_sqbox.signal(bars, WEEKDAY_END)
    assert sig is not None
    assert sig["side"] == side
    assert sig["comp_ratio"] <= soxl_sqbox.MAX_COMP_RATIO
    assert soxl_sqbox.MIN_DIST_H <= sig["dist_h"] < soxl_sqbox.MAX_DIST_H
    assert sig["rvol60"] >= soxl_sqbox.MIN_RVOL

    # Future bar after `end` must not affect causality.
    future = dict(bars[-1], timestamp=WEEKDAY_END, close=1.0, turnover=999_999.0)
    assert soxl_sqbox.signal(bars + [future], WEEKDAY_END) == sig

    # Weekend UTC is blocked (F1).
    weekend_bars = _synthetic_sqbox_bars(WEEKEND_END, side=side, dist_h=0.11, rvol=3.5)
    assert soxl_sqbox.signal(weekend_bars, WEEKEND_END) is None

    # Early breakout band S=2 rejects <0.08 and >=0.15 (F3).
    assert soxl_sqbox.signal(_synthetic_sqbox_bars(WEEKDAY_END, side=side, dist_h=0.05), WEEKDAY_END) is None
    assert soxl_sqbox.signal(_synthetic_sqbox_bars(WEEKDAY_END, side=side, dist_h=0.18), WEEKDAY_END) is None

    # Low volume surge is rejected.
    assert soxl_sqbox.signal(_synthetic_sqbox_bars(WEEKDAY_END, side=side, rvol=1.8), WEEKDAY_END) is None


def test_pre_entry_leverage_and_symbol_cap():
    assert symbol_cap("SOXLUSDT") == 10
    assert soxl_sqbox.pre_entry_leverage(0.0) == 5
    assert soxl_sqbox.pre_entry_leverage(0.10) == 5
    assert soxl_sqbox.pre_entry_leverage(0.225) == 4
    assert soxl_sqbox.pre_entry_leverage(0.35) == 2
    assert soxl_sqbox.pre_entry_leverage(0.50) == 2
    assert soxl_sqbox.pre_entry_leverage(0.0, exchange_max_leverage=3) == 3
    assert catalog.strategy_metadata(SOXL_SQBOX)["exposure"].startswith("固定 1–10×；灵活 1–10×")


def test_simulation_opens_stops_on_gap_and_enforces_cooldown(db):
    bars = _synthetic_sqbox_bars(WEEKDAY_END, side=1, dist_h=0.11, rvol=3.5)
    entry_px = bars[-1]["close"]
    now = WEEKDAY_END + 5_000
    snap = {"SOXLUSDT": {"bars": bars, "quote": {"price": str(entry_px), "timestamp": now}}}

    simulation.advance_portfolio(db, SOXL_SQBOX, snap, now)
    simulation.publish_allocation(db, SOXL_SQBOX, now)
    db.commit()

    trade = db.scalar(select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX))
    account = db.get(SimulationAccount, SOXL_SQBOX)
    assert trade is not None and trade.closed is None
    assert trade.quantity > 0
    assert trade.profile["leverage"] == 5
    assert float(trade.profile["stop_price"]) == pytest.approx(entry_px * 0.96, rel=1e-6)
    target = account.allocation["targets"]["SOXLUSDT"]
    assert target["leverage"] == 5 and target["flexible_eligible"] is True

    # Gap-down bar 5 minutes later should close at open price even during a quote outage.
    gap_bar_ts = WEEKDAY_END + 5 * MINUTE
    gap_open = entry_px * 0.94
    bars_after = bars + [
        {
            "timestamp": gap_bar_ts,
            "open": gap_open,
            "high": gap_open + 0.1,
            "low": gap_open - 0.1,
            "close": gap_open,
            "volume": 50.0,
            "turnover": 50.0 * gap_open,
            "closed": True,
        }
    ]
    t_exit = gap_bar_ts + MINUTE + 2_000
    simulation.advance_portfolio(db, SOXL_SQBOX, {"SOXLUSDT": {"bars": bars_after, "quote": None}}, t_exit)
    db.commit()
    db.refresh(trade)
    assert trade.closed == t_exit
    assert trade.reason == "STOP_LOSS"
    assert float(trade.exit) == pytest.approx(gap_open, rel=1e-6)

    # A new valid signal 5 minutes after close must be blocked by the 15m cooldown.
    cool_end = WEEKDAY_END + 11 * MINUTE
    cool_bars = _synthetic_sqbox_bars(cool_end, side=1, dist_h=0.11, rvol=3.5)
    cool_now = cool_end + 5_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": cool_bars, "quote": {"price": str(cool_bars[-1]["close"]), "timestamp": cool_now}}},
        cool_now,
    )
    db.commit()
    open_after = list(
        db.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX, SimulationTrade.closed.is_(None))
        )
    )
    assert open_after == []


def test_simulation_time_exit_at_12h(db):
    bars = _synthetic_sqbox_bars(WEEKDAY_END, side=-1, dist_h=0.11, rvol=3.5)
    entry_px = bars[-1]["close"]
    now = WEEKDAY_END + 5_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars, "quote": {"price": str(entry_px), "timestamp": now}}},
        now,
    )
    db.commit()
    trade = db.scalar(select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX))
    assert trade is not None and trade.quantity < 0

    # At 12h deadline, favorable close triggers TIME_EXIT.
    t_12h = now + soxl_sqbox.MAX_HOLD_MS
    exit_px = entry_px * 0.98
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars, "quote": {"price": str(exit_px), "timestamp": t_12h}}},
        t_12h,
    )
    db.commit()
    db.refresh(trade)
    assert trade.closed == t_12h
    assert trade.reason == "TIME_EXIT"
    assert trade.profit > 0


def test_flex_drawdown_brake_stale_quote_guard_and_slipped_ledger_parity(db):
    from finance_analysis.performance import backtest, metrics

    # 1. Stale pre-close quote (timestamp < end) must not trigger entry fill.
    bars = _synthetic_sqbox_bars(WEEKDAY_END, side=1, dist_h=0.11, rvol=3.5)
    entry_px = bars[-1]["close"]
    stale_now = WEEKDAY_END + 2_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars, "quote": {"price": str(entry_px), "timestamp": WEEKDAY_END - 5_000}}},
        stale_now,
    )
    db.commit()
    account = db.get(SimulationAccount, SOXL_SQBOX)
    assert account.status == "WAITING_QUOTE"
    assert db.scalar(select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX)) is None

    # 2. Fresh post-close quote opens at 5x; a 4% stop creates ~16% flexible DD -> next trade brakes to 4x.
    fresh_now = WEEKDAY_END + 5_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars, "quote": {"price": str(entry_px), "timestamp": fresh_now}}},
        fresh_now,
    )
    db.commit()
    trade1 = db.scalar(select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX))
    assert trade1 is not None and trade1.profile["leverage"] == 5

    # Hit 4% stop via bar touch; verify post-stop low doesn't pollute MAE beyond -4%.
    stop_bar_ts = WEEKDAY_END + 2 * MINUTE
    bars_stop = bars + [
        {
            "timestamp": stop_bar_ts,
            "open": entry_px * 0.99,
            "high": entry_px * 1.05,
            "low": entry_px * 0.90,
            "close": entry_px * 0.91,
            "volume": 50.0,
            "turnover": 50.0 * entry_px * 0.91,
            "closed": True,
        }
    ]
    t_stop = stop_bar_ts + MINUTE + 1_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars_stop, "quote": {"price": str(entry_px * 0.91), "timestamp": t_stop}}},
        t_stop,
    )
    db.commit()
    db.refresh(trade1)
    assert trade1.reason == "STOP_LOSS"
    assert trade1.performance["mae"] == pytest.approx(-0.04, abs=1e-6)
    assert trade1.performance["mfe"] == 0.0

    # After 15m cooldown, flexible wallet drawdown (~16%) must brake next entry from 5x to 4x.
    next_end = t_stop // MINUTE * MINUTE + 20 * MINUTE
    next_bars = _synthetic_sqbox_bars(next_end, side=1, dist_h=0.11, rvol=3.5)
    next_now = next_end + 3_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": next_bars, "quote": {"price": str(next_bars[-1]["close"]), "timestamp": next_now}}},
        next_now,
    )
    db.commit()
    trades = list(db.scalars(select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX).order_by(SimulationTrade.id)))
    assert len(trades) == 2 and trades[1].profile["leverage"] == 4

    # 3. Audited CSV ledgers match research_v2.json total return after slippage.
    start, end, base = backtest.window("contract")
    research = catalog.CATALOG[SOXL_SQBOX]["research"]
    fixed_calc = metrics.calculate(backtest.ledger("contract", SOXL_SQBOX, "fixed"), base, start, end)
    flex_calc = metrics.calculate(backtest.ledger("contract", SOXL_SQBOX, "flexible"), base, start, end)
    assert fixed_calc["rate"] * 100 == pytest.approx(research["fixed_1x_return_pct"], abs=0.01)
    assert flex_calc["rate"] * 100 == pytest.approx(research["flexible_return_pct"], abs=0.01)


def test_gap_tolerance_post_stop_peak_isolation_and_external_close_settlement(db):
    # 1. A small 5-bar gap prior to the 3h box (>90% 24h coverage) still produces a valid signal.
    bars = _synthetic_sqbox_bars(WEEKDAY_END, side=1, dist_h=0.11, rvol=3.5)
    gapped = bars[:100] + bars[105:]
    assert len(gapped) == 1436
    assert soxl_sqbox.signal(gapped, WEEKDAY_END) is not None

    # 2. Rebound live quote after a bar-based STOP_LOSS must not inflate peak_equity or flex_peak.
    entry_px = bars[-1]["close"]
    now = WEEKDAY_END + 5_000
    simulation.advance_portfolio(
        db, SOXL_SQBOX, {"SOXLUSDT": {"bars": gapped, "quote": {"price": str(entry_px), "timestamp": now}}}, now
    )
    db.commit()
    stop_ts = WEEKDAY_END + 2 * MINUTE
    bars_stop = gapped + [
        {
            "timestamp": stop_ts,
            "open": entry_px * 0.95,
            "high": entry_px * 0.955,
            "low": entry_px * 0.945,
            "close": entry_px * 0.95,
            "volume": 50.0,
            "turnover": 50.0 * entry_px * 0.95,
            "closed": True,
        }
    ]
    t_exit = stop_ts + MINUTE + 2_000
    # Live quote rebounded +10% after the stop bar closed.
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": bars_stop, "quote": {"price": str(entry_px * 1.10), "timestamp": t_exit}}},
        t_exit,
    )
    db.commit()
    account = db.get(SimulationAccount, SOXL_SQBOX)
    assert D(account.signal_state["peak_equity"]) == D(1000)
    assert D(account.signal_state["flex_peak"]) == D(1000)

    # 3. Shadow flex_wallet == 0 falls back to conservative 2x floor without halting fixed-1x entries.
    account.signal_state = {**account.signal_state, "flex_wallet": "0", "flex_equity": "0", "flex_peak": "1000"}
    db.commit()
    next_end = t_exit // MINUTE * MINUTE + 20 * MINUTE
    next_bars = _synthetic_sqbox_bars(next_end, side=1, dist_h=0.11, rvol=3.5)
    next_now = next_end + 3_000
    simulation.advance_portfolio(
        db,
        SOXL_SQBOX,
        {"SOXLUSDT": {"bars": next_bars, "quote": {"price": str(next_bars[-1]["close"]), "timestamp": next_now}}},
        next_now,
    )
    db.commit()
    open_trade = db.scalar(
        select(SimulationTrade).where(SimulationTrade.strategy == SOXL_SQBOX, SimulationTrade.closed.is_(None))
    )
    assert open_trade is not None and open_trade.profile["leverage"] == 2

    # 4. External close settlement helper updates flex_wallet and flex_peak accurately.
    manual_trade = SimulationTrade(
        strategy=SOXL_SQBOX,
        symbol="SOXLUSDT",
        opened=next_now,
        entry=D(100),
        quantity=D(8),
        profile={"leverage": 5, "flex_units": "40", "flex_basis": "100"},
    )
    settled = soxl_sqbox.settle_external_close(
        {"flex_wallet": "1000", "flex_peak": "1000"},
        manual_trade,
        D(105),
    )
    assert D(settled["flex_wallet"]) == D(1200)
    assert D(settled["flex_peak"]) == D(1200)


