"""LEAD15 frozen policies, closed-hour scoring and protection boundaries."""

from decimal import Decimal as D

import numpy as np
import pytest

from finance_analysis.crypto_strategy import catalog, evolution, protection
from finance_analysis.crypto_strategy.evolution import AD402, M01, Y107, HOUR
from finance_analysis.crypto_strategy.flexible_leverage import flexible_weight_scale
from finance_analysis.paper_trade.strategies import fa_core_multiscale as core


@pytest.mark.parametrize(
    "key,n,slot,sl,cap,tp,budget,full,gross,room",
    [
        (AD402, 3, 0.42, 2.8, 0.075, 2.5, 0.38, 0.14, 3.8, 0.74),
        (M01, 3, 0.50, 2.6, 0.070, 2.0, 0.50, 0.17, 4.6, 0.76),
        (Y107, 4, 0.42, 2.4, 0.065, 2.5, 0.36, 0.14, 3.6, 0.76),
    ],
)
def test_parameters_and_protection(key, n, slot, sl, cap, tp, budget, full, gross, room):
    assert list(catalog.ACTIVE_CATALOG) == [
        AD402, catalog.TRADFI, M01, Y107, catalog.orthogonal.FLOW, catalog.orthogonal.RV, catalog.SOXL_SQBOX
    ]
    cfg = catalog.config(key)
    assert len(cfg["declared_symbols"]) == 15
    assert cfg["eval_minutes"] == 480 and cfg["cooldown_minutes"] == 720
    assert cfg["top_k"] == n and cfg["max_slot_weight"] == slot
    assert cfg["hold_th"] == -0.18 and cfg["incumbent_bonus"] == 0.30
    assert cfg["open_close_only"] and cfg["adjust_mode"] == "A"
    assert cfg["sizing_multiple"] == 2 and float(cfg["sl_r"]) == sl
    assert cfg["leverage_parameters"] == dict(
        risk_budget_sl=budget, brake_start=0.04, brake_full=full, brake_floor=0.25, margin_room=room
    )
    assert catalog.FLEX_GROSS_CAP[key] == gross
    assert flexible_weight_scale({"BTCUSDT": dict(weight="1", leverage=2)}, gross, room) == D(str(room))
    for side in (1, -1):
        p = core.exit_profile(0.05, cfg, 100, signed_quantity=side)
        assert core.valid_profile(p, risk_bounds=cfg["risk_bounds"])
        assert float(p["stop_price"]) == pytest.approx(100 - side * 100 * cap)
        price = 100 + side * D(str(tp)) * 5
        assert protection.partial_price(key, side, D(100), D(5), price) == (price, 100 + side * D("1.5"))
    assert catalog.TP_FRACTION == 0.3 and catalog.EVOLUTION_GIVEBACK == (3.2, 0.4, 0.5)


@pytest.mark.parametrize("key", [AD402, M01, Y107])
def test_hourly_scores_exclude_future_candles_and_funding(key):
    symbols = catalog.LEAD15[:3]
    snaps = {}
    for j, symbol in enumerate(symbols):
        bars = []
        for i in range(550):
            p = 100 * np.exp((i - 500) * 0.004 * (1 if j != 1 else -1) + 0.002 * np.sin(i * 0.2 + j))
            bars.append(
                dict(timestamp=i * HOUR, open=p, high=p * 1.001, low=p * 0.999, close=p, volume=100, turnover=p * 100)
            )
        snaps[symbol] = dict(hourly=bars, funding_history=[dict(timestamp=100 * HOUR, rate=0.00001)])
    end = 550 * HOUR
    before = evolution.score(key, snaps, end, symbols)
    assert len(before) == 3 and all(r["r_unit"] > 0 and len(r["z_ret"]) == 336 for r in before)
    assert before[0]["hold_score"] > 0 > before[1]["hold_score"]
    for snap in snaps.values():
        snap["hourly"].append(dict(timestamp=end, open=1, high=2, low=1, close=2, turnover=100))
        snap["funding_history"].append(dict(timestamp=end, rate=1))
    assert evolution.score(key, snaps, end, symbols) == before
    assert evolution.score(key, snaps, 300 * HOUR, symbols) == []
    levels = {}
    chosen = core.select_portfolio({r["symbol"]: r for r in before}, {}, catalog.config(key), leverages=levels, end=end)
    expected = {
        AD402: ({"BTCUSDT": 6, "ETHUSDT": 2}, [1.15, -1.15, 1.093235209161591]),
        M01: ({"BTCUSDT": 6, "SOLUSDT": 6}, [1.15, -0.8803323322921663, 1.15]),
        Y107: ({"BTCUSDT": 6, "ETHUSDT": 1}, [1.15, -1.15, 1.15]),
    }
    assert set(chosen) == set(levels)
    assert levels == expected[key][0]
    assert [r["entry_score"] for r in before] == pytest.approx(expected[key][1])
    # An expensive long carry suppresses fresh longs without changing hold scores.
    for snap in snaps.values():
        snap["funding_history"][0]["rate"] = .01
    costly = evolution.score(key, snaps, end, symbols)
    assert costly[0]["entry_score"] == 0 and costly[1]["entry_score"] < 0
    assert [r["hold_score"] for r in costly] == [r["hold_score"] for r in before]
