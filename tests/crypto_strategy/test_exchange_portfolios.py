import asyncio
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands, execution, simulation
from finance_analysis.crypto_strategy.catalog import CATALOG, TRADFI
from finance_analysis.crypto_strategy.simulation import publish_allocation
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState, CryptoStrategyPeriod
from finance_analysis.database.models.live_trade import LiveExchangeRecord, LiveTradeControl
from finance_analysis.database.models.paper_trade import PaperExchangeRecord, PaperTradeControl
from finance_analysis.database.repositories import live_trade, paper_trade
from finance_analysis.integrations.crypto.binance_demo import DemoClient, DemoError
from finance_analysis.integrations.crypto.binance_live import LiveExecutionClient
from finance_analysis.live_trade.config import LiveConfig
from finance_analysis.paper_trade.config import DemoConfig


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for table in (SimulationAccount, SimulationTrade, ContractExecution, ContractRiskState, CryptoStrategyPeriod,
                  LiveTradeControl, PaperTradeControl, FuturesContract, PaperExchangeRecord, LiveExchangeRecord):
        table.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    @contextmanager
    def scope():
        with factory.begin() as session:
            yield session
    monkeypatch.setattr(live_trade, "session_scope", scope)
    monkeypatch.setattr(paper_trade, "session_scope", scope)
    yield scope
    engine.dispose()


def rule(symbol):
    return {"symbol": symbol, "quoteAsset": "USDT", "marginAsset": "USDT", "contractType": "PERPETUAL",
            "status": "TRADING", "underlyingType": "COIN", "orderTypes": ["MARKET"],
            "filters": [{"filterType": "LOT_SIZE", "minQty": ".001", "maxQty": "1000", "stepSize": ".001"},
                        {"filterType": "PRICE_FILTER", "tickSize": ".01"}]}


class Exchange:
    def __init__(self, equity, leverage):
        self.equity = equity
        self.leverages = dict.fromkeys(("BTCUSDT", "XRPUSDT", "QQQUSDT", "XAUUSDT", "SOXLUSDT"), leverage)
        self.available = equity
        self.held = {}
        self.orders = []
        self.by_id = {}
        self.timeout = False
        self.set_leverage = AsyncMock()
        self.open_orders = AsyncMock(return_value=[])

    async def positions(self):
        return [{"symbol": k, "positionAmt": str(v), "positionSide": "BOTH", "entryPrice": "100", "markPrice": "100",
                 "positionInitialMargin": str(abs(v) * 100 / self.leverages[k])}
                for k, v in self.held.items() if v]

    async def view(self):
        return {"configuration": {"dualSidePosition": False, "canTrade": True}, "account": {"totalMarginBalance": self.equity, "availableBalance": self.available},
                "positions": await self.positions(), "open_orders": [], "open_algos": [],
                "symbol_config": [{"symbol": k, "leverage": v} for k, v in self.leverages.items()]}

    async def quote(self, symbol):
        return {"price": "100", "time": execution.millis()}

    async def funding(self, symbol):
        return {"symbol": symbol, "markPrice": "100", "time": execution.millis()}

    async def submit(self, order):
        self.orders.append(order)
        sym = order["symbol"]
        qty = Decimal(order["quantity"])
        self.held[sym] = self.held.get(sym, 0) + (qty if order["side"] == "BUY" else -qty)
        row = {"clientOrderId": order["newClientOrderId"], "orderId": len(self.orders), "symbol": sym,
               "status": "FILLED", "executedQty": str(qty)}
        self.by_id[row["clientOrderId"]] = row
        with paper_trade.session_scope() as session:
            cmd = session.get(ContractExecution, row["clientOrderId"])
            record = PaperExchangeRecord if cmd.environment == "paper" else LiveExchangeRecord
            session.add(record(kind="trade", exchange_id=str(row["orderId"]), timestamp=execution.millis(), symbol=sym,
                               payload=dict(orderId=row["orderId"], qty=str(qty), side=order["side"], price="100",
                                            commission="0", commissionAsset="USDT", realizedPnl="0")))
        if self.timeout:
            raise DemoError("NETWORK", uncertain=True)
        return row

    async def query(self, symbol, key):
        return self.by_id[key]


def seed(db, preset, holdings=(("BTCUSDT", 2), ("XRPUSDT", -1))):
    now = utc_now()
    stamp = int(now.timestamp() * 1000)
    with db() as s:
        for env, control in (("paper", PaperTradeControl), ("live", LiveTradeControl)):
            s.add(control(id=1, enabled=True, updated_at=now - timedelta(seconds=3)))
            s.add(CryptoStrategyPeriod(environment=env, strategy=preset, actor_id=1,
                                       started_at=now - timedelta(seconds=3), start_equity=1000))
        acct = SimulationAccount(strategy=preset, started=stamp, evaluated=stamp, realized=0, status="RUNNING")
        s.add(acct)
        s.flush()
        for sym, quantity in holdings:
            s.add(SimulationTrade(strategy=preset, symbol=sym, quantity=quantity, entry=100,
                                  opened=stamp, stage=0, profile={"mark_price": "100"}))
        publish_allocation(s, preset, stamp)
    return stamp


def set_model_stop(db, env, symbol, price):
    preset = commands.model_state(env)["strategy"]
    with db() as session:
        account = session.get(SimulationAccount, preset)
        targets = account.allocation["targets"]
        updated = {**targets, symbol: {**targets[symbol], "stop_price": price}}
        account.allocation = {**account.allocation, "targets": updated}
    return commands.model_state(env)


async def cycle(env, exchange):
    leader = AsyncMock()
    leader.renew.return_value = True
    return await execution.run_cycle(env, exchange, leader, await exchange.view(), [rule("BTCUSDT"), rule("XRPUSDT"), rule("QQQUSDT"), rule("XAUUSDT"), rule("SOXLUSDT")])


