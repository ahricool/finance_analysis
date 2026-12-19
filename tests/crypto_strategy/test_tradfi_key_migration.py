"""Check both directions against real foreign keys and outstanding exchange orders."""
import os
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import commands, venue_model
from finance_analysis.crypto_strategy.catalog import TRADFI
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationFunding, SimulationTrade
from finance_analysis.database.models.crypto_strategy import ContractExecution, CryptoStrategyPeriod
from finance_analysis.database.models.notification import Notification, TradeAlertPreference
from finance_analysis.database.models.user import User


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_rename_keeps_all_tradfi_history(backend):
    url = "sqlite://" if backend == "sqlite" else os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("dedicated TEST_POSTGRES_URL required")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            if backend == "sqlite":
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            else:
                schema = f"tradfi_{uuid4().hex}"
                conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
                conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            with Operations.context(MigrationContext.configure(conn)):
                _check_history(conn)
    finally:
        engine.dispose()


def _check_history(conn):
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0121_tradfi_strategy_key").module
    old = "soxl_us_open_micro_flag_1x"
    models = (User, TradeAlertPreference, Notification, SimulationAccount, SimulationTrade, SimulationFunding,
              CryptoStrategyPeriod, ContractExecution)
    for model in models:
        model.__table__.create(conn)

    def add(model, **values):
        conn.execute(model.__table__.insert().values(**values))

    def snapshot():
        return {model: [dict(r) for r in conn.execute(select(model.__table__).order_by(
            *model.__table__.primary_key.columns)).mappings()] for model in models}

    now = datetime.now(timezone.utc)
    add(User, id=1, username="tester", email="test@example.com", role="admin")
    add(TradeAlertPreference, scope=f"contract:{old}", uid=1)
    add(Notification, message_type="trade", title=old, content=f"合约 · {old}", route_type="alert", severity="info")
    for key in (old, "venue:2"):
        add(SimulationAccount, strategy=key, started=1, evaluated=20, decision=10, signal_state={"watermark": 3},
            allocation={"revision": 10}, price=222, quote_time=18, realized=7, status="RUNNING")
        for closed in (None, 9):
            add(SimulationTrade, strategy=key, symbol="QQQUSDT", opened=1, closed=closed, stage=1,
                entry=100, quantity=2, profit=7 if closed else None, profile={"stop": 91}, performance={"mfe": 5})
    add(SimulationFunding, strategy=old, symbol="QQQUSDT", timestamp=5, quantity=2, cost=1)
    for i, env in enumerate(("paper", "live"), 1):
        add(CryptoStrategyPeriod, id=i, environment=env, strategy=old, actor_id=1, started_at=now,
            ended_at=now if i == 1 else None, start_equity=100)
        add(ContractExecution, id=f"order-{i}", environment=env, symbol="QQQUSDT", period_id=i, revision=10,
            action="MARKET" if i == 1 else "STOP", status="FILLED" if i == 1 else "WORKING",
            payload={"strategy": old, "exchange_id": "123", "order": {"quantity": "2"}},
            created_at=now, updated_at=now)
    before = snapshot()
    with pytest.raises(IntegrityError), conn.begin_nested():
        add(SimulationAccount, strategy=TRADFI, started=1, evaluated=2, realized=3, status="RUNNING")
        revision.upgrade()
    assert snapshot() == before
    # A late preference collision must also roll back the already moved ledger.
    with pytest.raises(IntegrityError), conn.begin_nested():
        add(TradeAlertPreference, scope=f"contract:{TRADFI}", uid=1)
        revision.upgrade()
    assert snapshot() == before
    revision.upgrade()
    after = snapshot()
    assert {r["strategy"] for r in after[SimulationAccount]} == {TRADFI, "venue:2"}
    assert [r["strategy"] for r in after[SimulationTrade]] == [TRADFI, TRADFI, "venue:2", "venue:2"]
    assert after[SimulationFunding][0]["strategy"] == TRADFI
    assert [r["strategy"] for r in after[CryptoStrategyPeriod]] == [TRADFI, TRADFI]
    for row, orig in zip(after[ContractExecution], before[ContractExecution], strict=True):
        assert row == {**orig, "payload": {**orig["payload"], "strategy": TRADFI}}
    assert after[TradeAlertPreference][0]["scope"] == f"contract:{TRADFI}"
    assert after[Notification][0]["content"] == f"合约 · {TRADFI}"
    assert old not in repr(after)
    # Exercise the consumers of historical Paper fills and open Live stops.
    with patch.object(commands, "scope", side_effect=lambda env: Session(conn)):
        fills = [{"symbol": "QQQUSDT", "orderId": 123}, {"symbol": "QQQUSDT", "orderId": 456}]
        commands.label_exchange_records("paper", None, [], fills)
        assert fills[0]["strategy_type"] == TRADFI and fills[0]["intent_id"] == "order-1"
        assert "strategy_type" not in fills[1]
        stop = {"symbol": "QQQUSDT", "clientAlgoId": "order-2"}
        commands.label_exchange_records("live", None, [stop], [])
        assert stop["strategy_type"] == TRADFI
    with Session(conn) as session:
        period = commands.selection(session, "live")
        assert period.strategy == TRADFI
        assert venue_model.account_for(session, period).strategy == "venue:2"
        assert session.get(SimulationAccount, TRADFI).realized == 7
    revision.downgrade()
    assert snapshot() == before
