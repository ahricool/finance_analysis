"""Real receipt migration and concurrent replay in a disposable PostgreSQL schema."""

import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from finance_analysis.database.models.portfolio import PortfolioAccount, PortfolioPosition, PortfolioMutation, PositionLot, TradeOperation
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.repositories.portfolio import PortfolioRepository
from finance_analysis.core.time import utc_now
from finance_analysis.portfolio.valuation import portfolio_summary
from finance_analysis.portfolio.service import PortfolioService
from finance_analysis.portfolio.errors import OperationConflictError


pytestmark = pytest.mark.skipif(not os.getenv("PORTFOLIO_TEST_POSTGRES_URL"), reason="Requires disposable PostgreSQL test DB")


@pytest.fixture
def migrated_portfolio():
    engine = create_engine(os.environ["PORTFOLIO_TEST_POSTGRES_URL"])
    schema = "portfolio_test_" + uuid4().hex
    scoped = engine.execution_options(schema_translate_map={None: schema})
    spec = importlib.util.spec_from_file_location(
        "portfolio_migration", Path(__file__).parents[2] / "alembic/versions/0063_portfolio_mutation.py",
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    class Database:
        @contextmanager
        def get_session(self):
            with Session(scoped) as session:
                yield session

        def _run_write_transaction(self, name, write):
            with Session(scoped) as session, session.begin():
                return write(session)

    db = Database()
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            migration.op = Operations(MigrationContext.configure(conn))
            migration.upgrade()
            inspector = inspect(conn)
            assert {c["name"] for c in inspector.get_columns("portfolio_mutation", schema=schema)} == set(PortfolioMutation.__table__.columns.keys())
            assert inspector.get_pk_constraint("portfolio_mutation", schema=schema)["constrained_columns"] == ["uid", "operation_id"]
        for model in (Instrument, PortfolioAccount, PortfolioPosition, PositionLot, TradeOperation):
            model.__table__.create(scoped)
        with Session(scoped) as session, session.begin():
            session.add(Instrument(code="600519.SH", market="CN", native_code="600519", name="Test", instrument_type="STOCK", currency="CNY", source="MANUAL"))
        yield PortfolioService(PortfolioRepository(db))
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            migration.op = Operations(MigrationContext.configure(conn))
            migration.downgrade()
            assert not inspect(conn).has_table("portfolio_mutation", schema=schema)
            migration.upgrade()
            assert inspect(conn).has_table("portfolio_mutation", schema=schema)
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_migration_and_concurrent_receipts(migrated_portfolio):
    service = migrated_portfolio
    db = service.repository.db
    account = service.ensure_accounts(1)[0]
    key = str(uuid4())
    barrier = Barrier(2)

    def buy(_):
        barrier.wait(timeout=10)
        return service.buy(1, account_id=account["id"], symbol="600519.SH", quantity="10", price="4", operation_id=key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        bought = list(pool.map(buy, range(2)))
    assert bought[0] == bought[1]
    position_id = bought[0]["id"]
    assert service.get_position(1, position_id)["quantity"] == 10
    assert len(service.list_operations(1, position_id)) == 1
    with pytest.raises(OperationConflictError):
        service.buy(1, account_id=account["id"], symbol="600519.SH", quantity="11", price="4", operation_id=key)
    key = str(uuid4())

    def sell(_):
        barrier.wait(timeout=10)
        return service.sell(1, position_id=position_id, quantity="10", price="5", operation_id=key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        sold = list(pool.map(sell, range(2)))
    assert sold[0] == sold[1]
    assert len(service.list_operations(1, position_id)) == 2
    assert service.list_accounts(1, market="CN")[0]["cash"] == 0
    with db.get_session() as session:
        assert len(session.execute(select(PortfolioMutation)).scalars().all()) == 2


def test_concurrent_buy_sell_lock_account_before_position(migrated_portfolio, monkeypatch):
    service = migrated_portfolio
    account = service.ensure_accounts(1)[0]
    buy = dict(account_id=account["id"], symbol="600519.SH", quantity="10", price="4")
    position_id = service.buy(1, **buy)["id"]
    barrier = Barrier(2)
    lock = service.repository.lock_account

    def lock_together(session, **kwargs):
        barrier.wait(timeout=10)
        account = lock(session, **kwargs)
        session.info["account_locked"] = account.id
        return account

    monkeypatch.setattr(service.repository, "lock_account", lock_together)

    def check_order(method):
        def checked(session, **kwargs):
            assert session.info.get("account_locked") == account["id"]
            return method(session, **kwargs)
        return checked

    for name in ("lock_position", "lock_open_position"):
        monkeypatch.setattr(service.repository, name, check_order(getattr(service.repository, name)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        buy_result = pool.submit(service.buy, 1, **buy, operation_id=str(uuid4()))
        sale = pool.submit(service.sell, 1, position_id=position_id, quantity=3, price=5, operation_id=str(uuid4()))
        assert buy_result.result(timeout=15)["id"] == sale.result(timeout=15)["id"] == position_id
    assert service.get_position(1, position_id)["quantity"] == 17
    assert len(service.list_operations(1, position_id)) == 3


def test_buy_committed_mid_snapshot_cannot_change_day_pnl(migrated_portfolio, monkeypatch):
    service = migrated_portfolio
    account = service.ensure_accounts(1)[0]
    now = utc_now()
    buy = dict(account_id=account["id"], symbol="600519.SH", quantity="10")
    service.buy(1, **buy, price="10", executed_at=now - timedelta(days=1))
    quote = SimpleNamespace(price=12, pre_close=10, quote_time=now, provider="test")
    feed = SimpleNamespace(get_realtime_quotes=lambda _: SimpleNamespace(data={"600519.SH": quote}))

    def read():
        row = portfolio_summary(1, "CN", service=service, market_data=feed, initialize_accounts=False)["positions"][0]
        return Decimal(row["quantity"]), Decimal(row["day_pnl"])

    assert read() == (10, 20)
    load = service.repository.operations_in_window

    def concurrent_buy(session, **kwargs):
        service.buy(1, **buy, price="12", executed_at=now)
        return load(session, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service.repository, "operations_in_window", concurrent_buy)
        assert read() == (10, 20)
    assert read() == (20, 20)
