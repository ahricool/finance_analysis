from datetime import date, timedelta

import numpy as np
import pytest

from finance_analysis.stock_strategies.engine import _atr_multiple, advance, executable, initial_state
from finance_analysis.stock_strategies.features import DataNotReady, indicators
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, HISTORICAL_STRATEGIES, STRATEGIES, definition
from finance_analysis.stock_strategies.signals import decide
from finance_analysis.stock_strategies.us_raw import _ols, _path, budgets, raw_inputs_us

from .helpers import inputs
from .test_cn_raw import A, B, ETFS, STOCKS, bear, panel

START = date(2026, 12, 22)
SPECS = {s.family: s for s in (*HISTORICAL_STRATEGIES, *STRATEGIES, *ACTIVE_STRATEGIES)}


def test_active_metadata_and_historical_baseline():
    for market in ("CN", "US"):
        specs = [s for s in ACTIVE_STRATEGIES if market in s.markets]
        assert len(specs) == 4
        for spec in specs:
            description = spec.describe(market)
            assert description["metadata"]["strategy_key"] == spec.key
            assert f"{market.lower()}_daily_sync" in description["metadata"]["universe"]
            assert len(description["rules"]) >= 7
            if spec.key == "regression_dd20":
                assert spec == definition(spec.key, market, HISTORICAL_STRATEGIES)
            else:
                new = spec.risk_engine == "20261226"
                assert spec.observation_start == (date(2026, 12, 26) if new else START) and spec.raw_db
                source = ("2026-12-22-evolution-3markets" if market=="US" or spec.family=="r9x4_fuse"
                          else "2026-12-22-high-cagr-factors")
                if new:
                    source = "2026-12-26-orthogonal-high-cagr"
                assert description["metadata"]["research_round"] == source
                assert (
                    description["metadata"]["research_url"]
                    == f"https://data.ahri.cool/research/{source}/"
                )
    assert definition("cn_allmarket_p60_n5", "CN", HISTORICAL_STRATEGIES).version == "1"
    assert SPECS["allmarket"].version == "2"


def test_breadth_floor_entry_only_and_capacity_dual():
    data = panel(START)
    data.stocks = STOCKS[:5]
    for code in data.stocks[2:]:
        data.features[code]["ma50"] = 101
    state = initial_state()
    result = decide(SPECS["allmarket"], state, data)
    assert result["breadth"] == 0.4 and result["candidates"]
    data.features[B]["ma50"] = 101
    state["positions"][A] = dict(leg="stock", stop=80)
    state["breadth_bad"] = 1
    result = decide(SPECS["allmarket"], state, data)
    assert result["candidates"] == [] and result["exits"][A] == ["连续两日广度不足"]
    assert decide(SPECS["dual_s3"], state, data)["exits"][A]
    for family in ("dual20_tilt", "all20_bonus", "largecap_s2"):
        result = decide(SPECS[family], state, data)
        assert not result["market"]["stock_on"] and not result["market"]["force_on"]
        assert result["breadth_bad"] == 0 and result["exits"][A] == []
    data.features[B]["ma50"] = 80
    data.features[A]["liquidity"] = 99_999_999
    result = decide(SPECS["dual_s3"], initial_state(), data)
    assert [x["code"] for x in result["candidates"] if x["leg"] == "stock"] == [B]
    assert _atr_multiple(SPECS["dual_s3"], dict(leg="stock", peak=123, entry_price=100)) == 1.3
    assert _atr_multiple(SPECS["dual_s3"], dict(leg="park", peak=123, entry_price=100)) == 2.5


def test_core_ranks_minimum_holding_and_soft_exit():
    data = panel(START)
    data.csi800_codes = tuple(f"600{i:03d}.SH" for i in range(10))
    for i, c in enumerate(data.csi800_codes):
        data.features[c] = dict(data.features[A], max_ret60=i / 100, atr=1 + i, overnight10=0.01 * i, mom60=0.01 * i)
        data.instruments[c] = dict(name=c, type="STOCK")
    spec = SPECS["core"]
    candidates = decide(spec, initial_state(), data)["candidates"]
    assert len(candidates) == 10 and candidates[0]["score"] == 2 and candidates[-1]["score"] == 1
    # A partial row must not change any percentile, even for its finite factors.
    data.csi800_codes += (A,)
    data.features[A].update(max_ret60=-1, overnight10=np.nan, ma200=60)
    del data.features[data.benchmark]
    assert decide(spec, initial_state(), data)["candidates"] == candidates
    state = initial_state()
    state["positions"][A] = dict(leg="stock", held_sessions=19)
    data.features[A]["ma200"] = np.inf
    assert not decide(spec, state, data)["exits"][A]
    state["positions"][A]["held_sessions"] = 20
    assert decide(spec, state, data)["exits"][A]
    state["positions"][A]["held_sessions"] = 1
    data.features[A]["ma200"] = 110
    assert decide(spec, state, data)["exits"][A]


