import hashlib
import math
from decimal import Decimal as D
from pathlib import Path

import pytest

from finance_analysis.crypto_strategy.catalog import CATALOG, CORR_SWING, DUAL_ALPHA_BETA, FLEX_GROSS_CAP, TRADFI, TURTLE
from finance_analysis.crypto_strategy.flexible_leverage import drawdown_brake, flexible_leverage, safety_ceiling, turtle_leverage
from finance_analysis.crypto_strategy.tradfi_trend_recovery import features
from finance_analysis.contracts.metrics import HOUR
from finance_analysis.paper_trade.strategies.fa_core_multiscale import WRAPPER_MULT


@pytest.mark.parametrize("key,size,fixed,flex,dd,h2", [
    (DUAL_ALPHA_BETA, 10, 49.49357801099645, 333.5825796201089, 27.395780473741414, 67.9227312820442),
    (CORR_SWING, 10, 52.70633482160121, 110.07618845967238, 29.85763393416294, -1.096696002468689),
    (TURTLE, 5, 71.40559475622108, 229.898801120246, 27.79743728826506, 50.83247344528989),
    (TRADFI, 10, 104.90054328502958, 679.5398152708293, 23.828478086009486, 79.72418996078636),
])
def test_v3_catalog(key, size, fixed, flex, dd, h2):
    preset = CATALOG[key]
    pool = preset["declared_symbols"]
    assert isinstance(pool, tuple) and len(pool) == len(set(pool)) == size
    assert len(WRAPPER_MULT) == 26 and set(pool).isdisjoint(WRAPPER_MULT)
    metrics = preset["research"]
    assert metrics["fixed_1x_cagr_pct"] == fixed
    assert metrics["cagr_pct"] == metrics["flexible_cagr_pct"] == flex
    assert metrics["max_dd_pct"] == metrics["flexible_max_dd_pct"] == dd
    assert metrics["flexible_liquidations"] == 0 and metrics["h2_oos_flexible_return_pct"] == h2
    for mode, windows in metrics["windows_3_5_10d"].items():
        assert set(windows) == {"3", "5", "10"}
        assert metrics["historical_max_dd_pct"][mode] >= metrics[mode + "_max_dd_pct"]
        for window in windows.values():
            assert window["rolling"]["count"] > 0
            for dist in ("return_pct", "max_dd_pct"):
                rolling = window["rolling"][dist]
                assert rolling["min"] <= rolling["median"] <= rolling["max"]


def test_v3_receipt_and_winner_parameters():
    from finance_analysis.crypto_strategy import catalog
    receipt = Path(catalog.__file__).with_name("research_v2.json")
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    assert digest == "fa70e6025c2985f7d616b423f768415bf060644b0dbd265b41c8e0822677c45b"
    assert FLEX_GROSS_CAP == {DUAL_ALPHA_BETA: 4.5, CORR_SWING: 5.5, TURTLE: 3.5, TRADFI: 2.8,
                              catalog.orthogonal.FLOW: 4.4, catalog.orthogonal.RV: 4.6,
                              catalog.AD402: 3.8, catalog.M01: 4.6, catalog.Y107: 3.6, catalog.SOXL_SQBOX: 5.0}
    for key, budget, mode in ((DUAL_ALPHA_BETA, .52, "B"), (CORR_SWING, .50, "B"),
                              (TURTLE, .34, "A"), (TRADFI, .33, "A")):
        start, full = (.04, .16) if key in (TRADFI,TURTLE) else (.05, .20 if key==CORR_SWING else .25)
        cfg = catalog.config(key)
        assert cfg["leverage_parameters"] == dict(risk_budget_sl=budget, brake_start=start, brake_full=full, brake_floor=.25, margin_room=.78)
        assert cfg["version"] == ("4" if key == TURTLE else "3")
        assert cfg["adjust_mode"] == mode
        for dd, expected in [(0, 1), (start, 1), ((start + full) / 2, .625), (full, .25), (.5, .25)]:
            assert drawdown_brake(dd, start, full) == pytest.approx(expected)