@pytest.mark.asyncio
@pytest.mark.parametrize("preset", CATALOG)
async def test_actual_exchange_fills_follow_same_signed_weights_and_exits_for_each_preset(db, preset):
    holdings = (
        (("SOXLUSDT", 2),)
        if preset == simulation.SOXL_SQBOX
        else (("QQQUSDT", 2), ("XAUUSDT", -1))
        if preset == TRADFI
        else (("BTCUSDT", 2), ("XRPUSDT", -1))
    )
    if preset == simulation.DUAL_ALPHA_BETA:
        holdings = (("BTCUSDT", 2), ("XAUUSDT", -1))
    stamp = seed(db, preset, holdings)
    exit_symbol = holdings[-1][0]
    venues = {"paper": Exchange(500, 5), "live": Exchange(2500, 7)}
    for env, client in venues.items():
        await cycle(env, client)
        await cycle(env, client)
        await cycle(env, client)
        assert len(client.orders) == len(holdings)
        assert {s: q * 100 / client.equity for s, q in client.held.items()} == {
            symbol: Decimal(quantity) / 10 * client.leverages[symbol] for symbol, quantity in holdings
        }
        client.set_leverage.assert_not_awaited()
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        acct.evaluated = stamp + 1
        trade = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == exit_symbol))
        trade.closed, trade.exit, trade.profit = stamp + 1, 100, 0
        publish_allocation(session, preset, stamp + 1)
    for env, client in venues.items():
        await cycle(env, client)
        assert client.orders[-1]["reduceOnly"] == "true"
        assert not client.held[exit_symbol]


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_tradfi_orders_follow_contract_status_without_an_underlying_session(db, env):
    seed(db, "fa_corr_swing_12h_1x", holdings=(("QQQUSDT", 1), ("XAGUSDT", 1)))
    rules = [
        {**rule("QQQUSDT"), "contractType": "TRADIFI_PERPETUAL", "underlyingType": "PREMARKET"},
        {**rule("XAGUSDT"), "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "status": "TRADING_HALT"},
    ]
    client = Exchange(1000, 1)
    client.schedule = AsyncMock(return_value={"marketSchedules": {}})
    leader = AsyncMock()
    leader.renew.return_value = True

    # Each cycle may submit one order. Give both targets a turn in either evaluation order.
    for _ in rules:
        await execution.run_cycle(env, client, leader, await client.view(), rules)

    assert {r["symbol"]: (r["action"], r["status"], r["reason"]) for r in commands.recent(env)} == {
        "QQQUSDT": ("MARKET", "FILLED", None),
        "XAGUSDT": ("CHECK", "BLOCKED", "DEMO_SYMBOL_UNAVAILABLE"),
    }
    assert [order["symbol"] for order in client.orders] == ["QQQUSDT"]
    client.schedule.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_order_reconciled_only_once_and_external_position_left_alone(db):
    seed(db, "fa_corr_swing_12h_1x")
    client = Exchange(500, 10)
    client.held["XRPUSDT"] = Decimal(2)
    client.timeout = True
    assert await cycle("live", client)
    assert commands.recent("live")[0]["status"] == "UNKNOWN"
    await cycle("live", client)
    await cycle("live", client)
    rows = commands.recent("live")
    assert len(client.orders) == 1 and any(r["action"] == "MARKET" and r["status"] == "FILLED" for r in rows)
    assert [r["reason"] for r in rows if r["action"] == "CHECK"] == ["交易所持仓与策略成交记录不一致"]
    assert client.held["XRPUSDT"] == Decimal(2)


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_only_manual_command_adjusts_leverage_with_switch_off(db, env):
    request = uuid4()
    row = commands.queue_leverage(env, "BTCUSDT", 3, request, 1)
    assert commands.queue_leverage(env, "BTCUSDT", 3, request, 1)["id"] == row["id"]
    with pytest.raises(ValueError):
        commands.queue_leverage(env, "BTCUSDT", 5, request, 1)
    with pytest.raises(ValueError):
        commands.queue_leverage(env, "XRPUSDT", 11, uuid4(), 1)
    client = Exchange(1000, 20)
    client.set_leverage.return_value = {"symbol": "BTCUSDT", "leverage": 3}
    assert await cycle(env, client)
    await cycle(env, client)
    client.set_leverage.assert_awaited_once_with("BTCUSDT", 3)
    assert commands.recent(env)[0]["status"] == "CONFIRMED" and client.orders == []


@pytest.mark.asyncio
@pytest.mark.parametrize("env,host", [("paper", "demo-fapi.binance.com"), ("live", "fapi.binance.com")])
async def test_leverage_request_uses_environment_credentials(env, host):
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "POST" and request.url.host == host and request.url.path == "/fapi/v1/leverage"
        assert request.headers["X-MBX-APIKEY"] == env and request.url.params["leverage"] == "4"
        assert request.url.params["signature"] and request.url.params["symbol"] == "BTCUSDT"
        return httpx.Response(200, json={"symbol": "BTCUSDT", "leverage": 4})
    transport = httpx.MockTransport(handler)
    client = (DemoClient(DemoConfig(env, "test"), transport) if env == "paper" else
              LiveExecutionClient(LiveConfig(env, "test"), transport))
    try:
        for bad in (0, 21, True, 2.5):
            with pytest.raises((ValueError, DemoError)):
                await client.set_leverage("BTCUSDT", bad)
        await client.set_leverage("BTCUSDT", 4)
        assert len(calls) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_reconciled_only_stop_is_not_adopted_or_replaced(db):
    seed(db, "fa_corr_swing_12h_1x", holdings=(("BTCUSDT", 2),))
    now = utc_now()
    with db() as session:
        session.add(ContractExecution(
            id="retired-stop", environment="live", symbol="BTCUSDT", action="STOP", status="WORKING",
            payload={"order": {"side": "SELL", "quantity": "1"}, "reconcile_only": True},
            created_at=now, updated_at=now,
        ))
    exchange = Exchange(1000, 1)
    view = await exchange.view()
    view["open_algos"] = [{"symbol": "BTCUSDT", "clientAlgoId": "retired-stop", "algoId": "8"}]
    exchange.cancel_stop = AsyncMock()
    exchange.protect = AsyncMock()
    acted = await execution.run_cycle("live", exchange, AsyncMock(), view, [rule("BTCUSDT")])
    assert not acted and not exchange.orders
    exchange.cancel_stop.assert_not_awaited()
    exchange.protect.assert_not_awaited()
    assert commands.active_commands("live")[0]["status"] == "WORKING"


@pytest.mark.asyncio
async def test_protective_stop_is_reduce_only_and_linked_to_actual_child_fill(db):
    seed(db, "fa_corr_swing_12h_1x")
    with db() as session:
        acct = session.get(SimulationAccount, "fa_corr_swing_12h_1x")
        plan = dict(acct.allocation)
        plan["targets"] = {"BTCUSDT": {**plan["targets"]["BTCUSDT"], "stop_price": "95"}}
        acct.allocation = plan
    client = Exchange(500, 5)
    client.protect = AsyncMock(side_effect=lambda order: {**order, "algoId": "123", "algoStatus": "NEW"})
    leader = AsyncMock()
    leader.renew.return_value = True
    rules = [rule("BTCUSDT")]
    async def process(opened=None):
        view = await client.view()
        view["open_algos"] = [opened] if opened else []
        return await execution.run_cycle("live", client, leader, view, rules)
    await process()
    await process()
    stop = client.protect.await_args.args[0]
    assert stop["reduceOnly"] == "true" and stop["side"] == "SELL" and Decimal(stop["quantity"]) == 5
    opened = {**stop, "algoId": "123", "algoStatus": "NEW"}
    await process(opened)
    assert commands.recent("live")[0]["status"] == "WORKING"
    client.query = AsyncMock(return_value={**opened, "algoStatus": "FINISHED", "actualOrderId": "345"})
    client.order_by_id = AsyncMock(return_value={"orderId": "345", "symbol": "BTCUSDT",
                                                 "executedQty": "5", "status": "FILLED"})
    client.held.clear()
    await process()
    assert commands.recent("live")[0]["status"] == "BLOCKED"  # Child receipt arrived before its fills.
    with db() as session:
        session.add(LiveExchangeRecord(
            kind="trade", symbol="BTCUSDT", exchange_id="346", timestamp=execution.millis(),
            payload=dict(orderId="345", qty="5", price="95", side="SELL", commission=0, commissionAsset="USDT"),
        ))
    await process()
    assert next(r for r in commands.recent("live") if r["action"] == "STOP")["status"] == "FILLED"
    book, _, exits = commands.portfolio_state("live", commands.model_state("live"), [], set())
    assert not book.invalid and not book.owned and not exits
    assert len(client.orders) == 1
    with db() as session:
        assert not commands.owned_quantities(commands.fills(session, "live"))


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("side", [1, -1])
async def test_tradfi_ratchet_replaces_stop_without_repeating_market_order(db, monkeypatch, env, side):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, side),))
    with db() as session:
        trade = session.scalar(select(SimulationTrade))
        trade.profile = simulation.fa_core.exit_profile(
            .0075, simulation.config(TRADFI), 100, entry_time=stamp, signed_quantity=side,
        )
        publish_allocation(session, TRADFI, stamp)

    client = Exchange(1000, 1)
    client.protect = AsyncMock(side_effect=lambda order: {**order, "algoId": "123", "algoStatus": "NEW"})
    client.cancel_stop = AsyncMock()
    leader = AsyncMock()
    leader.renew.return_value = True
    rules = [rule(symbol)]

    async def process(mark, opened=None):
        view = await client.view()
        view["open_algos"] = [opened] if opened else []
        for position in view["positions"]:
            position["markPrice"] = str(mark)
        await execution.run_cycle(env, client, leader, view, rules)

    await process(100)
    await process(100)
    initial = client.protect.await_args.args[0]
    assert Decimal(initial["triggerPrice"]) == 100 - side * Decimal("1.5")
    opened = {**initial, "algoId": "123", "algoStatus": "NEW"}
    await process(100, opened)
    client.cancel_stop.assert_not_awaited()

    minute = stamp // simulation.MINUTE * simulation.MINUTE
    now = minute + simulation.MINUTE + 5000
    monkeypatch.setattr(execution, "millis", lambda: now)
    mark = 100 + side * 2
    bar = dict(timestamp=minute, open=mark, high=mark, low=mark, close=mark, turnover=100, closed=True)
    snap = {"quote": {"timestamp": now, "price": str(mark)}, "bars": [bar]}
    with db() as session:
        session.info["eligible_symbols"] = set()  # Only the protective tick is due.
        simulation.advance_portfolio(session, TRADFI, {symbol: snap}, now)
        publish_allocation(session, TRADFI, now)
        assert session.get(SimulationAccount, TRADFI).allocation["revision"] == stamp
    await process(mark, opened)
    client.cancel_stop.assert_awaited_once_with("123")
    client.query = AsyncMock(return_value={**opened, "algoStatus": "CANCELED"})
    await process(mark)
    assert len(client.orders) == 1 and client.protect.await_count == 2
    replacement = client.protect.await_args.args[0]
    assert replacement["type"] == "STOP_MARKET" and replacement["reduceOnly"] == "true"
    assert replacement["side"] == ("SELL" if side > 0 else "BUY")
    assert replacement["quantity"] == initial["quantity"]
    assert Decimal(replacement["triggerPrice"]) == 100 + side * Decimal(".27")


@pytest.mark.asyncio
async def test_switch_and_model_revision_rechecked_at_durable_claim(db):
    seed(db, "fa_corr_swing_12h_1x")
    client = Exchange(500, 5)
    async def pause():
        with db() as session:
            session.get(LiveTradeControl, 1).enabled = False
        return True
    leader = AsyncMock()
    leader.renew.side_effect = pause
    await execution.run_cycle("live", client, leader, await client.view(), [rule("BTCUSDT"), rule("XRPUSDT")])
    assert not client.orders and not commands.recent("live")


