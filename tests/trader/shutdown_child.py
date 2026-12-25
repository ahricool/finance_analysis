"""Isolated process fixture. Use -S, no site packages, service configuration or sockets."""
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]


def fake(name, **members):
    module = ModuleType(name)
    module.__dict__.update(members)
    sys.modules[name] = module
    return module


def package(name):
    return fake("finance_analysis." + name, __path__=[str(ROOT / "src/finance_analysis" / name.replace(".", "/"))])


class WatchConflict(Exception):
    pass


def fixtures():
    for name in ("httpx", "requests", "websockets"):
        fake(name)
    fake("redis.exceptions", RedisError=ConnectionError, ResponseError=ValueError, WatchError=WatchConflict)
    package("config")
    package("database")
    package("integrations.market_data").MarketDataService = object
    fake("finance_analysis.database.config", get_database_config=None)
    fake("finance_analysis.database.session", DatabaseManager=SimpleNamespace(get_instance=bootstrap))
    fake("finance_analysis.database.repositories", contracts=None, paper_trade=SimpleNamespace(bind_account=None),
         live_trade=SimpleNamespace(bind=None))
    fake("finance_analysis.database.repositories.intraday_simulation", load_universe_symbols=lambda: ())
    fake("finance_analysis.integrations.market_data.config", provider_order=None, CN_STREAM_MINUTE_PROVIDERS=())
    fake("finance_analysis.integrations.market_data.registry", MINUTE_BARS=None)
    fake("finance_analysis.integrations.market_data.providers.longbridge.market",
         _to_longbridge_symbol=None, build_longbridge_config=None)
    fake("finance_analysis.market_review.trading_calendar", MARKET_EXCHANGE={}, xcals=None)
    fake("finance_analysis.intraday_options.scoring", rolling_bars=None, trend_summary=None)
    fake("finance_analysis.intraday_options.opportunities", calculate_opportunities=None, table_summary=None)
    fake("finance_analysis.intraday_options.opportunity_alert", queue_observation=None, dispatch_loop=idle)
    fake("finance_analysis.intraday_options.opportunity_tracking", observation=None)
    fake("finance_analysis.contracts.analysis", summarize=None)
    fake("finance_analysis.contracts.metric_sync", liquidity_loop=idle, metric_loop=idle)
    # The isolated -S process exercises shutdown with no NumPy, pandas or ORM packages.
    fake("finance_analysis.crypto_strategy.evolution", AD402="perp_gk_exp_ccgk_early_8h_1x",
         M01="perp_macro_squeeze_8h_1x", Y107="perp_vchan_semivol_8h_1x", SIGNALS={})
    fake("finance_analysis.database.models.crypto_simulation", SimulationAccount=object, SimulationTrade=object)
    if case == "simulation":
        fake("sqlalchemy", select=None)
        sys.modules["finance_analysis.database"].DatabaseManager = None
        fake("finance_analysis.database.models.notification", TradeAlertPreference=None, Notification=None)
        fake("finance_analysis.database.models.crypto_strategy", CryptoStrategyPeriod=None)
        fake("finance_analysis.database.models.contracts", FuturesContract=None)
        fake("finance_analysis.crypto_strategy.tradfi_trend_recovery")
        fake("finance_analysis.crypto_strategy.venue_model")
        fake("finance_analysis.notification.service", NotificationService=lambda: SimpleNamespace(push_existing=deliver))
        fake("finance_analysis.notification.routing", TelegramTopic=SimpleNamespace(FILLS=None))
    else:
        fake("finance_analysis.crypto_strategy.simulation", current_strategy_symbols=None)
    if case == "options":
        fake("finance_analysis.intraday_options.runtime", result_key=lambda s: s)
        fake("finance_analysis.intraday_options.notification", is_trade_event=lambda e: True, notify_trade_events=deliver)
        fake("finance_analysis.intraday_options.simulation", CONFIG=SimpleNamespace(workers=1))
        fake("finance_analysis.intraday_options.structure", execution_context=None)
        fake("finance_analysis.intraday_options.scoring", calculate=None, closed_session_bars=lambda *_: (),
             rolling_bars=lambda *_: ())
        fake("finance_analysis.database.repositories.intraday_simulation", load_universe_symbols=lambda: ("TEST.US",),
             load_daily_context=lambda *_: {}, open_retired_symbols=set, process=None,
             process_with_events=lambda *_: ({}, [{"kind": "entry"}]))
    fake("finance_analysis.crypto_strategy.leverage", exchange_leverages=lambda view: {})
    fake("finance_analysis.crypto_strategy.risk", wake_key=lambda env: f"wake:{env}",
         risk_summary=lambda env: {"liquidating": True},
         non_zero_positions=lambda rows: rows)
    fake("finance_analysis.crypto_strategy.commands", PENDING=("SENDING", "UNKNOWN"),
         active_commands=lambda env: [], claim_liquidation_order=claim, transition=transition, release_unsent=release_unsent)
    fake("finance_analysis.trader.fill_alerts", dispatch=dispatch)


