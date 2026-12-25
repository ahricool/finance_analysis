from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.crypto_strategy import dual_alpha_beta as dual, protection, turtle
from finance_analysis.crypto_strategy.catalog import CORR_SWING, TRADFI, TURTLE, config
from finance_analysis.crypto_strategy.flexible_leverage import flexible_leverage, rebalance_quantity
from finance_analysis.paper_trade.strategies.fa_core_multiscale import exit_profile


@pytest.mark.parametrize("side", [1, -1])
def test_dual_partial_and_lock_survive_replay(side):
    sym = "BTCUSDT"
    state = dual._init_sleeve_state(D(500))
    state["positions"][sym] = dict(
        qty=str(2 * side),
        flex_units=str(6 * side),
        entry="100",
        opened=MINUTE,
        r_px="5",
        peak_px="100",
        peak_bar=MINUTE,
        stop_px=str(100 - side * 10),
        stage=0,
        mark_px="100",
        leverage=3,
    )
    bar = dict(
        timestamp=2 * MINUTE,
        open=100,
        high=115 if side > 0 else 100,
        low=85 if side < 0 else 100,
        close=100 + side * 15,
        volume=1,
        turnover=100,
        closed=True,
    )
    args = (state, dual.ALPHA_SPEC, {sym: {"bars": [bar]}}, {}, {}, 3 * MINUTE, SimpleNamespace(realized=D(0)))
    fills = dual._advance_sleeve_stops_and_funding(*args)
    assert len(fills) == 1 and fills[0].reason == "PARTIAL_TP1" and fills[0].dq == D("-.6") * side
    assert not dual._advance_sleeve_stops_and_funding(*args)
    pos = state["positions"][sym]
    assert protection.protected(pos) and D(pos["entry"]) == 100
    assert D(pos["qty"]) == side * D("1.4") and D(pos["flex_units"]) == side * D("4.2")
    assert D(pos["stop_px"]) == 100 + side * D("1.25")
    assert rebalance_quantity(D(side), D(side * 2), D(100), allow_increase=False) == side


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("key,trigger,lock", [(CORR_SWING, 130, "16.5"), (TURTLE, 130, "3")])
def test_partial_scales_signed_units_once_and_ratchets(side, key, trigger, lock):
    account = SimpleNamespace(strategy=key, realized=D(0))
    profile = exit_profile(0.10, config(CORR_SWING), 100, signed_quantity=side)
    profile.update(anchor="100", entry_r="10", flex_units=str(30 * side))
    t = SimpleNamespace(
        symbol="BTCUSDT", opened=MINUTE, quantity=D(10 * side), entry=D(100), profile=profile, stage=0, performance={}
    )
    session = Mock()

    def tick(gain, now):
        assert not protection.monitor(session, account, t, key, {}, dict(price=100 + side * gain, timestamp=now), now)

    if key == CORR_SWING:
        tick(22, 2 * MINUTE)
        assert not session.add.called and D(t.profile["stop_price"]) == 100 + side * D("12.1")
    tick(trigger - 100, 3 * MINUTE)
    tick(trigger - 100, 4 * MINUTE)
    session.add.assert_called_once()
    assert t.quantity == 7 * side and D(t.profile["flex_units"]) == 21 * side
    assert t.profile["tp1_done"] and account.realized == 3 * (trigger - 100)
    assert D(t.profile["stop_price"]) == 100 + side * D(lock)
    if key == TURTLE:
        tick(50, 5 * MINUTE)
        assert D(t.profile["stop_price"]) == 100 + side * D("29.5")


def test_tradfi_cap_does_not_size_up():
    profile = exit_profile(0.06, config(TRADFI), 100, signed_quantity=1)
    assert D(profile["initial_stop"]) == D(".06") and D(profile["stop_price"]) == 94
    args = dict(score=0.45, threshold=0.45, risk_budget_sl=0.30)
    assert flexible_leverage("BTCUSDT", 0.06, sizing_distance=0.12, **args) == 2
    assert flexible_leverage("BTCUSDT", 0.06, **args) == 3