@pytest.mark.parametrize("overrides,expected", [
    ({}, 4), ({"score": .95}, 8), ({"aligned": .15}, 5), ({"aligned": -.15}, 3),
    ({"correlation": .4}, 6), ({"correlation": 5}, 2), ({"correlation": .1}, 4),
    ({"extension": -2, "max_ext": 2}, 3), ({"extension": 20, "max_ext": 2}, 3),
    ({"drawdown": .22}, 1), ({"distance": .025}, 8), ({"exchange_max_leverage": 2}, 2),
])
def test_a3_confidence_and_inverse_stop(overrides, expected):
    kwargs = {"distance": .05, "score": .4, "threshold": .4, "risk_budget_sl": .30, **overrides}
    assert flexible_leverage("BTCUSDT", **kwargs) == expected


def test_liquidation_ceiling_symbol_limit_and_turtle_stages():
    for d in (.023, .11, .48, 1.):
        assert flexible_leverage("BTCUSDT", d, score=1., threshold=.2, risk_budget_sl=2.) == min(
            20, math.floor(.95/(2*d)), math.floor(1/(.01*(1+2*d)+2*d+.001)))
    for d in (0, -1, math.nan, math.inf):
        assert flexible_leverage("BTCUSDT", d, score=1., threshold=.2) == safety_ceiling(d) == 0
    assert flexible_leverage("MUUSDT", .001, score=1., threshold=.2) == 10
    assert flexible_leverage("BTCUSDT", .001, score=.2, threshold=.2, risk_budget_sl=.04) == 3
    def turtle(**kwargs):
        return turtle_leverage("BTCUSDT", .01, channel_strength=3.6, drawdown=0., **kwargs)
    assert turtle() == 20
    assert turtle(basis_distance=.20) == 2
    assert turtle(basis_distance=.5) == 0
    assert turtle(sizing_distance=.10) == 3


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


@pytest.mark.parametrize("sign", [1, -1])
def test_dual_sleeves_adopt_safe_common_setting_preserve_peer_units_and_respect_band(sign):
    from finance_analysis.crypto_strategy.dual_alpha_beta import _adjust_sleeve, flexible_sleeve_positions
    symbol = "QQQUSDT"
    mark = D(100)
    # A new sleeve with a lower setting joins the peer. The peer's basis independently caps both at 4×.
    stop = 99 if sign == 1 else 101
    basis = 110 if sign == 1 else 91
    peer = {"qty": str(sign * 2), "entry": str(basis), "mark_px": "100", "stop_px": str(stop), "leverage": 8}
    new = dict(peer, qty=str(sign), entry="100", leverage=0)
    sleeves = {"alpha": {"initial_cap": "1000", "realized": "0", "positions": {symbol: peer}},
               "beta": {"initial_cap": "1000", "realized": "0", "positions": {symbol: new}}}
    quotes = {symbol: {"price": str(mark)}}
    _adjust_sleeve(sleeves, "beta", symbol, mark, 6, D(sign), quotes)
    level = safety_ceiling(sign * (basis - stop) / basis)
    assert new["leverage"] == peer["leverage"] == level
    assert D(peer["flex_units"]) == 16 * sign
    assert D(new["flex_units"]) == level * sign
    margin, _, protective_stop, shared = flexible_sleeve_positions(sleeves)[symbol]
    assert margin * shared == (16 + level) * sign and protective_stop == stop
    for drift, expected_ratio in [(".1499", "1"), (".15", "1.15")]:
        target = D(sign) * (1 + D(drift))
        _adjust_sleeve(sleeves, "beta", symbol, mark, level, target, quotes)
        assert D(new["flex_units"]) == level * sign * D(expected_ratio)
    units = D(new["flex_units"])
    _adjust_sleeve(sleeves, "beta", symbol, mark, 2, units / 2, quotes)
    assert D(new["flex_units"]) == units and D(peer["flex_units"]) == sign * 16
    assert peer["leverage"] == new["leverage"] == 2


def test_dual_repricing_cannot_spend_collateral_on_offsetting_sleeves():
    from finance_analysis.crypto_strategy.dual_alpha_beta import _adjust_sleeve
    symbol = "QQQUSDT"
    held = {"qty": "1", "entry": "100", "mark_px": "100", "stop_px": "99", "leverage": 10, "flex_units": "4"}
    new = dict(held, qty="-1", stop_px="101", leverage=0, flex_units="0")
    sleeves = {"alpha": {"initial_cap": "50", "realized": "0", "positions": {symbol: held}},
               "beta": {"initial_cap": "100", "realized": "0", "positions": {symbol: new}}}
    _adjust_sleeve(sleeves, "beta", symbol, D(100), 2, D(-1), {symbol: {"price": "100"}})
    assert held["leverage"] == 10 and new["flex_units"] == "0"
