from datetime import date, timedelta
from math import log, sqrt, tanh
from statistics import stdev
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from finance_analysis.interfaces.api.v1.endpoints import style_ratios as api
from finance_analysis.style_ratios import data, rotation
from finance_analysis.style_ratios.risk_appetite import aggregate, component, composite
from finance_analysis.style_ratios.rotation_config import BENCHMARK, WEIGHTS, validate


def path(q):
    return rotation.trajectory(q, [1] * len(q), range(len(q)))


@pytest.mark.parametrize(
    "q,zone,x",
    [
        ([2] * 71, "boundary", 100),
        ([1] * 70 + [1.10], "leading", 110),
        ([1] * 70 + [0.90], "lagging", 90),
        ([1] * 60 + [1.2] + [1] * 9 + [1.05], "weakening", None),
        ([1] * 60 + [0.8] + [1] * 9 + [0.95], "improving", None),
    ],
)
def test_trajectory(q, zone, x):
    points = path(q)
    assert all(p["x"] is p["y"] is p["zone"] is None for p in points[:70])
    last = points[-1]
    assert last["zone"] == zone
    if x:
        assert (last["x"], last["y"]) == pytest.approx((x, x))
    assert path(q + [1e8])[:-1] == points
    scaled = path([v * 12 for v in q])[-1]
    for key in ("x", "y"):
        assert last[key] == pytest.approx(scaled[key])
    assert rotation.quadrant(100 + 5e-10, 105) == "boundary"


def test_streak_gap_and_lags():
    q = [1] * 76 + [None] + [1] * 71
    p = path(q)
    assert p[75]["duration"] == 6 and p[75]["dx"] == 0
    assert p[76]["previous"] == "boundary" and p[76]["last_valid"] == 75
    assert not any(r["zone"] for r in p[76:-1])
    assert p[-1]["duration"] == 1 and p[-1]["previous"] is None
    rows = list(component(q, 1))
    assert rows[60]["score"] is None and rows[61]["score"] == 50
    assert rows[137]["score"] is None and rows[138]["score"] == 50


def test_volatility_sign_and_future():
    q = [1] * 61 + [1.01]
    result = list(component(q, 1))
    score = result[-1]["score"]
    assert score == pytest.approx(86.40, abs=0.02)
    assert list(component(q, -1))[-1]["score"] == pytest.approx(100 - score)
    assert list(component([v * 7 for v in q], 1))[-1]["score"] == pytest.approx(score)
    assert list(component(q + [1e9], 1))[:-1] == result


def test_thresholds_and_config():
    rows = [dict(score=i) for i in (80, 60, 40, 20, None)]
    assert aggregate([20, 20, 20, 10, 30], rows)[0]["score"] == pytest.approx(54.285714)
    assert rows[-1]["effective"] == 0 and rows[-1]["contribution"] is None
    assert aggregate([20, 20, 20, 9, 31], rows)[0]["score"] is None
    rows[3]["score"] = None
    assert aggregate([25, 25, 25, 10, 15], rows)[0]["reason"] == "count"
    assert all(r["effective"] is r["contribution"] is None for r in rows)
    for score, state in zip(
        [0, 20, 40, 60, 80, 100], ["strong_defense", "defense", "neutral", "attack", "strong_attack", "strong_attack"]
    ):
        assert aggregate([25] * 4, [dict(score=score) for _ in range(4)])[0]["state"] == state
    for m, weights in WEIGHTS.items():
        validate(m, weights)
        for bad in [
            weights[:-1],
            weights + weights[:1],
            [("missing", 1, 100)],
            [(weights[0][0], 0, 100)],
            [(weights[0][0], 1, 0)],
            [(WEIGHTS["US" if m == "CN" else "CN"][0][0], 1, 100)],
        ]:
            with pytest.raises(ValueError):
                validate(m, bad)


@pytest.mark.parametrize(
    "market,scores",
    [
        ("CN", [49, 16, 36, 2, 21, 31, 3, 18]),
        ("US", [31, 6, 6, None, 12, 29, 43]),
    ],
)
def test_exact_boundary_with_unequal_weights(market, scores):
    weights = [pct for _, _, pct in WEIGHTS[market]]
    rows = [dict(score=s) for s in scores]
    day, _ = aggregate(weights, rows)
    assert day["score"] == 20 and day["state"] == "defense"
    assert sum(row["contribution"] or 0 for row in rows) == pytest.approx(-30)
    rows[0]["score"] -= 1e-8
    below, _ = aggregate(weights, rows)
    assert below["score"] < 20 and below["state"] == "strong_defense"


def test_variable_volatility_matches_independent_sample():
    q = [1 + (i % 9) / 100 + i / 1000 for i in range(98)]
    prices = q[-62:-1]
    sigma = stdev(log(b / a) for a, b in zip(prices, prices[1:]))
    z = (0.6 * log(q[-1] / q[-21]) / sqrt(20) + 0.4 * log(q[-1] / q[-61]) / sqrt(60)) / sigma
    assert list(component(q, 1))[-1]["score"] == pytest.approx(50 + 50 * tanh(z / 2))