@pytest.mark.asyncio
async def test_pre_activation_target_waits_for_next_decision_and_does_not_repeat_diagnostic(db):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset)
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        acct.allocation = {**acct.allocation, "revision": acct.evaluated - 60_000,
                           "targets": {s: {**t, "qty_revision": acct.evaluated - 60_000} for s,t in acct.allocation["targets"].items()}}
    client = Exchange(500, 5)
    await cycle("paper", client)
    await cycle("paper", client)
    assert not client.orders
    assert [r["reason"] for r in commands.recent("paper")] == ["等待策略下一次决策"] * 2
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        now = execution.millis()
        acct.allocation = {**acct.allocation, "revision": now,
                           "targets": {s: {**t, "qty_revision": now} for s,t in acct.allocation["targets"].items()}}
    assert await cycle("paper", client)
    assert len(client.orders) == 1


@pytest.mark.asyncio
async def test_blocked_reduction_cannot_finance_opening_with_exchange_leverage(db):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset)
    client = Exchange(500, 5)
    await cycle("paper", client)
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        acct.allocation = {**acct.allocation, "revision": acct.evaluated + 1,
                           "targets": {"XRPUSDT": {"weight": "1", "price": "100"}}}
    view = await client.view()
    view["positions"][0]["markPrice"] = "100"
    view["open_orders"] = [{"symbol": "BTCUSDT", "clientOrderId": "external"}]
    client.positions = AsyncMock(return_value=view["positions"])
    leader = AsyncMock()
    leader.renew.return_value = True
    assert not await execution.run_cycle("paper", client, leader, view, [rule("BTCUSDT"), rule("XRPUSDT")])
    assert len(client.orders) == 1
    assert "等待释放组合仓位额度" in {r["reason"] for r in commands.recent("paper")}


@pytest.mark.asyncio
async def test_common_universe_excludes_venue_specific_symbols_but_preserves_old_marks(monkeypatch):
    from finance_analysis.crypto_strategy import simulation
    factory = httpx.AsyncClient
    calls = []
    def directory(request):
        calls.append(request.url.host)
        symbols = ["BTCUSDT", "SOLUSDT"] if request.url.host.startswith("demo") else ["BTCUSDT", "ETHUSDT"]
        return httpx.Response(200, json={"symbols": [rule(s) for s in symbols] + [{**rule("OLDUSDT"), "status": "BREAK"}]})
    monkeypatch.setattr(simulation.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(directory), **kw))
    monkeypatch.setattr(simulation, "_UNIVERSE_CACHE", (0, [], set()))
    monkeypatch.setattr(simulation.contracts, "contracts", lambda: [{"symbol": s} for s in ("BTCUSDT", "SOLUSDT", "ETHUSDT", "OLDUSDT")])
    monkeypatch.setattr(simulation, "_open_simulation_symbols", lambda: {"OLDUSDT"})
    assert await simulation._shared_symbols() == (["BTCUSDT", "OLDUSDT"], {"BTCUSDT"})
    assert simulation.current_strategy_symbols() == ["BTCUSDT"]
    monkeypatch.setattr(simulation, "_UNIVERSE_CACHE", (simulation.time.monotonic() - 91, ["OLDUSDT"], {"BTCUSDT"}))
    assert simulation.current_strategy_symbols() == []
    assert len(calls) == 2


@pytest.mark.parametrize("env", ["paper", "live"])
def test_admin_leverage_api_validates_range_and_deduplicates_requests(env, db, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from finance_analysis.interfaces.api.deps import require_admin
    from finance_analysis.interfaces.api.v1.endpoints import contract_execution, live_trade as live, paper_trade as paper

    app = FastAPI()
    path = f"/api/v1/crypto/{env}-trade"
    app.include_router((live if env == "live" else paper).router, prefix=path)
    monkeypatch.setattr(contract_execution, "account_settings", lambda _: ({"BTCUSDT": 20}, True))
    payload = {"symbol": "BTCUSDT", "leverage": 3, "request_id": str(uuid4())}
    batch = {"symbols": ["BTCUSDT"], "leverage": 3, "request_id": str(uuid4())}
    def denied():
        raise HTTPException(403)
    app.dependency_overrides[require_admin] = denied
    with TestClient(app) as client:
        assert client.post(path + "/leverage", json=payload).status_code == 403
        assert client.post(path + "/leverage/batch", json=batch).status_code == 403
        app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=1)
        for invalid in [0, 11, True, 1.5]:
            assert client.post(path + "/leverage", json={**payload, "leverage": invalid}).status_code == 422
            assert client.post(path + "/leverage/batch", json={**batch, "leverage": invalid}).status_code == 422
        result = client.post(path + "/leverage", json=payload)
        assert result.status_code == 202 and result.json()["environment"] == env
        assert client.post(path + "/leverage", json=payload).json()["id"] == result.json()["id"]
        assert len(commands.recent(env)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_unified_leverage_freezes_scope_and_reconciles_legs_independently(db, env):
    from finance_analysis.crypto_strategy import leverage
    from finance_analysis.database.models.live_trade import LiveAccountSnapshot
    from finance_analysis.database.models.paper_trade import PaperAccountSnapshot

    table = PaperAccountSnapshot if env == "paper" else LiveAccountSnapshot
    seed(db, "fa_corr_swing_12h_1x", holdings=())
    symbols = ["BTCUSDT", "CLUSDT", "MUUSDT", "QQQUSDT", "XRPUSDT"]
    exchange = Exchange(500, 4)
    exchange.leverages = {"BTCUSDT": 4}
    request = uuid4()
    view = {**await exchange.view(), "synced_at": utc_now().isoformat(), "complete": True,
            "strategy_symbols": symbols, "tradable_symbols": [*symbols, "OUTSIDEUSDT"]}
    with db() as session:
        table.__table__.create(session.connection())
        session.add(table(payload=view))
        session.add_all(FuturesContract(symbol=s, category="COIN") for s in symbols)
    with pytest.raises(ValueError, match="合约池已变化"):
        leverage.queue_batch(env, 4, [*symbols, "OUTSIDEUSDT"], request, 1)
    result = leverage.queue_batch(env, 4, list(reversed(symbols)), request, 1)
    assert [r["symbol"] for r in result["items"]] == symbols
    assert leverage.queue_batch(env, 4, symbols, request, 1) == result
    with pytest.raises(ValueError, match="其他操作"):
        leverage.queue_batch(env, 5, symbols, request, 1)
    with pytest.raises(ValueError, match="待核对"):
        leverage.queue_batch(env, 5, symbols, uuid4(), 1)
    with pytest.raises(ValueError, match="待核对"):
        commands.queue_leverage(env, "OUTSIDEUSDT", 2, uuid4(), 1)
    with db() as session:
        session.delete(session.get(FuturesContract, "QQQUSDT"))
    assert "QQQUSDT" not in leverage.snapshot(env)["strategy_symbols"]
    async def adjust(symbol, value):
        if symbol == "CLUSDT":
            raise DemoError(-2019)
        if symbol == "XRPUSDT":
            raise DemoError("NETWORK", uncertain=True)
        return {"symbol": symbol, "leverage": value}
    exchange.set_leverage.side_effect = adjust
    leader = AsyncMock()
    leader.renew.return_value = True
    for _ in range(3):
        await execution.run_cycle(env, exchange, leader, view, [rule(s) for s in symbols])
    assert sorted(args.args[0] for args in exchange.set_leverage.await_args_list) == ["CLUSDT", "MUUSDT", "XRPUSDT"]
    view["symbol_config"].append({"symbol": "XRPUSDT", "leverage": 4})
    await execution.run_cycle(env, exchange, leader, view, [rule(s) for s in symbols])
    latest = leverage.snapshot(env)["leverage_batch"]
    assert {row["symbol"]: row["status"] for row in latest["items"]} == {
        "BTCUSDT": "CONFIRMED", "MUUSDT": "CONFIRMED", "CLUSDT": "FAILED", "QQQUSDT": "BLOCKED", "XRPUSDT": "CONFIRMED",
    }
    assert not commands.active_commands(env) and exchange.set_leverage.await_count == 3
    with db() as session:
        session.add(table(payload={"complete": False}))
    assert leverage.queue_batch(env, 4, symbols, request, 1) == latest
    with pytest.raises(ValueError, match="快照"):
        leverage.queue_batch(env, 4, symbols, uuid4(), 1)
    assert not commands.recent("paper" if env == "live" else "live")


def test_static_backtests_expose_only_code_owned_historical_fields():
    from finance_analysis.crypto_strategy.catalog import ACTIVE_CATALOG, config, strategy_metadata, strategy_rules
    from finance_analysis.interfaces.api.v1.endpoints.crypto_strategy import backtests

    result = backtests()["items"]
    assert [row["key"] for row in result] == list(ACTIVE_CATALOG)
    for row in result:
        key = row["key"]
        assert row == {
            "key": key,
            **{k: CATALOG[key][k] for k in ("name", "description", "declared_symbols", "research", "backtest")},
            "parameters": config(key),
            "metadata": strategy_metadata(key),
            "rules": strategy_rules(key),
        }


@pytest.mark.asyncio
async def test_leverage_change_resizes_on_next_decision_and_uses_delta(db):
    preset = "fa_corr_swing_12h_1x"
    stamp = seed(db, preset, holdings=(("BTCUSDT", 2),))
    client = Exchange(1000, 5)
    assert await cycle("live", client)
    assert client.held["BTCUSDT"] == 10
    client.leverages["BTCUSDT"] = 2
    assert not await cycle("live", client)
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        acct.allocation = {"revision": stamp + 1, "targets": {"BTCUSDT": {"weight": ".2", "price": "100"}}}
    client.available = 0
    assert await cycle("live", client)
    assert client.held["BTCUSDT"] == 4
    assert Decimal(client.orders[-1]["quantity"]) == 6 and client.orders[-1]["reduceOnly"] == "true"
    assert commands.recent("live")[0]["payload"]["leverage"] == 2
    assert not await cycle("live", client)


@pytest.mark.asyncio
async def test_mixed_contract_leverages_use_separate_margin_budgets(db):
    seed(db, "fa_corr_swing_12h_1x", holdings=(("BTCUSDT", 6), ("XRPUSDT", -4)))
    client = Exchange(1000, 5)
    client.leverages["XRPUSDT"] = 2
    assert await cycle("paper", client)
    client.available = 399
    assert not await cycle("paper", client)
    assert commands.recent("paper")[0]["reason"] == "账户可用保证金不足"
    client.available = 400
    assert await cycle("paper", client)
    assert client.held == {"BTCUSDT": 30, "XRPUSDT": -8}


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [None, 0, 11, "1.5"])
async def test_unusable_leverage_allows_reversal_exit_but_blocks_entry(db, unknown):
    preset = "fa_corr_swing_12h_1x"
    stamp = seed(db, preset, holdings=(("BTCUSDT", 2),))
    client = Exchange(1000, 2)
    assert await cycle("paper", client)
    with db() as session:
        acct = session.get(SimulationAccount, preset)
        acct.allocation = {"revision": stamp + 1, "targets": {"BTCUSDT": {"weight": "-.2", "price": "100"}}}
    view = await client.view()
    view["symbol_config"] = [] if unknown is None else [{"symbol": "BTCUSDT", "leverage": unknown}]
    leader = AsyncMock()
    assert await execution.run_cycle("paper", client, leader, view, [rule("BTCUSDT")])
    assert client.held["BTCUSDT"] == 0 and client.orders[-1]["reduceOnly"] == "true"
    view["positions"] = []
    assert not await execution.run_cycle("paper", client, leader, view, [rule("BTCUSDT")])
    assert "杠杆" in commands.recent("paper")[0]["reason"]
    assert len(client.orders) == 2


