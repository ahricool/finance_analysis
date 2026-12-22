"""Causal signal inputs, portfolio ranking and persisted TradFi risk profiles."""
import math

import pytest

from finance_analysis.contracts.metrics import HOUR
from finance_analysis.crypto_strategy.catalog import TRADFI, config
from finance_analysis.crypto_strategy.tradfi_trend_recovery import features
from finance_analysis.paper_trade.strategies import fa_core_multiscale as core

END = 160 * HOUR


def _candles(logs):
    return [
        dict(timestamp=i * HOUR, open=p, high=p, low=p, close=p, turnover=p)
        for i, p in enumerate(map(math.exp, logs))
    ]


def _hours(slope=.001, pullback_age=4):
    logs = [4 + slope * i for i in range(160)]
    logs[-1 - pullback_age] = logs[-1] - 55 * slope
    return _candles(logs)


@pytest.mark.parametrize("symbol", ["BTCUSDT", "SOXLUSDT"])
def test_only_declared_symbols_score(symbol):
    assert features(symbol, _hours(), END) is None


def test_requires_history_and_traded_last_completed_hour():
    hours = _hours()
    assert features("QQQUSDT", hours[-48:], END) is not None
    assert features("QQQUSDT", hours[-47:], END) is None
    assert features("QQQUSDT", hours[:-1], END) is None
    hours[-1]["turnover"] = 0
    assert features("QQQUSDT", hours, END) is None


def test_requires_36_valid_differences_in_last_72_hours():
    hours = _hours()
    # A contiguous 35-hour gap removes 36 differences, including the first return after it.
    for bar in hours[-65:-30]:
        bar["turnover"] = 0
    assert features("QQQUSDT", hours, END) is not None
    hours[-30]["turnover"] = 0
    assert features("QQQUSDT", hours, END) is None


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("slope,risk", [(.0001, .007), (.004, .13)])
def test_signed_recovery_score_and_clamped_risk(side, slope, risk):
    signal = features("QQQUSDT", _hours(side * slope, pullback_age=6), END)
    assert signal["allow_entry"] and signal["r_unit"] == risk
    quality = side * signal["hold_score"]
    assert quality > .20
    assert signal["entry_score"] == pytest.approx(side * (.40 + .30 * min(2, quality)))
    assert signal["peer"] == 0.


def test_entry_score_saturates_while_hold_score_remains_uncapped():
    # Established trend, ten-hour pullback, four-hour recovery.
    logs = [3.9] * 80 + [4.] * 66
    logs.extend(4 - .0015 * i for i in range(1, 11))
    logs.extend(4 - .00375 * i for i in range(3, -1, -1))
    signal = features("QQQUSDT", _candles(logs), END)
    assert signal["hold_score"] > 2 and signal["entry_score"] == 1.


@pytest.mark.parametrize("reason", ["weak", "old", "flat_momentum", "wrong_momentum", "gap"])
def test_failed_recovery_still_scores_incumbent(reason):
    hours = _hours(.00001 if reason == "weak" else .001, pullback_age=7 if reason == "old" else 4)
    if reason in ("flat_momentum", "wrong_momentum"):
        price = hours[-1]["close"] * (1 if reason == "flat_momentum" else 1.001)
        hours[-4].update(open=price, high=price, low=price, close=price)
    if reason == "gap":
        hours[-2]["turnover"] = 0
    signal = features("QQQUSDT", hours, END)
    assert signal["allow_entry"] is False and signal["entry_score"] == 0.
    if reason == "weak":
        assert 0 < signal["hold_score"] <= .20
    else:
        assert signal["hold_score"] > .20


@pytest.mark.parametrize("factor", [2, 8])
def test_split_adjustment_matches_continuous_history_and_ignores_future(factor):
    hours = _hours()
    # The first post-split open is on the prior adjusted close.
    hours[-24].update(open=hours[-25]["close"], low=hours[-25]["close"])
    expected = features("NVDAUSDT", hours, END)
    for bar in hours[:-24]:
        for field in ("open", "high", "low", "close"):
            bar[field] *= factor
    hours.append(dict(timestamp=END, open=1, high=1, low=1, close=1, turnover=1))
    assert features("NVDAUSDT", hours, END) == expected


