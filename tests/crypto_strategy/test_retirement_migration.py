from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, create_engine, select

from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot, PaperExchangeRecord


def check_retirement(conn):
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    m0097 = scripts.get_revision("0097_paper_trade").module
    migration = scripts.get_revision("0106_retire_contract_presets").module
    account, trade, period = (
        model.__table__ for model in (SimulationAccount, SimulationTrade, CryptoStrategyPeriod)
    )
    for table in (account, trade, period):
        table.create(conn)
    with Operations.context(MigrationContext.configure(conn)):
        m0097.upgrade()
    reflected = MetaData()
    config = Table("paper_strategy", reflected, autoload_with=conn)
    intent = Table("paper_intent", reflected, autoload_with=conn)
    exchange = PaperExchangeRecord.__table__
    snapshot = PaperAccountSnapshot.__table__

    elite = "fa_core_elite_1x"
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    switch = start + timedelta(days=1)
    for preset in ("ema_cross", "perpetual_drive", elite):
        conn.execute(account.insert().values(strategy=preset, started=1, evaluated=2, realized=3, status="RUNNING"))
        for closed in (None, 2):
            conn.execute(trade.insert().values(strategy=preset, symbol="ETHUSDT", opened=1, closed=closed,
                                               quantity=1, entry=3, stage=0))
    for env, key, begin, end in (("paper", "perpetual_drive", start, switch), ("paper", elite, switch, None),
                                 ("live", "ema_cross", start, None)):
        conn.execute(period.insert().values(environment=env, strategy=key, started_at=begin, ended_at=end,
                                            actor_id=1, start_equity=100))
    survivor = {"strategy_type": elite, "eval_minutes": 240, "stop_pct": "8"}
    for symbol, cfg in (("ETHUSDT", {**survivor, "fast": 9, "drive_move_pct": "1.2"}),
                        ("BTCUSDT", {"strategy_type": "perpetual_drive"}), ("SOLUSDT", {"fast": 9, "slow": 21})):
        conn.execute(config.insert().values(symbol=symbol, config=cfg, enabled=True, cursor=0, status="WAITING", updated_at=start))

    def add(identifier, action, payload, date=start, owner="ETHUSDT", status="QUEUED"):
        conn.execute(intent.insert().values(id=identifier, symbol=owner or "ETHUSDT", strategy=owner,
                                            created_at=date, updated_at=date, action=action, payload=payload, status=status))

    add("old-entry", "SIGNAL", {"strategy_type": "perpetual_drive"})
    add("implicit-ema", "SIGNAL", {}, owner="SOLUSDT")
    add("old-risk-exit", "CLOSE", {})
    add("old-resize", "CANCEL", {"algo": True, "exchange_id": "22"})
    add("linked-old-exit", "CLOSE", {"entry_intent": "old-entry"}, switch)
    add("user-close", "CLOSE", {"expected_quantity": "1"})
    add("old-stop", "PROTECT", {}, switch, "BTCUSDT")
    add("unknown-entry", "SIGNAL", {"strategy_type": "ema_cross", "algo": False,
                                    "exchange_request": {"quantity": "1"}}, status="UNKNOWN")
    add("live-stop", "PROTECT", {"algo": True, "initial_stop": "0.01"}, status="SUBMITTED")
    add("pending-cancel", "CANCEL", {"algo": True, "exchange_id": "456"}, status="SUBMITTING")
    add("pre-catalog-stop", "PROTECT", {}, start - timedelta(days=1))
    add("new-entry", "SIGNAL", {"strategy_type": elite}, switch)
    add("new-stop", "PROTECT", {}, switch)
    add("user-order", "MANUAL", {}, owner=None)
    add("user-cancel", "CANCEL", {}, owner=None)
    conn.execute(exchange.insert().values(kind="order", symbol="ETHUSDT", exchange_id="22", timestamp=1,
                                          payload={"clientOrderId": "old-entry"}))

    history = {"account": {"totalMarginBalance": "1400"}}
    conn.execute(snapshot.insert().values(payload=history))
    balance = {"account": {"totalMarginBalance": "1552.31"}, "last_reconciled_at": switch.isoformat(),
               "positions": [{"symbol": "BTCUSDT", "source": "STRATEGY", "positionAmt": "1"}]}
    conn.execute(snapshot.insert().values(payload={**balance, "complete": True, "demo_coin_symbols": ["ETHUSDT"]}))

    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
    assert conn.scalars(select(account.c.strategy)).all() == [elite]
    assert conn.scalars(select(trade.c.strategy)).all() == [elite, elite]
    assert conn.execute(select(period.c.environment, period.c.strategy)).all() == [("paper", elite)]
    assert conn.execute(select(config.c.symbol, config.c.config, config.c.enabled)).all() == [("ETHUSDT", survivor, True)]
    assert dict(conn.execute(select(intent.c.id, intent.c.strategy)).all()) == {
        "new-entry": "ETHUSDT", "new-stop": "ETHUSDT", "user-order": None, "user-close": None, "user-cancel": None,
        "unknown-entry": None, "live-stop": None, "pending-cancel": None,
    }
    receipts = conn.execute(select(intent.c.id, intent.c.status, intent.c.payload).where(intent.c.action == "RECONCILE"))
    assert {row.id: (row.status, row.payload) for row in receipts} == {
        "unknown-entry": ("UNKNOWN", {"algo": False}),
        "live-stop": ("SUBMITTED", {"algo": True}),
        "pending-cancel": ("SUBMITTING", {"algo": True, "exchange_id": "456"}),
    }
    assert conn.scalar(select(exchange.c.payload)) == {"clientOrderId": "old-entry"}
    assert conn.scalars(select(snapshot.c.payload).order_by(snapshot.c.id)).all() == [history, {**balance, "complete": False}]