@pytest.mark.asyncio
async def test_unknown_increase_reserves_budget_until_reconciled(db):
    seed(db, "fa_corr_swing_12h_1x")
    client = Exchange(1000, 5)
    client.timeout = True
    assert await cycle("live", client)
    first = client.orders[0]["newClientOrderId"]
    # No receipt yet and position risk hasn't reflected the order either.
    client.held.clear()
    receipt = client.by_id[first]
    client.by_id[first] = {**receipt, "status": "NEW", "executedQty": "0"}
    assert not await cycle("live", client)
    assert len(client.orders) == 1
    client.by_id[first] = receipt
    client.held["BTCUSDT"] = Decimal(receipt["executedQty"])
    client.timeout = False
    assert await cycle("live", client)
    assert client.held["XRPUSDT"] == -5


@pytest.mark.parametrize("env", ["paper", "live"])
def test_mode_route_isolated_and_serialized_with_pending_commands(db, env):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from finance_analysis.crypto_strategy import leverage
    from finance_analysis.database.models.live_trade import LiveAccountSnapshot
    from finance_analysis.database.models.paper_trade import PaperAccountSnapshot
    from finance_analysis.interfaces.api.deps import require_admin
    from finance_analysis.interfaces.api.v1.endpoints.contract_execution import routes

    seed(db, TRADFI, holdings=())
    with db() as session:
        for model in (LiveAccountSnapshot, PaperAccountSnapshot):
            model.__table__.create(session.connection())
            session.add(model(payload={"complete": True, "synced_at": utc_now().isoformat(),
                                       "tradable_symbols": ["QQQUSDT", "BTCUSDT"]}))
        session.add(FuturesContract(symbol="QQQUSDT", category="ETF"))
    app = FastAPI()
    prefix = f"/api/v1/crypto/{env}-trade"
    app.include_router(routes(env), prefix=prefix)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=5)
    with TestClient(app) as client:
        assert client.get(prefix+"/execution").json()["leverage_mode"] == "fixed"
        url = prefix+"/leverage/mode"
        assert client.put(url, json={"leverage_mode": "dynamic"}).status_code == 422
        payload = client.put(url, json={"leverage_mode": "flexible"}).json()
        assert payload["leverage_mode"] == "flexible" and payload["strategy_symbols"] == ["QQQUSDT"]
        assert payload["declared_symbols"] == list(CATALOG[TRADFI]["declared_symbols"])
        assert leverage.snapshot("live" if env == "paper" else "paper")["leverage_mode"] == "fixed"
        with pytest.raises(ValueError, match="灵活模式"):
            commands.queue_leverage(env, "QQQUSDT", 4, uuid4(), 5)
        assert client.put(url, json={"leverage_mode": "fixed"}).status_code == 200
        row = commands.queue_leverage(env, "QQQUSDT", 4, uuid4(), 5)
        assert client.put(url, json={"leverage_mode": "flexible"}).status_code == 409
        commands.transition(env, row["id"], "CONFIRMED")
        with db() as session:
            session.add(ContractRiskState(environment=env, liquidating=True, updated_at=utc_now()))
        assert client.put(url, json={"leverage_mode": "flexible"}).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_flexible_order_waits_for_confirmed_account_setting(db, env):
    stamp = seed(db, TRADFI, holdings=(("QQQUSDT", 2),))
    with db() as session:
        commands.control(session, env).leverage_mode = "flexible"
        session.add(FuturesContract(symbol="QQQUSDT", category="ETF"))
        account = session.get(SimulationAccount, TRADFI)
        target = {"weight": ".5", "qty_revision": stamp, "price": "100", "stop_price": "99",
                  "leverage": 19, "flexible_eligible": True}
        account.allocation = {**account.allocation, "targets": {"QQQUSDT": target}}
    exchange = Exchange(1000, 2)
    exchange.leverage_brackets = AsyncMock(return_value=[{"symbol": "QQQUSDT", "brackets": [
        {"notionalFloor": 0, "notionalCap": 1000, "initialLeverage": 20},
        {"notionalFloor": 1000, "notionalCap": 100000, "initialLeverage": 12}]}])
    exchange.set_leverage.side_effect = DemoError("NETWORK", uncertain=True)
    assert await cycle(env, exchange)
    assert commands.recent(env)[0]["status"] == "UNKNOWN"
    assert exchange.orders == []
    assert not await cycle(env, exchange)
    exchange.set_leverage.assert_awaited_once_with("QQQUSDT", 12)
    exchange.leverages["QQQUSDT"] = 12
    assert await cycle(env, exchange)
    assert len(exchange.orders) == 1
    assert Decimal(exchange.orders[0]["quantity"]) * 100 <= exchange.equity * 3
    assert {c["action"]: c["status"] for c in commands.recent(env)} == {"MARKET": "FILLED", "LEVERAGE": "CONFIRMED"}


@pytest.mark.asyncio
async def test_restart_rechecks_flexible_budget_before_sending_queued_leverage(db):
    stamp = seed(db, TRADFI, holdings=())
    with db() as session:
        commands.control(session, "paper").leverage_mode = "flexible"
        session.add(FuturesContract(symbol="QQQUSDT", category="ETF"))
        account = session.get(SimulationAccount, TRADFI)
        account.allocation = {"revision": stamp, "targets": {"QQQUSDT": {
            "weight": ".1", "leverage": 12, "qty_revision": stamp, "price": "100", "stop_price": "99"}}}
    model = commands.model_state("paper")
    row = commands.queue_auto_leverage("paper", model, "QQQUSDT", 12)
    client = Exchange(1000, 2)
    client.leverage_brackets = AsyncMock(return_value={"symbol": "QQQUSDT", "brackets": [
        {"notionalFloor": 0, "notionalCap": 100000, "initialLeverage": 20}]})
    client.set_leverage.return_value = {"symbol": "QQQUSDT", "leverage": 12}
    client.available = 10
    assert not await cycle("paper", client)
    client.set_leverage.assert_not_called()
    client.available = 1000
    assert await cycle("paper", client)
    status = {c["id"]: c["status"] for c in commands.recent("paper")}
    assert status[row["id"]] == "ACCEPTED" and not client.orders
    assert not await cycle("paper", client)
    client.leverages["QQQUSDT"] = 12
    assert await cycle("paper", client)
    assert len(client.orders) == 1
    client.set_leverage.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["100", "101", "45"], ids=["at-stop", "past-stop", "wide-stop"])
