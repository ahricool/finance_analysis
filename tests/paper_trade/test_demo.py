import hashlib
import hmac
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.database.models.crypto_strategy import (
    ContractExecution,
    ContractRiskState,
    CryptoStrategyPeriod,
)
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperExchangeRecord,
    PaperTradeControl,
)
from finance_analysis.database.models.user import User
from finance_analysis.database.repositories import paper_trade as repo
from finance_analysis.integrations.crypto.binance_demo import DemoClient, DemoError
from finance_analysis.interfaces.api.deps import require_admin
from finance_analysis.interfaces.api.middlewares.auth import add_auth_middleware
from finance_analysis.interfaces.api.v1.endpoints import paper_trade
from finance_analysis.paper_trade.config import DemoConfig
from finance_analysis.paper_trade.runtime import PaperRuntime
from finance_analysis.paper_trade.strategy import (
    D,
    contract_rule,
    sized_quantity,
    validate_order,
)

RULE = {
    "symbol": "BTCUSDT",
    "status": "TRADING",
    "contractType": "PERPETUAL",
    "underlyingType": "COIN",
    "marginAsset": "USDT",
    "quoteAsset": "USDT",
    "filters": [
        {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "100", "stepSize": "0.001"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "maxQty": "50", "stepSize": "0.001"},
        {"filterType": "PRICE_FILTER", "minPrice": "0.1", "maxPrice": "1000000", "tickSize": "0.1"},
        {"filterType": "MIN_NOTIONAL", "notional": "5"},
    ],
}
SYMBOL = "BTCUSDT"


