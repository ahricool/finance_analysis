"""Selection boundaries, fill sequencing and retained research history."""

from datetime import date

import numpy as np
import pytest

from finance_analysis.performance import backtest
from finance_analysis.stock_strategies import orthogonal as model
from finance_analysis.stock_strategies.engine import _atr_multiple, advance, initial_state
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, RETIRED, definition

from .test_cn_raw import A, B, panel
from .test_evolution import us_data

SPECS = {s.family: s for s in ACTIVE_STRATEGIES}
DAY = date(2026, 12, 28)


def mr(day):
    data = panel(day)
    for f in data.features.values():
        f["ma5"] = 101
    data.trends["orthogonal"] = dict(n=2, b=0.5, eq=100, m10=99, m15=101, **{model.MR: {A: 90, B: 80}})
    return data


def test_mr_independent_gate_and_cash_weights():
    spec = SPECS[model.MR]
    day = mr(DAY)
    state, _ = advance(spec, initial_state(), day, DAY)
    assert state["plan"]["market"]["regime"] == "RISK_OFF"
    assert state["plan"]["market"]["stock_on"] and not state["positions"]
    state, row = advance(spec, state, mr(day.next_day), DAY)
    assert [r["quantity"] for r in row["payload"]["fills"]] == [7492, 2400]
    assert all("市场门控退出" in reasons for reasons in state["plan"]["exits"].values())
    assert state["cash"] == pytest.approx(1e6 - 989200 * 1.001)


def test_mb_exclusions_and_close_peak_tiers():
    for code in ["300001.SZ", "301001.SZ", "688001.SH", "689001.SH", "920001.BJ"]:
        assert not model.mainboard(code)
    for price, multiple in [(111, 1.8), (112, 1.35), (np.nextafter(122., np.inf), 0.99)]:
        assert _atr_multiple(SPECS[model.MB], dict(peak=price, entry_price=100)) == pytest.approx(multiple)


def test_us_universe_complement_and_park_policy():
    data = us_data(DAY)
    c = np.arange(127, dtype=float) + 100
    for f in data.features.values():
        f["panel"] = (c, c + 0.1, c + 1, c - 1, c * 10000, c * 1000000)
    data.breadth_codes = ("A.US", "B.US")
    obs = model.current(data)
    assert list(obs[model.GAP]) == ["A.US"]
    obs["b"] = 0.0
    data.trends["orthogonal"] = obs
    assert model.decide(SPECS[model.GAP], initial_state(), data)["candidates"] == []
    candidates = model.decide(SPECS[model.PB], initial_state(), data)["candidates"]
    assert candidates and all(v["leg"] == "park" and v["target"] == 0.8 for v in candidates)


def test_pullback_max_hold_uses_audited_ten_sessions():
    data = us_data(DAY)
    data.trends["orthogonal"] = dict(b=0.5, n=2, **{model.PB: {}})
    data.features["A.US"]["ma20"] = 101
    state = initial_state()
    p = state["positions"]["A.US"] = dict(peak=100, entry_price=100, leg="stock", held_sessions=9)
    assert not model.decide(SPECS[model.PB], state, data)["exits"]["A.US"]
    p["held_sessions"] = 10
    assert model.decide(SPECS[model.PB], state, data)["exits"]["A.US"] == ["达到持有期限"]


def test_retired_definitions_keep_every_ledger_and_research_version():
    retired = {"all20_bonus", "r9x4_fuse", "amihud_upvol_60", "rvol_accel_idio_126"}
    rows = [s for s in RETIRED if s.family in retired]
    assert len(rows) == 4
    for spec in rows:
        market = spec.markets[0]
        assert definition(spec.key, market) is spec and spec not in ACTIVE_STRATEGIES
        assert backtest.ledger(market, spec.key, "fixed")
        assert backtest.ledger_version(market, spec.key) == spec.describe(market)["metadata"]["research_round"]
