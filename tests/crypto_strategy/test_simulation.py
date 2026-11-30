from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import simulation as sim
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade


def test_migration_matches_registered_metadata(monkeypatch):
    module = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0105_crypto_simulation").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(connection)))
        module.upgrade()
        for table in (SimulationAccount.__table__, SimulationTrade.__table__):
            assert set(table.columns.keys()) == {c["name"] for c in inspect(connection).get_columns(table.name)}
        module.downgrade()
        assert inspect(connection).get_table_names() == []


def test_confirmed_inputs_and_real_ema_decision():
    now = 400 * sim.MINUTE + 20_000
    end = 400 * sim.MINUTE
    bars = [{"closed": True, "timestamp": t, "close": 100 if t < end - sim.MINUTE else 101}
            for t in range(0, end, sim.MINUTE)]
    rows = sim.confirmed([*bars, {"closed": True, "timestamp": end},
                          {"closed": False, "timestamp": end - sim.MINUTE}], now)
    assert rows == bars
    assert sim.decision("ema_cross", sim.config("ema_cross"), sim.MarketTick(now, sim.D(101), rows, []))[:2] == (end, "LONG")
    assert sim.decision("ema_cross", sim.config("ema_cross"), sim.MarketTick(now, sim.D(101), rows[:-2], [])) is None


def test_independent_accounts_restart_stale_quotes_and_stop_without_bars(monkeypatch):
    engine = create_engine("sqlite://")
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)
    now = sim.PERIOD + 20_000
    bars = [{"timestamp": sim.PERIOD - sim.MINUTE}]
    monkeypatch.setattr(sim, "decision", lambda strategy, *_: (
        sim.PERIOD, "SHORT" if strategy == "ema_cross" else "LONG", {}))
    with Session(engine) as session, session.begin():
        for strategy in sim.CATALOG:
            sim.advance(session, strategy, bars, [], {"price": 100, "timestamp": now}, now)
    with Session(engine) as session, session.begin():
        sim.advance(session, "ema_cross", bars, [], {"price": 110, "timestamp": now - 50000}, now + 5000)
        assert session.get(SimulationAccount, "ema_cross").status == "WAITING_QUOTE"
        sim.advance(session, "ema_cross", [], [], {"price": 102, "timestamp": now + 10000}, now + 10000)
        sim.advance(session, "ema_cross", bars, [], {"price": 102, "timestamp": now + 15000}, now + 15000)
    with Session(engine) as session:
        trades = session.scalars(select(SimulationTrade).order_by(SimulationTrade.id)).all()
        assert len(trades) == 2
        assert trades[0].profit == -2 and trades[0].reason == "STOP_LOSS"
        assert trades[1].closed is None
        assert session.get(SimulationAccount, "perpetual_drive").realized == 0


def test_overview_uses_latest_mark_and_keeps_idle_presets(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from finance_analysis.interfaces.api.v1.endpoints.crypto_strategy import simulation_router

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)

    @contextmanager
    def get_session():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(sim.DatabaseManager, "get_instance", lambda: SimpleNamespace(get_session=get_session))
    with Session(engine) as session, session.begin():
        session.add(SimulationAccount(strategy="ema_cross", started=1, evaluated=2, realized=5,
                                      price=98, quote_time=2, status="RUNNING"))
        session.add(SimulationTrade(strategy="ema_cross", symbol="ETHUSDT", opened=1, quantity=-1,
                                    entry=100, stage=0))
    app = FastAPI()
    app.include_router(simulation_router, prefix="/crypto/simulation")
    response = TestClient(app).get("/crypto/simulation")
    assert response.status_code == 200
    ema, drive = response.json()["items"]
    assert (ema["status"], ema["unrealized"], ema["equity"]) == ("STALE", 2, 1007)
    assert ema["trades"][0]["quantity"] == -1
    assert drive["status"] == "WAITING" and drive["equity"] is None and drive["trades"] == []