def test_wheel_defensive_r2_and_next_open():
    data = panel(START)
    data.etf_regime = "RISK_OFF"
    for i, c in enumerate(ETFS):
        data.features[c].update(return20=0.05)
        data.trends[40][c].update(weighted_r2=0.45 if i == 0 else 0.449)
    spec = SPECS["wheel"]
    state, _ = advance(spec, initial_state(), data, START)
    assert [r["code"] for r in state["plan"]["candidates"]] == [ETFS[0]]
    state, _ = advance(spec, state, panel(data.next_day), START)
    assert state["positions"][ETFS[0]]["quantity"] == 5000
    assert _atr_multiple(spec, dict(leg="stock", peak=120, entry_price=100)) == 1.2


def us_panel(day=START):
    data = inputs(day, {c: (100, 100) for c in ("A.US", "B.US", "CTVA.US", "SPY.US", "GLD.US")})
    data.safe_etfs = ("GLD.US", "LQD.US", "TLT.US")
    data.nasdaq100_codes = ("A.US", "B.US", "CTVA.US")
    data.trends = {
        60: {"A.US": 300, "B.US": 100, "CTVA.US": 400},
        126: {c: dict(residual=score, quality=(score, score, score)) for c, score in [("A.US", 2), ("B.US", 1)]},
    }
    for f in data.features.values():
        f.update(vol60=0.18, returns=np.linspace(-0.01, 0.01, 126))
    return data


@pytest.mark.parametrize("family", ["ndx", "residual", "quality"])
def test_us_replenishment_confirmation_and_safe_parking(family):
    spec = SPECS[family]
    data = us_panel()
    data.next_day = START + timedelta(days=6)
    state, _ = advance(spec, initial_state(), data, START)
    assert [c["code"] for c in state["plan"]["candidates"]] == ["A.US", "B.US"]
    tomorrow = us_panel(data.next_day)
    for prices in tomorrow.prices.values():
        prices[START.isoformat()] = 100
    tomorrow.features["A.US"].update(close=99, ma100=101, atr=99)
    state, _ = advance(spec, state, tomorrow, START)
    assert state["positions"]["A.US"]["quantity"] == pytest.approx(
        1e4 / spec.slots * (0.9 if family == "residual" else 1.0)
    )
    assert ("B.US" in state["positions"]) == (family == "ndx")
    assert bool(state["plan"]["exits"]["A.US"]) == (family != "ndx")
    tomorrow.features["SPY.US"]["ma200"] = 120
    state["macro_bad"] = 1
    risk = decide(spec, state, tomorrow)
    assert risk["market"]["regime"] == "RISK_OFF" and risk["exits"]["A.US"]
    assert [x["code"] for x in risk["candidates"]] == ["GLD.US"]
    assert budgets(spec, risk["candidates"], 2, 1000, 1000) == [980]
    tomorrow.features.pop("GLD.US")
    assert not decide(spec, state, tomorrow)["candidates"]


def test_us_prefix_and_inverse_atr_caps():
    data = us_panel()
    for index, code in enumerate(data.features):
        rows = []
        for i in range(261):
            price = 100 * np.exp(0.001 * i + 0.02 * np.sin(i * (0.3 + index * 0.04)))
            rows.append(dict(date=i, open=price, high=price + 1, low=price - 1, close=price, amount=5e7, volume=1e6))
        feature = indicators(rows, range(260), raw_db=True)
        rows[-1]["close"] = 1e8
        np.testing.assert_array_equal(feature["returns"], indicators(rows, range(260), raw_db=True)["returns"])
        data.features[code] = feature
    scores = raw_inputs_us(data).trends
    assert sum(scores[60].values()) == 600
    assert all(np.isfinite(r["residual"]) for r in scores[126].values())
    batch = [dict(leg="stock", atr=atr, signal_close=100, vt_scale=1.0) for atr in (1, 10, 20)]
    np.testing.assert_allclose(budgets(SPECS["quality"], batch, 8, 800, 1000), [145, 100, 55])


