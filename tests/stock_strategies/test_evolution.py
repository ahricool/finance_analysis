"""Boundary cases for the five newly promoted daily accounts."""

from datetime import date

import pytest

from finance_analysis.stock_strategies import evolution as evo
from finance_analysis.stock_strategies.engine import advance, initial_state
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, RETIRED
from finance_analysis.stock_strategies.signals import decide
from .helpers import inputs
from .test_cn_raw import A, B, MAIN, panel

START = date(2026, 12, 22)
SPECS = {s.family: s for s in (*ACTIVE_STRATEGIES, *RETIRED)}


def cn_data(day=START):
    data = panel(day)
    data.trends["evolution"] = {evo.AA: {A: 90, B: 80, MAIN: 100}}
    for code in data.stocks:
        data.features[code].update(raw_adv20=1e8, return20=0.01, vq20=40)
    return data


def test_aa_rank_before_screen_and_tilt_lots_and_fees():
    spec = SPECS[evo.AA]
    data = cn_data()
    state, _ = advance(spec, initial_state(), data, START)
    assert [c["code"] for c in state["plan"]["candidates"]][:2] == [A, B]
    state, report = advance(spec, state, cn_data(data.next_day), START)
    assert [f["quantity"] for f in report["payload"]["fills"]] == [5994, 3900]
    assert state["cash"] == pytest.approx(1e6 - 989400 * 1.001)
    assert state["positions"][A]["stop"] == 90
    state["positions"][A]["held_sessions"] = 8
    assert "持有满8个交易日" in decide(spec, state, data)["exits"][A]
    data.features[A]["raw_adv20"] -= 1
    data.features[B]["return20"] = 0
    assert not [c for c in decide(spec, initial_state(), data)["candidates"] if c["leg"] == "stock"]


def us_data(day=START):
    data = inputs(day, {s + ".US": (100, 100) for s in ("A", "B", "SPY", "QQQ", "GLD", "TLT", "XLE")})
    data.nasdaq100_codes = ("B.US",)
    data.breadth_codes = ("A.US",)
    data.etfs = ("SPY.US", "QQQ.US", "XLE.US")
    data.trends["evolution"] = {k: {"A.US": 0.85, "B.US": 0.70} for k in evo.US}
    for f in data.features.values():
        f.update(ma150=95, min_ret126=-0.24, return20=0.03)
    return data


@pytest.mark.parametrize("family", evo.US)
def test_gate_pool_and_monthly_rank_exit(family):
    spec = SPECS[family]
    data = us_data()
    s, _ = advance(spec, initial_state(), data, START)
    code = "A.US" if family == "idio_beta_mh" else "B.US"
    assert [c["code"] for c in s["plan"]["candidates"]] == [code]
    next_day = us_data(data.next_day)
    next_day.month_end = True
    next_day.features[code]["min_ret126"] = -0.25
    state, _ = advance(spec, s, next_day, START)
    assert "月末跌出前10" in state["plan"]["exits"][code]
    expected = 1.3 / 4 if evo.US[family].tilt else 0.25
    assert state["positions"][code]["quantity"] == pytest.approx(expected * 1e6 / 100.1)


def test_ad16_ma100_filter_and_cooldown():
    spec = SPECS[evo.BARBELL]
    data = us_data()
    data.features["QQQ.US"]["ma150"] = 101
    for c in ("GLD.US", "TLT.US", "XLE.US"):
        data.features[c]["mom60"] = -0.01 if c == "GLD.US" else -0.02
    state = initial_state()
    park = decide(spec, state, data)["candidates"][0]
    assert park["code"] == "GLD.US" and park["target"] == 0.8
    state["positions"][park["code"]] = dict(leg="park", held_sessions=5)
    data.features["GLD.US"]["ma100"] = 100
    assert not decide(spec, state, data)["exits"]["GLD.US"]
    state["positions"]["GLD.US"]["held_sessions"] += 1
    assert decide(spec, state, data)["exits"]["GLD.US"]
    state = initial_state()
    state.update(pause_remaining=1)
    state, _ = advance(spec, state, data, START)
    state["pause_remaining"] = 1
    state, _ = advance(spec, state, us_data(data.next_day), START)
    assert not state["positions"]


def test_cppivol_uses_completed_prior_returns_and_boost():
    state = dict(initial_state(), nav=900_000, returns20=[-0.05, 0.05] * 10)
    assert evo.exposure(state, evo.US["idio_beta_mh"], True) == pytest.approx(0.9)
    assert evo.exposure(state, evo.US[evo.BARBELL], True) == pytest.approx(0.45 / (0.05 * (20 / 19 * 252) ** 0.5))
    state["nav"] = 700_000
    assert evo.exposure(state, evo.US[evo.BARBELL], True) == 0.25
