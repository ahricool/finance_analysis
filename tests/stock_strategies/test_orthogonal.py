"""R3_11 selection boundaries, causal scores, execution and historical archive."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finance_analysis.performance import backtest
from finance_analysis.stock_strategies import orthogonal as model
from finance_analysis.stock_strategies.engine import advance, initial_state
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, RETIRED, definition

from .test_cn_raw import A, B, BENCH, MAIN, panel

SPEC = definition("cn_capitulation_mr_s1", "CN", ACTIVE_STRATEGIES)
DAY = date(2026, 12, 29)


def mr(day):
    data = panel(day)
    for f in data.features.values():
        f["ma5"] = 101
    data.trends["orthogonal"] = dict(n=2, b=0.5, eq=100, m10=99, m15=101, scores={A: 90, B: 80})
    return data


def test_single_slot_and_independent_gates():
    assert SPEC.slots == 1 and model.WEIGHTS == (1.0,)
    day = mr(DAY)
    state, _ = advance(SPEC, initial_state(), day, DAY)
    assert state["plan"]["market"]["regime"] == "RISK_OFF"
    assert state["plan"]["market"]["stock_on"] and not state["positions"]
    state, row = advance(SPEC, state, mr(day.next_day), DAY)
    assert [(r["code"], r["quantity"]) for r in row["payload"]["fills"]] == [(A, 9990)]
    assert state["plan"]["exits"] == {A: ["市场门控退出"]}
    assert state["cash"] == pytest.approx(1e6 - 999000 * 1.001)
    blocked = mr(day.next_day.replace(day=31))
    blocked.features[A]["open"] = 79
    state, _ = advance(SPEC, state, blocked, DAY)
    state, row = advance(SPEC, state, mr(blocked.next_day), DAY)
    sell, buy = row["payload"]["fills"]
    assert sell["signal_date"] == day.next_day.isoformat() and sell["reasons"] == ["市场门控退出"]
    assert buy["code"] == B and buy["quantity"] % 100 == 0


def test_filters_ranks_and_online_snapshot_are_causal():
    data = panel(DAY)
    n = 127
    c = pd.DataFrame({s: np.linspace(100, 110, n) for s in data.stocks})
    c.loc[n - 1, [A, B, MAIN]] = [107, 107, 107]
    c.loc[n - 6, B] = 108  # fails the five-day drawdown
    amount = c * 0 + model.ADV
    amount.loc[n - 1, MAIN] -= 1
    raw = dict(close=c, open=c + 1, amount=amount, benchmark=c * 0 + 100)
    scores, context = model.panels(raw)
    assert list(scores.iloc[-1].dropna().index) == [A]
    for s in data.stocks:
        v = c[s].to_numpy()
        data.features[s]["panel"] = (v, v + 1, v + 2, v - 2, v, amount[s].to_numpy())
    data.features[BENCH]["panel"] = (np.full(n, 100),)
    assert model.current(data) == model.snapshot((scores, context))
    for key in raw:
        raw[key] = pd.concat([raw[key], raw[key].iloc[-2:] * 2], ignore_index=True)
    for before, after in zip((scores, context), model.panels(raw)):
        pd.testing.assert_frame_equal(before, after.iloc[:n], check_exact=True)


def test_clean_high_atr_and_no_etf():
    data = mr(DAY)
    data.instruments[BENCH]["type"] = "ETF"
    data.features[A]["high"] = 120
    data.features[B]["atr"] = np.nan
    data.trends["orthogonal"]["scores"][BENCH] = 100
    assert not model.decide(SPEC, initial_state(), data)["candidates"]
    data.features[B]["atr"] = 1
    assert [v["code"] for v in model.decide(SPEC, initial_state(), data)["candidates"]] == [B]


@pytest.mark.parametrize(
    "close,off,age,reason",
    [
        (91.99, True, 5, "超跌止损"),
        (92, False, 4, None),
        (115, True, 5, "市场门控退出"),
        (100 * (1 + model.TP), False, 5, "超跌止盈"),
        (101, False, 5, "反弹收复MA5"),
        (100, False, 5, "达到持有期限"),
        (100, False, 4, None),
    ],
)
def test_exit_priority_and_boundaries(close, off, age, reason):
    result = model.exit_reasons(dict(entry_price=100, held_sessions=age), dict(close=close, ma5=100, valid=True), off)
    assert result == ([reason] if reason else [])


def test_retired_aa_keeps_ledger_and_research_version():
    spec = definition("cn_dual20_amihud_idio_s2", "CN", RETIRED)
    assert spec not in ACTIVE_STRATEGIES and backtest.ledger("CN", spec.key, "fixed")
    assert backtest.ledger_version("CN", spec.key) == "2026-12-22-evolution-3markets"
    assert backtest.ledger_version("CN", SPEC.key) == "2026-12-29-fa-metrics-high-cagr"