def test_legacy_launch_is_only_the_baseline_for_each_days_independent_scope(repository):
    from finance_analysis.database.repositories.stock_strategies import restore_scope, scope_delta

    legacy = {"hash": "original", "instruments": {B: {"name": "旧成员"}}, "stocks": [B]}
    legacy["extended_hash"] = "old"
    repository.launch(START, "CN", lambda: legacy)
    current = dict(stocks=[A], instruments={A: {"name": "新成员"}}, csi800=[A], hash="new")
    assert restore_scope(legacy, scope_delta(legacy, current)) == current
    assert repository.launch(START, "CN", lambda: pytest.fail("immutable launch"))[1] == legacy


def test_us_path_aligns_trailing_ranges_and_requires_thirty_returns():
    closes = np.arange(100.0, 161.0)
    high, low = closes[-35:] + 1, closes[-35:] - 1
    expected = _path(dict(closes=closes[-36:], ranges=(high, low)))
    assert expected > 0
    assert _path(dict(closes=closes, ranges=(high, low))) == expected
    assert _path(dict(closes=closes[-36:], ranges=(closes + 1, closes - 1))) == expected
    assert _path(dict(closes=closes[-30:], ranges=(high, low))) == 0
    assert _path(dict(closes=closes, ranges=([], []))) == 0


@pytest.mark.parametrize("field", ["log126", "returns", "spy", "mom126"])
@pytest.mark.parametrize("incomplete", [True, False], ids=["short", "nonfinite"])
def test_us_ols_rejects_incomplete_windows(field, incomplete):
    r = np.linspace(-0.01, 0.01, 126)
    f = dict(log126=np.linspace(4, 5, 126), returns=r.copy(), spy=r.copy(), mom126=0.3)
    if field == "mom126":
        f[field] = None if incomplete else np.inf
    elif incomplete:
        f[field] = f[field][1:]
    else:
        f[field][20] = np.nan
    result = _ols(f, f["spy"])
    assert np.isnan(result["residual"]) and np.isnan(result["quality"]).all()


def test_us_correlation_uses_overlapping_tail_for_short_incumbent_history():
    data = us_panel()
    state = initial_state()
    state["positions"]["B.US"] = dict(leg="stock")
    data.features["B.US"]["returns"] = data.features["B.US"]["returns"][-25:]
    del data.trends[126]["B.US"]
    result = decide(SPECS["quality"], state, data)
    assert result["candidates"][0]["conflicts"] == ["B.US"]


def test_us_quality_excludes_incomplete_rows_before_percentile_ranks():
    data = us_panel()
    data.trends[126]["B.US"]["quality"] = (np.nan, 99, 99)
    data.breadth_codes += ("CTVA.US",)  # No 126-day score.
    result = decide(SPECS["quality"], initial_state(), data)
    assert [(c["code"], c["score"]) for c in result["candidates"]] == [("A.US", 100)]


@pytest.mark.parametrize(
    "field,value",
    [
        ("ma200", -np.inf),
        ("ma100", None),
        ("max_return", -np.inf),
        ("liquidity", np.inf),
        ("mom126", np.inf),
        ("vol60", np.inf),
        ("residual", np.inf),
    ],
)
def test_us_residual_excludes_invalid_factors_and_defaults_missing_vol_target(field, value):
    data = us_panel()
    data.features[data.benchmark]["vol20"] = np.inf
    row = data.trends[126]["B.US"] if field == "residual" else data.features["B.US"]
    row[field] = value
    result = decide(SPECS["residual"], initial_state(), data)
    assert [(c["code"], c["vt_scale"]) for c in result["candidates"]] == [("A.US", 1.0)]