async def idle(*args, **kwargs):
    await asyncio.Event().wait()


def bootstrap():
    if case == "startup":
        signal_now()
        assert admitted.wait(3)
        trace.append("boot-finished")


def signal_now():
    os.kill(os.getpid(), signal.SIGTERM)


def claim(env, tag, symbol, leg, payload):
    trace.append("claim")
    ledger.execute("insert into commands values ('original-id', 'SENDING')")
    if case == "claim":
        signal_now()
        assert admitted.wait(3)
    if case == "lost":
        redis.strings[service.leader.key] = "successor"
    return "original-id"


def release_unsent(env, ident):
    assert redis.strings[service.leader.key] == service.leader.token
    assert ident == "original-id"
    ledger.execute("delete from commands where id=? and state='SENDING'", (ident,))
    trace.append("unsent")


def transition(env, ident, status, *args, **kwargs):
    assert not redis.closed
    assert redis.strings[service.leader.key] == service.leader.token
    if case == "receipt-error":
        trace.append("receipt-error")
        raise RuntimeError("database unavailable")
    ledger.execute("update commands set state=? where id=?", (status, ident))
    trace.append(status)


def deliver(*args, **kwargs):
    signal_now()
    assert admitted.wait(3)
    assert renewed.wait(4)
    assert not redis.closed
    trace.append("delivery-finished")


def dispatch(scope):
    if case in ("thread", "native-db") and scope == "paper":
        signal_now()
        assert admitted.wait(3)
        assert renewed.wait(4)
        assert redis.strings[service.leader.key] == service.leader.token
        trace.append("thread-finished")


