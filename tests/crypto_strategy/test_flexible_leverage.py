import math

import pytest

from finance_analysis.crypto_strategy.catalog import CATALOG, CORR_SWING, DUAL_ALPHA_BETA, FLEX_GROSS_CAP, TRADFI, TURTLE
from finance_analysis.crypto_strategy.flexible_leverage import drawdown_brake, flexible_leverage, safety_ceiling, turtle_leverage
from finance_analysis.crypto_strategy.tradfi_trend_recovery import features
from finance_analysis.contracts.metrics import HOUR
from finance_analysis.paper_trade.strategies.fa_core_multiscale import WRAPPER_MULT


@pytest.mark.parametrize("key,size,fixed,flex,dd", [
    (DUAL_ALPHA_BETA, 10, 74.0084104261211, 138.25350408969737, 21.921974951816193),
    (CORR_SWING, 15, 25.22960026597836, 32.95270344176655, 32.62722897308185),
    (TURTLE, 5, 85.34176256813612, 109.44863258731124, 28.99755202352966),
    (TRADFI, 10, 108.05089335782827, 495.357873236547, 26.443768784610366),
])
def test_v2_catalog(key, size, fixed, flex, dd):
    preset = CATALOG[key]
    pool = preset["declared_symbols"]
    assert isinstance(pool, tuple) and len(pool) == len(set(pool)) == size
    assert len(WRAPPER_MULT) == 26 and set(pool).isdisjoint(WRAPPER_MULT)
    metrics = preset["research"]
    assert metrics["fixed_1x_cagr_pct"] == fixed
    assert metrics["cagr_pct"] == metrics["flexible_cagr_pct"] == flex
    assert metrics["max_dd_pct"] == metrics["flexible_max_dd_pct"] == dd
    assert metrics["flexible_liquidations"] == 0 and metrics["h2_oos_flexible_return_pct"] > 0
    for mode, windows in metrics["windows_3_5_10d"].items():
        assert set(windows) == {"3", "5", "10"}
        assert metrics["historical_max_dd_pct"][mode] >= metrics[mode + "_max_dd_pct"]
        for window in windows.values():
            assert window["rolling"]["count"] > 0
            for dist in ("return_pct", "max_dd_pct"):
                rolling = window["rolling"][dist]
                assert rolling["min"] <= rolling["median"] <= rolling["max"]


def test_option2_gross_caps():
    assert FLEX_GROSS_CAP == {DUAL_ALPHA_BETA: 2, CORR_SWING: 4, TURTLE: 2, TRADFI: 2}


@pytest.mark.parametrize("drawdown,multiplier", [(0., 1.), (.10, 1.), (.18, .60), (.25, .25), (.40, .25)])
def test_option2_drawdown_brake(drawdown, multiplier):
    assert drawdown_brake(drawdown) == pytest.approx(multiplier)


def test_frozen_leverage_factors_and_both_liquidation_guards():
    inputs = dict(score=.95, threshold=.4, correlation=1., aligned=.2, normalized_returns=[.5]*24, drawdown=0.)
    assert flexible_leverage("QQQUSDT", .01, **inputs) == 19
    assert flexible_leverage("BTCUSDT", .01, **inputs) == 5
    assert flexible_leverage("XAUUSDT", .01, strength=3., **inputs) == 20
    assert flexible_leverage("MUUSDT", .01, strength=3., **inputs) == 10
    assert flexible_leverage("QQQUSDT", .01, **{**inputs, "correlation": 2}) == 10
    assert flexible_leverage("QQQUSDT", .01, **{**inputs, "drawdown": .18}) == 12
    assert flexible_leverage("QQQUSDT", .01, exchange_max_leverage=4, **inputs) == 4
    for d in (.023, .11, .48, 1.):
        level = flexible_leverage("QQQUSDT", d, strength=10., **inputs)
        assert level == min(20, math.floor(.95/(2*d)), math.floor(1/(.01*(1+2*d)+2*d+.001)))
    assert safety_ceiling(0) == safety_ceiling(math.nan) == 0
    assert [turtle_leverage("BTCUSDT", .01, unit=u, channel_strength=4., drawdown=0.) for u in (1, 2, 3)] == [1, 2, 3]
    assert turtle_leverage("BTCUSDT", .01, unit=3, channel_strength=4., drawdown=0., basis_distance=.5) == 0


@pytest.mark.parametrize("side", [1, -1])
def test_tradfi_recovery_requires_recent_pullback_and_closed_hours(side):
    logs = [4. + side * i * .001 for i in range(160)]
    def candles(series):
        rows = []
        for i, log in enumerate(series):
            price = math.exp(log)
            rows.append(dict(timestamp=i*HOUR, open=price, high=price*1.001, low=price*.999,
                             close=price, volume=10., turnover=10.*price))
        return rows
    end = 160*HOUR
    assert not features("QQQUSDT", candles(logs), end)["allow_entry"]
    logs[-5:-2] = [logs[-1] - side*.055]*3
    rows = candles(logs)
    signal = features("QQQUSDT", rows, end)
    assert signal["allow_entry"] and signal["entry_score"] * side > .4
    assert .007 <= signal["r_unit"] <= .13
    assert features("QQQUSDT", candles(logs + [logs[-1]+2.]), end) == signal
    assert features("QQQUSDT", rows[:-1], end) is None
    assert features("SOXLUSDT", rows, end) is None


def test_dual_sleeves_only_net_compatible_flexible_orders():
    from finance_analysis.crypto_strategy.dual_alpha_beta import flexible_sleeve_positions
    first = {"qty": "3", "mark_px": "100", "stop_px": "95", "leverage": 8}
    second = {**first, "qty": "-1", "stop_px": "105", "leverage": 0}
    sleeves = {"alpha": {"positions": {"QQQUSDT": first}}, "beta": {"positions": {"QQQUSDT": second}}}
    assert flexible_sleeve_positions(sleeves)["QQQUSDT"] == (3, 100, 95, 8)
    second["leverage"] = 8
    assert flexible_sleeve_positions(sleeves)["QQQUSDT"] == (2, 100, 95, 8)
    second["qty"] = "-3"
    assert flexible_sleeve_positions(sleeves) == {}