@pytest.mark.parametrize("missing_bar", [True, False], ids=["bar", "average"])
def test_us_missing_price_signal_preserves_confirmation_and_park(missing_bar):
    data = us_panel()
    state = initial_state()
    pos = state["positions"]["A.US"] = dict(leg="stock", ma100_below=1)
    state["positions"]["GLD.US"] = dict(leg="park")
    for code, field in (("A.US", "ma100"), ("GLD.US", "ma50")):
        if missing_bar:
            data.features[code]["valid"] = False
        else:
            data.features[code][field] = np.inf
    assert decide(SPECS["ndx"], state, data)["exits"] == {"A.US": [], "GLD.US": []}
    assert pos["ma100_below"] == 1
    data.features["A.US"].update(valid=True, ma100=101)
    assert decide(SPECS["ndx"], state, data)["exits"]["A.US"] == ["连续2日低于MA100"]
    # A scheduled switch back to stocks remains independent of the missing park signal.
    assert decide(SPECS["quality"], state, data)["exits"]["GLD.US"]


@pytest.mark.parametrize("field,value", [("ma50", -np.inf), ("mom60", np.inf), ("vol60", None)])
def test_us_park_requires_finite_inputs(field, value):
    data = us_panel()
    data.features[data.benchmark]["ma200"] = 110
    data.features["GLD.US"][field] = value
    assert not decide(SPECS["residual"], initial_state(), data)["candidates"]


@pytest.mark.parametrize("field", ["benchmark", "valid", "ma200", "mom126", "score"])
def test_wheel_requires_benchmark_and_context(field):
    data = panel(START)
    if field == "benchmark":
        del data.features[data.benchmark]
    elif field == "score":
        data.regimes[20]["score"] = np.nan
    else:
        data.features[data.benchmark][field] = False if field == "valid" else np.inf
    with pytest.raises(DataNotReady, match="等待ETF轮动基准及市场环境完整日线"):
        decide(SPECS["wheel"], initial_state(), data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("liquidity", np.inf),
        ("ma20", -np.inf),
        ("ma50", -np.inf),
        ("return20", np.inf),
    ],
)
def test_wheel_filters_invalid_candidates_and_checks_exit_signals_independently(field, value):
    data = panel(START)
    candidate, held, force = ETFS[:3]
    data.features[candidate].update(return20=0.1)
    data.features[candidate][field] = value
    state = initial_state()
    state["positions"][held] = dict(leg="stock", held_sessions=1)
    state["positions"][force] = dict(leg="force")
    data.features[held]["low20"] = np.inf
    data.features[force].update(force=np.inf, ema50=None)
    result = decide(SPECS["wheel"], state, data)
    assert not result["candidates"] and result["exits"] == {held: [], force: []}
    data.features[force]["ema50"] = 101
    assert decide(SPECS["wheel"], state, data)["exits"][force]


def test_cn_breadth_keeps_missing_ma50_out_of_numerator_only():
    data = panel(START)
    data.features[A]["ma50"] = -np.inf
    result = decide(SPECS["allmarket"], initial_state(), data)
    assert result["breadth_denominator"] == len(STOCKS)
    assert result["breadth"] == (len(STOCKS) - 1) / len(STOCKS)


def test_active_roster_excludes_retired_families_and_projects_rules():
    assert [s.family for s in ACTIVE_STRATEGIES] == [
        "dual20_tilt", "allmarket", "idio_beta_mh", "amihud_idio_60",
        "capitulation_mr", "mainboard10_lowvol", "non_ndx_gap_drift", "non_ndx_pullback_barbell",
    ]
    for family in ("dual_s3", "core", "wheel", "ndx", "residual", "quality"):
        assert SPECS[family] in HISTORICAL_STRATEGIES and SPECS[family] not in ACTIVE_STRATEGIES
        spec = SPECS[family]
        assert definition(spec.key, spec.markets[0], STRATEGIES) is spec
        assert definition(spec.key, spec.markets[0], ACTIVE_STRATEGIES) is None
    for family in ("dual20_tilt", "all20_bonus", "largecap_s2"):
        spec = SPECS[family]
        rules = {r["key"]: r["text"] for r in spec.describe("CN")["rules"]}
        assert "连续两日广度" not in rules["exit"]
        assert ("1.3" in rules["stop_loss"]) == (family != "all20_bonus")
        assert ("中位数" in rules["entry"]) == (family != "largecap_s2")
        assert spec.atr == (3.0 if family == "all20_bonus" else 2.5)
        for peak, multiple in [(113, 1.8), (123, 1.3)]:
            position = dict(leg="stock", peak=peak, entry_price=100)
            assert _atr_multiple(spec, position) == (3.0 if family == "all20_bonus" else multiple)
        assert ("65%" in rules["sizing"]) == (family != "largecap_s2")