async def test_flexible_zero_ceiling_blocks_before_exchange_brackets(db, stop):
    stamp = seed(db, TRADFI, holdings=())
    with db() as session:
        commands.control(session, "paper").leverage_mode = "flexible"
        account = session.get(SimulationAccount, TRADFI)
        account.allocation = {"revision": stamp, "targets": {"QQQUSDT": {
            "weight": ".1", "leverage": 2, "qty_revision": stamp, "price": "100", "stop_price": stop}}}
    client = Exchange(1000, 1)
    client.leverage_brackets = AsyncMock()
    assert not await cycle("paper", client)
    assert commands.recent("paper")[0]["reason"] == "策略保护距离不支持当前杠杆"
    client.leverage_brackets.assert_not_awaited()
    client.set_leverage.assert_not_awaited()
    assert client.orders == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("basis", "mark", "block"), [
    ("100", "100", None), ("0", "100", "等待同步持仓开仓均价"), ("200", "100", "策略保护距离不支持当前杠杆"),
    ("100", "98", "策略保护距离不支持当前杠杆"),
])
async def test_flexible_increase_uses_active_row_for_basis_and_margin(db, monkeypatch, basis, mark, block):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, 1),))
    client = Exchange(1000, 2)
    assert await cycle("paper", client)
    assert client.held[symbol] == 2
    with db() as session:
        commands.control(session, "paper").leverage_mode = "flexible"
        account = session.get(SimulationAccount, TRADFI)
        account.allocation = {"revision": stamp + 1, "targets": {symbol: {
            "weight": ".2", "leverage": 2, "qty_revision": stamp + 1, "price": "100", "stop_price": "99"}}}

    # Exercise the increase independently of the protective order maintenance cycle.
    monkeypatch.setattr(execution, "maintain_stop", AsyncMock(return_value=False))
    client.positions = AsyncMock(return_value=[
        {"symbol": symbol, "positionAmt": "0", "positionSide": "LONG", "entryPrice": "0", "positionInitialMargin": "0"},
        {"symbol": symbol, "positionAmt": "2", "positionSide": "BOTH", "entryPrice": basis,
         "positionInitialMargin": "100", "markPrice": mark},
    ])
    client.leverage_brackets = AsyncMock(return_value={"symbol": symbol, "brackets": [
        {"notionalFloor": 0, "notionalCap": 100000, "initialLeverage": 20}]})
    # Only the additional two units fit. Counting the empty row's margin would charge the existing two twice.
    client.available = 100
    if block:
        assert not await cycle("paper", client)
        assert commands.recent("paper")[0]["reason"] == block
        client.leverage_brackets.assert_not_awaited()
        assert len(client.orders) == 1
    else:
        assert await cycle("paper", client)
        assert client.held[symbol] == 4
        assert client.positions.await_count == 2
    client.set_leverage.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("weight,expected_units", [(".2", 4), (".3", 6), (".1", 2)])
async def test_open_position_confirms_new_setting_before_hold_add_or_trim(db, monkeypatch, env, weight, expected_units):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, 1),))
    client = Exchange(1000, 4)
    assert await cycle(env, client)
    assert client.held[symbol] == 4
    monkeypatch.setattr(execution, "maintain_stop", AsyncMock(return_value=False))
    with db() as session:
        session.add(FuturesContract(symbol=symbol, category="ETF"))
        commands.control(session, env).leverage_mode = "flexible"
        account = session.get(SimulationAccount, TRADFI)
        account.allocation = {"revision": stamp + 1, "targets": {symbol: {
            "weight": weight, "leverage": 2, "qty_revision": stamp + 1, "price": "100", "stop_price": "99"}}}
    client.leverage_brackets = AsyncMock(return_value={"symbol": symbol, "brackets": [
        {"notionalFloor": 0, "notionalCap": 100000, "initialLeverage": 20}]})
    client.set_leverage.return_value = {"symbol": symbol, "leverage": 2}
    if expected_units >= 4:
        client.available = 99
        assert not await cycle(env, client)
        client.set_leverage.assert_not_awaited()
        assert len(client.orders) == 1
        client.available = 1000
    assert await cycle(env, client)
    client.set_leverage.assert_awaited_once_with(symbol, 2)
    assert not await cycle(env, client)
    assert len(client.orders) == 1
    client.leverages[symbol] = 2
    assert await cycle(env, client) == (expected_units != 4)
    assert client.held[symbol] == expected_units
    if expected_units != 4:
        assert (client.orders[-1].get("reduceOnly") == "true") == (expected_units < 4)
    assert not await cycle(env, client)
    assert len(client.orders) == 1 + (expected_units != 4)
    assert any(r["action"] == "LEVERAGE" and r["status"] == "CONFIRMED" for r in commands.recent(env))


@pytest.mark.parametrize("side,stop", [(1, ".05"), (-1, "200.01")])
def test_stop_trigger_respects_contract_price_bounds_after_rounding(side, stop):
    contract = rule("BTCUSDT")
    contract["filters"][1].update(minPrice=".1", maxPrice="200")
    with pytest.raises(ValueError, match="价格范围"):
        execution._rounded_stop_trigger(contract, stop, side)
    assert execution._rounded_stop_trigger(contract, ".099", 1) == Decimal(".1")
    assert execution._rounded_stop_trigger(contract, "200.001", -1) == Decimal("200")


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("side,stop", [(1, "99.999"), (-1, "100.001")])
async def test_leverage_only_change_rechecks_rounded_stop_with_held_direction(db, env, side, stop):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, side),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    with db() as session:
        session.add(FuturesContract(symbol=symbol, category="ETF"))
        commands.control(session, env).leverage_mode = "flexible"
        session.get(SimulationAccount, TRADFI).allocation = {"revision": stamp + 1, "targets": {symbol: {
            "weight": str(side * Decimal(".05")), "leverage": 2, "price": "100", "stop_price": stop}}}
    client.leverage_brackets = AsyncMock(return_value={"symbol": symbol, "brackets": [
        {"notionalFloor": 0, "notionalCap": 100000, "initialLeverage": 20}]})
    assert not await cycle(env, client)
    client.set_leverage.assert_not_awaited()
    client.leverage_brackets.assert_not_awaited()
    assert client.held[symbol] == side and len(client.orders) == 1
    assert any(row["action"] == "CHECK" for row in commands.recent(env))


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_lower_leverage_trims_first_when_collateral_is_insufficient(db, monkeypatch, env):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, 1),))
    client = Exchange(1000, 4)
    assert await cycle(env, client)
    monkeypatch.setattr(execution, "maintain_stop", AsyncMock(return_value=False))
    with db() as session:
        session.add(FuturesContract(symbol=symbol, category="ETF"))
        commands.control(session, env).leverage_mode = "flexible"
        session.get(SimulationAccount, TRADFI).allocation = {"revision": stamp + 1, "targets": {symbol: {
            "weight": ".1", "leverage": 2, "qty_revision": stamp + 1, "price": "100", "stop_price": "99"}}}
    client.available = 10
    client.leverage_brackets = AsyncMock(return_value={"symbol": symbol, "brackets": [
        {"notionalFloor": 0, "notionalCap": 100000, "initialLeverage": 20}]})
    client.set_leverage.return_value = {"symbol": symbol, "leverage": 2}
    assert await cycle(env, client)
    client.set_leverage.assert_not_awaited()
    assert client.held[symbol] == 2 and client.orders[-1]["reduceOnly"] == "true"
    assert not await cycle(env, client)
    # Another leg may publish between the trim and collateral confirmation.
    if env == "live":
        with db() as session:
            account = session.get(SimulationAccount, TRADFI)
            account.allocation = {**account.allocation, "revision": stamp + 2}
    client.available = 60
    assert await cycle(env, client)
    client.set_leverage.assert_awaited_once_with(symbol, 2)
    client.leverages[symbol] = 2
    assert not await cycle(env, client)
    assert len(client.orders) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("weight", ["0", "-.1"])
