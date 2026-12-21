"""Exercise FA position protection across persistence and same-direction rebalancing."""

from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import simulation as sim
from finance_analysis.database.models.contracts import FuturesContract, FuturesMetricSample
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa


@pytest.mark.parametrize("side,peak,mark", [(1, "120", "114"), (-1, "80", "84")])
def test_existing_stage_two_keeps_its_confirmed_peak_after_upgrade(side, peak, mark):
    fill_time = 10 * fa.HOUR + 15_000
    persisted = {
        "r_unit": "0.02",
        "initial_stop": "0.046",
        "tier1_trigger": "0.043",
        "tier1_lock": "0.007",
        "tier2_trigger": "0.073",
        "trail_dist": "0.031",
        "peak_price": peak,
        "peak_bar": str(11 * fa.HOUR),
    }
    # A reconnect can deliver a current quote before it restores any minute bars.
    profile, stage = fa.advance_peaks_from_bars(
        persisted, 2, "100.00", [], side, entry_time=fill_time, now=12 * fa.HOUR,
    )
    assert Decimal(profile["peak_price"]) == Decimal(peak)
    assert int(profile["peak_bar"]) == 11 * fa.HOUR
    _, triggered, reason, _ = fa.ratchet_check(profile, stage, "100.00", mark, side)
    assert triggered and reason == "RATCHET_TRAIL"


def test_reload_with_equivalent_decimal_scale_preserves_tightened_stop():
    fill_time = 10 * fa.HOUR
    profile = fa.exit_profile(0.02, {}, "100.00", entry_time=fill_time, signed_quantity=1)
    profile, stage = fa.advance_peak(profile, 0, "100.00", 120, fill_time, 1, entry_time=fill_time)
    _, _, _, tightened = fa.ratchet_check(profile, stage, "100.00", 118, 1, climax=True)
    # JSON strings and the DB Numeric column can round-trip different trailing zeroes.
    reloaded, stage = fa.advance_peaks_from_bars(
        tightened, stage, Decimal("100.0000000000"), [], 1, entry_time=fill_time, now=12 * fa.HOUR,
    )
    _, triggered, _, final = fa.ratchet_check(reloaded, stage, 100, 117, 1)
    assert Decimal(final["stop_price"]) >= Decimal(tightened["stop_price"])
    assert triggered


@pytest.mark.parametrize("qty,stage,price", [("4.52", 0, 100), ("1", 2, 103)])
def test_rebalance_respects_hard_slot_cap_and_confirmed_peak(monkeypatch, qty, stage, price):
    engine = create_engine("sqlite://")
    for model in (FuturesContract, FuturesMetricSample, SimulationAccount, SimulationTrade):
        model.__table__.create(engine)
    now = 100 * fa.DAY + 30_000
    symbol = "XRPUSDT"
    base_cfg = sim.config(sim.CORR_SWING)
    settings = {**base_cfg, "open_close_only": False, "max_slot_weight": 0.45}
    monkeypatch.setattr(sim, "config", lambda key: settings if key == sim.CORR_SWING else base_cfg)
    opened = now - fa.HOUR
    profile = fa.exit_profile(0.02, settings, 100, entry_time=opened, signed_quantity=1)
    old_peak = 104 if stage == 2 else 100
    profile.update(peak_price=str(old_peak), peak_bar=str(opened // fa.MINUTE * fa.MINUTE))
    with Session(engine) as session, session.begin():
        session.add(FuturesContract(symbol=symbol, category="test"))
        session.add(SimulationAccount(strategy=sim.CORR_SWING, started=opened, evaluated=opened, realized=0, status="RUNNING"))
        session.add(SimulationTrade(strategy=sim.CORR_SWING, symbol=symbol, opened=opened,
                                    entry=100, quantity=Decimal(qty), stage=stage, profile=profile))
    features = {"symbol": symbol, "r_unit": 0.02}
    monkeypatch.setattr(fa, "contract_features", lambda *a, **kw: features)
    monkeypatch.setattr(fa, "score_universe", lambda *a, **kw: {symbol: features})
    monkeypatch.setattr(fa, "select_portfolio", lambda *a, **kw: {symbol: 0.45})
    with Session(engine, autoflush=False) as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {symbol: {"quote": {"price": price, "timestamp": now}}}, now)
    equity = Decimal(1000) + Decimal(qty) * (price - 100)
    with Session(engine) as session:
        position = session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))).one()
        expected = Decimal(qty) * price if stage else equity * Decimal("0.45")
        assert abs(position.quantity * price - expected) < Decimal("0.000001")
        assert position.stage >= stage
        assert Decimal(position.profile["peak_price"]) == old_peak
