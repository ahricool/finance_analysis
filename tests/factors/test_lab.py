import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from finance_analysis.factors.evaluation import combine, evaluate, search, standardize
from finance_analysis.factors.registry import Engine, Factor, REGISTRY, register
from finance_analysis.factors.simulation import simulate, targets


@pytest.fixture
def data():
    idx = pd.bdate_range("2024-01-01", periods=500)
    rng = np.random.default_rng(23)

    def random():
        return pd.DataFrame(rng.uniform(1, 2, (500, 8)), index=idx)

    c = random() + 10
    return dict(
        close=c,
        open=c - 0.1,
        high=c + 0.4,
        low=c - 0.4,
        volume=random(),
        amount=random()*1e8,
        eligible=c > 0,
        benchmark=random(),
        sector=random(),
        oi=random(),
        long_short_ratio=random(),
        taker_buy_ratio=random(),
        funding_rate=random(),
        funding_event=random(),
        taker_buy_turnover=random(),
    )


def test_incremental_cache_and_causality(data):
    for market in ["CN", "PERP"]:
        engine = Engine(market, {k: v.iloc[:70] for k, v in data.items()})
        keys = [k for k, s in REGISTRY.items() if market in s.markets]
        old = engine.batch(keys)
        engine.append({k: v.iloc[70:] for k, v in data.items()})
        for k in keys:
            out = engine.get(k)
            assert out.notna().any().any(), k
            pd.testing.assert_frame_equal(out.iloc[:70], old[k])
            pd.testing.assert_frame_equal(out, Engine(market, data).get(k))
        with pytest.raises(ValueError):
            engine.append(data)
    with pytest.raises(ValueError):
        engine.get("momentum", n=0)


def test_agent_extension_catches_future(data, monkeypatch):
    monkeypatch.setattr("finance_analysis.factors.registry.REGISTRY", REGISTRY.copy())
    f = Factor("future", "bad", "test", "shift", "negative control", ("close",), lambda d: d["close"].shift(-1))
    register(f)
    with pytest.raises(ValueError):
        register(f)
    with pytest.raises(AssertionError):
        Engine("CN", data).check("future", [60])


def test_label_purge_ties_cost_regime_and_time(data):
    o = data["open"]
    x = o.shift(-2) / o.shift(-1) - 1
    regimes = pd.Series("up", index=x.index)
    first = evaluate(x, o, horizons=[1], regimes=regimes)[0]
    assert first["rank_ic"] == first["ic"] == first["regimes"]["up"] == 1
    assert first["periods"] == len(o) - 2 and first["spread"] > first["net"]
    assert evaluate(x.iloc[:40], o.iloc[:40], horizons=[5])[0]["periods"] == 34
    assert evaluate(o * 0, o)[0]["rank_ic"] is None
    assert evaluate(x, o, horizons=[1], mode="time")[0]["rank_ic"] == 1
    assert evaluate(o.iloc[:1], o.iloc[:1])[0]["periods"] == 0


def test_composition_and_filter(data):
    o = data["open"]
    groups = o.copy()
    groups.iloc[:, :4] = 0
    groups.iloc[:, 4:] = 1
    assert np.allclose(standardize(o, groups).iloc[:, :4].sum(axis=1), 0)
    x = combine(data, {"open": 2, "close": -1}, condition=o > 11.5)
    assert x[o <= 11.5].isna().all().all()
    weights = targets(x, 2, entry=o > 11, exit=o > 11.8, exposure=0.5, environment=o[0] > 11.2)
    assert weights.sum(axis=1).max() <= 0.5 and not weights[o[0] <= 11.2].any().any()
    assert not search({"a": o, "b": o}, o)["trials"][0]["selected"]


def test_open_lag_suspension_terminal_cost():
    o = pd.DataFrame({"X": [1.0, 2.0, np.nan, 3.0]}, index=pd.date_range("2024-01-01", periods=4))
    target = o.fillna(0) * 0
    target.iloc[0] = 1
    r = simulate(target, o, o, "US", cost=0)
    assert r["total"] == 0.5 and r["blocked"] == r["stale"] == 1 and not r["remaining"]
    assert simulate(target, o, o, "US", cost=10)["total"] < 0.5


def test_failure_archived(tmp_path):
    from finance_analysis.factors.__main__ import execute

    with pytest.raises(FileNotFoundError):
        execute(Path("unavailable.csv"), "US", {}, tmp_path)
    assert "FileNotFoundError" in json.loads(next(tmp_path.glob("*.json")).read_text())["failure"]


