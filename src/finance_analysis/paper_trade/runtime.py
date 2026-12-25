"""Elected Trader owns all private Demo network I/O and portfolio order execution."""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone

import websockets
from redis.exceptions import RedisError

from finance_analysis.core.shutdown import bounded_io, interruptible_read, pause, join_thread
from finance_analysis.crypto_strategy import execution
from finance_analysis.crypto_strategy.simulation import current_strategy_symbols
from finance_analysis.database.repositories import contracts, paper_trade as repo
from finance_analysis.integrations.crypto.account_records import reconciliation_orders, usdt_perpetual_symbols
from finance_analysis.integrations.crypto.binance_demo import DemoClient, DemoError, WS

from .config import DemoConfig
from .strategy import D

logger = logging.getLogger(__name__)
STATUS_KEY = "futures:paper:v1:connection"
WEEK = 7 * 86400_000


def now_ms():
    return int(time.time() * 1000)


def ms(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


async def db(fn, *args):
    return await join_thread(fn, *args)


class PaperRuntime:
    def __init__(self, redis, client, leader, stop_event=None):
        self.redis, self.client, self.leader = redis, client, leader
        self.stop = stop_event or asyncio.Event()
        self.gate = execution.ExecutionGate(leader, self.stop)
        self.changed = asyncio.Event()
        self.stream_connected = False
        self.rules = []
        self._rules_loaded_at = 0.0
        self.view = None
        self.basic_view = None
        self.event_symbols = {}
        self.event_sequence = 0

    async def connection(self, state, reason=None):
        try:
            await self.redis.set(
                STATUS_KEY,
                json.dumps(
                    {
                        "status": state,
                        "stream_connected": self.stream_connected,
                        "reason": reason,
                    }
                ),
                ex=90,
            )
            return True
        except RedisError:
            logger.warning("Binance Demo connection status cache unavailable")
            return False

    async def stream_event(self, event):
        kind = event.get("e")
        if kind not in {
            "ACCOUNT_UPDATE",
            "ORDER_TRADE_UPDATE",
            "ALGO_UPDATE",
            "ACCOUNT_CONFIG_UPDATE",
            "CONDITIONAL_ORDER_TRIGGER_REJECT",
        }:
            return
        order = event.get("o", {})
        if order.get("s"):
            self.event_sequence += 1
            self.event_symbols[order["s"]] = self.event_sequence
        if (
            kind == "ORDER_TRADE_UPDATE"
            and self.view
            and self.view.get("account_alias")
            and order.get("s") in usdt_perpetual_symbols(self.rules)
        ):
            normalized = {
                "symbol": order["s"],
                "orderId": order["i"],
                "clientOrderId": order["c"],
                "side": order["S"],
                "type": order["o"],
                "status": order["X"],
                "origQty": order["q"],
                "executedQty": order["z"],
                "price": order["p"],
                "avgPrice": order["ap"],
                "positionSide": order["ps"],
                "reduceOnly": order["R"],
                "updateTime": event["T"],
            }
            if order["x"] == "NEW":
                normalized["time"] = event["T"]
            await db(repo.put_records, "order", [normalized])
            if order["x"] == "TRADE" and D(order["l"]) > 0:
                # Do not manufacture a fee when the event omits it; REST fills
                # the complete record on reconciliation.
                if order.get("N") and order.get("n") is not None:
                    await db(
                        repo.put_records,
                        "trade",
                        [
                            {
                                "symbol": order["s"],
                                "id": order["t"],
                                "orderId": order["i"],
                                "side": order["S"],
                                "positionSide": order["ps"],
                                "qty": order["l"],
                                "price": order["L"],
                                "realizedPnl": order["rp"],
                                "commission": order["n"],
                                "commissionAsset": order["N"],
                                "time": order["T"],
                            }
                        ],
                    )
        self.changed.set()

    async def stream(self):
        # Do not use the default WebSocket logger, which can include listenKey URLs.
        quiet = logging.getLogger("paper_trade.private_stream")
        quiet.disabled = True
        while not self.stop.is_set():
            try:
                if not await self.gate.renew():
                    return
                listen_key = (await self.client.listen())["listenKey"]
                if self.stop.is_set():
                    return
                async with websockets.connect(f"{WS}/private/ws/{listen_key}", logger=quiet, open_timeout=10) as ws:
                    self.stream_connected = True
                    self.changed.set()
                    renew_at = time.monotonic() + 1800
                    while not self.stop.is_set():
                        if time.monotonic() >= renew_at:
                            if not await self.gate.renew():
                                return
                            await self.client.listen("PUT")
                            renew_at = time.monotonic() + 1800
                        raw = await interruptible_read(self.stop, ws.recv, 30)
                        if raw is None:
                            continue
                        event = json.loads(raw)
                        if event.get("e") == "listenKeyExpired":
                            break
                        await self.stream_event(event)
            except Exception:
                if self.stop.is_set():
                    raise
                logger.warning("Binance Demo user stream unavailable; REST reconciliation remains active")
            finally:
                self.stream_connected = False
                self.changed.set()
            await pause(self.stop, 5)

    async def history(self, symbol, kind, start, end):
        # Binance limits REST history windows to seven days. A saturated page
        # is split by time; if indivisible, block execution rather than lose fills.
        self.gate.check()
        rows = await self.client.history(symbol, kind, startTime=start, endTime=end, limit=1000)
        if len(rows) < 1000:
            await db(repo.put_records, kind, rows)
        elif end > start:
            mid = (start + end) // 2
            await self.history(symbol, kind, start, mid)
            await self.history(symbol, kind, mid + 1, end)
        else:
            raise ValueError("HISTORY_PAGE_SATURATED")

    async def sync(self):
        self.basic_view = None
        sync_started = now_ms()
        self.gate.check()
        await self.client.sync_clock()
        self.gate.check()
        account = await self.client.account()
        self.gate.check()
        positions = await self.client.positions()
        self.gate.check()
        balances = await self.client.balances()
        self.gate.check()
        alias = next((b.get("accountAlias") for b in balances if b.get("accountAlias")), None)
        try:
            await db(repo.bind_account, alias)
        except ValueError:
            self.view = None
            self.rules = []
            self._rules_loaded_at = 0.0
            raise
        previous, _ = await db(repo.snapshots)
        self.basic_view = {
            **(previous or {}),
            "account": account,
            "positions": [],
            "reconcile_open_orders": reconciliation_orders(previous),
            "account_alias": alias,
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "complete": False,
        }
        self.gate.check()
        configuration = await self.client.configuration()
        self.gate.check()
        configs = await self.client.symbol_config()
        if not self.rules or time.monotonic() - self._rules_loaded_at >= 600.0:
            self.gate.check()
            self.rules = await self.client.rules()
            self._rules_loaded_at = time.monotonic()
        supported = usdt_perpetual_symbols(self.rules)
        positions = [dict(p) for p in positions if p["symbol"] in supported and D(p["positionAmt"])]
        self.basic_view["positions"] = positions
        shared = await db(contracts.contracts)
        demo_symbols = [
            r["symbol"]
            for r in self.rules
            if r.get("status") == "TRADING"
            and r.get("quoteAsset") == "USDT"
            and r.get("marginAsset") == "USDT"
            and r.get("contractType") in {"PERPETUAL", "TRADIFI_PERPETUAL"}
        ]
        self.basic_view.update(
            configuration=configuration,
            symbol_config=configs,
            demo_symbols=demo_symbols,
            shared_symbols=[r["symbol"] for r in shared],
        )
        self.gate.check()
        orders = [
            {**repo.normalize_ids(r), "source": "EXTERNAL"}
            for r in await self.client.open_orders()
            if r["symbol"] in supported
        ]
        await db(repo.put_records, "order", orders)
        self.basic_view["open_orders"] = orders
        self.gate.check()
        algos = [
            {**repo.normalize_ids(r), "source": "EXTERNAL"}
            for r in await self.client.open_orders(True)
            if r["symbol"] in supported
        ]
        await db(repo.put_records, "algo", algos)
        self.basic_view["open_algos"] = algos
        end = now_ms()
        previous_sync = (previous or {}).get("last_reconciled_at")
        start = min(end - 300_000, ms(previous_sync) - 300_000) if previous_sync else end - WEEK + 1
        if end - start > 90 * 86400_000:
            raise ValueError("DEMO_HISTORY_GAP_TOO_LONG")
        windows = [(cursor, min(cursor + WEEK - 1, end)) for cursor in range(start, end + 1, WEEK)]
        # Pull recent income account-wide so App trades outside the watchlist are discovered.
        for lower, upper in windows:
            page = 1
            while True:
                self.gate.check()
                income = await self.client.income(startTime=lower, endTime=upper, limit=1000, page=page)
                await db(
                    repo.put_records, "income", [r for r in income if not r.get("symbol") or r["symbol"] in supported]
                )
                if len(income) < 1000:
                    break
                page += 1
                if page > 100:
                    raise ValueError("INCOME_HISTORY_SATURATED")
        income = await db(repo.records, "income")
        recent_income = [r for r in income if r["time"] >= start]
        symbols = {r["symbol"] for r in positions + orders + algos + recent_income if r.get("symbol")}
        for kind in ("order", "algo"):
            symbols |= {
                r["symbol"]
                for r in await db(repo.records, kind)
                if int(r.get("updateTime", r.get("time", r.get("createTime", 0)))) >= start
            }
        event_symbols = dict(self.event_symbols)
        symbols |= event_symbols.keys()
        # A manual close can disappear from positions before the private event or income arrives.
        symbols |= {p["symbol"] for p in (previous or {}).get("positions", []) if p.get("symbol")}
        if not previous_sync:
            symbols |= {r["symbol"] for r in shared}
        # Include known previously open orders even if now canceled.
        previous_orders = reconciliation_orders(previous)
        symbols |= {r["symbol"] for r in previous_orders}
        sem = asyncio.Semaphore(3)

        async def _fetch_symbol_history(sym):
            async with sem:
                for kind in ("order", "trade", "algo"):
                    for lower, upper in windows:
                        await self.history(sym, kind, lower, upper)

        self.gate.check()
        tasks = [asyncio.create_task(_fetch_symbol_history(symbol)) for symbol in sorted(symbols & supported)]
        # One failure must not orphan another symbol's database thread.
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, execution.Stopping):
                raise result
        self.gate.check()
        for old in previous_orders:
            algo = "algoId" in old
            field = "clientAlgoId" if algo else "clientOrderId"
            if (
                old["symbol"] in supported
                and old.get(field)
                and not any(
                    r.get(field) == old[field] and r["symbol"] == old["symbol"] for r in (algos if algo else orders)
                )
            ):
                try:
                    self.gate.check()
                    row = await self.client.query(old["symbol"], old[field], algo)
                    await db(repo.put_records, "algo" if algo else "order", [row])
                except DemoError as exc:
                    if exc.code not in {-2013, -2011}:
                        raise
        funding = {}
        for symbol in {p["symbol"] for p in positions}:
            try:
                self.gate.check()
                funding[symbol] = await self.client.funding(symbol)
            except DemoError:
                # Rate display is optional; accounting uses actual income.
                funding[symbol] = {}
        for p in positions:
            p["source"] = "EXTERNAL"
            c = next((r for r in configs if r["symbol"] == p["symbol"]), {})
            p["leverage"] = c.get("leverage")
            p["direction"] = "LONG" if D(p["positionAmt"]) > 0 else "SHORT"
            p["marginType"] = c.get("marginType")
            p["fundingRate"] = funding.get(p["symbol"], {}).get("lastFundingRate")
            p["nextFundingTime"] = funding.get(p["symbol"], {}).get("nextFundingTime")
        self.view = {
            "account": account,
            "positions": positions,
            "account_alias": alias,
            "complete": True,
            "sync_started": sync_started,
            "last_reconciled_at": datetime.fromtimestamp(end / 1000, timezone.utc).isoformat(),
            "configuration": configuration,
            "symbol_config": configs,
            "open_orders": orders,
            "open_algos": algos,
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "shared_symbols": [r["symbol"] for r in shared],
            "strategy_symbols": await db(current_strategy_symbols, "paper", demo_symbols),
            "demo_symbols": demo_symbols,
        }
        self.gate.check()
        await db(repo.save_snapshot, self.view)
        for symbol, generation in event_symbols.items():
            if self.event_symbols.get(symbol) == generation:
                self.event_symbols.pop(symbol, None)
        self.basic_view = None
        return self.view

    async def run(self):
        stream = None
        try:
            while not self.stop.is_set():
                sync_started = now_ms()
                try:
                    if self.leader:
                        rules = self.rules if time.monotonic() - self._rules_loaded_at < 600.0 else None
                        await execution.expedite_close("paper", self.client, self.gate, rules, repo.bind_account)
                    # Reconcile once, with a cutoff after the last admitted close.
                    view = await self.sync()
                    self.gate.check()
                    if stream is None:
                        stream = asyncio.create_task(self.stream())
                    await self.connection("CONNECTED")
                    if await execution.run_cycle("paper", self.client, self.gate, view, self.rules):
                        self.changed.set()
                except execution.Stopping:
                    break
                except DemoError as exc:
                    if self.stop.is_set():
                        raise
                    if self.basic_view:
                        await db(repo.save_snapshot, self.basic_view)
                    self._rules_loaded_at = 0.0
                    state = (
                        "AUTH_FAILED"
                        if exc.code in {401, -2014, -2015, -1022}
                        else "DEGRADED" if self.basic_view else "UNAVAILABLE"
                    )
                    await self.connection(state, str(exc))
                    if exc.code in {418, 429, -1003}:
                        await pause(self.stop, 60)
                except Exception as exc:
                    if self.stop.is_set():
                        raise
                    if self.basic_view:
                        await db(repo.save_snapshot, self.basic_view)
                    logger.warning("Binance Demo reconciliation failed")
                    await self.connection(
                        "DEGRADED" if self.basic_view else "UNAVAILABLE",
                        str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else "RECONCILIATION_FAILED",
                    )
                urgent = await interruptible_read(
                    self.stop, lambda: execution.wait_for_change("paper", self.redis, self.changed, sync_started), 20,
                )
                self.changed.clear()
                if not urgent:
                    await pause(self.stop, 2)
        finally:
            if stream:
                if not self.stop.is_set():
                    stream.cancel()
                    await asyncio.gather(stream, return_exceptions=True)
                else:
                    await stream


async def run_paper_trade(redis, leader, stop_event=None):
    stop = stop_event or asyncio.Event()
    if stop.is_set():
        return
    config = DemoConfig.from_env()
    if config.status != "CONFIGURED":
        return
    client = DemoClient(config)
    try:
        while not stop.is_set():
            try:
                await PaperRuntime(redis, client, leader, stop).run()
            except Exception:
                if stop.is_set():
                    raise
                logger.warning("Binance Demo runtime stopped unexpectedly; reconnecting")
                await pause(stop, 10)
    finally:
        await bounded_io(client.close())
