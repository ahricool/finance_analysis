from datetime import datetime, timezone

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState
from finance_analysis.database.models.notification import Notification, TradeAlertPreference, TradeAlertReceipt
from finance_analysis.database.models.user import User
from finance_analysis.trader.fill_alerts import prepare, VENUES


@pytest.mark.parametrize("scope", ["paper", "live"])
def test_private_opt_in_partial_close_reversal_and_replay(scope):
    engine = create_engine("sqlite://")
    _, record, snapshot = VENUES[scope]
    for model in (User, Notification, record, snapshot, ContractExecution, ContractRiskState):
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
    from finance_analysis.crypto_strategy.catalog import AD402, TRADFI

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
    paths = ["/stocks/CN/cn_allmarket_p60_n5/trade-alerts", "/stocks/US/us_sp500_idio_beta_s4/trade-alerts",
             f"/contracts/{AD402}/trade-alerts", f"/contracts/{TRADFI}/trade-alerts"]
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


@pytest.mark.parametrize("scope", ["paper", "live"])
def test_order_and_close_all_summaries_keep_every_receipt(scope):
    engine = create_engine("sqlite://")
    _, record, snapshot = VENUES[scope]
    for model in (User, Notification, record, snapshot, ContractExecution, ContractRiskState,
                  TradeAlertReceipt, TradeAlertPreference):
        model.__table__.create(engine)
    now = datetime.fromtimestamp(5, timezone.utc)
    with Session(engine) as s:
        s.add(User(id=1, username="admin", role="admin", email="admin@example.org"))
        s.add(TradeAlertPreference(scope=scope, uid=1, enabled_at=now))
        s.add(snapshot(payload={"complete": True, "sync_started": 12000,
                                "last_reconciled_at": "1970-01-01T00:00:13+00:00",
                                "synced_at": "1970-01-01T00:00:14+00:00", "positions": [], "account": {}}))
        risk = ContractRiskState(environment=scope, updated_at=now, liquidating=True)
        s.add(risk)
        for symbol, count in zip(("ETHUSDT", "QQQUSDT", "SPYUSDT", "XAUUSDT"), (5, 12, 1, 138)):
            s.add(ContractExecution(environment=scope, id=symbol, action="LIQUIDATE", status="FILLED",
                                    revision=5000, payload={"manual_close": True, "exchange_id": "8",
                                                            "filled": str(count)},
                                    created_at=now, updated_at=now, symbol=symbol))
            for i in range(count):
                s.add(record(kind="trade", symbol=symbol, exchange_id=str(i), timestamp=8000,
                             payload={"orderId": 8, "qty": "1", "price": "10", "side": "SELL",
                                      "commission": "0.01", "commissionAsset": "USDT", "realizedPnl": "1"}))
        for i, price in enumerate(("10", "14", "12")):
            s.add(record(kind="trade", symbol="XAUUSDT", exchange_id=str(200+i), timestamp=6000,
                         payload={"orderId": 7, "qty": "46", "side": "BUY", "price": price,
                                  "commissionAsset": "USDT", "commission": "0.1", "realizedPnl": "0"}))
        s.commit()
        opening, = prepare(s, scope)
        assert "开多 XAUUSDT" in opening[2] and "均价 12 · 数量 138" in opening[2]
        assert "手续费 0.3 USDT" in opening[2]
        s.commit()
        assert prepare(s, scope) == []
        risk.liquidating = False
        # A final acknowledgement can arrive one feed update before the last fill.
        last = s.get(record, ("trade", "XAUUSDT", "137"))
        payload = dict(last.payload)
        s.delete(last)
        s.commit()
        assert prepare(s, scope) == []
        s.add(record(kind="trade", symbol="XAUUSDT", exchange_id="137", timestamp=8000, payload=payload))
        s.commit()
        closing, = prepare(s, scope)
        assert "一键平仓 · 4 单 / 156 笔成交" in closing[2]
        assert "合计已实现盈亏 156 USDT" in closing[2] and "手续费 1.38 USDT" in closing[2]
        assert "平多 XAUUSDT" in closing[2] and "138 笔成交" in closing[2]
        assert closing[3] != opening[3]
        s.commit()
        assert len(list(s.scalars(select(TradeAlertReceipt)))) == 159
        assert prepare(s, scope) == []


def test_partial_order_waits_for_terminal_quantity_and_only_reports_new_fills():
    engine = create_engine("sqlite://")
    _, record, snapshot = VENUES["paper"]
    for model in (User, Notification, record, snapshot, ContractExecution, ContractRiskState,
                  TradeAlertReceipt, TradeAlertPreference):
        model.__table__.create(engine)
    with Session(engine) as s:
        s.add(User(id=1, username="admin", role="admin", email="admin@example.org"))
        s.add(TradeAlertPreference(scope="paper", uid=1, enabled_at=datetime.fromtimestamp(1, timezone.utc)))
        view = snapshot(payload={"complete": True, "sync_started": 9000,
                                 "last_reconciled_at": "1970-01-01T00:00:10+00:00",
                                 "synced_at": "1970-01-01T00:00:10+00:00", "account": {},
                                 "positions": [{"symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "-4"}]})
        order = record(kind="order", symbol="ETHUSDT", exchange_id="11", timestamp=5000,
                       payload={"status": "PARTIALLY_FILLED", "executedQty": "1"})
        trade = {"orderId": "11", "qty": "1", "price": "10", "side": "SELL",
                 "commission": "0.1", "commissionAsset": "USDT"}
        s.add_all([view, order, record(kind="trade", symbol="ETHUSDT", exchange_id="1", timestamp=5000, payload=trade)])
        s.commit()
        assert prepare(s, "paper") == []
        order.payload = {"status": "FILLED", "executedQty": "4"}
        s.commit()
        assert prepare(s, "paper") == []
        s.add(record(kind="trade", symbol="ETHUSDT", exchange_id="2", timestamp=6000,
                     payload={**trade, "qty": "3", "price": "14", "commissionAsset": "BNB"}))
        s.commit()
        message, = prepare(s, "paper")
        assert "开空 ETHUSDT" in message[2] and "均价 13 · 数量 4" in message[2]
        assert "0.1 BNB" in message[2] and "0.1 USDT" in message[2]
        s.commit()
        assert prepare(s, "paper") == []