async def trader():
    from finance_analysis.trader import service as module, __main__ as cli
    from finance_analysis.paper_trade import runtime as paper
    from finance_analysis.live_trade import runtime as live
    from finance_analysis.crypto_strategy import execution

    class Exchange:
        async def listen(self):
            trace.append("listen")
            if case == "idle":
                return {"listenKey": "fake"}
            raise ConnectionError

        async def query(self, symbol, ident):
            trace.append("lookup-" + ident)
            signal_now()
            await service.stop_event.wait()
            return dict(symbol=symbol, clientOrderId=ident, orderId=9, status="FILLED", executedQty="1")

        async def submit(self, order):
            trace.append(order["newClientOrderId"])
            signal_now()
            await service.stop_event.wait()
            signal_now()
            if case == "hang-renew-flight":
                await wait_until(lambda: service.leader.fenced, timeout=3)
                assert "released" not in trace and not redis.closed
                trace.append("writer-returned")
            await asyncio.sleep(0.03)
            if case == "unknown":
                raise execution.LiveReadError("network", uncertain=True)
            return dict(symbol="BTCUSDT", clientOrderId="original-id", orderId=9, status="FILLED", executedQty="1")

        async def close(self):
            trace.append("exchange-closed")
            if case == "hang-exchange-close":
                await idle()
            if case == "client-error":
                raise RuntimeError("close failed")

    async def sync(runtime):
        if case == "backoff":
            asyncio.get_running_loop().call_later(.02, signal_now)
            raise paper.DemoError(429)
        if case == "idle":
            return {"complete": False}
        if case in ("client-error", "redis-error", "hang-exchange-close"):
            asyncio.get_running_loop().call_later(.02, signal_now)
            return {"complete": False}
        return {"complete": True, "positions": [{"symbol": "BTCUSDT", "positionAmt": "1"}]}

    @asynccontextmanager
    async def private_ws(*args, **kwargs):
        async def recv():
            trace.append("recv")
            signal_now()
            await idle()

        try:
            yield SimpleNamespace(recv=recv)
        finally:
            trace.append("ws-closed")

    live.websockets.connect = private_ws
    global service
    service = module.TraderService(config=config, repository=repo)
    module.TraderService = lambda: service
    if case != "options":
        service._run_options = service.stop_event.wait
    else:
        from finance_analysis.market_stream import session
        from finance_analysis.intraday_options import scheduler
        session.session_bounds = lambda *_: None
        scheduler.cache_ttl = lambda *_: 30
    if case != "simulation":
        service._run_simulation = service.stop_event.wait
    else:
        from finance_analysis.crypto_strategy import simulation
        simulation._shared_symbols = AsyncMock(return_value=((), set()))
        simulation.load_market_snapshots = AsyncMock(return_value={})
        simulation.CATALOG = {"fake": {}}
        simulation._HOURLY_CACHE = SimpleNamespace(run=idle, set_symbols=lambda symbols: None)
        simulation.settle_portfolio = lambda *_: simulation.alerts.push((1, "fake", "fake"))

    async def boundary():
        def stop_in_claim(*args, **kwargs):
            trace.append("claimed")
            signal_now()
            assert admitted.wait(3)
            return "original-id"

        async def forbidden(*args, **kwargs):
            trace.append("unexpected-write")
            raise AssertionError("Exchange write after stop")

        gate = execution.ExecutionGate(service.leader, service.stop_event)
        symbol = "BTCUSDT"
        client = SimpleNamespace(set_leverage=forbidden, cancel_stop=forbidden, protect=forbidden, cancel=forbidden)
        if case == "leverage":
            execution.commands.claim_leverage = stop_in_claim
            row = dict(symbol=symbol, id="original-id", payload={"leverage": 2}, created_at=datetime.now(UTC).isoformat())
            await execution.manual_leverage("live", client, gate, row, {symbol}, {})
        elif case == "market":
            execution.commands.claim_order = stop_in_claim
            execution.commands.exchange_key = lambda *_: "original-id"
            book = SimpleNamespace(owned={symbol: execution.D(1)}, entries={}, remaining_scale={},
                                   invalid=set(), released={}, reduced={})
            execution.commands.portfolio_state = lambda *_: (book, set(), set())
            execution.commands.model_state = lambda *_: dict(
                enabled=True, strategy="turtle_border_pyramid_1x", evaluated=execution.millis(),
                revision=execution.millis(), activated=0, period=1, targets={},
            )
            positions = [dict(symbol=symbol, positionAmt="1", positionSide="BOTH", markPrice="110")]
            client.positions = AsyncMock(return_value=positions)
            client.quote = AsyncMock(return_value=dict(price="110", time=execution.millis()))
            client.open_orders = AsyncMock(return_value=[])
            client.submit = forbidden
            rules = [dict(symbol=symbol, status="TRADING", contractType="PERPETUAL", marginAsset="USDT",
                          quoteAsset="USDT", filters=[dict(filterType="LOT_SIZE", stepSize=1, minQty=1, maxQty=100)])]
            view = dict(positions=positions, open_orders=[], open_algos=[], account={"totalMarginBalance": "100"},
                        configuration=dict(canTrade=True, dualSidePosition=False))
            await execution.run_cycle("live", client, gate, view, rules,
                                      guard=dict(pending=[], acted=False, liquidating=False))
        elif case == "cancel":
            execution.commands.claim_stop_cancel = stop_in_claim
            working = dict(symbol=symbol, action="STOP", status="WORKING", id="original-id",
                           payload={"exchange_id": "9", "order": {"side": "SELL", "quantity": "1"}})
            await execution.maintain_stop("live", client, gate, {"positions": []}, [], {"targets": {}}, {},
                                          [working], symbol)
        else:
            execution.commands.claim_order = stop_in_claim
            positions = [dict(symbol=symbol, positionAmt="1", positionSide="BOTH", markPrice="110")]
            client.positions = AsyncMock(return_value=positions)
            rules = [dict(symbol=symbol, status="TRADING", contractType="PERPETUAL", marginAsset="USDT",
                          quoteAsset="USDT", filters=[dict(filterType="PRICE_FILTER", tickSize="1")])]
            model = {"targets": {symbol: {"stop_price": "90", "weight": "1"}}}
            view = {"positions": positions, "open_orders": [], "open_algos": []}
            await execution.maintain_stop("live", client, gate, view, rules, model, {symbol: execution.D(1)}, [], symbol)
        trace.append("boundary-finished")

    if case in ("leverage", "cancel", "protect", "market"):
        service._run_live = boundary
    if case == "hang-renew":
        async def concurrent_renewals():
            first = asyncio.create_task(service.leader.renew())
            await asyncio.sleep(0)
            second = asyncio.create_task(service.leader.renew())
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert isinstance(results[0], TimeoutError) and results[1] is not True
            assert not service.leader._renew_lock.locked()
            assert not await service.leader.renew()
            trace.append("mutex-free-fenced")

        service._run_live = concurrent_renewals

    paper.DemoConfig.from_env = lambda: SimpleNamespace(status="NOT_CONFIGURED")
    live.LiveConfig.from_env = lambda: SimpleNamespace(configured=False)
    if case in ("claim", "flight", "backoff", "client-error", "hang-exchange-close", "hang-renew-flight"):
        paper.DemoConfig.from_env = lambda: SimpleNamespace(status="CONFIGURED")
        paper.DemoClient = lambda cfg: Exchange()
        paper.PaperRuntime.sync = sync
    elif case in ("idle", "unknown", "lost", "reconcile", "receipt-error", "redis-error"):
        if case == "reconcile":
            ledger.execute("insert into commands values ('original-id', 'UNKNOWN')")
            execution.commands.active_commands = lambda env: [
                dict(id=ident, status=state, symbol="BTCUSDT", action="MARKET", payload={})
                for ident, state in ledger.execute("select * from commands where state='UNKNOWN'")
            ]
        live.LiveConfig.from_env = lambda: SimpleNamespace(configured=True)
        live.LiveExecutionClient = lambda cfg: Exchange()
        live.LiveMonitor.sync = sync
    return await run(cli)


