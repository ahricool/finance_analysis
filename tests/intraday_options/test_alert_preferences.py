"""Shared opt-in migration, persistence and both detail endpoints."""
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from finance_analysis.interfaces.api.v1.schemas.market_data import OpportunityAlertPreferencePayload
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.interfaces.api.v1.endpoints import crypto, market_data


def test_default_off_and_independent_stock_contract_switches(monkeypatch):
    from types import SimpleNamespace
    engine = create_engine("sqlite://")
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0109_opportunity_alert_optin").module
    tracking = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0112_opportunity_tracking").module
    kinds = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0122_opportunity_alert_kinds").module
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        tracking.upgrade()
        connection.exec_driver_sql("insert into opportunity_alert_preference(symbol) values ('LEGACY.US')")
        kinds.upgrade()
    FuturesContract.__table__.create(engine)
    with Session(engine) as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.commit()
        assert market_data.get_opportunity_alert("LEGACY.US", session).enabled_kinds == []
        assert "LEGACY.US" not in market_data.alert_preferences.tracking_views(session)
        for endpoint, symbol in ((market_data, "AAPL.US"), (crypto, "BTCUSDT")):
            assert not endpoint.get_opportunity_alert(symbol, session).enabled_kinds
            for kind, enabled, expected in [
                ("box_retest", True, ["box_retest"]), ("box_retest", True, ["box_retest"]),
                ("box_breakout", True, ["box_breakout", "box_retest"]), ("box_retest", False, ["box_breakout"]),
            ]:
                payload = OpportunityAlertPreferencePayload(kind=kind, enabled=enabled)
                assert endpoint.set_opportunity_alert(symbol, payload, session).enabled_kinds == expected
                assert endpoint.get_opportunity_alert(symbol, session).enabled_kinds == expected
        manager = SimpleNamespace(session_scope=lambda: Session(engine))
        monkeypatch.setattr(market_data.alert_preferences.DatabaseManager, "get_instance", lambda: manager)
        assert market_data.alert_preferences.subscribed_stocks() == ["AAPL.US"]
        crypto.set_opportunity_alert("BTCUSDT", OpportunityAlertPreferencePayload(kind="box_breakout", enabled=False), session)
        assert not crypto.get_opportunity_alert("BTCUSDT", session).enabled_kinds
        assert market_data.get_opportunity_alert("AAPL.US", session).enabled_kinds == ["box_breakout"]
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        kinds.downgrade()
        assert connection.exec_driver_sql("select count(*) from opportunity_alert_preference").scalar() == 2
        tracking.downgrade()
        migration.downgrade()
    assert not inspect(engine).has_table("opportunity_alert_preference")


def test_postgres_concurrent_shape_edits_and_minute_replay():
    import json
    import os
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from uuid import uuid4

    import pytest

    from finance_analysis.core.time import utc_now
    from finance_analysis.database.models.notification import Notification
    from finance_analysis.database.models.stock import Instrument
    from finance_analysis.database.models.user import User
    from finance_analysis.database.repositories import opportunity_alert as repo

    url = os.getenv("INTRADAY_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Requires isolated INTRADAY_TEST_POSTGRES_URL")
    schema = "alert_test_" + uuid4().hex
    admin = create_engine(url)
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    try:
        with admin.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        scripts = ScriptDirectory.from_config(Config("alembic.ini"))
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            scripts.get_revision("0109_opportunity_alert_optin").module.upgrade()
            scripts.get_revision("0112_opportunity_tracking").module.upgrade()
            conn.exec_driver_sql("INSERT INTO opportunity_alert_preference(symbol) VALUES ('OLD.US')")
            scripts.get_revision("0122_opportunity_alert_kinds").module.upgrade()
            for model in (User, Instrument, Notification):
                model.__table__.create(conn)

        def enable(kind):
            with Session(engine) as session, session.begin():
                repo.set_kind(session, "TEST.US", kind, True)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(enable, ["box_breakout", "trend_recovery", "box_retest", "pivot_breakout"]))
            with Session(engine) as session:
                assert not repo.enabled_kinds(session, "OLD.US")
                assert repo.enabled_kinds(session, "TEST.US") == [
                    "box_breakout", "box_retest", "pivot_breakout", "trend_recovery",
                ]
            at = utc_now()
            sample = json.dumps(dict(
                at=at.isoformat(), trend="bullish", candles=[[at.isoformat(), 99, 101, 100]],
                signals=[dict(kind="box_breakout", direction="bullish", status="confirmed", structure_id="test",
                              expires_at=(at + timedelta(minutes=10)).isoformat(), invalidation=99)],
            ))

            def replay(_):
                with Session(engine) as session, session.begin():
                    return repo.record_batch(session, {"TEST.US": sample}, at)

            assert sum(map(len, pool.map(replay, range(8)))) == 1
        with Session(engine) as session:
            assert session.query(Notification).count() == 1
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        admin.dispose()
