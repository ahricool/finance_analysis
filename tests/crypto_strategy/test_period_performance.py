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
from finance_analysis.database.models.crypto_strategy import ContractExecution, CryptoStrategyPeriod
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
        for model in (ContractExecution, CryptoStrategyPeriod, PaperAccountSnapshot, PaperExchangeRecord,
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
    assert row["profit"] == 0 and row["equity"] == 101
    assert row["trade_count"] == row["holding_seconds"] == 0
    assert row["annualized_return"] == 0

    def deny():
        raise HTTPException(403)

    client.app.dependency_overrides[require_admin] = deny
    for env in ("paper", "live"):
        assert client.get(f"/{env}/strategy-periods").status_code == 403


def trade(db, hour, side, qty, price, *, env="paper", symbol="BTCUSDT", equity=None, fee=0, period_id=1):
    model = PaperExchangeRecord if env == "paper" else LiveExchangeRecord
    row = fill(hour, symbol, qty, side, model=model)
    row.payload.update(orderId=row.exchange_id, price=price, commission=fee, commissionAsset="USDT")
    db.add(row)
    if equity is not None:
        db.add(ContractExecution(
            id=uuid4().hex, environment=env, period_id=period_id, symbol=symbol, action="MARKET",
            created_at=at(hour), updated_at=at(hour), status="FILLED",
            payload=dict(filled=str(qty), order={"side": side}, exchange_id=row.exchange_id,
                         reduce_only=False, equity=str(equity), strategy=DUAL_ALPHA_BETA),
        ))


@pytest.mark.parametrize("env", ["paper", "live"])
def test_transfer_external_add_manual_reduction_and_new_capital(account, env):
    client, db = account
    model = PaperAccountSnapshot if env == "paper" else LiveAccountSnapshot
    db.add(period(env, 0, initial=600))
    db.flush()
    trade(db, 1, "BUY", 2, 100, equity=1000, fee=1, env=env)
    trade(db, 2, "BUY", 1, 500, env=env, fee=7)
    trade(db, 3, "SELL", 1, 110, env=env, fee=1)
    for hour, balance in [(4, 1090), (5, 9090), (6, 300)]:
        db.add(point(hour, balance, model, complete=True, positions=[
            {"symbol": "BTCUSDT", "positionAmt": "2", "markPrice": "110"}]))
        db.flush()
        row, = client.get(f"/{env}/strategy-periods").json()
        assert row["equity"] == balance
        assert row["profit"] == 18 and row["return_rate"] == 0.018
        assert row["max_drawdown"] == 0 and row["trade_count"] == 2

    # Two units sold, only the last strategy unit and half the exit fee belong to FA.
    trade(db, 7, "SELL", 2, 105, env=env, fee=2)
    trade(db, 8, "SELL", 1, 90, env=env, equity=2000)
    trade(db, 9, "BUY", 1, 70, env=env)
    trade(db, 10, "BUY", 1, 75, env=env)
    db.add(point(24, 8000, model, complete=True, positions=[
        {"symbol": "BTCUSDT", "positionAmt": "1", "markPrice": "200"}]))
    db.flush()
    row, = client.get(f"/{env}/strategy-periods").json()
    assert row["profit"] == 32 and row["return_rate"] == 0.022
    assert row["trade_count"] == 5 and row["holding_seconds"] == 7 * 3600
    assert row["max_drawdown"] == pytest.approx(1 - 1.012 / 1.018)
    assert row["annualized_return"] == pytest.approx(1.022**365 - 1)


def test_frozen_boundaries_union_of_overlapping_trades_and_funding(account):
    client, db = account
    db.add_all([period("paper", 0, 48, final=9999), period("paper", 48, initial=9999)])
    db.flush()
    trade(db, 1, "BUY", 1, 100, equity=100)
    trade(db, 2, "SELL", 1, 100, equity=100, symbol="ETHUSDT")
    trade(db, 3, "BUY", 1, 110)
    funding = fill(3.5, "BTCUSDT", 0, "", "income")
    funding.payload = dict(incomeType="FUNDING_FEE", income="-4", asset="USDT")
    db.add(funding)
    trade(db, 4, "SELL", 1, 110)
    trade(db, 5, "BUY", 1, 100, symbol="ETHUSDT")
    trade(db, 48, "BUY", 1, 100)
    db.add_all([point(2, 9000, marks={"BTCUSDT": "120", "ETHUSDT": "100"}),
                point(3, 50000, marks={"BTCUSDT": "90", "ETHUSDT": "100"}),
                point(47.999, 200, synced_at=at(48.001).isoformat(), complete=True, positions=[])])
    db.flush()
    current, previous = client.get("/paper/strategy-periods").json()
    assert current["profit"] == 0 and current["trade_count"] == 0
    assert previous["equity"] == 9999 and previous["profit"] == 8
    assert previous["return_rate"] == 0.08 and previous["max_drawdown"] == 0.25
    assert previous["holding_seconds"] == 4 * 3600 and previous["trade_count"] == 4


def test_no_snapshot_incomplete_and_unreconciled(account):
    client, db = account
    db.add(period("paper", 0))
    db.flush()
    trade(db, 1, "BUY", 1, 100, equity=100)
    for row in (None, point(2, 101, complete=True, positions=[]), point(3, "1e999", complete=False)):
        if row:
            db.add(row)
        db.flush()
        current, = client.get("/paper/strategy-periods").json()
        for key in ("profit", "return_rate", "annualized_return", "holding_seconds", "trade_count"):
            assert current[key] is None