def test_funding_day_boundary_and_adverse_gap_first():
    day = DAY * 100
    rows = [dict(timestamp=t, rate=0.0002) for t in range(day - 8 * DAY, day, 8 * HOUR)]
    expected = turtle.funding_7d(rows, day)
    assert expected == pytest.approx(0.21915)
    assert (
        turtle.funding_7d(rows + [dict(timestamp=day, rate=-1), dict(timestamp=day + HOUR, rate=-1)], day) == expected
    )
    account = SimpleNamespace(strategy=TURTLE, realized=D(0))
    trade = SimpleNamespace(
        quantity=D(1), entry=D(100), opened=day, stage=0, profile=dict(stop_price="90", entry_r="5")
    )
    bar = dict(timestamp=day, open=80, low=75, high=140, close=120, volume=10, turnover=1200, closed=True)
    session = Mock()
    assert protection.monitor(session, account, trade, TURTLE, {"bars": [bar]}, None, day + MINUTE)
    assert trade.exit == 80 and account.realized == -20 and not session.add.called


@pytest.mark.parametrize("side", [1, -1])
def test_tradfi_first_replayed_bar_caps_legacy_stop(side):
    profile = exit_profile(0.06, config(TRADFI), 100, signed_quantity=side)
    profile.update(bar_stop=str(100 - side * 10), stop_price=str(100 - side * 10))
    trade = SimpleNamespace(quantity=D(side), entry=D(100), opened=MINUTE, stage=0, profile=profile)
    account = SimpleNamespace(strategy=TRADFI, realized=D(0))
    bar = dict(timestamp=MINUTE, open=100, low=93, high=107, close=100, volume=1, turnover=100, closed=True)
    assert protection.monitor(Mock(), account, trade, TRADFI, {"bars": [bar]}, None, 2 * MINUTE)
    assert trade.exit == 100 - side * 6 and account.realized == -6


@pytest.mark.parametrize("bar", [True, False])
def test_partial_records_trigger_quote_separately_from_processing_time(bar):
    account = SimpleNamespace(strategy=TURTLE, realized=D(0))
    trade = SimpleNamespace(
        symbol="BTCUSDT",
        opened=MINUTE,
        quantity=D(10),
        entry=D(100),
        stage=0,
        performance={},
        profile=dict(stop_price="90", entry_r="10"),
    )
    session = Mock()
    candle = dict(timestamp=MINUTE, open=100, low=99, high=131, close=130, volume=1, turnover=130, closed=True)
    snap = {"bars": [candle]} if bar else {}
    now = 3 * MINUTE
    quote = dict(price=130, timestamp=now - 123)
    assert not protection.monitor(session, account, trade, TURTLE, snap, quote, now)
    session.add.assert_called_once()
    fill = session.add.call_args.args[0]
    assert fill.reason == "PARTIAL_TP1" and fill.closed == trade.profile["tp1_time"] == now
    assert fill.profile["exit_quote_time"] == (2 * MINUTE - 1 if bar else quote["timestamp"])


def test_funding_empty_hourly_series(monkeypatch):
    monkeypatch.setattr(turtle, "_causal_annualized_funding_series", lambda *args: [])
    assert turtle.funding_7d([], 100 * DAY) == 0.0


def test_m27_cap_and_flexible_room():
    from finance_analysis.crypto_strategy.catalog import TP_FRACTION, TP, DUAL_ALPHA_BETA
    from finance_analysis.crypto_strategy.flexible_leverage import flexible_weight_scale
    from finance_analysis.crypto_strategy.execution import check_flexible_budget

    assert TP_FRACTION == .30
    from finance_analysis.crypto_strategy.evolution import AD402, M01, Y107
    from finance_analysis.crypto_strategy.orthogonal import FLOW, RV
    assert TP == {FLOW: (2.8, .30), RV: (2.5, .30), AD402: (2.5, .30), M01: (2, .30), Y107: (2.5, .30),
                  DUAL_ALPHA_BETA: (3, .25), CORR_SWING: (3, .25), TURTLE: (3, .30)}
    for side in (-1, 1):
        profile = exit_profile(.08, config(CORR_SWING), 100, signed_quantity=side)
        assert D(profile["stop_price"]) == 100 - 10*side
        assert D(profile["r_unit"]) == D(".08")
    assert flexible_weight_scale({"A": dict(weight="1", leverage=2)}, 4) == D(".78")
    account = dict(totalMarginBalance=100, availableBalance=100)
    check_flexible_budget(account, D(100), [], "A", 0, 1, 2, D(156), 4)
    with pytest.raises(ValueError, match="额度"):
        check_flexible_budget(account, D(100), [], "A", 0, 1, 2, D(157), 4)