def test_single_asset_time_states_and_round_trip(data):
    o = data["open"][[0]]
    m = evaluate(o, o, mode="time", horizons=[1], window=10)[0]
    assert m["spread"] is not None and m["net"] is not None
    # One observed cross section, then a gap. Buy and sell both legs exactly once.
    prices = data["open"].iloc[:5]
    x = prices.copy()
    x.iloc[1:] = np.nan
    stats = evaluate(x, prices, horizons=[1], cost=10)[0]
    assert stats["turnover"] == 4
    assert stats["spread"] - stats["net"] == pytest.approx(0.004)


def test_holdout_does_not_change_selection(data):
    from finance_analysis.factors.research import run
    from finance_analysis.market_review.trading_calendar import get_trading_days_between

    index = data["open"].index
    days = get_trading_days_between("us", index[0].date(), index[-1].date())
    raw = pd.DataFrame(
        {k: data[k].loc[pd.to_datetime(days)].stack() for k in ("open", "high", "low", "close", "volume")}
    )
    raw.index.names = ["date", "code"]
    raw = raw.reset_index()
    raw["code"] = raw.code.astype(str) + ".US"
    raw["market"] = "US"
    raw["market_regime"] = "NEUTRAL"
    raw["data_source"] = "test"
    raw["generated_at"] = raw.date.dt.strftime("%Y-%m-%dT22:00:00Z")
    plan = dict(start=str(days[15]), split=str(days[55]), keys=["absorption", "oversold", "downside"])
    expected = run(raw, "US", **plan)
    # Distort both outcomes and signals *after* the boundary.
    raw.loc[(raw.date >= pd.Timestamp(days[55])) & (raw.code == "0.US"), ["open", "high", "low", "close"]] *= 2
    updated = run(raw, "US", **plan)
    assert expected["correlation"] == updated["correlation"]
    assert [x["train"] for x in expected["items"]] == [x["train"] for x in updated["items"]]
    assert expected["items"][1]["test"] != updated["items"][1]["test"]
    raw.loc[0, "generated_at"] = "2025-01-01T22:00:00Z"
    with pytest.raises(ValueError, match="backfilled"):
        run(raw, "US", **plan)


def _observation(day, code, stamp, *, price=10, volume=1000):
    return {
        "date": day, "code": code, "market": "US" if code.endswith(".US") else "CN",
        "open": price, "high": price, "low": price, "close": price, "volume": volume,
        "market_regime": "NEUTRAL", "data_source": "test", "generated_at": stamp,
    }


@pytest.mark.parametrize("stamp", ["2026-09-18", "2026-09-18T15:00:00"])
def test_membership_requires_both_time_and_zone(stamp):
    from finance_analysis.factors.research import prepare

    raw = pd.DataFrame([_observation("2026-09-18", "600001.SH", stamp)])
    with pytest.raises(ValueError, match="explicit timezone"):
        prepare(raw, "CN")


@pytest.mark.parametrize("stamp", ["2026-09-18 08:00:00+00", "2026-09-18T08:00Z", "2026-09-18T16:00:00.123+08:00"])
def test_membership_accepts_aware_csv_timestamps(stamp):
    from finance_analysis.factors.research import prepare

    raw = pd.DataFrame([_observation("2026-09-18", "600001.SH", stamp)])
    frames, _, _ = prepare(raw, "CN")
    assert frames["eligible"].iloc[0, 0]


def test_zero_volume_open_blocks_execution_without_redistributing_the_order():
    from finance_analysis.factors.research import run

    days = pd.bdate_range("2026-09-14", periods=8)
    rows = []
    for i, day in enumerate(days):
        stamp = day.strftime("%Y-%m-%dT22:00Z")
        rows.append(_observation(day, "AAPL.US", stamp, price=11 if i >= 6 else 10, volume=0 if i == 5 else 1000))
        rows.append(_observation(day, "MSFT.US", stamp))
    result = run(
        pd.DataFrame(rows), "US", start=days[0], split=days[4], keys=["oversold"],
        horizons=[1], params={"oversold": {"n": 1}}, cost=0,
    )
    test = result["benchmark"]["test"]
    assert test["total"] == 0 and test["blocked"] == 1
    assert test["ledger"][1]["positions"] == 1
    assert test["ledger"][1]["turnover"] == 0.5
    metric = result["items"][0]["test"][0]
    assert metric["eligible"] == 3 and metric["paired"] == 2