async def streamer():
    from finance_analysis.market_stream import service as module, __main__ as cli
    from finance_analysis.market_stream.symbol_state import SubscriptionTarget
    from finance_analysis.integrations.market_data.realtime_state.models import MarketEvent
    from finance_analysis.contracts import service as contracts

    module.us_minute_session = lambda *_: "regular"
    symbol = "TEST.US"
    contract = "BTCUSDT"

    class SDK(FakeStreamingClient):
        async def connect(self, generation, sink):
            trace.append("connect")
            if case == "hang-connect":
                async def queued():
                    assert not await service.manager.health_check()
                    trace.append("queue-resolved")

                service.subscription_reconcile_task = asyncio.create_task(queued())
                await asyncio.sleep(0)
                signal_now()
                try:
                    await idle()
                finally:
                    trace.append("connect-cancelled")
            if case == "reconnect":
                asyncio.get_running_loop().call_later(.02, signal_now)
                raise ConnectionError
            if case == "connecting":
                signal_now()
                await service.stop_event.wait()
            await super().connect(generation, sink)

        async def subscribe(self, symbols):
            trace.append("subscribe")
            await super().subscribe(symbols)
            now = datetime.now(UTC)

            def emit(price):
                self.event_sink(MarketEvent("quote", symbol, now, now, None, None, {"last_price": price}, self.generation))

            emit(10)
            self.event_sink(MarketEvent("quote", symbol, now, now, None, None,
                                        {"last_price": 101}, self.generation - 1))
            if case in ("candles", "between-batches", "bar-race"):
                minute = now.replace(second=0, microsecond=0)
                for confirmed in (True, False):
                    payload = dict(bar_time=minute, open=10, high=11, low=10, close=11, confirmed=confirmed)
                    self.event_sink(MarketEvent("candle_1m", symbol, now, now, None, None, payload, self.generation))
            if case == "normal-start":
                async def after_start():
                    await wait_until(lambda: service.manager.connection_status == module.ConnectionStatus.READY)
                    await asyncio.sleep(.04)
                    assert not service.stop_event.is_set()
                    trace.append("still-serving")
                    signal_now()

                service.subscription_reconcile_task = asyncio.create_task(after_start())
            elif case in ("stream-lost", "replace-on-stop"):
                redis.strings[service.leader_lock.key] = "successor"
                if case == "replace-on-stop":
                    signal_now()
            elif case not in ("contract", "contract-error", "periodic", "background-error", "contract-race",
                               "hang-contract", "native-reader", "hang-periodic"):
                signal_now()
                await service.stop_event.wait()
                emit(99)
                signal_now()

        async def unsubscribe(self, symbols):
            trace.append("unsubscribe")
            if case == "hang-unsubscribe":
                await idle()
            if case == "slow-sdk":
                await wait_until(renewed.is_set, timeout=3)
                trace.append("unsubscribe-finished")
            if case == "unsubscribe-error":
                raise RuntimeError("unsubscribe failed")

        async def close(self):
            trace.append("sdk-closed")
            if case == "hang-sdk-close":
                await idle()
            if case == "sdk-error":
                raise RuntimeError("SDK failed")

    @asynccontextmanager
    async def connect(*args, **kwargs):
        async def recv():
            if "frame" not in trace:
                trace.append("frame")
                return json.dumps({"data": {"e": "24hrTicker", "s": contract, "E": contracts.now_ms(),
                                            "c": "10", "P": "1", "q": "123"}})
            if case != "periodic":
                if case in ("hang-contract", "contract-race"):
                    await wait_until(lambda: "subscribe" in trace)
                signal_now()
            await idle()
        yield SimpleNamespace(recv=recv)

    async def contract_write(key, value, **kwargs):
        if key == contracts.key(contract, "quote"):
            trace.append("contract-write")
            if case == "hang-contract":
                await idle()
            if case == "contract-error":
                raise RuntimeError("contract flush failed")
            if case == "periodic":
                signal_now()
                await service.stop_event.wait()
                await asyncio.sleep(.05)
                trace.append("exec-finished")
        return await FakeRedis.set(redis, key, value, **kwargs)

    async def write_batch(quotes, *args):
        trace.append(f"quote-{quotes[symbol].last_price}")
        if case == "candles":
            assert args[0][symbol].confirmed
            trace.append("confirmed-current")
        if case == "flush-error":
            raise RuntimeError("batch failed")
        if case == "hang-batch":
            await idle()
        await RealtimeStateRepository.write_batch(repo, quotes, *args)
        if case == "between-batches":
            replace_owner()

    global service
    monitor = module.WatchListMonitor(lambda: {symbol: SubscriptionTarget(symbol, "US")})
    service = module.MarketStreamService(config=config, repository=repo, watchlist_monitor=monitor,
                                         client_factory=SDK, history_loader=SimpleNamespace(fetch=idle))
    module.MarketStreamService = lambda: service
    if case == "native-sdk":
        from finance_analysis.integrations.market_data.providers.longbridge import streaming

        def create_context(config, loop):
            signal_now()
            assert admitted.wait(3) and renewed.wait(4)
            assert not redis.closed and "sdk-closed" not in trace
            trace.append("native-returned")
            return object()

        class Adapter(streaming.LongbridgeStreamingClient):
            def _drop_context(self):
                assert self.context is not None
                super()._drop_context()
                trace.append("sdk-closed")

        streaming.build_longbridge_config = object
        fake("longbridge.openapi", AsyncQuoteContext=SimpleNamespace(create=create_context))
        service.manager.client_factory = Adapter

    if case == "between-phases":
        drain = service._drain_events

        async def handover():
            await drain()
            replace_owner()

        service._drain_events = handover

    if case == "startup-error":
        def failed_factory():
            trace.append("startup-error")
            raise ValueError("subscription startup failed")

        service.manager.client_factory = failed_factory

    if case == "native-reader":
        def read():
            signal_now()
            assert admitted.wait(3) and renewed.wait(4)
            assert not redis.closed and "released" not in trace
            trace.append("native-returned")

        async def reader(redis):
            await asyncio.to_thread(read)

        module.dispatch_loop = reader

    if case == "background-error":
        from finance_analysis.core.shutdown import join_thread

        def fail_during_drain():
            signal_now()
            assert admitted.wait(3)
            trace.append("write-failed")
            raise RuntimeError("background failure")

        async def dispatch_loop(redis):
            await join_thread(fail_during_drain)

        module.dispatch_loop = dispatch_loop

    if case in ("candles", "between-batches", "bar-race"):
        async def write_bars(batch):
            assert len(batch[symbol]) == 1 and batch[symbol][0].confirmed
            await RealtimeStateRepository.upsert_bars_batch(repo, batch)
            trace.append("bar-written")

        repo.upsert_bars_batch = write_bars
    repo.write_batch = write_batch
    if case in ("contract", "contract-error", "periodic", "contract-race", "hang-contract"):
        redis.set = contract_write
        contracts.websockets.connect = connect
        contracts.BinanceClient = lambda: SimpleNamespace(close=AsyncMock(), klines=AsyncMock(return_value=[]))
        contracts.ContractCollector.symbols = AsyncMock(return_value={contract})
    else:
        contracts.run_collector = idle
    code = await run(cli)
    if "successor" in redis.strings.values() and "taken-over" in trace:
        assert redis.hashes[keys.quote_key(symbol)] == {"last_price": "777"}
        assert redis.strings[keys.bars_revision_key(symbol)] == "new-bars"
        assert redis.strings[contracts.key(contract, "quote")] == "new-contract"
    return code