@pytest.mark.parametrize("family,hold,first", [("dual20_tilt", 5, .65), ("all20_bonus", 5, .65), ("largecap_s2", 5, .5)])
def test_new_cn_preemption_and_weights(family, hold, first):
    from finance_analysis.stock_strategies.cn_raw import PARK_MIN_HOLD, preempt
    from .test_cn_raw import MAIN

    spec = SPECS[family]
    data = panel(START)
    if family == "largecap_s2":
        assert not decide(spec, initial_state(), data)["candidates"]
        for c in STOCKS:
            data.features[c].update(liquidity=150e6, median_amount=0)
            data.trends[60][c]["weighted_r2"] = 0.8 if c == A else 0.1
            data.trends[40][c]["trend_score"] = 0
    state, _ = advance(spec, initial_state(), data, START)
    queue = state["plan"]["candidates"]
    assert queue[0]["score"] == {"dual20_tilt": 73.5, "all20_bonus": 83.5, "largecap_s2": 76}[family]
    assert (MAIN in [r["code"] for r in queue]) == (family != "dual20_tilt")
    state, _ = advance(spec, state, panel(data.next_day), START)
    assert state["positions"][A]["quantity"] == (5000 if family=="largecap_s2" else int(10000 * first / 1.001))
    assert PARK_MIN_HOLD[family] == hold
    for age in (4, 5):
        pos = {ETFS[0]: dict(leg="park", held_sessions=age, opened_date=START.isoformat())}
        exits = {ETFS[0]: []}
        data.rotation[ETFS[0]]["overheated"] = True
        result = decide(spec, dict(initial_state(), positions=pos), data)
        assert bool(result["exits"][ETFS[0]]) == (age >= hold)
        preempt(pos, exits, queue, 2)
        assert exits[ETFS[0]] == ["防御ETF让位给强势股票"]


@pytest.mark.parametrize("family", ["resid_reg", "ndx_p60_s4", "high52_reg"])
def test_us_daily_rank_paused_park_and_risk(family):
    spec = SPECS[family]
    data = us_panel()
    data.trends["path"] = {"A.US": 90, "B.US": 70}
    for i, c in enumerate(data.stocks):
        data.features[c].update(reg126_r2=.4-i*.1, high52w_prox=.95-i*.2, atr=2+i)
    state = initial_state()
    picks = decide(spec, state, data)["candidates"]
    assert [p["code"] for p in picks] == ["A.US", "B.US"]
    expected = {
        "resid_reg": [1.0, 0.5],
        "ndx_p60_s4": [0.75 * 300 / 400 + 0.25 * 0.5, 0.75 * 100 / 400 + 0.25],
        "high52_reg": [0.95 * 0.4 * 0.9, 0.75 * 0.3 * 0.7],
    }
    assert [p["score"] for p in picks] == pytest.approx(expected[family])
    batch = [dict(p, signal_close=100) for p in picks]
    np.testing.assert_allclose(budgets(spec, batch, 2, 1000, 1000), [600, 400])
    state["pause_remaining"] = 15
    assert [p["code"] for p in decide(spec, state, data)["candidates"]] == ["GLD.US"]
    state["pause_remaining"] = 0
    data.features["A.US"]["max_return"] = .2
    assert [p["code"] for p in decide(spec, state, data)["candidates"]] == ["B.US"]
    state["positions"]["A.US"] = dict(leg="stock")
    data.features["A.US"].update(close=69, ma100=70)
    assert bool(decide(spec, state, data)["exits"]["A.US"]) == (family != "ndx_p60_s4")
    assert decide(spec, state, data)["exits"]["A.US"]