@pytest.mark.parametrize("risk", [.005, .007, .0085, .0099, .01, .011, .125, .13, .15])
def test_legacy_profiles_survive_narrower_entry_bounds(risk):
    profile = core.exit_profile(risk, {"risk_bounds": (.005, .15)}, 100)
    assert core.valid_profile(profile)
    for bounds in ((.012, .12), (.007, .13)):
        assert core.valid_profile(profile, risk_bounds=bounds)


@pytest.mark.parametrize("risk", [.004, .16])
def test_profile_accepts_explicit_wider_entry_bounds(risk):
    bounds = (.004, .16)
    profile = core.exit_profile(risk, {"risk_bounds": bounds}, 100)
    assert not core.valid_profile(profile)
    assert core.valid_profile(profile, risk_bounds=bounds)


@pytest.mark.parametrize("value", [0, -.01, .001, .5, "NaN", "Infinity", "-Infinity", "bad", None])
def test_invalid_risk_is_rejected(value):
    settings = config(TRADFI)
    profile = core.exit_profile(.007, settings, 100)
    assert not core.valid_profile(dict(profile, r_unit=value), risk_bounds=settings["risk_bounds"])


@pytest.mark.parametrize("key", [
    "r_unit", "initial_stop", "tier1_trigger", "tier1_lock", "tier2_trigger", "trail_dist",
])
def test_incomplete_or_nonfinite_profile_is_rejected(key):
    profile = core.exit_profile(.007, config(TRADFI), 100)
    profile.pop(key)
    assert not core.valid_profile(profile)
    profile[key] = "NaN"
    assert not core.valid_profile(profile)


def test_top_two_rank_by_absolute_entry_score_with_incumbent_bonus():
    settings = config(TRADFI)
    assert (settings["top_k"], settings["incumbent_bonus"], settings["hold_th"]) == (2, .20, -.10)
    scored = {}
    for symbol, hold in (("QQQUSDT", .50), ("SPYUSDT", -.90), ("XAUUSDT", 1.2)):
        signal = features(symbol, _hours(), END)
        scored[symbol] = dict(signal, hold_score=hold, entry_score=math.copysign(.40 + .30 * abs(hold), hold))
    targets = core.select_portfolio(scored, {}, settings)
    assert set(targets) == {"XAUUSDT", "SPYUSDT"} and targets["SPYUSDT"] < 0
    # 0.50 + 0.20 beats the short's 0.67 even without another recovery.
    scored["QQQUSDT"].update(allow_entry=False, entry_score=0.)
    assert set(core.select_portfolio(scored, {"QQQUSDT": 1}, settings)) == {"XAUUSDT", "QQQUSDT"}


@pytest.mark.parametrize("symbol,cap", [
    ("NVDAUSDT", 10), ("MUUSDT", 10), ("SNDKUSDT", 10), ("SKHYNIXUSDT", 10),
    ("SPYUSDT", 20), ("QQQUSDT", 20), ("XAUUSDT", 20),
])
def test_mode_a_leverage_with_neutral_consensus_and_early_brake(symbol, cap):
    settings = config(TRADFI)
    assert settings["adjust_mode"] == "A"
    assert settings["leverage_parameters"] == dict(margin_room=.78, risk_budget_sl=.33, brake_start=.04, brake_full=.16, brake_floor=.25)
    signal = features(symbol, _hours(.0001), END)
    assert signal["peer"] == 0 and signal["r_unit"] == .007
    for drawdown, brake in ((.04, 1), (.10, .625), (.16, .25)):
        levels = {}
        core.select_portfolio({symbol: signal}, {}, settings, leverages=levels, drawdown=drawdown)
        confidence = .65 + .95 * (signal["entry_score"] - .35) / .55
        assert levels[symbol] == min(cap, round(.33 / .014 * confidence * brake))
