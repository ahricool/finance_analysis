"""Tests for 15% drawdown circuit breaker, empty-position enable gate, and crypto strategy/system fixes."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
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
    LiveTradeControl,
    LiveTradeControlEvent,
)
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperIntent,
    PaperStrategy,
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
        Notification,
        FuturesContract,
        SimulationAccount,
        SimulationTrade,
        CryptoStrategyPeriod,
        ContractExecution,
        ContractRiskState,
        PaperTradeControl,
        PaperAccountSnapshot,
        PaperIntent,
        PaperStrategy,
        LiveTradeControl,
        LiveTradeControlEvent,
        LiveAccountSnapshot,
    ):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    @contextmanager
    def scope():
        with factory.begin() as session:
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
def test_enable_requires_empty_positions_and_resets_peak(risk_db, env, monkeypatch):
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

        # 3. Flat & fresh -> enabled (200) and initializes peak_equity to current equity
        snap_repo.save_snapshot(_flat_snapshot("4800.00", positions=[]))
        enabled = client.put(f"{path}/control", json={"enabled": True})
        assert enabled.status_code == 200
        body = enabled.json()
        assert body["enabled"] is True
        assert D(body["peak_equity"]) == D("4800.00")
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


class _BreakerExchange:
    def __init__(self, equity: str, positions: list[dict], open_orders=None, open_algos=None):
        self.equity = equity
        self.held = [dict(p) for p in positions]
        self.open_orders_list = list(open_orders or [])
        self.open_algos_list = list(open_algos or [])
        self.submitted = []
        self.canceled_stops = []
        self.canceled_orders = []
        self.by_id = {}

    async def view(self):
        return {
            "complete": True,
            "sync_started": execution.millis(),
            "configuration": {"dualSidePosition": False, "canTrade": True},
            "account": {"totalMarginBalance": self.equity},
            "positions": [dict(p) for p in self.held if D(p["positionAmt"]) != 0],
            "open_orders": list(self.open_orders_list),
            "open_algos": list(self.open_algos_list),
            "symbol_config": [],
        }

    async def cancel_stop(self, algo_id):
        self.canceled_stops.append(algo_id)
        self.open_algos_list = [a for a in self.open_algos_list if str(a["algoId"]) != str(algo_id)]

    async def cancel(self, symbol, order_id, algo=False):
        self.canceled_orders.append((symbol, order_id, algo))
        self.open_orders_list = [o for o in self.open_orders_list if str(o["orderId"]) != str(order_id)]

    async def submit(self, order):
        self.submitted.append(order)
        sym = order["symbol"]
        ps = order.get("positionSide", "BOTH")
        qty = D(order["quantity"])
        delta = qty if order["side"] == "BUY" else -qty
        for p in self.held:
            if p["symbol"] == sym and p.get("positionSide", "BOTH") == ps:
                p["positionAmt"] = str(D(p["positionAmt"]) + delta)
        row = {
            "clientOrderId": order["newClientOrderId"],
            "orderId": str(len(self.submitted)),
            "symbol": sym,
            "status": "FILLED",
            "executedQty": str(qty),
        }
        self.by_id[row["clientOrderId"]] = row
        return row

    async def query(self, symbol, key):
        return self.by_id[key]


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_15pct_drawdown_breaker_liquidates_all_disables_notifies_and_resets_peak(risk_db, env, monkeypatch):
    snap_repo = paper_repo if env == "paper" else live_repo
    snap_repo.save_snapshot(_flat_snapshot("1000.00"))
    risk.set_trading_control(env, True, actor_id=1)

    pushed = []
    monkeypatch.setattr(
        risk.NotificationService,
        "push_existing",
        lambda self, content, **kw: pushed.append((content, kw)),
    )

    leader = AsyncMock()
    leader.renew.return_value = True
    rules = [_rule("BTCUSDT"), _rule("NVDAUSDT")]
    exchange = _BreakerExchange(
        equity="1200.00",
        positions=[
            {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "-0.02", "entryPrice": "50000", "unRealizedProfit": "50"},
            {"symbol": "NVDAUSDT", "positionSide": "BOTH", "positionAmt": "3.0", "entryPrice": "150", "unRealizedProfit": "-10"},
        ],
        open_orders=[{"symbol": "BTCUSDT", "orderId": "801"}],
        open_algos=[{"symbol": "BTCUSDT", "algoId": "901", "clientAlgoId": "stop-1"}],
    )

    # 1. Equity rises to 1200 -> updates peak_equity, no trigger
    await execution.run_cycle(env, exchange, leader, await exchange.view(), rules)
    assert D(risk.risk_summary(env)["peak_equity"]) == D("1200.00")
    assert not pushed and not exchange.submitted

    # 2. Equity drops to exactly 1020.00 (exactly 15.00% drawdown -> NOT strictly > 15%)
    exchange.equity = "1020.00"
    await execution.run_cycle(env, exchange, leader, await exchange.view(), rules)
    assert risk.risk_summary(env)["liquidating"] is False
    assert not pushed and not exchange.submitted

    # 3. Equity drops to 1019.00 (15.083% > 15%) -> trips circuit breaker!
    exchange.equity = "1019.00"
    assert await execution.run_cycle(env, exchange, leader, await exchange.view(), rules) is True
    # Wait for non-blocking background alert dispatch task to finish.
    if execution._BG_ALERT_TASKS:
        await asyncio.gather(*list(execution._BG_ALERT_TASKS))
    # Switch is immediately OFF, notification persisted & pushed ONCE
    ctrl = paper_repo.trade_control() if env == "paper" else live_repo.control()
    assert ctrl["enabled"] is False
    assert risk.risk_summary(env)["liquidating"] is True
    assert len(pushed) == 1
    assert "回撤超 15%" in pushed[0][0]
    with risk_db() as s:
        notifs = list(s.scalars(select(Notification)))
        assert len(notifs) == 1 and notifs[0].uid == 1 and notifs[0].severity == "error"
        if env == "live":
            evts = list(s.scalars(select(LiveTradeControlEvent).order_by(LiveTradeControlEvent.id)))
            assert len(evts) == 2 and evts[-1].enabled is False and evts[-1].previous is True

    # Manual re-enable MUST be rejected while liquidating / holding positions
    snap_repo.save_snapshot(_flat_snapshot("1019.00", positions=[]))
    with pytest.raises(ValueError, match="回撤熔断清仓"):
        risk.set_trading_control(env, True, actor_id=1)

    # Continue execution cycles until all orders canceled and all positions liquidated (even with switch OFF!)
    for _ in range(6):
        await execution.run_cycle(env, exchange, leader, await exchange.view(), rules)

    assert exchange.canceled_stops == ["901"]
    assert exchange.canceled_orders == [("BTCUSDT", "801", False)]
    assert {o["symbol"] for o in exchange.submitted} == {"BTCUSDT", "NVDAUSDT"}
    assert all(o["reduceOnly"] == "true" and o["type"] == "MARKET" for o in exchange.submitted)
    assert not risk.non_zero_positions(exchange.held)
    assert risk.risk_summary(env)["liquidating"] is False
    # Still only 1 notification sent across all liquidation cycles
    assert len(pushed) == 1

    # 4. After flat, manually re-enable -> peak resets to 1019.00!
    snap_repo.save_snapshot(_flat_snapshot("1019.00", positions=[]))
    res = risk.set_trading_control(env, True, actor_id=1)
    assert res["enabled"] is True and D(res["peak_equity"]) == D("1019.00") and res["triggered_at"] is None

    # Drop to 900.00 (-11.68% from new peak 1019, even though -25% from old 1200) -> must NOT trip!
    exchange.equity = "900.00"
    await execution.run_cycle(env, exchange, leader, await exchange.view(), rules)
    ctrl_after = paper_repo.trade_control() if env == "paper" else live_repo.control()
    assert ctrl_after["enabled"] is True and len(pushed) == 1

    # Drop to 860.00 (-15.60% from new peak 1019) -> trips again and sends a new notification!
    exchange.equity = "860.00"
    await execution.run_cycle(env, exchange, leader, await exchange.view(), rules)
    if execution._BG_ALERT_TASKS:
        await asyncio.gather(*list(execution._BG_ALERT_TASKS))
    ctrl_final = paper_repo.trade_control() if env == "paper" else live_repo.control()
    assert ctrl_final["enabled"] is False and len(pushed) == 2


def test_wrapper_score_penalty_applies_to_fa_core_elite_1x():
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
    scored = fa_core.score_universe([feat_native, feat_wrapper], config("fa_core_elite_1x"))
    # KORUUSDT (3x wrapper) must be penalized by -0.14 entry_score under all19_tiered,
    # while holding penalty (-0.10) is applied directionally in select_portfolio.
    assert scored["SKHYNIXUSDT"]["entry_score"] - scored["KORUUSDT"]["entry_score"] >= 0.139
    assert scored["KORUUSDT"]["wrapper_mult"] == 3.0


def test_open_close_only_and_stop_pct_cap_and_universe_exit(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (FuturesContract, SimulationAccount, SimulationTrade):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    end0 = 25_000 * 240 * sim.MINUTE
    now0 = end0 + 20_000
    with factory.begin() as s:
        s.add_all([FuturesContract(symbol="BTCUSDT", category="COIN"), FuturesContract(symbol="SKHYUSDT", category="ETF")])
        s.add(SimulationAccount(strategy="fa_core_elite_1x", started=now0 - 1000, evaluated=now0 - 1000, realized=D(0), status="RUNNING"))
        # Existing BTCUSDT long (eligible) and SKHYUSDT long (removed from eligible!)
        btc_prof = fa_core.exit_profile(0.10, config("fa_core_elite_1x"), D("100"), entry_time=now0 - 1000, signed_quantity=D("2"), apply_stop_cap=True)
        # Verify stop_pct=8% cap is respected (0.10 * 2.30 = 23% capped to 8% -> stop_price = 92)
        assert D(btc_prof["stop_price"]) == D("92")
        s.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=now0 - 1000, entry=D("100"), quantity=D("2"),
            stage=0, profile={**btc_prof, "mark_price": "100", "mark_time": now0 - 1000},
        ))
        s.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="SKHYUSDT", opened=now0 - 1000, entry=D("100"), quantity=D("1"),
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
        sim.advance_portfolio(s, "fa_core_elite_1x", snaps, now0)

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
        s.add(CryptoStrategyPeriod(environment="live", strategy="fa_core_elite_1x", actor_id=1,
                                   started_at=now - timedelta(seconds=5), start_equity=1000))
        s.add(SimulationAccount(strategy="fa_core_elite_1x", started=stamp, evaluated=stamp, realized=0, status="RUNNING"))
        s.flush()
        s.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=stamp, entry=D("100"), quantity=D("2"),
            stage=0, profile={"mark_price": "100", "stop_price": "92"},
        ))
        sim.publish_allocation(s, "fa_core_elite_1x", stamp)
        first_rev = s.get(SimulationAccount, "fa_core_elite_1x").allocation["revision"]

    # Ratchet tightens stop from 92 -> 105 without changing quantity or decision -> revision preserved, stop updated!
    with risk_db() as s:
        acct = s.get(SimulationAccount, "fa_core_elite_1x")
        acct.evaluated = stamp + 5000
        tr = s.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        tr.stage = 2
        tr.profile = {**tr.profile, "mark_price": "115", "stop_price": "105"}
        sim.publish_allocation(s, "fa_core_elite_1x", stamp + 5000)
        alloc = s.get(SimulationAccount, "fa_core_elite_1x").allocation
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
            action="MARKET", status="FILLED", payload={"filled": "2", "order": {"side": "BUY"}, "strategy": "fa_core_elite_1x"},
            created_at=now, updated_at=now,
        ))
        s.add(ContractExecution(
            id="old-stop", environment="live", period_id=1, revision=first_rev, symbol="BTCUSDT",
            action="STOP", status="WORKING",
            payload={"exchange_id": "555", "order": {"side": "SELL", "quantity": "2", "triggerPrice": "92.00"}, "strategy": "fa_core_elite_1x"},
            created_at=now, updated_at=now,
        ))
    model = commands.model_state("live")
    owned, _, _ = commands.execution_state("live", model["period"], model["revision"])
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
        migration.downgrade()
        assert ContractRiskState.__tablename__ not in inspect(conn).get_table_names()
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

    # 2. Seed Live account with an existing strategy period + strategy fill + external position, then trigger breaker.
    live_repo.save_snapshot(_flat_snapshot("1000"))
    risk.set_trading_control("live", True, actor_id=1)
    with risk_db() as s:
        s.add(CryptoStrategyPeriod(
            environment="live", strategy="fa_core_elite_1x", actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.flush()
        period = commands.selection(s, "live")
        s.add(ContractExecution(
            id="strat-fill-1", environment="live", period_id=period.id, revision=1, symbol="BTCUSDT",
            action="MARKET", status="FILLED",
            payload={"filled": "1", "order": {"side": "BUY"}, "strategy": "fa_core_elite_1x"},
            created_at=now, updated_at=now,
        ))

    # Drop equity > 15% with 150 qty (exceeds MARKET_LOT_SIZE maxQty=50 -> must chunk to 50)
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
    monkeypatch.setattr(risk, "push_drawdown_alerts", lambda msgs: None)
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

    # Cycle 1: trips breaker, claims liquidation chunked to 50, fails with -1003 -> FAILED (not stuck!)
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
    assert res["enabled"] is True and D(res["peak_equity"]) == D("800")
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
    assert res["enabled"] is True and res["peak_equity"] == "5000"

    # Re-enabling while already enabled with open positions is idempotent (does not 409 or reset peak)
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
    assert again["enabled"] is True and D(again["peak_equity"]) == D("5000")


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
            strategy="fa_core_elite_1x", started=rev, evaluated=rev, decision=rev,
            status="RUNNING", realized=D(0),
            allocation={
                "revision": rev, "decision": rev, "quantities": {"BTCUSDT": "2"},
                "targets": {"BTCUSDT": {"weight": "0.3", "price": "100", "stop_price": "99.95"}},
            },
        ))
        s.add(CryptoStrategyPeriod(
            environment="live", strategy="fa_core_elite_1x", actor_id=1, started_at=now, start_equity=D("1000"),
        ))
        s.add(ContractExecution(
            id="f1", environment="live", period_id=1, revision=rev, symbol="BTCUSDT",
            action="MARKET", status="FILLED", payload={"filled": "2", "order": {"side": "BUY"}, "strategy": "fa_core_elite_1x"},
            created_at=now, updated_at=now,
        ))
        s.add(ContractExecution(
            id="s1", environment="live", period_id=1, revision=rev, symbol="BTCUSDT",
            action="STOP", status="WORKING",
            payload={"exchange_id": "888", "order": {"side": "SELL", "quantity": "2", "triggerPrice": "92.00"}, "strategy": "fa_core_elite_1x"},
            created_at=now, updated_at=now,
        ))
    model = commands.model_state("live")
    owned, _, _ = commands.execution_state("live", model["period"], model["revision"])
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
    with pytest.raises(ValueError, match="回撤熔断清仓"):
        service.switch("live", "fa_core_elite_1x", 1)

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
