from datetime import datetime, timezone

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.database.models.notification import Notification, TradeAlertPreference
from finance_analysis.database.models.user import User
from finance_analysis.trader.fill_alerts import prepare, VENUES


@pytest.mark.parametrize("scope", ["paper", "live"])
def test_private_opt_in_partial_close_reversal_and_replay(scope):
    engine = create_engine("sqlite://")
    _, record, snapshot = VENUES[scope]
    for model in (User, Notification, record, snapshot):
        model.__table__.create(engine)
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0110_trade_alerts").module
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    with Session(engine) as s:
        s.add(User(id=1, username="admin", role="admin", email="admin@example.org"))
        view = {"complete": True, "sync_started": 6000, "last_reconciled_at": "1970-01-01T00:00:07+00:00",
                "synced_at": "1970-01-01T00:00:08+00:00", "account": {"totalUnrealizedProfit": "2"},
                "positions": [{"symbol": "BTCUSDT", "positionAmt": "-1", "positionSide": "BOTH"}]}
        s.add(snapshot(payload=view))
        for i, side, qty in [(1, "BUY", "1"), (2, "BUY", "3"), (3, "SELL", "2"), (4, "SELL", "2")]:
            s.add(record(kind="trade", exchange_id=str(i), symbol="BTCUSDT", timestamp=i*1000,
                         payload={"qty": qty, "side": side, "price": "10", "realizedPnl": "0"}))
        s.add(record(kind="income", exchange_id="fee", symbol="BTCUSDT", timestamp=2100,
                     payload={"asset": "USDT", "incomeType": "COMMISSION", "income": "-0.25"}))
        s.commit()
        assert prepare(s, scope) == []
        s.add(TradeAlertPreference(scope=scope, uid=1, enabled_at=datetime.fromtimestamp(1.5, timezone.utc)))
        s.commit()
        messages = prepare(s, scope)
        assert len(messages) == 3
        assert all(uid == 1 and "BTCUSDT 空 1" in body and "累计总收益 1.75" in body
                   for uid, _, body, _ in messages)
        titles = [m.title for m in s.scalars(select(Notification).order_by(Notification.id))]
        assert [t.split(" · ")[1] for t in titles] == ["开多 BTCUSDT", "平多 BTCUSDT", "平多并开空 BTCUSDT"]
        s.rollback()
        assert len(prepare(s, scope)) == 3
        s.commit()
        assert prepare(s, scope) == []
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert not inspect(conn).has_table("trade_alert_preference")


def test_shared_switch_only_records_first_enable_and_keeps_venues_separate():
    from types import SimpleNamespace
    from finance_analysis.interfaces.api.v1.endpoints.trade_alerts import TradeAlerts, routes

    engine = create_engine("sqlite://")
    TradeAlertPreference.__table__.create(engine)
    admin = SimpleNamespace(id=1, role="admin")
    with Session(engine) as session:
        read, change = [r.endpoint for r in routes("live").routes]
        assert not read(session, admin, "live").enabled
        change(TradeAlerts(enabled=True), admin, session, "live")
        assert read(session, admin, "live").enabled
        enabled_at = session.get(TradeAlertPreference, "live").enabled_at
        change(TradeAlerts(enabled=True), SimpleNamespace(id=2), session, "live")
        pref = session.get(TradeAlertPreference, "live")
        assert pref.uid == 1 and pref.enabled_at == enabled_at
        assert session.get(TradeAlertPreference, "paper") is None
        change(TradeAlerts(enabled=False), admin, session, "live")
        assert not read(session, admin, "live").enabled


def test_contract_simulation_alert_covers_adds_and_closed_slices():
    from decimal import Decimal
    from finance_analysis.crypto_strategy import simulation
    from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

    engine = create_engine("sqlite://")
    for model in (SimulationAccount, SimulationTrade, Notification):
        model.__table__.create(engine)
    key = next(iter(simulation.ACTIVE_CATALOG))
    with Session(engine) as s:
        s.add(SimulationAccount(strategy=key, started=1, evaluated=20, realized=3, status="RUNNING"))
        pos = SimulationTrade(strategy=key, symbol="ABC", quantity=3, entry=9, opened=1, stage=0,
                              profile={"mark_price": "10"})
        s.add(pos)
        s.flush()
        assert simulation._fill_alert(s, key, 20, {pos.id: Decimal(3)}) is None
        _, body, _ = simulation._fill_alert(s, key, 20, {pos.id: Decimal(1)})
        assert "开多 ABC · 2.00000000" in body and "累计总收益 +6.00 USDT" in body
        s.add(SimulationTrade(strategy=key, symbol="ABC", quantity=1, entry=9, exit=10, opened=1, closed=21,
                              stage=0, profit=1, reason="REBALANCE_TRIM"))
        _, body, _ = simulation._fill_alert(s, key, 21, {pos.id: Decimal(4)})
        assert "平多 ABC" in body and "开多" not in body and "REBALANCE_TRIM" in body


def test_strategy_detail_switches_are_independent_and_admin_only():
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from finance_analysis.interfaces.api.deps import get_db, require_current_user
    from finance_analysis.interfaces.api.v1.endpoints import crypto_strategy, stock_strategies
    from finance_analysis.crypto_strategy.catalog import DUAL_ALPHA_BETA, TURTLE

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    TradeAlertPreference.__table__.create(engine)
    app = FastAPI()
    app.include_router(stock_strategies.router, prefix="/stocks")
    app.include_router(crypto_strategy.simulation_router, prefix="/contracts")
    admin = SimpleNamespace(id=1, role="admin")
    app.dependency_overrides[require_current_user] = lambda: admin

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = session
    paths = ["/stocks/CN/cn_allmarket_p60_n5/trade-alerts", "/stocks/US/regression_dd20/trade-alerts",
             f"/contracts/{DUAL_ALPHA_BETA}/trade-alerts",f"/contracts/{TURTLE}/trade-alerts"]
    from finance_analysis.interfaces.api.deps import require_admin
    with TestClient(app) as client:
        assert client.put(paths[0], json={"enabled": True}).status_code in (401, 403)
        app.dependency_overrides[require_admin] = lambda: admin
        for inactive in ("/stocks/CN/breadth", "/stocks/US/momentum60"):
            assert client.put(inactive + "/trade-alerts", json={"enabled": True}).status_code == 404
        for path in paths:
            assert client.get(path).json() == {"enabled": False, "editable": True}
            assert client.put(path, json={"enabled": True}).json() == {"enabled": True}
        assert client.put(paths[0], json={"enabled": False}).is_success
        assert client.get(paths[1]).json()["enabled"] and client.get(paths[2]).json()["enabled"]
        assert client.put("/contracts/unknown/trade-alerts", json={"enabled": True}).status_code == 404