@pytest.fixture
def db_repo(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (
        PaperExchangeRecord,
        PaperAccountSnapshot,
        PaperTradeControl,
        ContractExecution,
        ContractRiskState,
        CryptoStrategyPeriod,
        Notification,
        User,
    ):
        model.__table__.create(engine)
    factory = sessionmaker(engine)

    @contextmanager
    def session():
        with factory.begin() as s:
            yield s

    monkeypatch.setattr(repo, "session_scope", session)
    yield engine
    engine.dispose()


@pytest.mark.asyncio
async def test_demo_transport_signature_host_algo_and_uncertain_write(caplog):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.host == "demo-fapi.binance.com"
        assert request.headers["X-MBX-APIKEY"] == "mock-key"
        assert "mock-secret" not in str(request.url)
        if request.url.path == "/fapi/v1/listenKey":
            return httpx.Response(200, json={"listenKey": "mock-listen"})
        query, signature = request.url.query.decode().rsplit("&signature=", 1)
        assert signature == hmac.new(b"mock-secret", query.encode(), hashlib.sha256).hexdigest()
        if request.method == "DELETE":
            return httpx.Response(200, json={"code": "200"})
        if request.method == "POST":
            return httpx.Response(503, json={"code": -1007, "msg": "mock-secret"})
        return httpx.Response(200, json={"status": "NEW"})

    client = DemoClient(DemoConfig("mock-key", "mock-secret"), httpx.MockTransport(handler))
    try:
        with pytest.raises(DemoError) as exc:
            await client.submit({"symbol": SYMBOL, "newClientOrderId": "unique"})
        assert exc.value.uncertain and "mock-secret" not in str(exc.value)
        assert len(calls) == 1
        await client.query(SYMBOL, "unique")
        await client.query(SYMBOL, "algo-unique", True)
        await client.cancel(SYMBOL, "123", True)
        await client.listen()
        with pytest.raises(DemoError, match="DEMO_ENDPOINT_NOT_ALLOWED"):
            await client.request("GET", "https://fapi.binance.com/fapi/v3/account")
    finally:
        await client.close()
    assert [r.url.path for r in calls] == [
        "/fapi/v1/order",
        "/fapi/v1/order",
        "/fapi/v1/algoOrder",
        "/fapi/v1/algoOrder",
        "/fapi/v1/listenKey",
    ]
    assert "mock-key" not in caplog.text and "mock-secret" not in caplog.text and "signature=" not in caplog.text


def test_decimal_order_rules():
    assert sized_quantity(RULE, "100", "30000") == D("0.003")
    assert validate_order(RULE, {"type": "LIMIT", "quantity": "0.001", "price": "10000.0"}, "10000") == D("0.001")
    for quantity, price in [("0.0011", "10000"), ("0.001", "10000.01"), ("0.001", "10")]:
        with pytest.raises(ValueError):
            validate_order(RULE, {"type": "LIMIT", "quantity": quantity, "price": price}, "10000")
    with pytest.raises(ValueError):
        contract_rule([RULE], "NOTDEMO")


def test_exchange_record_dedup_and_monotonic_updates(db_repo):
    trade = {"symbol": SYMBOL, "id": 12, "orderId": 1, "time": 123}
    repo.put_records("trade", [trade, trade])
    assert len(repo.records("trade")) == 1
    repo.put_records("order", [{"symbol": SYMBOL, "orderId": 1, "updateTime": 5, "status": "FILLED"}])
    repo.put_records("order", [{"symbol": SYMBOL, "orderId": 1, "updateTime": 4, "status": "NEW"}])
    assert repo.records("order")[0]["status"] == "FILLED"
    assert "futures_contract" not in inspect(db_repo).get_table_names()


def test_admin_only_disabled_snapshot_and_no_manual_trade_routes(monkeypatch, db_repo):
    monkeypatch.setenv("BINANCE_DEMO_API_KEY", "")
    monkeypatch.setenv("BINANCE_DEMO_API_SECRET", "")
    app = FastAPI()
    app.include_router(paper_trade.router, prefix="/api/v1/crypto/paper-trade")
    add_auth_middleware(app)
    with TestClient(app) as client:
        assert client.get("/api/v1/crypto/paper-trade").status_code == 401
    app = FastAPI()
    app.include_router(paper_trade.router, prefix="/api/v1/crypto/paper-trade")

    def non_admin():
        raise HTTPException(403, "admin required")

    app.dependency_overrides[require_admin] = non_admin
    with TestClient(app) as client:
        assert client.get("/api/v1/crypto/paper-trade").status_code == 403
        assert client.post("/api/v1/crypto/paper-trade/orders", json={}).status_code == 404
    app.dependency_overrides[require_admin] = lambda: object()
    with TestClient(app) as client:
        # Manual open/close/cancel endpoints are permanently removed
        assert client.post("/api/v1/crypto/paper-trade/close", json={}).status_code == 404
        assert client.post("/api/v1/crypto/paper-trade/cancel", json={}).status_code == 404
        result = client.get("/api/v1/crypto/paper-trade").json()
        assert result["connection"]["status"] == "NOT_CONFIGURED"
        assert result["view"] is None and result["realized_net"] is None
        assert "strategies" not in result and "intents" not in result


@pytest.mark.asyncio
async def test_reconcile_normal_algo_stream_and_app_records(db_repo, monkeypatch):
    from finance_analysis.database.repositories import contracts
    from finance_analysis.paper_trade.runtime import now_ms

    monkeypatch.setattr(contracts, "contracts", lambda: [{"symbol": SYMBOL, "category": "COIN"}])
    timestamp = now_ms() - 1000
    normal = []
    algo_orders = []
    fills = []
    positions = []
    income = []
    alias = "test-account"
    account = {"totalMarginBalance": "1000", "totalWalletBalance": "1000", "availableBalance": "900"}

    def handler(request):
        assert request.url.host == "demo-fapi.binance.com"
        path = request.url.path
        read = {
            "/fapi/v1/time": {"serverTime": now_ms()},
            "/fapi/v3/account": account,
            "/fapi/v3/balance": [{"accountAlias": alias, "asset": "USDT", "balance": "1000"}],
            "/fapi/v3/positionRisk": positions,
            "/fapi/v1/accountConfig": {"dualSidePosition": False, "canTrade": True},
            "/fapi/v1/symbolConfig": [{"symbol": SYMBOL, "leverage": 2, "marginType": "ISOLATED"}],
            "/fapi/v1/exchangeInfo": {"symbols": [RULE]},
            "/fapi/v1/openOrders": [r for r in normal if r["status"] in {"NEW", "PARTIALLY_FILLED"}],
            "/fapi/v1/openAlgoOrders": [r for r in algo_orders if r["algoStatus"] == "NEW"],
            "/fapi/v1/allOrders": normal,
            "/fapi/v1/allAlgoOrders": algo_orders,
            "/fapi/v1/userTrades": fills,
            "/fapi/v1/income": income,
            "/fapi/v2/ticker/price": {"price": "10000", "time": now_ms()},
            "/fapi/v1/premiumIndex": {"lastFundingRate": "0.0001", "nextFundingTime": now_ms() + 1000},
        }
        assert path in read, path
        return httpx.Response(200, json=read[path])

    client = DemoClient(DemoConfig("test-key", "test-secret"), httpx.MockTransport(handler))
    runtime = PaperRuntime(Mock(), client, Mock(renew=AsyncMock(return_value=True)))
    try:
        view = await runtime.sync()
        assert view["account"]["totalMarginBalance"] == "1000"
        assert view["complete"] is True
        # WS event and REST duplicate the same trade ID -> deduplicated cleanly.
        normal.append(
            {
                "symbol": SYMBOL,
                "orderId": 100,
                "clientOrderId": "app-order-1",
                "status": "PARTIALLY_FILLED",
                "side": "BUY",
                "type": "MARKET",
                "time": timestamp,
                "updateTime": timestamp + 1,
                "origQty": "0.002",
                "executedQty": "0.001",
                "price": "0",
            }
        )
        positions[:] = [
            {
                "symbol": SYMBOL,
                "positionSide": "BOTH",
                "positionAmt": "0.001",
                "entryPrice": "10000",
                "markPrice": "10000",
                "unRealizedProfit": "0",
            }
        ]
        event = {
            "e": "ORDER_TRADE_UPDATE",
            "T": timestamp + 1,
            "o": {
                "s": SYMBOL,
                "i": 100,
                "c": "app-order-1",
                "S": "BUY",
                "o": "MARKET",
                "X": "PARTIALLY_FILLED",
                "q": "0.002",
                "z": "0.001",
                "p": "0",
                "ap": "10000",
                "ps": "BOTH",
                "R": False,
                "x": "TRADE",
                "l": "0.001",
                "N": "USDT",
                "n": "0.01",
                "t": 123,
                "L": "10000",
                "rp": "0",
                "T": timestamp + 1,
            },
        }
        fill = {
            "symbol": SYMBOL,
            "id": 123,
            "orderId": 100,
            "side": "BUY",
            "qty": "0.001",
            "price": "10000",
            "realizedPnl": "0",
            "commission": "0.01",
            "commissionAsset": "USDT",
            "time": timestamp + 1,
        }
        fills.append(fill)
        await runtime.stream_event(event)
        await runtime.stream_event(event)
        view = await runtime.sync()
        assert len(repo.records("trade")) == 1
        assert view["positions"][0]["source"] == "EXTERNAL"
        assert view["positions"][0]["fundingRate"] == "0.0001"
        assert view["positions"][0]["leverage"] == 2
        # A different account must not be merged with the first account's ledger.
        alias = "other-account"
        with pytest.raises(ValueError, match="DEMO_ACCOUNT_CHANGED"):
            await runtime.sync()
        assert repo.snapshots()[0]["account_alias"] == "test-account"
    finally:
        await client.close()


def test_migration_upgrade_downgrade_keeps_contract_watchlist():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parents[2] / "alembic" / "versions" / "0097_paper_trade.py"
    spec = importlib.util.spec_from_file_location("paper_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE futures_contract (symbol TEXT PRIMARY KEY)"))
        connection.execute(text("INSERT INTO futures_contract VALUES ('BTCUSDT')"))
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        tables = set(inspect(connection).get_table_names())
        assert {"paper_strategy", "paper_intent", "paper_exchange_record", "paper_account_snapshot"} <= tables
        for model in (PaperExchangeRecord, PaperAccountSnapshot):
            actual = {c["name"] for c in inspect(connection).get_columns(model.__tablename__)}
            assert actual == set(model.__table__.columns.keys())
        migration.downgrade()
        assert inspect(connection).get_table_names() == ["futures_contract"]
        assert connection.execute(text("SELECT symbol FROM futures_contract")).scalar() == SYMBOL
    engine.dispose()


