from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy.orm import Session

from finance_analysis.database.models.factor_research import FactorResearch
from finance_analysis.database.repositories.factor_research import save
from finance_analysis.interfaces.api.deps import get_db, require_current_user
from finance_analysis.interfaces.api.v1.endpoints.factors import router


def test_archive_migration_and_authenticated_reads(monkeypatch):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    import os

    import pytest

    url = os.environ.get("QUANT_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url or "test" not in (sa.engine.make_url(url).database or ""):
        pytest.skip("requires an isolated PostgreSQL test database")
    engine = sa.create_engine(url)
    rev = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0119_factor_research").module
    with engine.connect() as conn:
        # Temporary namespace, rolled back on exit even if the DB is already at head.
        conn.execute(sa.text("create schema factor_lab_test"))
        conn.execute(sa.text("set local search_path to factor_lab_test"))
        monkeypatch.setattr(rev, "op", Operations(MigrationContext.configure(conn)))
        rev.upgrade()
        assert set(FactorResearch.__table__.columns.keys()) == {
            c["name"] for c in sa.inspect(conn).get_columns("factor_research", schema="factor_lab_test")
        }
        with Session(bind=conn) as db:
            app = FastAPI()
            app.include_router(router, prefix="/factors")
            app.dependency_overrides[get_db] = lambda: db
            with TestClient(app) as client:
                assert client.get("/factors").status_code in (401, 403)
                app.dependency_overrides[require_current_user] = lambda: object()
                out = client.get("/factors").json()
                assert out["record"]["market"] == "CN"
                assert len(out["record"]["result"]["correlation"]["keys"]) == 31
                us = client.get("/factors?market=US").json()["record"]
                assert us["market"] == "US"
                catalog = {f["key"]: f for f in us["catalog"]}
                assert catalog["atr_pct"]["formula"] == "ATR14 / C"
                assert catalog["high52w_prox"]["formula"] == "C / max_252(H)"
                assert catalog["high52w_prox"]["inputs"] == ["close", "high"]
                assert client.get("/factors?market=PERP").json()["record"]["market"] == "PERP"
                assert client.post("/factors").status_code == 405
                record = dict(
                    out["record"], id="1" * 32, created="2030-01-01T00:00:00Z", result=None, failure="negative control"
                )
                save(db, record)
                assert client.get("/factors").json()["record"]["failure"] == "negative control"
                assert client.get("/factors?offset=1").json()["record"]["id"] == out["record"]["id"]
                assert client.get("/factors?offset=2").status_code == 404
                assert client.get("/factors?market=US&run=" + record["id"]).status_code == 404
        rev.downgrade()
        assert not sa.inspect(conn).has_table("factor_research", schema="factor_lab_test")
