from importlib.resources import files

import numpy as np
import pandas as pd
import pytest

from finance_analysis.factors.registry import Engine, REGISTRY
from finance_analysis.interfaces.api.v1.schemas.factors import Record
from finance_analysis.performance.service import catalog


@pytest.mark.parametrize("market,count", [("CN", 31), ("US", 32), ("PERP", 24)])
def test_frozen_record_and_prefixes(market, count):
    payload = files("finance_analysis.factors").joinpath(f"round_{market}.json").read_bytes()
    record = Record.model_validate_json(payload)
    assert len(payload) < 800000 and record.market == market
    result = record.result
    required = {
        "CN": {"neg_ret3", "neg_intra_20", "neg_ols_resid_10", "log_amihud_20", "omi_20", "neg_clv_5"},
        "US": {"log_amihud_actual_20", "gap_up_drift_20", "pullback_dd20", "cat_surge_hold_20"},
        "PERP": {"taker_ofi", "net_carry_sharpe", "crowd_pressure"},
    }
    assert required[market] <= set(record.plan.keys)
    for factor in record.catalog:
        assert tuple(factor.strategies) == REGISTRY[factor.key].strategies
    assert result.correlation.keys == record.plan.keys and len(result.items) == count
    assert all(len(b.ledger) > 100 and b.ledger[0].nav == 1 for b in result.benchmark.values())
    assert record.plan.horizons == ([1, 3, 5] if market == "PERP" else [1, 5, 10, 20])
    rng = np.random.default_rng(72)
    c = pd.DataFrame(np.exp(rng.normal(0, 0.02, (550, 3)).cumsum(axis=0)))
    frames = dict(
        close=c,
        high=c * 1.05,
        low=c * 0.95,
        open=c * 0.99,
        volume=c * 100,
        amount=c * 2e8,
        benchmark=c.iloc[:, [0, 0, 0]].set_axis(c.columns, axis=1),
        eligible=c > 0,
        taker_buy_ratio=c * 0.45,
        funding_rate=c * 0.001,
        funding_event=c * 0.00001,
        taker_buy_turnover=c * 9e7,
    )
    engine = Engine(market, frames)
    links = {f"{s['market']}/{s['key']}": {f["key"] for f in s["factors"]} for s in catalog()}
    for item in result.items:
        for metrics in [item.train, item.test]:
            assert all(0 < len(m.curve) <= 120 and m.paired > 0 and m.rank_ic is not None for m in metrics)
        key = item.key
        assert set(REGISTRY[key].strategies) == {s for s in links if key in links[s]}
        engine.check(key, [1, 55, 160, 275, 480])
        assert engine.get(key).notna().any().any()
    changed = {k: v.copy() for k, v in frames.items()}
    for frame in changed.values():
        if frame.dtypes.iloc[0] != bool:
            frame.iloc[400:] *= 1.5
    perturbed = Engine(market, changed)
    for key in required[market]:
        pd.testing.assert_frame_equal(engine.get(key).iloc[:400], perturbed.get(key).iloc[:400], check_exact=True)
    partial = Engine(market, {k: v.iloc[:275] for k, v in frames.items()})
    partial.batch(record.plan.keys)
    partial.append({k: v.iloc[275:] for k, v in frames.items()})
    for key in record.plan.keys:
        pd.testing.assert_frame_equal(engine.get(key), partial.get(key))


def test_us_atr_direction_and_intraday_high_match_frozen_catalog():
    record = Record.model_validate_json(files("finance_analysis.factors").joinpath("round_US.json").read_bytes())
    catalog = {item.key: item for item in record.catalog}
    close = pd.DataFrame({"A.US": [100.0] * 252})
    high = close + 1
    high.iloc[0, 0] = 125
    engine = Engine("US", dict(close=close, high=high, low=close - 1))
    assert engine.get("atr_pct").iloc[-1, 0] == pytest.approx(0.02)
    assert engine.get("high52w_prox").iloc[-1, 0] == pytest.approx(0.8)
    assert catalog["atr_pct"].name == "ATR百分比波动率"
    assert catalog["atr_pct"].formula == "ATR14 / C"
    assert catalog["atr_pct"].description == "14日ATR占收盘价比例，美股实证与高动量领涨正相关"
    assert catalog["high52w_prox"].formula == "C / max_252(H)"
    assert tuple(catalog["high52w_prox"].inputs) == ("close", "high")
    atr = next(item for item in record.result.items if item.key == "atr_pct")
    assert round(atr.test[-1].rank_ic, 4) == 0.0376
    assert round(atr.test[-1].net * 10000, 1) == 166.8
