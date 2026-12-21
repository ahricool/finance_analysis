from datetime import date, timedelta

import numpy as np
import pytest

from finance_analysis.stock_strategies.engine import _atr_multiple, advance, initial_state
from finance_analysis.stock_strategies.features import DataNotReady, indicators
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, HISTORICAL_STRATEGIES, definition
from finance_analysis.stock_strategies.signals import decide
from finance_analysis.stock_strategies.us_raw import _ols, _path, budgets, raw_inputs_us

from .helpers import inputs
from .test_cn_raw import A, B, ETFS, STOCKS, panel

START = date(2026, 12, 22)
SPECS = {s.family: s for s in ACTIVE_STRATEGIES}


def test_active_metadata_and_historical_baseline():
    for market in ("CN", "US"):
        specs = [s for s in ACTIVE_STRATEGIES if market in s.markets]
        assert len(specs) == 4
        for spec in specs:
            description = spec.describe(market)
            assert description["metadata"]["strategy_key"] == spec.key
            assert len(description["rules"]) >= 7
            if spec.key == "regression_dd20":
                assert spec == definition(spec.key, market, HISTORICAL_STRATEGIES)
            else:
                assert spec.observation_start == START and spec.raw_db
                assert description["metadata"]["research_round"] == "2026-12-21-three-markets-4x3"
                assert (
                    description["metadata"]["research_url"]
                    == "https://data.ahri.cool/research/2026-12-21-three-markets-4x3/"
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
    assert result["candidates"] == [] and result["exits"][A] == []
    assert decide(SPECS["dual_s3"], state, data)["exits"][A]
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


def test_legacy_membership_extended_once_under_launch_lock(repository):
    from types import SimpleNamespace
    from finance_analysis.stock_strategies.inputs import InputLoader

    row = SimpleNamespace(code=A, name="样本", instrument_type="STOCK", listing_status="ACTIVE")
    resolver = SimpleNamespace(resolve_universe=lambda key: [row])
    loader = InputLoader(repository=repository, resolver=resolver)
    legacy = {"hash": "original", "instruments": {}, "stocks": [B]}
    repository.launch(START, "CN", lambda: legacy)
    _, frozen = repository.launch(START, "CN", lambda: None, extend=loader.extend_frozen)
    assert frozen["hash"] == "original" and frozen["csi800"] == [A] and frozen["stocks"] == [B]
    resolver.resolve_universe = lambda key: pytest.fail("membership must remain frozen")
    assert repository.launch(START, "CN", lambda: None, extend=loader.extend_frozen)[1] == frozen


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