async def test_close_and_flip_can_exit_during_unconfirmed_leverage(db, weight):
    symbol = "QQQUSDT"
    stamp = seed(db, TRADFI, holdings=((symbol, 1),))
    client = Exchange(1000, 4)
    assert await cycle("paper", client)
    with db() as session:
        commands.control(session, "paper").leverage_mode = "flexible"
        session.get(SimulationAccount, TRADFI).allocation = {"revision": stamp + 1, "targets": {symbol: {
            "weight": weight, "leverage": 2, "price": "100", "stop_price": "99"}}}
        session.add(ContractExecution(id="awaiting-setting", environment="paper", symbol=symbol, action="LEVERAGE",
                                      status="ACCEPTED", payload={"automatic": True, "leverage": 2},
                                      created_at=utc_now(), updated_at=utc_now()))
    assert await cycle("paper", client)
    assert client.held[symbol] == 0 and client.orders[-1]["reduceOnly"] == "true"
    client.set_leverage.assert_not_awaited()


@pytest.mark.parametrize("weight,delta", [(".22999", 0), (".23", ".6"), (".17005", 0), (".17001", "-.6"), (".17", "-.6")])
def test_live_mode_b_band_uses_exchange_units_after_rounding(weight, delta):
    for side in (1, -1):
        change, _, _ = execution.order_delta(
            Decimal(4 * side), Decimal(weight) * side, Decimal(1000), Decimal(100), rule("BTCUSDT"), 2,
            "flexible", rebalance=True,
        )
        assert change == side * Decimal(delta)


def manual_fill(db, env, client, quantity, trade_id, *, price=105):
    symbol = "BTCUSDT"
    record = PaperExchangeRecord if env == "paper" else LiveExchangeRecord
    with db() as session:
        session.add(record(kind="trade", exchange_id=str(trade_id), timestamp=execution.millis(), symbol=symbol,
                           payload=dict(orderId=trade_id, qty=str(abs(quantity)), price=str(price),
                                        commission=0, commissionAsset="USDT", side="BUY" if quantity > 0 else "SELL")))
    client.held[symbol] = client.held.get(symbol, 0) + quantity


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("new_total", [600, 2000])
async def test_transfer_only_changes_next_entry_even_in_same_revision(db, env, new_total):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset)
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    client.equity = client.available = new_total
    assert await cycle(env, client)
    assert client.held == {"BTCUSDT": 2, "XRPUSDT": -Decimal(new_total) / 1000}
    with db() as session:
        account = session.get(SimulationAccount, preset)
        rev = execution.millis()
        account.allocation = {**account.allocation, "revision": rev, "targets": {
            s: {**t, "qty_revision": rev} for s, t in account.allocation["targets"].items()
        }}
    assert not await cycle(env, client)
    assert len(client.orders) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_manual_exit_releases_only_this_venue_restarts_and_can_reenter(db, env):
    import asyncio
    from finance_analysis.crypto_strategy import venue_model
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    manual_fill(db, env, client, -1, 101)
    assert not await cycle(env, client)
    assert client.held["BTCUSDT"] == 1
    manual_fill(db, env, client, -1, 102)
    assert not await cycle(env, client)
    assert not await cycle(env, client)
    assert "BTCUSDT" not in commands.model_state(env)["targets"]
    other = "live" if env == "paper" else "paper"
    assert "BTCUSDT" in commands.model_state(other)["targets"]
    await asyncio.sleep(.005)
    with db() as session:
        period = commands.selection(session, env)
        account = venue_model.account_for(session, period)
        assert account.strategy != preset and account.realized == 10
        assert len(list(session.scalars(select(SimulationTrade).where(
            SimulationTrade.strategy == account.strategy, SimulationTrade.closed.is_(None))))) == 0
        assert session.get(SimulationAccount, preset).realized == 0
        now = execution.millis()
        session.add(SimulationTrade(strategy=account.strategy, symbol="BTCUSDT", opened=now, entry=100, quantity=1,
                                    stage=0, profile={"mark_price": "100"}))
        account.evaluated = now
        publish_allocation(session, preset, now, ledger=account.strategy)
    client.equity = client.available = 2020
    assert await cycle(env, client)
    assert client.held["BTCUSDT"] == 2
    assert not await cycle(env, client)


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("reverse", [True, False])
async def test_reverse_or_same_size_reopen_stays_external(db, env, reverse):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    manual_fill(db, env, client, -4 if reverse else -2, 100)
    if not reverse:
        manual_fill(db, env, client, 2, 101)
    assert not await cycle(env, client)
    view = await client.view()
    commands.label_exchange_records(env, view, [], [])
    position, = view["positions"]
    assert position["source"] == "EXTERNAL" and Decimal(position["strategyAmt"]) == 0
    assert Decimal(position["externalAmt"]) == (-2 if reverse else 2)
    assert len(client.orders) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_mixed_position_protection_exit_and_budget(db, env):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset)
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    manual_fill(db, env, client, 3, 105)
    view = await client.view()
    commands.label_exchange_records(env, view, [], [])
    position, = view["positions"]
    assert position["source"] == "MIXED" and Decimal(position["externalAmt"]) == 3
    assert await cycle(env, client)
    assert client.held["XRPUSDT"] == Decimal("-.7")
    model = set_model_stop(db, env, "BTCUSDT", "90")
    rules = [rule("BTCUSDT")]
    client.protect = AsyncMock(return_value={})
    state = commands.portfolio_state(env, model, await client.positions(), set())
    assert await execution.maintain_stop(env, client, AsyncMock(), view, rules, model, state[0].owned, [], "BTCUSDT")
    stop = client.protect.await_args.args[0]
    assert Decimal(stop["quantity"]) == 2 and stop["reduceOnly"] == "true"
    commands.transition(env, stop["clientAlgoId"], "CANCELED")
    with db() as session:
        account = session.get(SimulationAccount, preset)
        target = account.allocation["targets"]["XRPUSDT"]
        account.allocation = {"revision": execution.millis(), "targets": {"XRPUSDT": target}}
    assert await cycle(env, client)
    assert client.held["BTCUSDT"] == 3 and client.orders[-1]["reduceOnly"] == "true"


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_manual_close_cancels_only_our_working_stop_before_new_entry(db, env):
    preset = "fa_corr_swing_12h_1x"
    rev = seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    now = utc_now()
    with db() as session:
        period = commands.selection(session, env)
        session.add(ContractExecution(
            id="our-stop", environment=env, symbol="BTCUSDT", period_id=period.id, action="STOP", status="WORKING",
            revision=rev, created_at=now, updated_at=now,
            payload=dict(order=dict(side="SELL", quantity="2", triggerPrice="90"), exchange_id="15", strategy=preset),
        ))
    manual_fill(db, env, client, -2, 120)
    manual_fill(db, env, client, 2, 121)
    client.cancel_stop = AsyncMock()
    view = await client.view()
    view["open_algos"] = [{"symbol": "BTCUSDT", "clientAlgoId": name, "algoId": key}
                          for name, key in [("external-stop", "16"), ("our-stop", "15")]]
    assert await execution.run_cycle(env, client, AsyncMock(), view, [rule("BTCUSDT")])
    client.cancel_stop.assert_awaited_once_with("15")
    assert len(client.orders) == 1


@pytest.mark.asyncio
async def test_delayed_manual_close_does_not_release_or_trade_on_snapshot_alone(db):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle("live", client)
    client.held.clear()
    assert not await cycle("live", client)
    assert "BTCUSDT" in commands.model_state("live")["targets"]
    client.held["BTCUSDT"] = 2
    manual_fill(db, "live", client, -2, 150)
    assert not await cycle("live", client)
    assert "BTCUSDT" not in commands.model_state("live")["targets"]


@pytest.mark.asyncio
async def test_partial_manual_cut_scales_later_decisions_without_refilling(db):
    preset = "fa_corr_swing_12h_1x"
    seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle("paper", client)
    manual_fill(db, "paper", client, -1, 200)
    client.equity = client.available = 3000
    with db() as session:
        account = session.get(SimulationAccount, preset)
        stamp = execution.millis()
        account.allocation = {"revision": stamp, "targets": {"BTCUSDT": {"weight": ".2", "price": "100"}}}
    assert not await cycle("paper", client)
    assert client.held["BTCUSDT"] == 1
    state = commands.portfolio_state("paper", commands.model_state("paper"), await client.positions(), set())
    assert state[0].remaining_scale["BTCUSDT"] == Decimal(".5")