def check_fa_retirement(conn):
    from finance_analysis.database.models.crypto_strategy import ContractExecution
    from finance_analysis.database.models.live_trade import LiveTradeControl
    from finance_analysis.database.models.notification import Notification, TradeAlertPreference
    from finance_analysis.database.models.paper_trade import PaperTradeControl
    from finance_analysis.database.models.user import User

    for model in (User, TradeAlertPreference, Notification, PaperTradeControl, LiveTradeControl, SimulationAccount,
                  SimulationTrade, CryptoStrategyPeriod, ContractExecution, PaperExchangeRecord):
        model.__table__.create(conn)

    def insert(model, **values):
        conn.execute(model.__table__.insert().values(**values))

    now = datetime.now(timezone.utc)
    retired = ("fa_core_elite_1x", "fa_core_growth_155x", "fa_strict_trigger_1h")
    keep = "fa_corr_swing_12h_1x"
    insert(User, id=1, username="tester", email="test@example.com", role="admin")
    insert(PaperTradeControl, id=1, enabled=True)
    insert(LiveTradeControl, id=1, enabled=True)
    for index, key in enumerate((*retired, keep), 1):
        insert(SimulationAccount, strategy=key, started=1, evaluated=2, realized=10, status="RUNNING")
        for closed in (None, 2):
            insert(SimulationTrade, strategy=key, symbol="ETHUSDT", opened=1, closed=closed, quantity=1, entry=10, stage=0)
        insert(CryptoStrategyPeriod, id=index, strategy=key, environment="paper" if index == 1 else "live",
               started_at=now, ended_at=None if key in (retired[0], keep) else now, actor_id=1, start_equity=100)
        insert(TradeAlertPreference, scope=f"contract:{key}", uid=1)
    insert(TradeAlertPreference, scope="paper", uid=1)

    order = {"side": "SELL", "quantity": "1", "triggerPrice": "80"}
    for key, period, action, status, payload in (
        ("by-period", 1, "CHECK", "BLOCKED", {}),
        ("by-key", None, "MARKET", "FILLED", {"strategy": retired[1]}),
        ("retired-stop", 1, "STOP", "WORKING", {"strategy": retired[0], "order": order, "exchange_id": "8"}),
        ("unconfirmed", 2, "MARKET", "UNKNOWN", {"strategy": retired[1], "order": {"side": "BUY"},
                                                  "filled": "0.25", "weight": "0.2", "equity": "1000"}),
        ("active-fill", 4, "MARKET", "FILLED", {"strategy": keep}),
        ("leverage", None, "LEVERAGE", "QUEUED", {"leverage": 3}),
        ("liquidation", None, "LIQUIDATE", "SENDING", {"strategy": "RISK_LIQUIDATION"}),
    ):
        insert(ContractExecution, id=key, period_id=period, environment="paper" if period == 1 else "live",
               action=action, status=status, symbol="ETHUSDT", payload=payload, revision=12, created_at=now, updated_at=now)
    insert(PaperExchangeRecord, kind="trade", symbol="ETHUSDT", exchange_id="8", timestamp=1, payload={"qty": "1"})
    retired_title = "合约策略模拟 · FA 核心进取 1.55x · 成交"
    kept_title = "合约策略模拟 · FA 相关性波段 12h · 成交"
    for title, uid in ((retired_title, None), (retired_title, 1), (kept_title, None)):
        insert(Notification, title=title, uid=uid, message_type="trade", content=title, severity="info", route_type="alert")

    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0115_retire_fa_presets").module
    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        migration.upgrade()

    assert conn.scalars(select(SimulationAccount.strategy)).all() == [keep]
    assert conn.scalars(select(SimulationTrade.strategy)).all() == [keep, keep]
    assert conn.scalars(select(CryptoStrategyPeriod.strategy)).all() == [keep]
    assert not conn.scalar(select(PaperTradeControl.enabled))
    assert conn.scalar(select(LiveTradeControl.enabled))
    assert set(conn.scalars(select(TradeAlertPreference.scope))) == {"paper", f"contract:{keep}"}
    assert set(conn.execute(select(Notification.title, Notification.uid))) == {(retired_title, 1), (kept_title, None)}
    assert conn.scalar(select(PaperExchangeRecord.payload)) == {"qty": "1"}
    commands = {row.id: row for row in conn.execute(ContractExecution.__table__.select())}
    assert set(commands) == {"active-fill", "leverage", "liquidation", "retired-stop", "unconfirmed"}
    assert commands["active-fill"].period_id == 4 and commands["active-fill"].payload == {"strategy": keep}
    for key in ("retired-stop", "unconfirmed"):
        assert commands[key].period_id is None and commands[key].revision is None
        assert "strategy" not in commands[key].payload
    assert commands["retired-stop"].payload == {"order": order, "exchange_id": "8", "reconcile_only": True}
    assert commands["unconfirmed"].status == "UNKNOWN"
    assert commands["unconfirmed"].payload == {"order": {"side": "BUY"}, "filled": "0.25", "reconcile_only": True}

    # Run a fresh runtime session after migration. Unresolved orders can be queried by
    # client ID without acquiring a new owner, then disappear once reconciled.
    from contextlib import contextmanager
    from unittest.mock import patch
    from sqlalchemy.orm import Session
    from finance_analysis.crypto_strategy import commands as ledger

    @contextmanager
    def scope(env):
        with Session(conn) as session, session.begin():
            yield session

    with patch.object(ledger, "scope", scope):
        order_view = {"symbol": "ETHUSDT", "clientAlgoId": "retired-stop"}
        ledger.label_exchange_records("paper", None, [order_view], [])
        assert "strategy_type" not in order_view
        ledger.transition("live", "unconfirmed", "ACCEPTED", result={"filled": "0.5"})
        assert any(row["id"] == "unconfirmed" for row in ledger.active_commands("live"))
        ledger.transition("live", "unconfirmed", "FILLED", result={"filled": "1"})
        ledger.transition("paper", "retired-stop", "CANCELED")
        assert all(row["id"] != "unconfirmed" for row in ledger.recent("live"))
        assert ledger.recent("paper") == []


@pytest.mark.parametrize("verify", [check_retirement, check_fa_retirement],
                         ids=["0106", "0115"])
def test_retirement_removes_only_strategy_owned_history(verify):
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        verify(conn)


@pytest.mark.parametrize("verify", [check_retirement, check_fa_retirement],
                         ids=["0106", "0115"])
def test_retirement_on_postgresql(verify):
    url = os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("dedicated TEST_POSTGRES_URL required")
    engine = create_engine(url)
    try:
        # PostgreSQL rolls back the test schema and the data migration on close.
        with engine.connect() as conn:
            schema = f"retire_presets_{uuid4().hex}"
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            verify(conn)
    finally:
        engine.dispose()