def test_reweight_and_difference():
    series = [[dict(score=s) for _ in range(6)] for s in (80, 60, 40, 20, 90, 30)]
    series[4][0]["score"] = series[5][5]["score"] = None
    risk = composite([20, 20, 20, 10, 20, 10], series)
    assert risk[-1]["changed5"] and not risk[0]["changed5"]
    assert all(c[0]["delta5"] is None for c in series)
    assert sum(c[-1]["delta5"] for c in series) == pytest.approx(risk[-1]["delta5"])
    assert sum(c[-1]["contribution"] or 0 for c in series) == pytest.approx(risk[-1]["score"] - 50)
    assert series[4][-1]["weight_delta"] > 0 > series[5][-1]["weight_delta"]


@pytest.fixture
def market_api(monkeypatch):
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(400)]
    days = [d for d in days if d.weekday() < 5 and d != date(2025, 12, 25)]
    prices = {}

    def load(s, m, codes, end):
        sessions = [d for d in days if d <= end]
        values = {c: prices.setdefault(c, dict.fromkeys(days, 1.0)) for c in codes}
        legs = {c: dict(code=c, name="测试", first=None, last=None, gaps=0, source="fixture") for c in codes}
        return sessions, None, values, legs

    batch = Mock(side_effect=load)
    monkeypatch.setattr(data, "load", batch)
    monkeypatch.setattr(data, "target", lambda m, as_of: as_of or days[-1])
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_db] = object
    client = TestClient(app)
    assert client.get("/rotation?market=CN").status_code == 401
    app.dependency_overrides[api.require_current_user] = lambda: SimpleNamespace(id=1)
    return client, batch, prices, days


@pytest.mark.parametrize("m,n", [("CN", 9), ("US", 16)])
def test_readonly_market_window_and_missing(m, n, market_api):
    client, batch, prices, days = market_api
    url = "/rotation?market=" + m
    for extra in ("&window=2d", "&uid=2", "&codes=X", "&weights=1", "&as_of=2000-01-01"):
        assert client.get(url + extra).status_code == 422
    assert client.get("/rotation?market=HK").status_code == 422
    response = client.get(url + "&window=3m")
    assert "no-store" in response.headers["cache-control"]
    batch.assert_called_once()
    short = response.json()
    assert len(short["assets"]) == n and short["meta"]["offset"] == 19
    assert short["risk"]["score"][-1] == 50 and short["assets"][0]["duration"][0] > 1
    assert len(batch.call_args.args[2]) == n + 1
    whole = client.get(url + "&window=all").json()
    assert whole["meta"]["data_version"] == short["meta"]["data_version"]
    assert whole["assets"][0]["duration"][-len(short["sessions"]) :] == short["assets"][0]["duration"]
    prices[BENCHMARK[m]].pop(days[-1])
    missing = client.get(url).json()
    assert all(a["zone"][-1] is None for a in missing["assets"])
    assert missing["risk"]["benchmark20"][-1] is None
    assert missing["risk"]["score"][-1] == (50 if m == "US" else None)
    assert missing["meta"]["data_version"] != whole["meta"]["data_version"]
    prices[BENCHMARK[m]][days[-1]] = 1.0
    if m == "CN":
        prices["515080.SH"][days[-1]] = 1.1
        assert client.get(url).json()["components"][-1]["score"][-1] < 50
    past = client.get(url + "&window=all&as_of=" + str(days[-2])).json()
    assert past["risk"]["score"] == whole["risk"]["score"][:-1]
    for p in prices.values():
        p.clear()
    empty = client.get(url).json()
    assert not any(empty["risk"]["count"]) and empty["meta"]["last_valid"] is None
    assert empty["assets"][0]["reason"][-1] == "both"


def test_revision_and_as_of_are_session_aligned(market_api):
    client, _, prices, days = market_api
    url = "/rotation?market=US&window=3m"
    prior = url + "&as_of=" + str(days[-2])
    before = client.get(prior).json()
    latest = client.get(url).json()
    prices["QQQ.US"][days[-1]] = 1.1
    revised = client.get(url).json()
    assert revised["meta"]["data_version"] != latest["meta"]["data_version"]
    assert revised["risk"]["score"][-1] != latest["risk"]["score"][-1]
    assert revised["assets"][0]["zone"][-1] == "leading"
    assert client.get(prior).json() == before
    prices["SPY.US"].pop(days[-6])
    missing = client.get(url).json()
    assert missing["risk"]["coverage"][-1] == 0.7
    assert missing["risk"]["score"][-1] is not None
    assert missing["assets"][0]["last_valid"][-1] == str(days[-7])
    assert missing["assets"][0]["x"][-1] is None
    assert missing["assets"][0]["own"][-1] == pytest.approx(0.1)


def test_db_only_filters(monkeypatch):
    days = [date(2025, 1, i) for i in (2, 3, 6, 7)]
    bars = [SimpleNamespace(trade_date=d, close=c, volume=v) for d, c, v in zip(days, [1, 0, 1, 1], [1, 1, 0, 1])]
    read = Mock(return_value=SimpleNamespace(data={"SPY.US": bars}))
    monkeypatch.setattr(data, "MarketDataService", lambda: SimpleNamespace(get_daily_bars=read))
    monkeypatch.setattr(data.repo, "etf_sources", lambda *a: [])
    monkeypatch.setattr(data.InstrumentRepository, "names_in_session", lambda *a: {})
    _, _, values, _ = data.load(None, "US", {"SPY.US"}, days[-1])
    assert values["SPY.US"] == {days[0]: 1, days[-1]: 1}
    assert read.call_args.kwargs == dict(adjustment="forward", source_policy="db_only")