def replace_owner():
    from finance_analysis.contracts.cache import key

    trace.append("taken-over")
    redis.strings[keys.LEADER_LOCK_KEY] = "successor"
    redis.hashes[keys.quote_key("TEST.US")] = {"last_price": "777"}
    redis.strings[keys.bars_revision_key("TEST.US")] = "new-bars"
    redis.strings[key("BTCUSDT", "quote")] = "new-contract"


async def run(cli):
    original = service.request_stop

    def stop():
        original()
        admitted.set()
        trace.append("stop")

    service.request_stop = stop
    code = await cli._run()
    assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    return code


if __name__ == "__main__":
    case = sys.argv[1]
    trace = []
    admitted, renewed = threading.Event(), threading.Event()
    fixtures()
    from tests.market_stream.fakes import FakePipeline, FakeRedis, FakeStreamingClient, wait_until
    from finance_analysis.core import shutdown
    from finance_analysis.integrations.market_data.realtime_state import keys
    from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
    from finance_analysis.market_stream.config import MarketStreamConfig

    if case == "transport":
        from finance_analysis.market_stream.leader_lock import service_redis

        settings = {"socket_timeout": None, "socket_connect_timeout": None, "retry_on_timeout": True}
        client = SimpleNamespace(connection_pool=SimpleNamespace(connection_kwargs=settings))
        fake("redis.asyncio", Redis=SimpleNamespace(from_url=lambda *args, **kwargs: client))
        fake("redis.asyncio.retry", Retry=lambda backoff, count: count)
        fake("redis.backoff", NoBackoff=object)
        assert service_redis("redis://fake") is client
        assert 0 < settings["socket_connect_timeout"] <= settings["socket_timeout"] <= shutdown.IO_SECONDS
        assert settings["retry"] == 0 and not settings["retry_on_timeout"] and not settings["retry_on_error"]
        trace.append("limits-applied")

    if case.startswith(("hang-", "native-")):
        shutdown.IO_SECONDS = .18
    if case.startswith("native-"):
        shutdown.DRAIN_WARNING_SECONDS = .35

    class Pipeline(FakePipeline):
        async def watch(self, *names):
            await super().watch(*names)
            self.owners = {name: redis.strings.get(name) for name in names if name.startswith("lock:")}

        async def execute(self):
            from finance_analysis.contracts.cache import key

            names = [args[0] for _, args, _ in self.calls]
            quote = keys.quote_key("TEST.US") in names
            bars = keys.bars_revision_key("TEST.US") in names
            contract = key("BTCUSDT", "quote") in names
            if quote or bars or contract:
                assert self.owners.keys() == {keys.LEADER_LOCK_KEY}
                if ((quote and case == "quote-race") or (bars and case == "bar-race")
                        or (contract and case == "contract-race")):
                    replace_owner()  # After WATCH + GET, before the server accepts EXEC.
                if quote and case == "own-renewal" and "watch-conflict" not in trace:
                    # EXPIRE also modifies a watched key, even if its value is unchanged.
                    assert await service.leader_lock.renew()
                    trace.append("watch-conflict")
                    self.calls.clear()
                    raise WatchConflict("Watched variable changed.")
                if any(redis.strings.get(k) != v for k, v in self.owners.items()):
                    trace.append("exec-aborted")
                    self.calls.clear()
                    raise WatchConflict("Watched variable changed.")
            if keys.TRADER_HEARTBEAT_KEY in names and case == "hang-heartbeat":
                signal_now()
                await idle()
            result = await super().execute()
            if quote:
                trace.append("quote-committed")
                if case == "hang-periodic":
                    signal_now()
                    await idle()
                if case == "hang-write":
                    await idle()  # Redis committed the batch but never returned its reply.
                if case == "ambiguous-write":
                    raise WatchConflict("Connection lost while watching")
            return result

    class Redis(FakeRedis):
        def pipeline(self, transaction=False):
            return Pipeline(self)

        async def get(self, key):
            if key == keys.LEADER_LOCK_KEY and case == "hang-read":
                signal_now()
                await idle()
            return await super().get(key)

        async def set(self, key, value, **kwargs):
            if case == "hang-acquire" and key.startswith("lock:"):
                signal_now()
                await idle()
            return await super().set(key, value, **kwargs)

        async def eval(self, script, numkeys, key, token, *args):
            if ("EXPIRE" in script and
                    (case == "hang-renew" or (case == "hang-renew-flight" and admitted.is_set()))):
                trace.append("renew-start")
                signal_now()
                await idle()
            if "EXPIRE" not in script and case == "hang-release":
                trace.append("release-start")
                await idle()
            result = await super().eval(script, numkeys, key, token, *args)
            if "EXPIRE" in script and case == "after-renew" and admitted.is_set():
                trace.append("drain-renewal")
                if trace.count("drain-renewal") == 2:
                    replace_owner()
            if "EXPIRE" not in script:
                trace.append("released" if result else "mismatch")
            elif admitted.is_set() and result and asyncio.current_task().get_name() in ("trader-lease", "market-stream-lock"):
                renewed.set()
                trace.append("renewed")
            return result

        async def aclose(self):
            trace.append("redis-closed")
            if case == "hang-close":
                await idle()
            await super().aclose()
            if case == "redis-error":
                raise RuntimeError("Redis close failed")

    ledger = sqlite3.connect(":memory:", check_same_thread=False)
    ledger.execute("create table commands (id text primary key, state text)")
    redis = Redis()
    repo = RealtimeStateRepository(redis)
    config = MarketStreamConfig(redis_url="redis://fake", leader_lock_ttl_seconds=3,
                                redis_flush_interval_ms=25 if case == "hang-periodic" else 60000)
    code = asyncio.run(trader() if sys.argv[2] == "trader" else streamer())
    print(json.dumps([trace, ledger.execute("select * from commands").fetchall(), list(redis.strings.values())]))
    raise SystemExit(code)