def test_us_percentiles_precede_liquidity_ma_and_index_screens():
    data = us_panel()
    data.stocks += ("C.US", "D.US", "CTVA.US")
    data.features["A.US"].update(reg126_r2=-0.1, vol60=0.01, atr=2, liquidity=5e6)
    data.features["B.US"].update(reg126_r2=0.4, atr=3, ma100=100)
    data.features["C.US"] = dict(data.features["A.US"], reg126_r2=0.3, atr=1, liquidity=4e6)
    data.features["D.US"] = dict(data.features["A.US"], reg126_r2=0.2, atr=4, ma200=np.nan)
    data.trends[126]["C.US"] = dict(residual=3)
    data.trends[126]["D.US"] = dict(residual=np.nan)
    for family, score in [
        ("resid_reg", 0.75 * 2 / 3 + 0.25 * 1 / 4),
        ("ndx_p60_s4", 0.75 * 300 / 400 + 0.25 * 2 / 4),
    ]:
        picks = decide(SPECS[family], initial_state(), data)["candidates"]
        assert [p["code"] for p in picks] == ["A.US"]
        assert picks[0]["score"] == pytest.approx(score)
        data.features["A.US"]["ma200"] = 100
        assert not decide(SPECS[family], initial_state(), data)["candidates"]
        data.features["A.US"]["ma200"] = 60


def test_high52_uses_intraday_high_and_requires_ma200_history_only():
    rows = [dict(date=i, open=100, close=100, high=101, low=99, volume=1e6, amount=1e7) for i in range(253)]
    rows[0]["high"], rows[1]["high"] = 200, 125
    assert indicators(rows, range(253), raw_db=True)["high52w_prox"] == pytest.approx(0.8)
    data = us_panel()
    data.trends["path"] = {"A.US": 75, "B.US": 90}
    for c in data.stocks:
        data.features[c].update(high52w_prox=0.8, reg126_r2=0.5, ma200=110, liquidity=1e7)
    data.features["B.US"]["liquidity"] -= 1
    picks = decide(SPECS["high52_reg"], initial_state(), data)["candidates"]
    assert [p["code"] for p in picks] == ["A.US"] and picks[0]["score"] == pytest.approx(0.3)
    data.features["A.US"]["ma200"] = np.nan
    assert not decide(SPECS["high52_reg"], initial_state(), data)["candidates"]


@pytest.mark.parametrize("family", ["resid_reg", "high52_reg", "ndx_p60_s4"])
def test_daily_refill_and_independent_review_calendar(family):
    data = us_panel()
    data.trends["path"] = {"A.US": 75}
    data.features["A.US"].update(high52w_prox=0.8, reg126_r2=0.5)
    spec = SPECS[family]
    state = initial_state()
    state["positions"]["Z.US"] = dict(leg="stock")
    assert decide(spec, state, data)["candidates"]
    weekly = family == "ndx_p60_s4"
    for data.month_end, data.next_day in [(False, START + timedelta(days=6)), (True, START + timedelta(days=1))]:
        exits = decide(spec, state, data)["exits"]["Z.US"]
        assert exits == ([f"跌出前{10 if weekly else 5}名"] if weekly != data.month_end else [])


def test_research_liquidity_and_limit_buffer_apply_to_both_legs():
    data = panel(START)
    data.features[A]["raw_adv20"] = np.nan
    data.features[B]["high"] = 119.7
    assert not decide(SPECS["dual20_tilt"], initial_state(), data)["candidates"]
    assert decide(SPECS["dual_s3"], initial_state(), data)["candidates"][0]["code"] == A
    bear(data)
    fund = ETFS[0]
    data.features[fund]["high"] = 109.7
    data.features[ETFS[1]]["raw_adv20"] = 1e8 - 1
    candidates = decide(SPECS["all20_bonus"], initial_state(), data)["candidates"]
    assert candidates and not set(ETFS[:2]).intersection(item["code"] for item in candidates)
    for code, gap in [(A, 19.7), (fund, 9.7)]:
        for side, sign in [("BUY", 1), ("SELL", -1)]:
            data.features[code]["open"] = 100 + sign * gap
            assert not executable(data, code, side, strict=True)
            data.features[code]["open"] -= sign * 0.01
            assert executable(data, code, side, strict=True)


def test_park_atr_exit_precedes_minimum_hold():
    spec = SPECS["all20_bonus"]
    data = bear(panel(START))
    state, _ = advance(spec, initial_state(), data, START)
    tomorrow = bear(panel(data.next_day))
    tomorrow.features[ETFS[0]]["close"] = 87
    state, _ = advance(spec, state, tomorrow, START)
    assert state["positions"][ETFS[0]]["held_sessions"] == 1
    assert state["plan"]["exits"][ETFS[0]] == ["收盘跌破此前ATR跟踪线"]
