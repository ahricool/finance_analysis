from math import prod

import pytest

from finance_analysis.style_ratios.catalog import LONG_HISTORY, STYLE_NAMES
from finance_analysis.style_ratios.evaluation import FEE, simulate
from finance_analysis.style_ratios.periods import holding_periods


def replay(prices, actions, rule="fixed"):
    rows = [dict(day=str(i), ratio=x, a=x, b=1) for i, x in enumerate(prices)]
    events = [dict(action=action, planned=str(i), executed=None) for i, action in actions]
    entries = {}
    simulate(rows, events, {r["day"]: (r["a"], 1) for r in rows if r["a"]}, rule, entries=entries)
    return rows, holding_periods(rows, entries, rule)


def test_switch_close_belongs_to_previous_period_and_costs_to_next():
    rows, spans = replay([1, 2, 4, 3, 2, 3], [(1, "A"), (4, "B"), (6, "A")])
    initial, a, b = spans
    assert initial["side"] == "equal" and initial["total"] == 0.5
    assert a["start"] == "1" and a["end"] == "4" and a["days"] == 3
    assert a["drawdown"] == pytest.approx(-0.5)
    assert a["total"] == pytest.approx((1 + 0.5 * (1 - FEE) / (1 + FEE)) / 1.5 - 1)
    assert a["opposite"] == 0 and a["excess"] == a["total"]
    assert b["ongoing"] and b["end"] == "5" and b["opposite"] == 0.5
    assert prod(1 + s["total"] for s in spans) == pytest.approx(rows[-1]["nav"])


def test_gap_and_missed_execution_do_not_move_the_position():
    _, spans = replay([1, 2, None, 4, 5], [(1, "A"), (2, "B")])
    assert len(spans) == 2 and spans[1]["side"] == "A" and spans[1]["gap"]
    assert all(spans[1][k] is None for k in ("total", "opposite", "excess", "drawdown"))
    assert holding_periods([], {}, "trend") == []


def test_staged_uses_real_cash_and_does_not_split_stop_or_half():
    rows, spans = replay([1, 1, 2, 2, 3, 4], [(1, "start"), (3, "stop"), (4, "half"), (5, "B")], "staged")
    assert [s["side"] for s in spans] == ["cash", "A", "B"]
    assert 0 < spans[1]["total"] < 0.02
    assert spans[-1]["ongoing"] and spans[-1]["days"] == 0
    assert prod(1 + s["total"] for s in spans) == pytest.approx(rows[-1]["nav"])


def test_every_preset_leg_has_an_exposure_label():
    assert set(STYLE_NAMES) == LONG_HISTORY