@pytest.mark.asyncio
async def test_missing_credentials_never_constructs_private_client(monkeypatch):
    from finance_analysis.paper_trade import runtime

    monkeypatch.setenv("BINANCE_DEMO_API_KEY", "")
    monkeypatch.setenv("BINANCE_DEMO_API_SECRET", "")
    constructor = Mock(side_effect=AssertionError("Must not create client"))
    monkeypatch.setattr(runtime, "DemoClient", constructor)
    assert DemoConfig.from_env().status == "NOT_CONFIGURED"
    await runtime.run_paper_trade(Mock(), Mock())
    constructor.assert_not_called()


def test_account_binding_before_first_snapshot_and_identity_isolation(db_repo):
    repo.bind_account("first")
    assert repo.snapshots()[0] is None
    repo.put_records("order", [{"symbol": SYMBOL, "orderId": 9, "time": 1, "status": "NEW"}])
    with pytest.raises(ValueError, match="DEMO_ACCOUNT_CHANGED"):
        repo.bind_account("other")
    assert repo.records("order")[0]["orderId"] == "9"
    repo.bind_account("first")


def test_global_control_migration_matches_schema():
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).parents[2] / "alembic" / "versions" / "0099_paper_control.py"
    spec = importlib.util.spec_from_file_location("paper_control_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        assert {c["name"] for c in inspect(conn).get_columns(PaperTradeControl.__tablename__)} == set(
            PaperTradeControl.__table__.columns.keys()
        ) - {"leverage_mode"}
        migration.downgrade()
        assert not inspect(conn).has_table(PaperTradeControl.__tablename__)
    engine.dispose()


