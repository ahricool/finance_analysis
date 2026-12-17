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


def test_default_off_and_independent_stock_contract_switches():
    engine = create_engine("sqlite://")
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0109_opportunity_alert_optin").module
    tracking = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0112_opportunity_tracking").module
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        tracking.upgrade()
    FuturesContract.__table__.create(engine)
    with Session(engine) as session:
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN"))
        session.commit()
        for endpoint, symbol in ((market_data, "AAPL.US"), (crypto, "BTCUSDT")):
            assert not endpoint.get_opportunity_alert(symbol, session).enabled
            for enabled in (True, True, False, True):
                endpoint.set_opportunity_alert(symbol, OpportunityAlertPreferencePayload(enabled=enabled), session)
                assert endpoint.get_opportunity_alert(symbol, session).enabled == enabled
        crypto.set_opportunity_alert("BTCUSDT", OpportunityAlertPreferencePayload(enabled=False), session)
        assert market_data.get_opportunity_alert("AAPL.US", session).enabled
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        tracking.downgrade()
        migration.downgrade()
    assert not inspect(engine).has_table("opportunity_alert_preference")