@pytest.mark.asyncio
async def test_detached_model_advances_and_retires_without_touching_simulation(db):
    from finance_analysis.crypto_strategy import venue_model
    from finance_analysis.database.models.crypto_simulation import SimulationFunding

    preset = "fa_corr_swing_12h_1x"
    seed(db, preset, (("BTCUSDT", 2),))
    client = Exchange(1000, 1)
    assert await cycle("paper", client)
    manual_fill(db, "paper", client, -2, 200)
    assert not await cycle("paper", client)
    with db() as session:
        SimulationFunding.__table__.create(session.connection())
        public = session.get(SimulationAccount, preset)
        stamp = public.evaluated + 1000
        venue_model.advance_detached(session, preset, {}, stamp)
        period = commands.selection(session, "paper")
        private = venue_model.account_for(session, period)
        assert private.evaluated == stamp and not private.allocation["targets"]
        assert public.evaluated < stamp and "BTCUSDT" in public.allocation["targets"]
        venue_model.retire(session, period)
        assert session.get(SimulationAccount, venue_model.key(period)) is None
        assert session.scalar(select(SimulationTrade)).strategy == preset


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_stopped_before_protect_can_reclaim_immediately_without_touching_manual_lots(db, env):
    seed(db, "fa_corr_swing_12h_1x")
    symbol = "BTCUSDT"
    model = set_model_stop(db, env, symbol, "95")
    client = Exchange(500, 5)
    client.held[symbol] = Decimal(3)
    client.protect = AsyncMock(side_effect=lambda order: {**order, "algoId": "123"})
    rules = [rule(symbol)]
    stop = asyncio.Event()
    leader = AsyncMock()
    leader.renew.return_value = True
    gate = execution.ExecutionGate(leader, stop)

    async def protect():
        return await execution.maintain_stop(env, client, gate, await client.view(), rules, model,
                                             {symbol: Decimal(2)}, commands.active_commands(env), symbol)

    async def stop_after_claim():
        if commands.active_commands(env):
            stop.set()
        return True

    leader.renew.side_effect = stop_after_claim
    assert not await protect()
    client.protect.assert_not_awaited()
    assert not commands.active_commands(env)
    leader.renew.side_effect = None
    gate = execution.ExecutionGate(leader, asyncio.Event())
    assert await protect()
    client.protect.assert_awaited_once()
    assert Decimal(client.protect.await_args.args[0]["quantity"]) == 2
    assert commands.active_commands(env)[0]["status"] == "ACCEPTED"


@pytest.mark.parametrize("action, before, after", [
    ("LEVERAGE", "SENDING", "QUEUED"), ("STOP", "CANCELING", "WORKING"),
    ("STOP", "UNKNOWN", "UNKNOWN"), ("MARKET", "ACCEPTED", "ACCEPTED"),
    ("LIQUIDATE", "SENDING", None), ("MARKET", "SENDING", None),
])
def test_release_unsent_is_scoped_to_the_claim(db, action, before, after):
    now = utc_now()
    with db() as session:
        session.add(ContractExecution(id="local", environment="paper", symbol="BTCUSDT", action=action,
                                      status=before, payload={}, created_at=now, updated_at=now))
    commands.release_unsent("live", "local")
    assert commands.active_commands("paper")[0]["status"] == before
    commands.release_unsent("paper", "local")
    rows = commands.active_commands("paper")
    assert [row["status"] for row in rows] == ([] if after is None else [after])


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("reverse", [False, True])
async def test_confirmed_rejection_can_retry_only_the_exit_leg(db, monkeypatch, env, reverse):
    symbol = "BTCUSDT"
    stamp = seed(db, simulation.CORR_SWING, ((symbol, 2),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    with db() as session:
        account = session.get(SimulationAccount, simulation.CORR_SWING)
        targets = {symbol: {"weight": "-.1", "price": "100"}} if reverse else {}
        account.allocation = {"revision": stamp + 1, "targets": targets}
    submit = client.submit
    client.submit = AsyncMock(side_effect=DemoError(-1021))
    assert await cycle(env, client)
    original = client.submit.await_args.args[0]
    assert original["reduceOnly"] == "true"
    assert not await cycle(env, client)  # cooldown
    client.submit.assert_awaited_once()
    client.submit = submit
    monkeypatch.setattr(commands, "utc_now", lambda: utc_now() + timedelta(seconds=16))
    assert await cycle(env, client)
    assert client.held[symbol] == 0
    retry = client.orders[-1]
    assert retry["reduceOnly"] == "true" and retry["newClientOrderId"] != original["newClientOrderId"]
    assert commands.recent(env)[0]["payload"]["retry_of"] == original["newClientOrderId"]
    assert await cycle(env, client) == reverse
    assert client.held[symbol] == (-1 if reverse else 0)
    assert not await cycle(env, client)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["rejected", "partial", "timeout", "increase", "no_quantity", "stale_rejection"])
async def test_only_definite_unfilled_closes_have_a_bounded_retry_budget(db, monkeypatch, kind):
    symbol = "BTCUSDT"
    stamp = seed(db, simulation.CORR_SWING, ((symbol, 2),))
    client = Exchange(1000, 1)
    if kind != "increase":
        assert await cycle("paper", client)
        with db() as session:
            session.get(SimulationAccount, simulation.CORR_SWING).allocation = {"revision": stamp + 1, "targets": {}}

    async def reject(order):
        if kind == "timeout":
            raise DemoError("NETWORK", uncertain=True)
        identity = {"orderId": 99, "symbol": symbol, "clientOrderId": order["newClientOrderId"]}
        if kind == "no_quantity":
            return {**identity, "status": "REJECTED"}
        if kind == "stale_rejection":
            return {**identity, "status": "PARTIALLY_FILLED", "executedQty": "1"}
        return {**identity, "status": "REJECTED", "executedQty": "1" if kind == "partial" else "0"}

    client.submit = AsyncMock(side_effect=reject)
    monkeypatch.setattr(commands, "EXIT_RETRY_BACKOFF_SECONDS", (0, 0))
    assert await cycle("paper", client)
    if kind == "timeout":
        row = commands.active_commands("paper")[0]
        assert row["status"] == "UNKNOWN"
        commands.transition("paper", row["id"], "FAILED", "订单未到达交易所（核对超时）")
    if kind == "stale_rejection":
        row = commands.active_commands("paper")[0]
        await execution.record_order("paper", row, {
            "orderId": 99, "symbol": symbol, "clientOrderId": row["id"], "status": "REJECTED", "executedQty": "0",
        })
        receipt = commands.recent("paper")[0]
        assert receipt["payload"]["filled"] == "1"
        assert not receipt["payload"]["rejected"]
    for _ in range(4):
        await cycle("paper", client)
    ids = [c.args[0]["newClientOrderId"] for c in client.submit.await_args_list]
    assert len(ids) == len(set(ids)) == (3 if kind == "rejected" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("weight,stop,mark,age", [
    (".2", "100.5", "100", 0), ("-.2", "99.5", "100", 0),
    (".2", "99.999", "100", 0), ("-.2", "100.001", "100", 0),
    (".2", "99", "99", 0), ("-.2", "101", "102", 0), (".2", "99", "100", 61_000),
])
async def test_fixed_entry_requires_valid_rounded_stop_at_quote_and_mark(db, env, weight, stop, mark, age):
    stamp = seed(db, simulation.CORR_SWING, ())
    with db() as session:
        session.get(SimulationAccount, simulation.CORR_SWING).allocation = {"revision": stamp, "targets": {
            "BTCUSDT": {"weight": weight, "price": "101", "stop_price": stop}}}
    client = Exchange(1000, 1)
    client.funding = AsyncMock(return_value={"symbol": "BTCUSDT", "markPrice": mark, "time": stamp - age})
    assert not await cycle(env, client)
    assert not client.orders
    assert commands.recent(env)[0]["status"] == "BLOCKED"


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("closing", [True, False])
async def test_manual_leverage_waits_for_exit_or_missing_stop(db, env, closing):
    symbol = "BTCUSDT"
    stamp = seed(db, simulation.CORR_SWING, ((symbol, 2),))
    client = Exchange(1000, 1)
    assert await cycle(env, client)
    with db() as session:
        targets = {} if closing else {symbol: {"weight": ".2", "price": "100", "stop_price": "95"}}
        session.get(SimulationAccount, simulation.CORR_SWING).allocation = {"revision": stamp + 1, "targets": targets}
    client.protect = AsyncMock(side_effect=lambda order: {**order, "algoId": "77", "algoStatus": "NEW"})
    commands.queue_leverage(env, symbol, 2, uuid4(), 1)
    assert await cycle(env, client)
    client.set_leverage.assert_not_awaited()
    if closing:
        assert client.held[symbol] == 0
        client.set_leverage.return_value = {"symbol": symbol, "leverage": 2}
        assert await cycle(env, client)
        client.set_leverage.assert_awaited_once_with(symbol, 2)
    else:
        client.protect.assert_awaited_once()
        assert client.held[symbol] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_directory_outage_preserves_surviving_flexible_position(db, env, monkeypatch):
    preset = simulation.CORR_SWING
    stamp = seed(db, preset)
    with db() as session:
        commands.control(session, env).leverage_mode = "flexible"
        account = session.get(SimulationAccount, preset)
        account.allocation = None
        for trade in session.scalars(select(SimulationTrade)):
            trade.profile = {**trade.profile, "leverage": 1, "stop_price": "98" if trade.quantity > 0 else "102"}
        publish_allocation(session, preset, stamp)
        original = account.allocation["flexible_targets"]["BTCUSDT"]
    client = Exchange(1000, 1)
    monkeypatch.setattr(execution, "maintain_stop", AsyncMock(return_value=False))
    client.leverage_brackets = AsyncMock(return_value=[
        {"symbol": sym, "brackets": [{"initialLeverage": 10, "notionalCap": 1000000, "notionalFloor": 0}]}
        for sym in ("BTCUSDT", "XRPUSDT")
    ])
    assert await cycle(env, client)
    assert await cycle(env, client)
    assert client.held == {"BTCUSDT": 2, "XRPUSDT": -1}
    with db() as session:
        trade = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "XRPUSDT"))
        trade.closed, trade.exit, trade.reason, trade.profit = stamp + 1, 102, "STOP", -2
        session.get(SimulationAccount, preset).evaluated = stamp + 1
        session.info["eligible_symbols"] = set()
        publish_allocation(session, preset, stamp + 1)
        assert session.get(SimulationAccount, preset).allocation["flexible_targets"] == {"BTCUSDT": original}
        assert session.get(SimulationAccount, preset).allocation["entry_blocked"] == ["BTCUSDT"]
    assert await cycle(env, client)
    assert client.held == {"BTCUSDT": 2, "XRPUSDT": 0}
    with db() as session:
        session.info["eligible_symbols"] = {"BTCUSDT", "XRPUSDT"}
        session.get(SimulationAccount, preset).evaluated = stamp + 2
        publish_allocation(session, preset, stamp + 2)
        assert "entry_blocked" not in session.get(SimulationAccount, preset).allocation
    assert not await cycle(env, client)
    assert len(client.orders) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("mode", ["fixed", "flexible"])
