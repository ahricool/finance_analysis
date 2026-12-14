"""Account chart queries are private, environment-specific and independent of the newest snapshot."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.database.models.live_trade import LiveAccountSnapshot
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot
from finance_analysis.interfaces.api.deps import get_db, require_admin
from finance_analysis.interfaces.api.v1.endpoints import live_trade, paper_trade

START = datetime(2026, 6, 1, tzinfo=UTC)


def point(index, equity):
    return {"observed_at": START + timedelta(minutes=index), "payload": {"account": {"totalMarginBalance": equity}}}


@pytest.fixture
def account_app():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (PaperAccountSnapshot, LiveAccountSnapshot):
        model.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(insert(PaperAccountSnapshot), [point(i, str(i)) for i in range(1600)])
        conn.execute(insert(LiveAccountSnapshot), [point(0, "500"), point(1, None)])

    def session():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(paper_trade.router, prefix="/paper")
    app.include_router(live_trade.router, prefix="/live")
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[require_admin] = lambda: object()
    with TestClient(app) as client:
        yield client, engine
    engine.dispose()


def test_admin_and_bounds(account_app):
    client, _ = account_app
    bounds = {"start": "2026-06-01T08:00:00+08:00", "end": "2026-06-01T00:02:00Z"}
    response = client.get("/paper/equity", params=bounds)
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "total": 2,
        "points": [{"time": "2026-06-01T00:00:00Z", "equity": "0"}, {"time": "2026-06-01T00:01:00Z", "equity": "1"}],
    }
    assert [p["equity"] for p in client.get("/live/equity").json()["points"]] == ["500", None]
    assert client.get("/paper/equity").json()["total"] == 1600
    assert client.get("/paper/equity", params={"end": START.isoformat()}).json() == {"total": 0, "points": []}
    assert client.get("/paper/equity", params={"start": "2026-06-01T00:00"}).status_code == 422
    assert client.get("/paper/equity", params={**bounds, "start": bounds["end"]}).status_code == 422

    def deny():
        raise HTTPException(403)

    client.app.dependency_overrides[require_admin] = deny
    for env in ("live", "paper"):
        assert client.get(f"/{env}/equity").status_code == 403


def test_malformed_balances_are_gaps_and_do_not_hide_valid_history(account_app):
    client, engine = account_app
    values = ["N/A", "", "NaN", None, " -3.12 ", "1.1e-4", "0", "Infinity"]
    with engine.begin() as conn:
        conn.execute(insert(LiveAccountSnapshot), [point(i, value) for i, value in enumerate(values, 2)])
    data = client.get("/live/equity", params={"start": (START + timedelta(minutes=2)).isoformat()}).json()
    assert [p["equity"] for p in data["points"]] == [None, None, None, None, "-3.12", "1.1e-4", "0", None]


def test_long_range_preserves_extrema_endpoints_and_missing_values(account_app):
    client, engine = account_app
    exceptions = {17: "-12.35", 18: "101.45", 19: None, 9999: "25.41"}
    with engine.begin() as conn:
        conn.execute(insert(LiveAccountSnapshot), [point(i, exceptions.get(i, "90")) for i in range(2, 10000)])
    history = client.get("/live/equity").json()
    assert history["total"] == 10000
    points = history["points"]
    assert len(points) <= 3600
    assert points[0]["equity"] == "500"
    assert points[-1]["equity"] == "25.41"
    by_time = {datetime.fromisoformat(p["time"]): p["equity"] for p in points}
    assert list(by_time) == sorted(by_time)
    for index, equity in exceptions.items():
        assert by_time[START + timedelta(minutes=index)] == equity
