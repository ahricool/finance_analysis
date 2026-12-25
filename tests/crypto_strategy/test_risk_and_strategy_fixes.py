"""Shared venue controls, legacy liquidation recovery and crypto strategy regression tests."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from threading import RLock
from datetime import datetime, timedelta
from decimal import Decimal
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands, execution, risk, simulation as sim
from finance_analysis.crypto_strategy.catalog import config
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState, CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import (
    LiveAccountSnapshot,
    LiveExchangeRecord,
    LiveTradeControl,
    LiveTradeControlEvent,
)
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperExchangeRecord,
    PaperTradeControl,
)
from finance_analysis.database.models.user import User
from finance_analysis.database.repositories import live_trade as live_repo, paper_trade as paper_repo
from finance_analysis.interfaces.api.deps import require_admin
from finance_analysis.interfaces.api.v1.endpoints import live_trade as live_ep, paper_trade as paper_ep
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core

D = Decimal


def _rule(symbol: str):
    return {
        "symbol": symbol,
        "quoteAsset": "USDT",
        "marginAsset": "USDT",
        "contractType": "PERPETUAL",
        "status": "TRADING",
        "underlyingType": "COIN",
        "orderTypes": ["MARKET"],
        "filters": [
            {"filterType": "LOT_SIZE", "minQty": ".001", "maxQty": "1000", "stepSize": ".001"},
            {"filterType": "PRICE_FILTER", "minPrice": "0.01", "maxPrice": "1000000", "tickSize": "0.01"},
        ],
    }


@pytest.fixture
def risk_db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (
        User,
        Notification, LiveExchangeRecord, PaperExchangeRecord,
        FuturesContract,
        SimulationAccount,
        SimulationTrade,
        CryptoStrategyPeriod,
        ContractExecution,
        ContractRiskState,
        PaperTradeControl,
        PaperAccountSnapshot,
        LiveTradeControl,
        LiveTradeControlEvent,
        LiveAccountSnapshot,
    ):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    # StaticPool shares a single SQLite connection between concurrent symbol workers.
    connection_lock = RLock()

    @contextmanager
    def scope():
        with connection_lock, factory.begin() as session:
            yield session

    monkeypatch.setattr(paper_repo, "session_scope", scope)
    monkeypatch.setattr(live_repo, "session_scope", scope)
    with scope() as s:
        s.add(User(id=1, username="admin", email="admin@example.com", password_hash="x", role="admin"))
    yield scope
    engine.dispose()


def _flat_snapshot(equity: str = "5000.00", positions: list[dict] | None = None, *, age_seconds: int = 0) -> dict:
    ts = (utc_now() - timedelta(seconds=age_seconds)).isoformat()
    return {
        "complete": True,
        "synced_at": ts,
        "account": {"totalMarginBalance": equity, "totalWalletBalance": equity},
        "configuration": {"dualSidePosition": False, "canTrade": True},
        "positions": positions or [],
        "open_orders": [],
        "open_algos": [],
    }


@pytest.mark.parametrize("env", ["paper", "live"])
def test_enable_requires_empty_positions(risk_db, env, monkeypatch):
    app = FastAPI()
    ep = paper_ep if env == "paper" else live_ep
    path = f"/api/v1/crypto/{env}-trade"
    app.include_router(ep.router, prefix=path)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=1)
    monkeypatch.setattr(ep, "connection", AsyncMock(return_value={"status": "CONNECTED", "stream_connected": True}))

    snap_repo = paper_repo if env == "paper" else live_repo

    with TestClient(app) as client:
        # 1. No snapshot -> rejected (503)
        assert client.put(f"{path}/control", json={"enabled": True}).status_code == 503

        # 2. Non-empty position (even external/manual NVDAUSDT) -> rejected (409)
        snap_repo.save_snapshot(
            _flat_snapshot(
                "4800.00",
                positions=[{"symbol": "NVDAUSDT", "positionSide": "BOTH", "positionAmt": "3.19"}],
            )
        )
        blocked = client.put(f"{path}/control", json={"enabled": True})
        assert blocked.status_code == 409
        assert "非空仓" in blocked.json()["detail"]
        assert "NVDAUSDT" in blocked.json()["detail"]

        # 3. Flat & fresh -> enabled (200) without creating an account drawdown policy
        snap_repo.save_snapshot(_flat_snapshot("4800.00", positions=[]))
        enabled = client.put(f"{path}/control", json={"enabled": True})
        assert enabled.status_code == 200
        body = enabled.json()
        assert body["enabled"] is True
        assert "drawdown_limit_pct" not in body and "peak_equity" not in body
        assert body["liquidating"] is False

        # 4. Turning off works even if positions exist
        snap_repo.save_snapshot(
            _flat_snapshot(
                "4900.00",
                positions=[{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "-0.01"}],
            )
        )
        disabled = client.put(f"{path}/control", json={"enabled": False})
        assert disabled.status_code == 200 and disabled.json()["enabled"] is False


def _seed_legacy_liquidation(scope, env):
    now = utc_now()
    with scope() as session:
        commands.control(session, env).enabled = False
        session.add(ContractRiskState(environment=env, liquidating=True, triggered_at=now, updated_at=now))


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_account_drawdown_still_executes_shared_strategy_target(risk_db, env):
    repo = paper_repo if env == "paper" else live_repo
    repo.save_snapshot(_flat_snapshot("1000"))
    risk.set_trading_control(env, True, actor_id=1)
    now = utc_now()
    rev = int(now.timestamp() * 1000)
    with risk_db() as session:
        assert session.get(ContractRiskState, env) is None
        # A previous release may have recorded a high-water mark.
        session.add(ContractRiskState(environment=env, peak_equity=D("1000"), liquidating=False, updated_at=now))
        session.add(CryptoStrategyPeriod(
            environment=env, strategy=sim.DUAL_ALPHA_BETA, actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        session.add(SimulationAccount(
            strategy=sim.DUAL_ALPHA_BETA, started=rev, evaluated=rev, decision=rev, status="RUNNING", realized=D(0),
            allocation={"revision": rev, "targets": {"ETHUSDT": {"weight": "0.25", "price": "100", "qty_revision": rev}}},
        ))
    view = _flat_snapshot("800", [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1", "positionInitialMargin": "100"}])
    view["symbol_config"] = [{"symbol": "ETHUSDT", "leverage": 1}]
    view["account"]["availableBalance"] = "700"
    view["open_orders"] = [{"symbol": "BTCUSDT", "orderId": "801"}]
    view["open_algos"] = [{"symbol": "BTCUSDT", "algoId": "901", "clientAlgoId": "existing-stop"}]
    exchange = AsyncMock()
    exchange.positions.return_value = view["positions"]
    exchange.quote.return_value = {"price": "100", "time": rev}
    exchange.open_orders.side_effect = [view["open_orders"], view["open_algos"]]
    exchange.submit.side_effect = lambda order: {
        "symbol": order["symbol"], "clientOrderId": order["newClientOrderId"],
        "orderId": "802", "status": "FILLED", "executedQty": order["quantity"],
    }
    leader = SimpleNamespace(renew=AsyncMock(return_value=True))
    assert await execution.run_cycle(env, exchange, leader, view, [_rule("ETHUSDT")])
    exchange.submit.assert_awaited_once()
    order = exchange.submit.await_args.args[0]
    assert (order["symbol"], order["side"], D(order["quantity"])) == ("ETHUSDT", "BUY", D("1.75"))
    exchange.cancel.assert_not_awaited()
    exchange.cancel_stop.assert_not_awaited()
    assert risk.control_with_risk(env)["enabled"] is True
    with risk_db() as session:
        assert not session.get(ContractRiskState, env).liquidating
        assert session.scalar(select(Notification.id)) is None
        command = session.scalars(select(ContractExecution)).one()
        assert (command.action, command.status) == ("MARKET", "FILLED")


def test_wrapper_excluded_before_cross_section_scoring():
    feat_native = {
        "symbol": "SKHYNIXUSDT",
        "raw_close": 100.0,
        "macro_raw": 60.0,
        "meso_score": 55.0,
        "meso_ext": 0.5,
        "meso_pb_resume": 0.0,
        "comp_brk": 0.0,
        "r_unit": 0.03,
        "ret_24h": 0.04,
        "ret_3d": 0.08,
        "buy_share": 0.54,
        "funding_rate": 0.0001,
        "spread_bps": 1.0,
        "micro_ext": 0.3,
        "opp_rec": 0.0,
        "opp_cont": 0.0,
        "opp_alert95": 0.0,
    }
    feat_wrapper = {**feat_native, "symbol": "KORUUSDT"}
    scored = fa_core.score_universe([feat_native, feat_wrapper], config(sim.CORR_SWING))
    assert scored == fa_core.score_universe([feat_native], config(sim.CORR_SWING))
    assert "KORUUSDT" not in scored


def test_open_close_only_and_universe_exit(monkeypatch):
    engine = create_engine("sqlite://")
    from finance_analysis.database.models.contracts import FuturesMetricSample
    for model in (FuturesContract, FuturesMetricSample, SimulationAccount, SimulationTrade):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    end0 = 25_000 * 720 * sim.MINUTE
    now0 = end0 + 20_000
    with factory.begin() as s:
        s.add_all([FuturesContract(symbol="BTCUSDT", category="COIN"), FuturesContract(symbol="SKHYUSDT", category="ETF")])
        s.add(SimulationAccount(strategy=sim.CORR_SWING, started=now0 - 1000, evaluated=now0 - 1000, realized=D(0), status="RUNNING"))
        # Existing BTCUSDT long (eligible) and SKHYUSDT long (removed from eligible!)
        btc_prof = fa_core.exit_profile(0.10, config(sim.CORR_SWING), D("100"), entry_time=now0 - 1000, signed_quantity=D("2"))
        s.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="BTCUSDT", opened=now0 - 1000, entry=D("100"), quantity=D("2"),
            stage=0, profile={**btc_prof, "mark_price": "100", "mark_time": now0 - 1000},
        ))
        s.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="SKHYUSDT", opened=now0 - 1000, entry=D("100"), quantity=D("1"),
            stage=0, profile={**btc_prof, "mark_price": "100", "mark_time": now0 - 1000},
        ))

    monkeypatch.setattr(fa_core, "contract_features", lambda sym, *a, **kw: {"symbol": sym, "r_unit": 0.10})
    monkeypatch.setattr(fa_core, "score_universe", lambda feats, cfg: {
        f["symbol"]: {"symbol": f["symbol"], "hold_score": 0.4, "entry_score": 0.4, "macro_score": 40.0,
                      "meso_score": 40.0, "r_unit": 0.10, "allow_entry": True, "wrapper_mult": 1.0,
                      "cluster": 1, "pair_group": 0}
        for f in feats
    })
    # Target asks for BTCUSDT at 0.05 (much smaller than held 0.20) -> open_close_only=True MUST keep original 2.0 qty!
    monkeypatch.setattr(fa_core, "select_portfolio", lambda *a, **kw: {"BTCUSDT": 0.05})

    snaps = {
        "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 105.0, "timestamp": now0}, "bars": [], "daily": []},
        "SKHYUSDT": {"symbol": "SKHYUSDT", "quote": {"price": 102.0, "timestamp": now0}, "bars": [], "daily": []},
    }
    with factory.begin() as s:
        s.info["eligible_symbols"] = {"BTCUSDT"}  # SKHYUSDT dropped from venue directory!
        sim.advance_portfolio(s, sim.CORR_SWING, snaps, now0)

    with factory() as s:
        btc = s.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT", SimulationTrade.closed.is_(None)))
        trims = list(s.scalars(select(SimulationTrade).where(SimulationTrade.reason == "REBALANCE_TRIM")))
        skhy = s.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "SKHYUSDT"))
        assert btc is not None and btc.quantity == D("2") and not trims
        assert skhy.closed == now0 and skhy.reason == "UNIVERSE_EXIT" and skhy.profit == D("2")
    engine.dispose()


@pytest.mark.asyncio
async def test_publish_allocation_and_maintain_stop_tighten_exchange_stop_on_ratchet(risk_db):
    now = utc_now()
    stamp = int(now.timestamp() * 1000)
    with risk_db() as s:
        s.add(LiveTradeControl(id=1, enabled=True, updated_at=now - timedelta(seconds=5)))
        s.add(CryptoStrategyPeriod(environment="live", strategy=sim.CORR_SWING, actor_id=1,
                                   started_at=now - timedelta(seconds=5), start_equity=1000))
        s.add(SimulationAccount(strategy=sim.CORR_SWING, started=stamp, evaluated=stamp, realized=0, status="RUNNING"))
        s.flush()
        s.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="BTCUSDT", opened=stamp, entry=D("100"), quantity=D("2"),
            stage=0, profile={"mark_price": "100", "stop_price": "92"},
        ))
        sim.publish_allocation(s, sim.CORR_SWING, stamp)
        first_rev = s.get(SimulationAccount, sim.CORR_SWING).allocation["revision"]

    # Ratchet tightens stop from 92 -> 105 without changing quantity or decision -> revision preserved, stop updated!
    with risk_db() as s:
        acct = s.get(SimulationAccount, sim.CORR_SWING)
        acct.evaluated = stamp + 5000
        tr = s.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        tr.stage = 2
        tr.profile = {**tr.profile, "mark_price": "115", "stop_price": "105"}
        sim.publish_allocation(s, sim.CORR_SWING, stamp + 5000)
        alloc = s.get(SimulationAccount, sim.CORR_SWING).allocation
        assert alloc["revision"] == first_rev
        assert alloc["targets"]["BTCUSDT"]["stop_price"] == "105"

    # Execution maintains stop: cancels old stop at 92 when new tightened stop is 105 (and mark=115 > 105)
    client = Mock()
    client.cancel_stop = AsyncMock()
    client.protect = AsyncMock(side_effect=lambda o: {**o, "algoId": "777", "algoStatus": "NEW"})
    client.positions = AsyncMock(return_value=[{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "2", "markPrice": "115"}])
    leader = AsyncMock()
    leader.renew.return_value = True
    with risk_db() as s:
        s.add(ContractExecution(
            id="fill-1", environment="live", period_id=1, revision=first_rev, symbol="BTCUSDT",
            action="MARKET", status="FILLED", payload={"filled": "2", "order": {"side": "BUY"}, "strategy": sim.CORR_SWING},
            created_at=now, updated_at=now,
        ))
        s.add(ContractExecution(
            id="old-stop", environment="live", period_id=1, revision=first_rev, symbol="BTCUSDT",
            action="STOP", status="WORKING",
            payload={"exchange_id": "555", "order": {"side": "SELL", "quantity": "2", "triggerPrice": "92.00"}, "strategy": sim.CORR_SWING},
            created_at=now, updated_at=now,
        ))
    model = commands.model_state("live")
    with risk_db() as session:
        owned = commands.owned_quantities(commands.fills(session, "live", model["period"]))
    pending = commands.active_commands("live")
    view = {
        "positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "2", "markPrice": "115"}],
        "open_orders": [],
        "open_algos": [{"symbol": "BTCUSDT", "algoId": "555", "clientAlgoId": "old-stop"}],
    }
    assert await execution.maintain_stop("live", client, leader, view, [_rule("BTCUSDT")], model, owned, pending, "BTCUSDT") is True
    client.cancel_stop.assert_awaited_once_with("555")


@pytest.mark.asyncio
async def test_shared_symbols_reuses_last_good_directory_on_transient_failure(monkeypatch):
    factory = httpx.AsyncClient
    fail = False

    def handler(request):
        if fail:
            raise httpx.ConnectTimeout("timeout")
        return httpx.Response(200, json={"symbols": [_rule("BTCUSDT")]})

    monkeypatch.setattr(sim.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(sim, "_UNIVERSE_CACHE", (0.0, [], set()))
    monkeypatch.setattr(sim, "_LAST_GOOD_ELIGIBLE", (0.0, set()))
    monkeypatch.setattr(sim.contracts, "contracts", lambda: [{"symbol": "BTCUSDT"}])
    monkeypatch.setattr(sim, "_open_simulation_symbols", lambda: set())

    syms, elig = await sim._shared_symbols()
    assert syms == ["BTCUSDT"] and elig == {"BTCUSDT"}

    # Expire short cache & fail HTTP -> must reuse last known eligible set instead of wiping to empty!
    fail = True
    monkeypatch.setattr(sim, "_UNIVERSE_CACHE", (0.0, [], set()))
    syms2, elig2 = await sim._shared_symbols()
    assert syms2 == ["BTCUSDT"] and elig2 == {"BTCUSDT"}


def test_migration_0113_contract_risk_state_matches_model():
    path = Path(__file__).parents[2] / "alembic" / "versions" / "0113_contract_risk_state.py"
    spec = importlib.util.spec_from_file_location("migration_0113", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        cols = {c["name"] for c in inspect(conn).get_columns(ContractRiskState.__tablename__)}
        assert cols == set(ContractRiskState.__table__.columns.keys())
        with pytest.raises(RuntimeError, match="irreversible"):
            migration.downgrade()
    engine.dispose()


@pytest.mark.asyncio
async def test_live_hedge_liquidation_allowed_and_retry_chunking_no_deadlock(risk_db, monkeypatch):
    """Covers C1 (Live hedge close), C2 (retry after failure + maxQty chunking + -2013 recovery), C4 (LIQUIDATE isolation & period rollover)."""
    from finance_analysis.integrations.crypto.binance_live import LiveExecutionClient, LiveReadError
    from finance_analysis.live_trade.config import LiveConfig

    now = utc_now()
    # 1. Verify LiveExecutionClient.submit accepts hedge-mode closing orders and rejects hedge-mode opens.
    submitted = []

    def handler(request):
        submitted.append(request.url.path)
        return httpx.Response(200, json={"orderId": 999, "symbol": "BTCUSDT", "status": "FILLED", "executedQty": "1"})

    client_http = LiveExecutionClient(
        LiveConfig(key="k", secret="s"),
        transport=httpx.MockTransport(handler),
    )
    await client_http.submit({"symbol": "BTCUSDT", "type": "MARKET", "side": "SELL", "positionSide": "LONG", "quantity": "1"})
    await client_http.submit({"symbol": "BTCUSDT", "type": "MARKET", "side": "BUY", "positionSide": "SHORT", "quantity": "1"})
    with pytest.raises(ValueError, match="INVALID_PORTFOLIO_ORDER"):
        await client_http.submit({"symbol": "BTCUSDT", "type": "MARKET", "side": "BUY", "positionSide": "LONG", "quantity": "1"})
    await client_http.close()

    # 2. Seed Live account with an existing strategy period + strategy fill + external position, then resume a pre-upgrade liquidation.
    live_repo.save_snapshot(_flat_snapshot("1000"))
    risk.set_trading_control("live", True, actor_id=1)
    with risk_db() as s:
        s.add(CryptoStrategyPeriod(
            environment="live", strategy=sim.TRADFI, actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.flush()
        period = commands.selection(s, "live")
        s.add(ContractExecution(
            id="strat-fill-1", environment="live", period_id=period.id, revision=1, symbol="BTCUSDT",
            action="MARKET", status="FILLED",
            payload={"filled": "1", "order": {"side": "BUY"}, "strategy": sim.TRADFI},
            created_at=now, updated_at=now,
        ))

    # Existing liquidation with 150 qty (exceeds MARKET_LOT_SIZE maxQty=50 -> must chunk to 50)
    # First attempt fails with transient -1003; after cooldown retry succeeds!
    view = {
        "complete": True,
        "synced_at": now.isoformat(),
        "sync_started": int(now.timestamp() * 1000),
        "account": {"totalMarginBalance": "800"},
        "positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "150", "entryPrice": "100", "unRealizedProfit": "-200"}],
        "open_orders": [],
        "open_algos": [],
    }
    _seed_legacy_liquidation(risk_db, "live")
    monkeypatch.setattr(commands, "LIQUIDATION_RETRY_SECONDS", 0)
    rule_max50 = {
        **_rule("BTCUSDT"),
        "filters": [
            {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "maxQty": "50", "stepSize": "0.001"},
            {"filterType": "PRICE_FILTER", "minPrice": "0.1", "maxPrice": "1000000", "tickSize": "0.1"},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ],
    }

    leader = SimpleNamespace(renew=AsyncMock(return_value=True))
    calls = []

    async def fake_submit(order):
        calls.append(order)
        if len(calls) == 1:
            raise LiveReadError(-1003, uncertain=False)
        return {
            "orderId": 777 + len(calls),
            "clientOrderId": order["newClientOrderId"],
            "symbol": order["symbol"],
            "status": "FILLED",
            "executedQty": order["quantity"],
        }

    fake_client = SimpleNamespace(
        submit=AsyncMock(side_effect=fake_submit),
        query=AsyncMock(side_effect=LiveReadError(-2013)),
        cancel_stop=AsyncMock(),
        cancel=AsyncMock(),
    )

    # Cycle 1: resumes liquidation, claims chunked to 50, fails with -1003 -> FAILED (not stuck!)
    acted1 = await execution.run_cycle("live", fake_client, leader, view, [rule_max50])
    assert acted1 is True
    assert D(calls[0]["quantity"]) == D("50")

    # Verify M2: claim_order is blocked while liquidating=True even for reduce_only/protection
    with risk_db() as s:
        assert s.get(ContractRiskState, "live").liquidating is True
        period_id = commands.selection(s, "live").id
    assert commands.claim_order(
        "live", {"period": period_id, "revision": 1}, "BTCUSDT", "exit", {"reduce_only": True, "order": {}},
    ) is None

    # Cycle 2: retries liquidation with a fresh attempt key and succeeds!
    acted2 = await execution.run_cycle("live", fake_client, leader, view, [rule_max50])
    assert acted2 is True
    assert len(calls) == 2
    assert calls[1]["newClientOrderId"] != calls[0]["newClientOrderId"]
    assert D(calls[1]["quantity"]) == D("50")

    # Verify C4: liquidation rows have action="LIQUIDATE" & period_id=None (owned_quantities NOT polluted!)
    with risk_db() as s:
        liq_rows = list(s.scalars(select(ContractExecution).where(ContractExecution.action == "LIQUIDATE")))
        assert len(liq_rows) == 2
        assert all(r.period_id is None for r in liq_rows)
        owned_before_reenable = commands.owned_quantities(commands.fills(s, "live", period_id))
        assert owned_before_reenable == {"BTCUSDT": D("1")}

    # Cycle 3: flat account completes liquidation
    flat_view = {**view, "positions": []}
    await execution.run_cycle("live", fake_client, leader, flat_view, [rule_max50])
    assert risk.risk_summary("live")["liquidating"] is False

    # Manual re-enable rolls over CryptoStrategyPeriod so owned_quantities cleanly starts at {}!
    live_repo.save_snapshot(_flat_snapshot("800"))
    res = risk.set_trading_control("live", True, actor_id=1)
    assert res["enabled"] is True
    with risk_db() as s:
        new_period = commands.selection(s, "live")
        assert new_period is not None and new_period.id != period_id
        assert commands.owned_quantities(commands.fills(s, "live", new_period.id)) == {}


def test_enable_gate_synced_at_freshness_open_orders_and_idempotency(risk_db):
    """Covers H1: stale observed_at + fresh synced_at allowed, open_orders rejected, already-enabled idempotent."""
    now = utc_now()
    # 1. In-place snapshot refresh: observed_at is 120s old, but synced_at is fresh (now) -> MUST pass!
    with risk_db() as s:
        s.add(PaperAccountSnapshot(
            observed_at=now - timedelta(seconds=120),
            payload={
                "complete": True,
                "synced_at": now.isoformat(),
                "account": {"totalMarginBalance": "5000"},
                "positions": [],
                "open_orders": [{"symbol": "ETHUSDT", "orderId": 1}],
                "open_algos": [],
            },
        ))
    # Rejected because of resting open order
    with pytest.raises(ValueError, match="未成交挂单"):
        risk.set_trading_control("paper", True)

    # Remove open order -> succeeds despite observed_at being 120s old!
    with risk_db() as s:
        snap = s.scalar(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1))
        snap.payload = {**snap.payload, "open_orders": []}
    res = risk.set_trading_control("paper", True)
    assert res["enabled"] is True

    # Re-enabling while already enabled with open positions is idempotent (does not 409)
    with risk_db() as s:
        s.add(PaperAccountSnapshot(
            observed_at=now,
            payload={
                "complete": True,
                "synced_at": now.isoformat(),
                "account": {"totalMarginBalance": "5200"},
                "positions": [{"symbol": "BTCUSDT", "positionAmt": "0.1"}],
                "open_orders": [],
                "open_algos": [],
            },
        ))
    again = risk.set_trading_control("paper", True)
    assert again["enabled"] is True and again["updated_at"] == res["updated_at"]


def test_wrapper_penalty_exits_losing_wrapper_faster_not_slower():
    """Covers H4: directional holding penalty makes losing leveraged wrappers exit faster, never slower."""
    settings = {
        "universe_policy": "all19_tiered",
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.16,
        "top_k": 3,
        "max_slot_weight": 0.42,
        "max_gross_weight": 1.0,
        "target_port_vol": 0.28,
    }
    # Long KORUUSDT (3x wrapper) with hold_score = -0.05:
    # For a 1x coin, -0.05 >= -0.08 stays held; for 3x wrapper, eff_hold = -0.05 - 0.10 = -0.15 < -0.08 -> MUST EXIT!
    scored = {
        "KORUUSDT": {
            "symbol": "KORUUSDT",
            "production_close": 100.0,
            "hold_score": -0.05,
            "entry_score": -0.05,
            "macro_score": -5.0,
            "meso_score": -5.0,
            "meso_ext": 0.0,
            "r_unit": 0.04,
            "allow_entry": True,
            "wrapper_mult": 3.0,
            "cluster": 5,
            "pair_group": 1,
        },
        "BTCUSDT": {
            "symbol": "BTCUSDT",
            "production_close": 100.0,
            "hold_score": -0.05,
            "entry_score": -0.05,
            "macro_score": -5.0,
            "meso_score": -5.0,
            "meso_ext": 0.0,
            "r_unit": 0.04,
            "allow_entry": True,
            "wrapper_mult": 1.0,
            "cluster": 1,
            "pair_group": 0,
        },
    }
    weights = fa_core.select_portfolio(scored, {"KORUUSDT": 1, "BTCUSDT": 1}, settings)
    assert "KORUUSDT" not in weights
    assert "BTCUSDT" in weights


@pytest.mark.asyncio
async def test_maintain_stop_requires_mark_buffer_before_canceling_working_stop(risk_db):
    """Covers M1: do not cancel active stop when mark is missing or within 0.15% of desired trigger."""
    now = utc_now()
    rev = int(now.timestamp() * 1000)
    with risk_db() as s:
        s.add(LiveTradeControl(id=1, enabled=True, updated_at=now))
        s.add(SimulationAccount(
            strategy=sim.CORR_SWING, started=rev, evaluated=rev, decision=rev,
            status="RUNNING", realized=D(0),
            allocation={
                "revision": rev, "decision": rev, "quantities": {"BTCUSDT": "2"},
                "targets": {"BTCUSDT": {"weight": "0.3", "price": "100", "stop_price": "99.95"}},
            },
        ))
        s.add(CryptoStrategyPeriod(
            environment="live", strategy=sim.CORR_SWING, actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.add(ContractExecution(
            id="f1", environment="live", period_id=1, revision=rev, symbol="BTCUSDT",
            action="MARKET", status="FILLED", payload={"filled": "2", "order": {"side": "BUY"}, "strategy": sim.CORR_SWING},
            created_at=now, updated_at=now,
        ))
        s.add(ContractExecution(
            id="s1", environment="live", period_id=1, revision=rev, symbol="BTCUSDT",
            action="STOP", status="WORKING",
            payload={"exchange_id": "888", "order": {"side": "SELL", "quantity": "2", "triggerPrice": "92.00"}, "strategy": sim.CORR_SWING},
            created_at=now, updated_at=now,
        ))
    model = commands.model_state("live")
    with risk_db() as session:
        owned = commands.owned_quantities(commands.fills(session, "live", model["period"]))
    pending = commands.active_commands("live")
    leader = SimpleNamespace(renew=AsyncMock(return_value=True))
    client = SimpleNamespace(cancel_stop=AsyncMock())

    # Mark missing -> must NOT cancel
    view_no_mark = {"positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "2"}], "open_orders": [], "open_algos": []}
    assert await execution.maintain_stop("live", client, leader, view_no_mark, [_rule("BTCUSDT")], model, owned, pending, "BTCUSDT") is False

    # Mark too close (100.0 vs trigger 99.95 -> 0.05% < 0.15% buffer) -> must NOT cancel
    view_close_mark = {"positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "2", "markPrice": "100.0"}], "open_orders": [], "open_algos": []}
    assert await execution.maintain_stop("live", client, leader, view_close_mark, [_rule("BTCUSDT")], model, owned, pending, "BTCUSDT") is False
    client.cancel_stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_missing_order_recovers_after_grace_window(risk_db):
    """Covers C2: stale SENDING/UNKNOWN order returning -2013 transitions to FAILED after 60s grace window."""
    from finance_analysis.integrations.crypto.binance_live import LiveReadError

    old = utc_now() - timedelta(seconds=120)
    with risk_db() as s:
        s.add(ContractExecution(
            id="stale-1", environment="live", period_id=None, revision=1, symbol="BTCUSDT",
            action="LIQUIDATE", status="SENDING", payload={"order": {"side": "SELL"}},
            created_at=old, updated_at=old,
        ))
    row = commands.active_commands("live")[0]
    client = SimpleNamespace(query=AsyncMock(side_effect=LiveReadError(-2013)))
    await execution.reconcile("live", client, row, {"open_orders": [], "open_algos": []})
    assert commands.active_commands("live") == []
    with risk_db() as s:
        assert s.get(ContractExecution, "stale-1").status == "FAILED"


def test_round2_guards_working_stop_switch_block_and_hedge_cooldown_isolation(risk_db):
    """Covers R2-M2 (WORKING stop blocks enable), R2-M3 (switch blocked while liquidating), R2-M4 (hedge side cooldown isolation)."""
    from finance_analysis.crypto_strategy import service

    now = utc_now()
    # R2-M2: unreconciled WORKING stop blocks enabling even if account snapshot is flat
    paper_repo.save_snapshot(_flat_snapshot("5000"))
    with risk_db() as s:
        s.add(ContractExecution(
            id="working-stop-1", environment="paper", period_id=1, revision=1, symbol="BTCUSDT",
            action="STOP", status="WORKING", payload={"order": {"side": "SELL"}},
            created_at=now, updated_at=now,
        ))
    with pytest.raises(ValueError, match="待核对"):
        risk.set_trading_control("paper", True, actor_id=1)

    # R2-M3: service.switch() is blocked while ContractRiskState.liquidating is True
    with risk_db() as s:
        s.add(ContractRiskState(environment="live", liquidating=True, updated_at=now))
    with pytest.raises(ValueError, match="清仓"):
        service.switch("live", sim.TRADFI, 1)

    # R2-M4: failed LONG liquidation cooldown does NOT block SHORT liquidation on the same symbol
    trigger_tag = int(now.timestamp() * 1000)
    with risk_db() as s:
        s.add(ContractExecution(
            id="liq-long-fail", environment="live", period_id=None, revision=trigger_tag, symbol="BTCUSDT",
            action="LIQUIDATE", status="FAILED", reason="-1003",
            payload={"filled": "0", "order": {"symbol": "BTCUSDT", "side": "SELL", "positionSide": "LONG"}},
            created_at=now, updated_at=now,
        ))
    # LONG is in cooldown -> None
    assert commands.claim_liquidation_order(
        "live", trigger_tag, "BTCUSDT", "LONG:1",
        {"order": {"symbol": "BTCUSDT", "side": "SELL", "positionSide": "LONG"}},
    ) is None
    # SHORT is NOT blocked by LONG's cooldown -> succeeds!
    short_key = commands.claim_liquidation_order(
        "live", trigger_tag, "BTCUSDT", "SHORT:1",
        {"order": {"symbol": "BTCUSDT", "side": "BUY", "positionSide": "SHORT"}},
    )
    assert short_key is not None


@pytest.mark.asyncio
async def test_migration_0113_retires_legacy_paper_tables_and_liquidates_existing_positions(monkeypatch):
    """0113 drops legacy paper_strategy/paper_intent, disables Paper switch, and forces liquidation if legacy rows existed."""
    from sqlalchemy import text

    path_0097 = Path(__file__).parents[2] / "alembic" / "versions" / "0097_paper_trade.py"
    path_0099 = Path(__file__).parents[2] / "alembic" / "versions" / "0099_paper_control.py"
    path_0113 = Path(__file__).parents[2] / "alembic" / "versions" / "0113_contract_risk_state.py"

    def _load(name, p):
        spec = importlib.util.spec_from_file_location(name, p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    m0097, m0099, m0113 = _load("m0097", path_0097), _load("m0099", path_0099), _load("m0113", path_0113)

    # Case A: empty legacy tables -> drops tables cleanly WITHOUT setting liquidating=True
    engine_empty = create_engine("sqlite://")
    with engine_empty.begin() as conn:
        op_ctx = Operations(MigrationContext.configure(conn))
        m0097.op = m0099.op = m0113.op = op_ctx
        m0097.upgrade()
        m0099.upgrade()
        conn.execute(text("INSERT INTO paper_trade_control (id, enabled, updated_at) VALUES (1, 1, '2026-11-30T00:00:00+00:00')"))
        m0113.upgrade()
        assert not inspect(conn).has_table("paper_strategy")
        assert not inspect(conn).has_table("paper_intent")
        assert conn.execute(text("SELECT enabled FROM paper_trade_control WHERE id = 1")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM contract_risk_state")).scalar_one() == 0
    engine_empty.dispose()

    # Case B: legacy paper_strategy row exists -> disables Paper switch, drops tables, sets liquidating=True,
    # and Trader cancels open algos/orders & market-closes every existing position using deterministic trigger_tag!
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (ContractExecution, CryptoStrategyPeriod, Notification, User):
        model.__table__.create(engine)
    with engine.begin() as conn:
        op_ctx = Operations(MigrationContext.configure(conn))
        m0097.op = m0099.op = m0113.op = op_ctx
        m0097.upgrade()
        m0099.upgrade()
        conn.execute(text("INSERT INTO paper_trade_control (id, enabled, updated_at) VALUES (1, 1, '2026-11-30T00:00:00+00:00')"))
        conn.execute(
            text(
                "INSERT INTO paper_strategy (symbol, enabled, config, cursor, status, updated_at) "
                "VALUES ('ETHUSDT', 0, '{}', 0, 'LEGACY_EXIT_ONLY', '2026-11-30T00:00:00+00:00')"
            )
        )
        m0113.upgrade()
        assert not inspect(conn).has_table("paper_strategy")
        assert not inspect(conn).has_table("paper_intent")
        assert conn.execute(text("SELECT enabled FROM paper_trade_control WHERE id = 1")).scalar_one() == 0
        conn.execute(text("ALTER TABLE paper_trade_control ADD COLUMN leverage_mode VARCHAR(16) DEFAULT 'fixed' NOT NULL"))
        row = conn.execute(
            text("SELECT environment, liquidating, triggered_at FROM contract_risk_state WHERE environment = 'paper'")
        ).one()
        assert row[0] == "paper" and bool(row[1]) is True and row[2] is None

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    @contextmanager
    def scope():
        with factory.begin() as session:
            yield session

    monkeypatch.setattr(paper_repo, "session_scope", scope)
    now = utc_now()
    submitted: list[dict] = []
    canceled_stops: list[str] = []
    canceled_orders: list[tuple] = []

    async def fake_submit(order):
        submitted.append(order)
        return {
            "orderId": 900 + len(submitted),
            "clientOrderId": order["newClientOrderId"],
            "symbol": order["symbol"],
            "status": "FILLED",
            "executedQty": order["quantity"],
        }

    client = SimpleNamespace(
        cancel_stop=AsyncMock(side_effect=lambda aid: canceled_stops.append(aid)),
        cancel=AsyncMock(side_effect=lambda sym, oid, algo=False: canceled_orders.append((sym, oid, algo))),
        submit=AsyncMock(side_effect=fake_submit),
        query=AsyncMock(),
    )
    leader = SimpleNamespace(renew=AsyncMock(return_value=True))
    base_view = {
        "complete": True,
        "synced_at": now.isoformat(),
        "sync_started": int(now.timestamp() * 1000),
        "account": {"totalMarginBalance": "5000"},
    }

    # Step 1: cancel legacy algo stop
    view1 = {
        **base_view,
        "positions": [{"symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "0.5", "entryPrice": "2000"}],
        "open_algos": [{"symbol": "ETHUSDT", "algoId": "701", "clientAlgoId": "legacy-stop"}],
        "open_orders": [{"symbol": "ETHUSDT", "orderId": "801"}],
    }
    assert await execution.run_cycle("paper", client, leader, view1, [_rule("ETHUSDT")]) is True
    assert canceled_stops == ["701"]

    # Step 2: cancel resting normal order
    view2 = {**view1, "open_algos": []}
    assert await execution.run_cycle("paper", client, leader, view2, [_rule("ETHUSDT")]) is True
    assert canceled_orders == [("ETHUSDT", "801", False)]

    # Step 3: market-close legacy position with reduceOnly=true
    view3 = {**view2, "open_orders": []}
    assert await execution.run_cycle("paper", client, leader, view3, [_rule("ETHUSDT")]) is True
    assert len(submitted) == 1
    assert submitted[0]["symbol"] == "ETHUSDT"
    assert submitted[0]["side"] == "SELL"
    assert submitted[0]["quantity"] == "0.5"
    assert submitted[0]["reduceOnly"] == "true"

    # Step 4: account now flat -> complete_liquidation clears liquidating=False
    view4 = {**view3, "positions": []}
    assert await execution.run_cycle("paper", client, leader, view4, [_rule("ETHUSDT")]) is False
    assert risk.risk_summary("paper")["liquidating"] is False
    engine.dispose()


@pytest.mark.parametrize("env,ep,repo", [("paper", paper_ep, paper_repo), ("live", live_ep, live_repo)])
@pytest.mark.asyncio
async def test_confirmed_close_all_then_switch_strategy(risk_db, env, ep, repo, monkeypatch):
    from finance_analysis.crypto_strategy import service
    from finance_analysis.interfaces.api.v1.endpoints import contract_execution

    app = FastAPI()
    path = f"/api/v1/crypto/{env}-trade"
    app.include_router(ep.router, prefix=path)
    wake = AsyncMock()
    monkeypatch.setattr(contract_execution, "wake_trader", wake)
    connection = AsyncMock(return_value={"status": "WAITING"})
    monkeypatch.setattr(ep, "connection", connection)
    repo.save_snapshot(_flat_snapshot())
    first, second = list(sim.ACTIVE_CATALOG)[:2]
    service.switch(env, first, 1)
    risk.set_trading_control(env, True, 1)
    positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.012"},
        {"symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "-2"},
    ]
    view = _flat_snapshot(positions=positions)
    view.update(open_algos=[{"symbol": "BTCUSDT", "algoId": "70"}],
                open_orders=[{"symbol": "ETHUSDT", "orderId": "80"}])
    body = {"confirmed": True, "synced_at": view["synced_at"], "positions": [
        {"symbol": p["symbol"], "position_side": p["positionSide"], "amount": p["positionAmt"]} for p in positions
    ]}
    url = f"{path}/close-all"
    with TestClient(app) as api:
        assert api.post(url, json=body).status_code == 401
        app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=1)
        assert api.post(url, json={**body, "confirmed": False}).status_code == 422
        assert api.post(url, json=body).status_code == 503
        connection.return_value = {"status": "CONNECTED"}
        assert api.post(url, json=body).status_code == 409
        repo.save_snapshot(_flat_snapshot(positions=positions, age_seconds=100))
        assert api.post(url, json=body).status_code == 409
        repo.save_snapshot({**view, "complete": False})
        assert api.post(url, json=body).status_code == 409
        repo.save_snapshot(view)
        assert api.post(url, json={**body, "positions": body["positions"][:1]}).status_code == 409
        assert risk.control_with_risk(env)["enabled"]
        wake.assert_not_called()

        commands.queue_leverage(env, "ETHUSDT", 3, "before-close", 1)
        result = api.post(url, json=body)
        assert result.status_code == 202 and result.json()["liquidating"] and not result.json()["enabled"]
        assert api.post(url, json=body).status_code == 409
        assert not risk.risk_summary("live" if env == "paper" else "paper")["liquidating"]
        wake.assert_awaited_once_with(env)
    with risk_db() as session:
        receipt = session.scalar(select(ContractExecution).where(ContractExecution.action == "CLOSE_ALL"))
        assert receipt.payload["actor_id"] == 1
        if env == "live":
            event = session.scalar(select(LiveTradeControlEvent).where(LiveTradeControlEvent.enabled.is_(False)))
            assert event.actor_id == 1 and event.previous
    assert not commands.active_commands(env)
    with pytest.raises(ValueError, match="清仓"):
        service.switch(env, second, 1)
    with pytest.raises(ValueError, match="清仓"):
        risk.set_trading_control(env, True, 1)

    async def fill(order):
        return {**order, "clientOrderId": order["newClientOrderId"], "orderId": "9",
                "status": "FILLED", "executedQty": order["quantity"]}

    client = SimpleNamespace(
        sync_clock=AsyncMock(), balances=AsyncMock(return_value=[{"accountAlias": "demo"}]),
        positions=AsyncMock(return_value=positions),
        open_orders=AsyncMock(side_effect=lambda algo=False: view["open_algos" if algo else "open_orders"]),
        cancel_stop=AsyncMock(), cancel=AsyncMock(), submit=AsyncMock(side_effect=fill),
    )
    leader = execution.ExecutionGate(SimpleNamespace(renew=AsyncMock(return_value=True)), asyncio.Event())

    stale = {**_flat_snapshot(), "sync_started": risk.risk_summary(env)["manual_revision"] - 1}
    assert await execution.run_cycle(env, client, leader, stale, [])
    assert risk.risk_summary(env)["liquidating"]
    client.submit.assert_not_called()

    async def cycle():
        view["sync_started"] = execution.millis()
        view["synced_at"] = utc_now().isoformat()
        repo.save_snapshot(view)
        return await execution.run_cycle(env, client, leader, view, [_rule(p["symbol"]) for p in positions])

    bind = paper_repo.bind_account if env == "paper" else live_repo.bind
    await execution.expedite_close(env, client, leader, [_rule(p["symbol"]) for p in positions], bind)
    client.cancel_stop.assert_awaited_once_with("70")
    client.cancel.assert_awaited_once_with("ETHUSDT", "80", False)
    assert risk.control_with_risk(env)["liquidating"]
    submitted = {call.args[0]["symbol"]: call.args[0] for call in client.submit.await_args_list}
    for index, side in enumerate(("SELL", "BUY")):
        order = submitted[positions[index]["symbol"]]
        assert order["side"] == side and order["type"] == "MARKET" and order["reduceOnly"] == "true"
        assert D(order["quantity"]) == abs(D(positions[index]["positionAmt"]))
    view.update(positions=[], open_orders=[], open_algos=[])
    assert not await cycle()
    assert client.submit.await_count == 2
    assert not risk.control_with_risk(env)["liquidating"]
    assert not risk.control_with_risk(env)["enabled"]
    service.switch(env, second, 1)
    with risk_db() as session:
        assert commands.selection(session, env).strategy == second
    repo.save_snapshot(_flat_snapshot(positions=positions))
    with pytest.raises(ValueError, match="清仓状态已变化"):
        risk.request_close_all(env, 1, datetime.fromisoformat(body["synced_at"]),
                               [(p["symbol"], "BOTH", D(p["positionAmt"])) for p in positions])


def test_no_individual_close_or_cancel_endpoints_on_paper_or_live(risk_db):
    """Account close-all does not expose manual per-order actions."""
    for env, ep in (("paper", paper_ep), ("live", live_ep)):
        app = FastAPI()
        prefix = f"/api/v1/crypto/{env}-trade"
        app.include_router(ep.router, prefix=prefix)
        app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=1)
        with TestClient(app) as client:
            assert client.post(f"{prefix}/close", json={}).status_code == 404
            assert client.post(f"{prefix}/cancel", json={}).status_code == 404
            assert client.post(f"{prefix}/orders", json={}).status_code == 404


@pytest.mark.asyncio
async def test_round1_fixes_leverage_no_deadlock_stop_pending_guard_switch_flat_and_0113_snapshot_exposure(risk_db, monkeypatch):
    """Regression coverage for Round 1 C1, H1, H2, M2, M3."""
    from uuid import uuid4
    from sqlalchemy import text
    from finance_analysis.crypto_strategy import leverage, service

    now = utc_now()
    # C1 + M2 + H1: QUEUED LEVERAGE must NEVER deadlock liquidation; pending STOP blocks complete_liquidation;
    # completing liquidation immediately rolls over active CryptoStrategyPeriod so disabled Paper stays clean.
    paper_repo.save_snapshot(_flat_snapshot("1000"))
    risk.set_trading_control("paper", True, actor_id=1)
    with risk_db() as s:
        s.add(CryptoStrategyPeriod(
            environment="paper", strategy=sim.CORR_SWING, actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.flush()
        old_period_id = commands.selection(s, "paper").id
        s.add(ContractExecution(
            id="lev-q-1", environment="paper", period_id=None, revision=None, symbol="BTCUSDT",
            action="LEVERAGE", status="QUEUED", payload={"leverage": 3, "actor_id": 1},
            created_at=now, updated_at=now,
        ))
        s.add(ContractExecution(
            id="fill-pre-1", environment="paper", period_id=old_period_id, revision=1, symbol="BTCUSDT",
            action="MARKET", status="FILLED", payload={"filled": "1", "order": {"side": "BUY"}, "strategy": sim.CORR_SWING},
            created_at=now, updated_at=now,
        ))

    _seed_legacy_liquidation(risk_db, "paper")
    submitted = []

    async def fake_submit(order):
        submitted.append(order)
        return {
            "orderId": 500 + len(submitted),
            "clientOrderId": order["newClientOrderId"],
            "symbol": order["symbol"],
            "status": "FILLED",
            "executedQty": order["quantity"],
        }

    client = SimpleNamespace(
        submit=AsyncMock(side_effect=fake_submit),
        query=AsyncMock(return_value={}),
        cancel_stop=AsyncMock(),
        cancel=AsyncMock(),
        set_leverage=AsyncMock(return_value={"symbol": "BTCUSDT", "leverage": 3}),
    )
    leader = SimpleNamespace(renew=AsyncMock(return_value=True))
    breach_view = {
        "complete": True,
        "synced_at": now.isoformat(),
        "sync_started": int(now.timestamp() * 1000),
        "account": {"totalMarginBalance": "800"},
        "positions": [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1", "entryPrice": "100"}],
        "open_orders": [],
        "open_algos": [],
    }
    # C1: Even with QUEUED LEVERAGE on BTCUSDT, liquidation immediately claims and submits close!
    assert await execution.run_cycle("paper", client, leader, breach_view, [_rule("BTCUSDT")]) is True
    assert len(submitted) == 1 and submitted[0]["symbol"] == "BTCUSDT"
    # C1: While liquidating=True, new leverage requests are rejected.
    with pytest.raises(ValueError, match="清仓"):
        commands.queue_leverage("paper", "ETHUSDT", 2, uuid4(), 1)
    with pytest.raises(ValueError, match="清仓"):
        leverage.queue_batch("paper", 2, ["BTCUSDT"], uuid4(), 1)

    # M2: A pending STOP command in CANCELING prevents premature complete_liquidation even when flat
    with risk_db() as s:
        s.add(ContractExecution(
            id="stop-canceling-1", environment="paper", period_id=old_period_id, revision=1, symbol="BTCUSDT",
            action="STOP", status="CANCELING", payload={"order": {"side": "SELL"}},
            created_at=now, updated_at=now,
        ))
    flat_view = {**breach_view, "positions": []}
    await execution.run_cycle("paper", client, leader, flat_view, [_rule("BTCUSDT")])
    assert risk.risk_summary("paper")["liquidating"] is True

    # Once STOP finishes canceling, liquidation completes AND immediately rolls over Period (H1)!
    commands.transition("paper", "stop-canceling-1", "CANCELED")
    await execution.run_cycle("paper", client, leader, flat_view, [_rule("BTCUSDT")])
    assert risk.risk_summary("paper")["liquidating"] is False
    with risk_db() as s:
        new_period = commands.selection(s, "paper")
        assert new_period is not None and new_period.id != old_period_id
        assert new_period.start_equity == D("800")
        assert commands.owned_quantities(commands.fills(s, "paper", new_period.id)) == {}

    # H2: service.switch() blocks unowned/external positions & open orders, and accepts stale observed_at with fresh synced_at
    with risk_db() as s:
        s.add(PaperAccountSnapshot(
            observed_at=now - timedelta(seconds=120),
            payload={
                "complete": True,
                "synced_at": now.isoformat(),
                "account": {"totalMarginBalance": "800"},
                "configuration": {"dualSidePosition": False, "canTrade": True},
                "positions": [{"symbol": "ETHUSDT", "positionAmt": "0.5"}],
                "open_orders": [],
                "open_algos": [],
            },
        ))
    with pytest.raises(ValueError, match="非空仓"):
        service.switch("paper", sim.TRADFI, 1)
    with risk_db() as s:
        snap = s.scalar(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1))
        snap.payload = {**snap.payload, "positions": [], "open_orders": [{"symbol": "ETHUSDT", "orderId": 1}]}
    with pytest.raises(ValueError, match="未成交挂单"):
        service.switch("paper", sim.TRADFI, 1)
    with risk_db() as s:
        snap = s.scalar(select(PaperAccountSnapshot).order_by(PaperAccountSnapshot.id.desc()).limit(1))
        snap.payload = {**snap.payload, "open_orders": []}
    # Succeeds even though observed_at is 120s old because synced_at is fresh!
    service.switch("paper", sim.TRADFI, 1)

    # M3: 0113 triggers Paper liquidation if latest paper_account_snapshot has exposure even when legacy tables are empty
    path_0097 = Path(__file__).parents[2] / "alembic" / "versions" / "0097_paper_trade.py"
    path_0099 = Path(__file__).parents[2] / "alembic" / "versions" / "0099_paper_control.py"
    path_0113 = Path(__file__).parents[2] / "alembic" / "versions" / "0113_contract_risk_state.py"

    def _load(name, p):
        sp = importlib.util.spec_from_file_location(name, p)
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
        return mod

    m0097, m0099, m0113 = _load("m0097_m3", path_0097), _load("m0099_m3", path_0099), _load("m0113_m3", path_0113)
    eng = create_engine("sqlite://")
    with eng.begin() as conn:
        op_ctx = Operations(MigrationContext.configure(conn))
        m0097.op = m0099.op = m0113.op = op_ctx
        m0097.upgrade()
        m0099.upgrade()
        conn.execute(text("INSERT INTO paper_trade_control (id, enabled, updated_at) VALUES (1, 1, '2026-11-30T00:00:00+00:00')"))
        conn.execute(text(
            "INSERT INTO paper_account_snapshot (observed_at, payload) "
            "VALUES ('2026-11-30T00:00:00+00:00', '{\"positions\": [{\"symbol\": \"BTCUSDT\", \"positionAmt\": \"0.02\"}]}')"
        ))
        m0113.upgrade()
        assert conn.execute(text("SELECT enabled FROM paper_trade_control WHERE id = 1")).scalar_one() == 0
        assert bool(conn.execute(text("SELECT liquidating FROM contract_risk_state WHERE environment = 'paper'")).scalar_one()) is True
    eng.dispose()


def test_round2_no_double_period_rollover_on_downtime_deposit_and_stop_retry_cap(risk_db):
    """Regression coverage for Round 2 M1 (no fabricated PnL from post-liquidation deposit) and L1 (STOP retry cap)."""
    from finance_analysis.crypto_strategy import service

    now = utc_now()
    # M1: Start at 1000, fill a trade, resume a pre-upgrade liquidation at 800.
    live_repo.save_snapshot(_flat_snapshot("1000"))
    risk.set_trading_control("live", True, actor_id=1)
    with risk_db() as s:
        s.add(CryptoStrategyPeriod(
            environment="live", strategy=sim.TRADFI, actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.flush()
        p1 = commands.selection(s, "live")
        s.add(ContractExecution(
            id="m1-fill", environment="live", period_id=p1.id, revision=1, symbol="BTCUSDT",
            action="MARKET", status="FILLED",
            payload={"filled": "1", "order": {"side": "BUY"}, "strategy": sim.TRADFI},
            created_at=now, updated_at=now,
        ))
    # Complete the previously recorded liquidation at 800 (rolls over Period #1 -> empty Period #2)
    _seed_legacy_liquidation(risk_db, "live")
    risk.complete_liquidation("live", D("800"))

    # While disabled, admin deposits 200 USDT (flat equity now 1000) and manually re-enables.
    live_repo.save_snapshot(_flat_snapshot("1000"))
    res = risk.set_trading_control("live", True, actor_id=1)
    assert res["enabled"] is True

    # Must have exactly 2 periods (not 3), Period #1 PnL remains -200 (not 0), active Period #2 starts at 1000.
    with risk_db() as s:
        periods = list(s.scalars(select(CryptoStrategyPeriod).where(CryptoStrategyPeriod.environment == "live").order_by(CryptoStrategyPeriod.id)))
        assert len(periods) == 2
        assert periods[0].end_equity - periods[0].start_equity == D("-200")
        assert periods[1].ended_at is None and periods[1].start_equity == D("1000")
    ov = service.overview()
    dual = next(i for i in ov["items"] if i["key"] == sim.TRADFI)
    assert dual["live"] is None  # No exchange fills to attribute the historical account loss.

    # L1: Protective STOP retries stop once STOP_MAX_RETRIES failed attempts exist for the same revision
    rev = int(now.timestamp() * 1000)
    with risk_db() as s:
        s.add(SimulationAccount(
            strategy=sim.TRADFI, started=rev, evaluated=rev, decision=rev,
            status="RUNNING", realized=D(0),
            allocation={"revision": rev, "decision": rev, "quantities": {}, "targets": {}},
        ))
        active_p = commands.selection(s, "live")
        base_key = commands.exchange_key("live", active_p.id, rev, "BTCUSDT", "stop:1:95")
        old_ts = now - timedelta(hours=1)
        for idx in range(commands.STOP_MAX_RETRIES):
            key = base_key if idx == 0 else commands.exchange_key("live", active_p.id, rev, "BTCUSDT", f"stop:1:95:r{idx}")
            s.add(ContractExecution(
                id=key, environment="live", period_id=active_p.id, revision=rev, symbol="BTCUSDT",
                action="STOP", status="FAILED", reason="-2021",
                payload={"filled": "0", "reduce_only": True, "order": {"side": "SELL"}},
                created_at=old_ts, updated_at=old_ts,
            ))
    model = commands.model_state("live")
    assert commands.claim_order(
        "live", model, "BTCUSDT", "stop:1:95", {"reduce_only": True, "order": {"side": "SELL"}}, protection=True,
    ) is None


@pytest.mark.parametrize("env,control", [("paper", PaperTradeControl), ("live", LiveTradeControl)])
@pytest.mark.parametrize("key", [sim.CORR_SWING, sim.TURTLE])
def test_pending_period_continues_without_public_alerts_until_switched(risk_db, monkeypatch, env, control, key):
    from finance_analysis.crypto_strategy import service

    assert key not in sim.ACTIVE_CATALOG
    with pytest.raises(ValueError, match="待验证"):
        service.switch(env, key, 1)
    with risk_db() as session:
        session.add(control(id=1, enabled=True))
        session.add(CryptoStrategyPeriod(
            environment=env, strategy=key, actor_id=1, started_at=utc_now(), start_equity=D("1000"),
        ))
    view = service.overview()
    assert view["selected"][env] == key
    assert {item["key"]: item["selectable"] for item in view["items"]} == {
        **dict.fromkeys(sim.ACTIVE_CATALOG,True), key: False,
    }
    monkeypatch.setattr(sim.DatabaseManager, "get_instance", lambda: SimpleNamespace(session_scope=risk_db))
    advance, publish, detached, notify = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setattr(sim, "advance_portfolio", advance)
    monkeypatch.setattr(sim, "publish_allocation", publish)
    monkeypatch.setattr(sim.venue_model, "advance_detached", detached)
    monkeypatch.setattr(sim.alerts, "push", notify)
    sim.settle_portfolio(key, {}, 100)
    assert advance.call_count == publish.call_count == detached.call_count == 1
    assert advance.call_args.args[1] == key
    assert risk.set_trading_control(env, False, 1)["enabled"] is False
    with pytest.raises(ValueError, match="待验证"):
        risk.set_trading_control(env, True, 1)
    # Paper must still be able to maintain stops and reduce positions after disabling entries.
    sim.settle_portfolio(key, {}, 200)
    assert advance.call_count == publish.call_count == detached.call_count == 2
    with risk_db() as session:
        assert not session.get(control, 1).enabled
        assert commands.selection(session, env).strategy == key

    (paper_repo if env == "paper" else live_repo).save_snapshot(_flat_snapshot())
    service.switch(env, sim.TRADFI, 1)
    assert risk.set_trading_control(env, True, 1)["enabled"] is True
    sim.settle_portfolio(key, {}, 300)
    assert advance.call_count == publish.call_count == detached.call_count == 2
    notify.assert_not_called()
    assert key not in {item["key"] for item in service.overview()["items"]}
    assert service.switch_history(env)[0]["from_name"] == sim.CATALOG[key]["name"]


def _manual_batch(env, symbols):
    positions = [{"symbol": sym, "positionSide": "BOTH", "positionAmt": "2"} for sym in symbols]
    view = _flat_snapshot(positions=positions)
    repo = paper_repo if env == "paper" else live_repo
    repo.save_snapshot(view)
    risk.request_close_all(env, 1, datetime.fromisoformat(view["synced_at"]), [(s, "BOTH", D(2)) for s in symbols])
    gate = execution.ExecutionGate(SimpleNamespace(renew=AsyncMock(return_value=True)), asyncio.Event())
    client = SimpleNamespace(
        sync_clock=AsyncMock(), balances=AsyncMock(return_value=[{"accountAlias": "demo"}]),
        positions=AsyncMock(return_value=positions), open_orders=AsyncMock(return_value=[]),
        query=AsyncMock(), cancel_stop=AsyncMock(), submit=AsyncMock(),
    )
    return client, gate, [_rule(s) for s in symbols], repo.bind_account if env == "paper" else repo.bind


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_concurrent_manual_close_tracks_stops_and_rechecks_quantity(risk_db, env):
    symbols = ["ETHUSDT", "QQQUSDT", "SPYUSDT", "XAUUSDT"]
    client, gate, rules, bind = _manual_batch(env, symbols)
    now = utc_now()
    with risk_db() as session:
        for symbol in symbols:
            session.add(ContractExecution(
                id=symbol, symbol=symbol, action="STOP", status="WORKING", environment=env,
                payload={"exchange_id": symbol}, created_at=now, updated_at=now,
            ))
    algos = [{"symbol": s, "algoId": s, "clientAlgoId": s} for s in symbols]
    client.open_orders.side_effect = lambda algo=False: algos if algo else []
    # All four must be in flight together. The normal account/history loop must not run between contracts.
    barrier = asyncio.Barrier(4)

    async def cancel(symbol):
        await asyncio.wait_for(barrier.wait(), 3)

    async def query(symbol, client_id, algo):
        return {"symbol": symbol, "clientAlgoId": client_id, "algoId": symbol, "algoStatus": "CANCELED"}

    async def position(symbol=None):
        if not symbol:
            return [{"symbol": sym, "positionAmt": "2"} for sym in symbols]
        return [] if symbol == "SPYUSDT" else [{"symbol": symbol, "positionAmt": "1"}]

    async def submit(order):
        assert order["symbol"] != "SPYUSDT" and order["quantity"] == "1"
        return dict(order, status="FILLED", orderId=7, executedQty="1", clientOrderId=order["newClientOrderId"])

    client.cancel_stop.side_effect = cancel
    client.query.side_effect = query
    client.positions.side_effect = position
    client.submit.side_effect = submit
    await execution.expedite_close(env, client, gate, rules, bind)
    assert client.submit.await_count == 3 and not commands.active_commands(env)
    assert risk.risk_summary(env)["liquidating"]  # still waiting for a complete sync


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_manual_batch_uncertain_or_partial_fill_never_resends(risk_db, env):
    client, gate, rules, bind = _manual_batch(env, ["BTCUSDT", "ETHUSDT"])

    async def submit(order):
        if order["symbol"] == "BTCUSDT":
            raise execution.DemoError("NETWORK", uncertain=True)
        return dict(order, status="PARTIALLY_FILLED", orderId=9, executedQty="1",
                    clientOrderId=order["newClientOrderId"])

    client.submit.side_effect = submit
    await execution.expedite_close(env, client, gate, rules, bind)
    assert {r["status"] for r in commands.active_commands(env)} == {"UNKNOWN", "ACCEPTED"}
    await execution.expedite_close(env, client, gate, rules, bind)
    assert client.submit.await_count == 2
    assert risk.risk_summary(env)["liquidating"]


@pytest.mark.asyncio
async def test_manual_close_checks_binding_and_lease_and_rate_limit(risk_db):
    client, gate, rules, bind = _manual_batch("live", ["BTCUSDT"])
    bind("different")
    with pytest.raises(ValueError, match="ACCOUNT_CHANGED"):
        await execution.expedite_close("live", client, gate, rules, bind)
    client.open_orders.assert_not_awaited()
    client.balances.return_value = [{"accountAlias": "different"}]
    client.submit.side_effect = execution.LiveReadError(429)
    with pytest.raises(execution.LiveReadError):
        await execution.expedite_close("live", client, gate, rules, bind)
    assert client.submit.await_count == 1
    gate.leader.renew.return_value = False
    with pytest.raises(RuntimeError, match="admission failed"):
        await execution.expedite_close("live", client, gate, rules, bind)
    assert gate.stop.is_set() and client.submit.await_count == 1


@pytest.mark.asyncio
async def test_manual_close_unconfirmed_stop_and_private_wake(risk_db):
    client, gate, rules, bind = _manual_batch("paper", ["BTCUSDT"])
    now = utc_now()
    with risk_db() as session:
        session.add(ContractExecution(
            id="stop", symbol="BTCUSDT", action="STOP", environment="paper", status="WORKING",
            payload={"exchange_id": "8"}, created_at=now, updated_at=now - timedelta(hours=1),
        ))
    algo = {"symbol": "BTCUSDT", "algoId": "8", "clientAlgoId": "stop"}
    client.open_orders.side_effect = lambda algo_order=False: [algo] if algo_order else []
    client.query.side_effect = execution.DemoError(-2013)
    await execution.expedite_close("paper", client, gate, rules, bind)
    client.submit.assert_not_called()
    assert commands.active_commands("paper")[0]["status"] == "CANCELING"
    # An old WORKING timestamp must not consume the cancel reconciliation grace period.
    await execution.expedite_close("paper", client, gate, rules, bind)
    assert client.cancel_stop.await_count == 1
    client.submit.assert_not_called()
    changed = asyncio.Event()
    changed.set()
    store = SimpleNamespace(get=AsyncMock(side_effect=[b"101", b"99"]))
    assert await execution.wait_for_change("paper", store, changed, 100)
    assert not await execution.wait_for_change("paper", store, changed, 100)