async def test_outage_allows_exit_but_no_reverse_entry_until_symbol_returns(db, env, mode):
    symbol, preset = "BTCUSDT", simulation.CORR_SWING
    stamp = seed(db, preset, ((symbol, 2),))
    with db() as session:
        commands.control(session, env).leverage_mode = mode
        if mode == "flexible":
            trade = session.scalar(select(SimulationTrade))
            trade.profile = {**trade.profile, "leverage": 1, "stop_price": "95"}
            session.get(SimulationAccount, preset).allocation = None
            publish_allocation(session, preset, stamp)
    client = Exchange(1000, 1)
    client.leverage_brackets = AsyncMock(return_value=[
        {"symbol": symbol, "brackets": [{"initialLeverage": 10, "notionalCap": 1000000, "notionalFloor": 0}]}
    ])
    assert await cycle(env, client)
    assert client.held[symbol] == 2
    for tick, eligible in enumerate((set(), {"XRPUSDT"}, {symbol}), 1):
        with db() as session:
            trade = session.scalar(select(SimulationTrade))
            trade.quantity = -1
            trade.profile = {**trade.profile, "leverage": 1, "stop_price": "105"}
            session.info["eligible_symbols"] = eligible
            session.get(SimulationAccount, preset).evaluated = stamp + tick
            publish_allocation(session, preset, stamp + tick)
        model = commands.model_state(env)
        assert model["revision"] == stamp + 1
        if tick == 1:
            assert await cycle(env, client)
            assert client.held[symbol] == 0 and client.orders[-1]["reduceOnly"] == "true"
        if symbol not in eligible:
            assert not await cycle(env, client)
            assert len(client.orders) == 2
            assert not commands.queue_auto_leverage(env, model, symbol, 2)
            assert not commands.claim_order(env, model, symbol, "target", {"reduce_only": False})
        else:
            assert await cycle(env, client)
            assert client.held[symbol] == -1


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_stop_update_after_price_check_defers_entry_without_changing_revision(db, env):
    symbol = "BTCUSDT"
    stamp = seed(db, simulation.CORR_SWING, ((symbol, 2),))
    with db() as session:
        trade = session.scalar(select(SimulationTrade))
        trade.profile = {**trade.profile, "stop_price": "95"}
        session.get(SimulationAccount, simulation.CORR_SWING).evaluated = stamp + 1
        publish_allocation(session, simulation.CORR_SWING, stamp + 1)
    client = Exchange(1000, 1)

    async def open_orders(algos=False):
        if algos:
            with db() as session:
                trade = session.scalar(select(SimulationTrade))
                trade.profile = {**trade.profile, "stop_price": "99.999"}
                session.get(SimulationAccount, simulation.CORR_SWING).evaluated = stamp + 2
                publish_allocation(session, simulation.CORR_SWING, stamp + 2)
        return []

    client.open_orders = open_orders
    assert not await cycle(env, client)
    current = commands.model_state(env)
    assert current["revision"] == stamp
    assert current["targets"][symbol]["stop_price"] == "99.999"
    assert not await cycle(env, client)
    assert not client.orders


def test_automatic_leverage_rechecks_same_revision_stop_at_queue_and_claim(db):
    stamp = seed(db, TRADFI, holdings=())
    symbol = "QQQUSDT"

    def publish(stop_price):
        with db() as session:
            account = session.get(SimulationAccount, TRADFI)
            account.allocation = {"revision": stamp, "targets": {symbol: {
                "weight": ".1", "leverage": 2, "price": "100", "stop_price": stop_price}}}

    with db() as session:
        commands.control(session, "paper").leverage_mode = "flexible"
        session.add(FuturesContract(symbol=symbol, category="ETF"))
    publish("90")
    model = commands.model_state("paper")
    publish("95")
    assert commands.queue_auto_leverage("paper", model, symbol, 2) is None
    row = commands.queue_auto_leverage("paper", commands.model_state("paper"), symbol, 2)
    publish("99")
    assert not commands.claim_leverage("paper", row["id"])
    assert commands.recent("paper")[0]["status"] == "QUEUED"
    checked = commands.queue_auto_leverage("paper", commands.model_state("paper"), symbol, 2)
    assert checked["id"] == row["id"] and checked["payload"]["stop_price"] == "99"
    assert commands.claim_leverage("paper", row["id"])
    assert not commands.claim_leverage("paper", row["id"])


@pytest.mark.asyncio
async def test_stop_receipts_preserve_child_and_highest_confirmed_fill(db):
    symbol = "BTCUSDT"
    stamp = seed(db, simulation.CORR_SWING, ((symbol, 2),))
    model = commands.model_state("paper")
    oid = commands.claim_order("paper", model, symbol, "stop:2:95", {
        "weight": ".2", "reduce_only": True, "order": {"side": "SELL", "quantity": "2"},
    }, protection=True)
    assert oid and model["revision"] == stamp
    client = Exchange(1000, 1)

    async def receipt(child, status, qty):
        client.query = AsyncMock(return_value={
            "symbol": symbol, "clientAlgoId": oid, "algoId": 123, "algoStatus": "FINISHED", "actualOrderId": child,
        })
        client.order_by_id = AsyncMock(return_value={
            "symbol": symbol, "orderId": child, "status": status, "executedQty": qty,
        })
        row = commands.active_commands("paper")[0]
        await execution.reconcile_stop("paper", client, row, await client.view())
        return commands.recent("paper")[0]

    assert (await receipt(345, "FILLED", "0"))["status"] == "SENDING"
    assert (await receipt(345, "CANCELED", "-1"))["status"] == "SENDING"
    assert (await receipt(345, "PARTIALLY_FILLED", "1"))["status"] == "ACCEPTED"
    mismatch = await receipt(346, "FILLED", "2")
    assert mismatch["status"] == "ACCEPTED" and mismatch["payload"]["child_id"] == "345"
    terminal = await receipt(345, "CANCELED", "0")
    assert terminal["status"] == "CANCELED" and terminal["payload"]["filled"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
async def test_partial_after_equity_change_trims_owned_contracts_once(db, env):
    symbol = "BTCUSDT"
    preset = simulation.CORR_SWING
    stamp = seed(db, preset, ((symbol, 2),))
    client = Exchange(1000, 2)
    await cycle(env, client)
    assert client.held[symbol] == 4
    client.equity = 3000
    with db() as session:
        account = session.get(SimulationAccount, preset)
        trade = session.scalar(select(SimulationTrade))
        trade.quantity = Decimal("1.2")
        account.evaluated = stamp + 1
        trade.stage = 2
        trade.profile = dict(trade.profile, tp1_done=True, tp1_time=account.evaluated)
        publish_allocation(session, preset, account.evaluated)
    target = commands.model_state(env)["targets"][symbol]
    assert target["guarded"] and Decimal(target["reduce_fraction"]) == Decimal(".4")
    await cycle(env, client)
    await cycle(env, client)
    assert client.held[symbol] == Decimal("2.4")
    assert len(client.orders) == 2 and client.orders[-1]["reduceOnly"] == "true"
