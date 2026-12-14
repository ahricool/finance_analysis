"""Read-only strategy periods, independently for Paper and Live."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.crypto_strategy.catalog import DUAL_ALPHA_BETA
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveExchangeRecord
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot, PaperExchangeRecord
from finance_analysis.interfaces.api.deps import get_db, require_admin
from finance_analysis.interfaces.api.v1.endpoints import live_trade, paper_trade

START = datetime(2026, 6, 1, tzinfo=UTC)


def at(hours):
    return START + timedelta(hours=hours)


def period(env, start, end=None, initial=100, final=None):
    return CryptoStrategyPeriod(
        environment=env, strategy=DUAL_ALPHA_BETA, actor_id=1, started_at=at(start), start_equity=initial,
        ended_at=at(end) if end is not None else None, end_equity=final,
    )


def point(time, equity, model=PaperAccountSnapshot, **extra):
    return model(observed_at=at(time), payload={"account": {"totalMarginBalance": equity}, **extra})


def fill(time, symbol, qty, side, kind="trade", model=PaperExchangeRecord):
    return model(kind=kind, timestamp=round(at(time).timestamp() * 1000), symbol=symbol, exchange_id=uuid4().hex,
                 payload={"qty": qty, "side": side})


@pytest.fixture(params=["sqlite"] + (["postgres"] if os.getenv("TEST_POSTGRES_URL") else []))
def account(request):
    if request.param == "postgres":
        engine = create_engine(os.environ["TEST_POSTGRES_URL"])
    else:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.connect() as conn, Session(conn) as db:
        if request.param == "postgres":
            schema = f"period_stats_{uuid4().hex}"
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
        for model in (CryptoStrategyPeriod, PaperAccountSnapshot, PaperExchangeRecord,
                      LiveAccountSnapshot, LiveExchangeRecord):
            model.__table__.create(conn)
        app = FastAPI()
        app.include_router(paper_trade.router, prefix="/paper")
        app.include_router(live_trade.router, prefix="/live")
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[require_admin] = lambda: object()
        with TestClient(app) as client:
            yield client, db
    engine.dispose()


def test_private_and_isolated(account):
    client, db = account
    assert client.get("/paper/strategy-periods").json() == []
    db.add_all([period("live", 0), point(24, 101, LiveAccountSnapshot, complete=True, positions=[]),
                point(24, 90), fill(2, "BTCUSDT", 1, "BUY"), fill(3, "BTCUSDT", 1, "SELL")])
    db.flush()
    assert client.get("/paper/strategy-periods").json() == []
    response = client.get("/live/strategy-periods")
    assert response.headers["cache-control"] == "private, no-store"
    row, = response.json()
    assert row["profit"] == 1
    assert row["trade_count"] == row["holding_seconds"] == 0
    assert row["annualized_return"] == pytest.approx(1.01**365 - 1)

    def deny():
        raise HTTPException(403)

    client.app.dependency_overrides[require_admin] = deny
    for env in ("paper", "live"):
        assert client.get(f"/{env}/strategy-periods").status_code == 403


def test_full_history_frozen_boundaries_and_open_short(account):
    client, db = account
    db.add_all([period("paper", 0, 48, final=90), period("paper", 48, initial=90)])
    db.add_all([point(-1, 999), point(1, 120), point(2, "NaN"), point(3, 72)])
    db.add_all(point(4 + i / 60, 100) for i in range(1500))
    db.add_all([
        point(47.999, 200, synced_at=at(48.001).isoformat()),
        point(60, 99, complete=True, positions=[{"symbol": "BTCUSDT", "positionAmt": "-2"}]),
        fill(-1, "BTCUSDT", "1", "BUY"), fill(1, "BTCUSDT", "1", "SELL", kind="order"),
        fill(1, "BTCUSDT", "1", "BUY"), fill(2, "ETHUSDT", "0.25", "SELL"),
        fill(3, "BTCUSDT", "0.3", "SELL"), fill(4, "BTCUSDT", "0.7", "SELL"),
        fill(5, "ETHUSDT", "0.25", "BUY"), fill(48, "BTCUSDT", "1", "SELL"),
        fill(52, "BTCUSDT", "1", "SELL"), fill(61, "BTCUSDT", "2", "BUY"),
    ])
    db.flush()
    current, previous = client.get("/paper/strategy-periods").json()
    assert current["id"] != previous["id"] and current["strategy"] == previous["strategy"]
    assert current["ended_at"] is None and current["as_of"] == "2026-06-03T12:00:00Z"
    assert current["profit"] == 9 and current["return_rate"] == 0.1
    assert current["duration_seconds"] == current["holding_seconds"] == 12 * 3600
    assert current["max_drawdown"] == pytest.approx(101 / 200)
    assert current["trade_count"] == 2 and current["trades_per_day"] == 4
    assert previous["profit"] == -10 and previous["return_rate"] == -0.1
    assert previous["max_drawdown"] == 0.4
    assert previous["trade_count"] == 5 and previous["trades_per_day"] == 2.5
    assert previous["holding_seconds"] == 4 * 3600


def test_no_snapshot_missing_fills_and_extreme_annualization(account):
    client, db = account
    db.add_all([period("paper", 0, 1, final=200), point(0.5, 300), period("paper", 2),
                fill(0.1, "BTCUSDT", 1, "BUY"), point(1.5, 2000)])
    db.flush()
    waiting, closed = client.get("/paper/strategy-periods").json()
    for key in ("profit", "return_rate", "duration_seconds", "holding_seconds", "trades_per_day", "trade_count"):
        assert waiting[key] is None
    assert closed["holding_seconds"] is None
    assert closed["annualized_return"] is None
    assert closed["max_drawdown"] == pytest.approx(1 / 3)
    db.add_all([point(3, "bad", complete=False), fill(2, "BTCUSDT", "bad", "BUY")])
    db.flush()
    row = client.get("/paper/strategy-periods").json()[0]
    assert row["profit"] is None and row["holding_seconds"] is None


def test_live_incomplete_and_unreconciled_positions_do_not_invent_holding_time(account):
    client, db = account
    db.add_all([
        period("live", 0),
        fill(1, "BTCUSDT", 1, "BUY", model=LiveExchangeRecord),
        point(2, 105, LiveAccountSnapshot, complete=True, positions=[]),
    ])
    db.flush()
    row, = client.get("/live/strategy-periods").json()
    assert row["holding_seconds"] is None and row["trade_count"] == 1
    db.add(point(3, "1e999", LiveAccountSnapshot, complete=False))
    db.flush()
    row, = client.get("/live/strategy-periods").json()
    assert row["profit"] is None and row["holding_seconds"] is None