def test_reconcile_order_candidates_retained_after_partial_snapshot():
    from finance_analysis.integrations.crypto.account_records import reconciliation_orders

    old = {"symbol": SYMBOL, "orderId": "100", "clientOrderId": "old"}
    new = {"symbol": SYMBOL, "algoId": "100", "clientAlgoId": "new"}
    partial = {"reconcile_open_orders": [old], "open_orders": [], "open_algos": [new]}
    assert reconciliation_orders(partial) == [old, new]


def test_crypto_strategy_migration_and_switch_accounting(db_repo):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from finance_analysis.crypto_strategy.catalog import AD402
    from finance_analysis.crypto_strategy.service import overview, switch
    from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    spec = spec_from_file_location(
        "crypto_strategy_migration", Path(__file__).parents[2] / "alembic/versions/0102_crypto_strategy.py"
    )
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    CryptoStrategyPeriod.__table__.drop(db_repo, checkfirst=True)
    from sqlalchemy import text

    with db_repo.begin() as connection:
        connection.execute(text("CREATE TABLE IF NOT EXISTS paper_strategy (symbol TEXT PRIMARY KEY, enabled BOOLEAN, status TEXT)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
    from finance_analysis.database.models.crypto_simulation import SimulationAccount
    for table in (LiveAccountSnapshot, LiveTradeControl, SimulationAccount):
        table.__table__.create(db_repo)
    from datetime import datetime, timezone
    from sqlalchemy import select

    view = {
        "complete": True,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "account": {"totalMarginBalance": "100.125"},
        "configuration": {"dualSidePosition": False},
        "shared_symbols": ["ETHUSDT", "BTCUSDT"],
        "demo_symbols": ["ETHUSDT"],
    }
    repo.save_snapshot(view)
    with repo.session_scope() as s:
        s.add(LiveAccountSnapshot(payload=view))
    switch("paper", AD402, 1)
    switch("paper", AD402, 2)
    switch("live", "tradfi_trend_recovery_4h_1x", 2)
    with repo.session_scope() as s:
        period = s.scalar(
            select(CryptoStrategyPeriod).where(
                CryptoStrategyPeriod.environment == "paper", CryptoStrategyPeriod.ended_at.is_(None)
            )
        )
        now = datetime.now(timezone.utc)
        s.add(
            ContractExecution(
                id="owned-fill-1",
                environment="paper",
                period_id=period.id,
                revision=1,
                symbol="ETHUSDT",
                action="MARKET",
                status="FILLED",
                payload={"filled": "0.1", "order": {"side": "BUY"}, "strategy": AD402},
                created_at=now,
                updated_at=now,
            )
        )
    repo.save_snapshot({**view, "positions": [{"symbol": "ETHUSDT", "positionAmt": "0.1"}]})
    with pytest.raises(ValueError, match="空仓|持仓"):
        switch("paper", "tradfi_trend_recovery_4h_1x", 1)
    repo.save_snapshot({**view, "account": {"totalMarginBalance": "99.99"}, "positions": []})
    switch("paper", "tradfi_trend_recovery_4h_1x", 1)
    result = overview()
    assert result["selected"] == {"paper": "tradfi_trend_recovery_4h_1x", "live": "tradfi_trend_recovery_4h_1x"}
    original = next(item for item in result["items"] if item["key"] == AD402)
    assert original["paper"] is None  # Incomplete fills cannot turn an account balance change into strategy P&L.
    assert original["live"] is None and original["research"]["flexible_cagr_pct"] is not None and len(original["periods"]) == 1
    with db_repo.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert not connection.dialect.has_table(connection, CryptoStrategyPeriod.__tablename__)


def test_snapshot_switches_use_settlement_skip_rollovers_and_isolate_accounts(db_repo, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from finance_analysis.crypto_strategy.catalog import CATALOG, CORR_SWING, TURTLE
    from finance_analysis.crypto_strategy.service import switch_history
    from finance_analysis.database.repositories import live_trade

    monkeypatch.setattr(live_trade, "session_scope", repo.session_scope)

    start = datetime(2026, 6, 1, tzinfo=UTC)

    def period(environment, strategy, begin, end, equity):
        return CryptoStrategyPeriod(
            environment=environment, actor_id=1, strategy=strategy,
            started_at=start + timedelta(minutes=begin), start_equity=100,
            ended_at=start + timedelta(minutes=end) if end is not None else None,
            end_equity=equity,
        )

    with repo.session_scope() as session:
        session.add_all([
            period("paper", CORR_SWING, 0, 1, 101),
            period("live", TURTLE, 0, 2, 999),
            period("paper", CORR_SWING, 1, 3, 123.25),
            period("live", CORR_SWING, 2, None, None),
            # Re-enabling a strategy with no fills moved its baseline after the actual switch.
            period("paper", TURTLE, 7, 8, 124),
            period("paper", CORR_SWING, 8, None, None),
        ])
    monkeypatch.setenv("BINANCE_DEMO_API_KEY", "")
    monkeypatch.setenv("BINANCE_DEMO_API_SECRET", "")
    app = FastAPI()
    app.include_router(paper_trade.router, prefix="/paper")
    app.dependency_overrides[require_admin] = lambda: object()
    with TestClient(app) as client:
        response = client.get("/paper")
        assert response.status_code == 200
        rows = response.json()["strategy_switches"]
    assert len(rows) == 2
    assert rows[0]["time"] == "2026-06-01T00:03:00Z"
    assert float(rows[0]["equity"]) == 123.25
    assert rows[0]["from_name"] == CATALOG[CORR_SWING]["name"]
    assert rows[0]["to_name"] == rows[1]["from_name"] == CATALOG[TURTLE]["name"]
    assert rows[1]["to_name"] == rows[0]["from_name"]
    assert [float(row["equity"]) for row in switch_history("live")] == [999]
