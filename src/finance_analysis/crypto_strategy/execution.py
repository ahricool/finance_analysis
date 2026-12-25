"""Execute portfolio orders across venues. Independent manual exits can run concurrently by symbol."""
import asyncio
import logging
import time
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR

from redis.exceptions import RedisError

from finance_analysis.core.shutdown import join_owned
from finance_analysis.core.time import utc_isoformat, utc_now
from finance_analysis.crypto_strategy import commands, risk
from finance_analysis.crypto_strategy.catalog import CATALOG, FLEX_GROSS_CAP, MARGIN_ROOM, leverage_parameters
from finance_analysis.crypto_strategy.flexible_leverage import flexible_weight_scale, rebalance_quantity, safety_ceiling, symbol_cap
from finance_analysis.crypto_strategy.leverage import exchange_leverages
from finance_analysis.integrations.crypto.account_records import usdt_perpetual_symbols
from finance_analysis.integrations.crypto.binance_demo import DemoError
from finance_analysis.integrations.crypto.binance_live import LiveReadError
from finance_analysis.paper_trade.strategy import D, contract_rule, filters, sized_quantity, validate_order

logger = logging.getLogger(__name__)
EXCHANGE_ERRORS = (DemoError, LiveReadError)
STOP_REPLACE_MIN_DIFF = D("0.002")
STOP_REPLACE_MARK_BUFFER = D("0.0015")
MISSING_ORDER_GRACE_MS = 60_000
CLOSE_CONCURRENCY = 4


class Stopping(Exception):
    """Abort an unfinished read without publishing a partial reconciliation."""


class ExecutionGate:
    """Single event-loop admission point shared by private WS and account execution."""

    def __init__(self, leader, stop):
        self.leader = leader
        self.stop = stop

    def check(self):
        if self.stop.is_set():
            raise Stopping

    async def renew(self):
        if self.stop.is_set():
            return False
        try:
            if self.leader is None or not await self.leader.renew():
                raise RuntimeError("Trader lease lost before exchange write")
        except Exception as exc:
            self.stop.set()
            raise RuntimeError("Exchange admission failed") from exc
        return not self.stop.is_set()


async def _claim(leader, fn, *args, **kwargs):
    """Check before enqueue and again when a potentially queued DB worker starts."""
    if not await leader.renew():
        return None

    def claim():
        if isinstance(leader, ExecutionGate):
            leader.check()
        return fn(*args, **kwargs)

    return await asyncio.to_thread(claim)


async def _admit_claimed(leader, env, key):
    """Last check before exchange I/O. A lost/ambiguous lease leaves the claim for reconciliation."""
    if await leader.renew():
        return True
    # The gate short-circuits on stop. Verify ownership before undoing a local reservation.
    if key and isinstance(leader, ExecutionGate) and await leader.leader.renew():
        await asyncio.to_thread(commands.release_unsent, env, key)
    return False


def millis():
    return time.time_ns() // 1_000_000


async def wait_for_change(env, redis, changed, sync_started):
    """Wake an idle account loop on a private event or a new admin request."""
    while True:
        try:
            await asyncio.wait_for(changed.wait(), timeout=0.5)
        except TimeoutError:
            pass
        try:
            if int(await redis.get(risk.wake_key(env)) or 0) >= sync_started:
                return True
        except (RedisError, TimeoutError, ValueError, TypeError):
            await changed.wait()
        if changed.is_set():
            return False


def position_amount(positions, symbol):
    rows = [p for p in positions if p["symbol"] == symbol and D(p["positionAmt"])]
    if any(p["positionSide"] != "BOTH" for p in rows):
        raise ValueError("ONE_WAY_MODE_REQUIRED")
    return sum((D(p["positionAmt"]) for p in rows), D(0))


def active_position(positions, symbol):
    row = next((p for p in positions if p["symbol"] == symbol and D(p["positionAmt"]) != 0), None)
    if row is None:
        raise ValueError("等待同步非零持仓")
    return row


def order_delta(
    actual,
    weight,
    equity,
    price,
    rule,
    leverage,
    leverage_mode="fixed",
    *,
    rebalance=False,
    guarded=False,
    reduce_fraction=None,
):
    if actual * weight < 0:
        return -actual, True, "exit"
    if actual * weight > 0 and reduce_fraction:
        fraction = D(reduce_fraction)
        if not 0 < fraction < 1:
            raise ValueError("无效的减仓比例")
        size = sized_quantity(rule, abs(actual) * fraction * price, price)
        return (-size if actual > 0 else size), True, "target"
    if guarded and weight and not actual:
        return D(0), False, "target"
    target = D(0)
    if weight:
        limit = 20 if leverage_mode == "flexible" else 10
        if type(leverage) is not int or not 1 <= leverage <= limit:
            raise ValueError(f"请同步合约杠杆并确认倍数在 1 至 {limit} 之间")
        target = sized_quantity(rule, abs(weight) * equity * leverage, price)
        if weight < 0:
            target = -target
    if rebalance and actual * weight > 0:
        target = rebalance_quantity(actual, target, price)
    if guarded and abs(target) > abs(actual):
        target = actual
    delta = target - actual
    return delta, actual * delta < 0, "target"


def bracket_leverage(response, symbol, ceiling, base_notional, held_notional):
    # The requested setting must support both the existing position and the post-fill notional.
    rows = response if isinstance(response, list) else [response]
    brackets = next((r["brackets"] for r in rows if r.get("symbol") == symbol), [])
    for leverage in range(ceiling, 0, -1):
        notional = max(base_notional * leverage, held_notional)
        if any(D(b["notionalFloor"]) <= notional < D(b["notionalCap"]) and leverage <= int(b["initialLeverage"])
               for b in brackets):
            return leverage
    raise ValueError("当前仓位缺少可用的交易所杠杆档位")


async def safe_target_leverage(client, rule, target, symbol, level, weight, equity, price, actual, positions):
    if not target.get("flexible_eligible", True) or not target.get("stop_price"):
        raise ValueError("策略保护距离不支持加仓")
    # A leverage-only update may have no market delta. Its stop must still be placeable.
    stop = _rounded_stop_trigger(rule, target["stop_price"], weight)
    side = 1 if weight > 0 else -1
    ceiling = min(level, safety_ceiling(side * (price - stop) / price))
    if actual:
        held = active_position(positions, symbol)
        basis = D(held.get("entryPrice") or 0)
        if not basis.is_finite() or basis <= 0:
            raise ValueError("等待同步持仓开仓均价")
        mark = D(held.get("markPrice") or 0)
        if not mark.is_finite() or mark <= 0:
            raise ValueError("等待同步持仓标记价格")
        ceiling = min(ceiling, safety_ceiling(side * (mark - stop) / mark))
        basis_distance = side * (basis - stop) / basis
        if basis_distance > 0:
            ceiling = min(ceiling, safety_ceiling(basis_distance))
    if ceiling < 1:
        raise ValueError("策略保护距离不支持当前杠杆")
    return bracket_leverage(await client.leverage_brackets(symbol), symbol, ceiling,
                            abs(weight * equity), max(abs(actual * price), abs(actual * mark)) if actual else D(0))


def position_notional(row):
    if row.get("notional") is not None:
        return abs(D(row["notional"]))
    return abs(D(row["positionAmt"]) * D(row["markPrice"]))


def entry_budget(view, owned):
    """Reserve external margin once. Available balance is still checked immediately before an increase."""
    account = view["account"]
    equity = D(account["totalMarginBalance"])
    reserved = D(account.get("totalOpenOrderInitialMargin") or 0)
    for p in view["positions"]:
        amount = D(p["positionAmt"])
        external = amount - owned.get(p["symbol"], D(0))
        if not amount or not external:
            continue
        margin = D(p.get("positionInitialMargin") or 0)
        if margin <= 0:
            return D(0)
        reserved += margin * abs(external / amount)
    return max(D(0), equity - reserved)


def check_margin(account, equity, positions, additional_margin):
    used = D(0)
    for position in positions:
        if D(position["positionAmt"]):
            margin = D(position["positionInitialMargin"])
            if margin <= 0:
                raise ValueError("等待同步持仓初始保证金")
            used += margin
    if used + additional_margin > min(equity, D(account["totalMarginBalance"])):
        raise ValueError("等待释放组合仓位额度")
    if additional_margin > D(account["availableBalance"]):
        raise ValueError("账户可用保证金不足")


def check_flexible_budget(account, equity, positions, symbol, actual, price, leverage, increase, cap, room=MARGIN_ROOM):
    equity = min(equity, D(account["totalMarginBalance"]))
    used = sum(position_notional(p) for p in positions if D(p["positionAmt"]))
    if used + increase > equity * D(str(cap)):
        raise ValueError("组合毛敞口达到策略上限")
    additional = increase / leverage
    if actual:
        held = active_position(positions, symbol)
        additional += max(D(0), max(position_notional(held), abs(actual * price)) / leverage - D(held["positionInitialMargin"]))
    check_margin(account, equity * D(room), positions, additional)


async def record_order(env, row, order):
    if order.get("clientOrderId") != row["id"] or order.get("symbol") != row["symbol"]:
        return
    status = order.get("status")
    filled = D(order.get("executedQty", 0))
    if filled < 0 or (status == "FILLED" and not filled):
        return
    state = {"FILLED": "FILLED", "CANCELED": "CANCELED", "EXPIRED": "EXPIRED",
             "EXPIRED_IN_MATCH": "EXPIRED", "REJECTED": "FAILED"}.get(status, "ACCEPTED")
    await asyncio.to_thread(commands.transition, env, row["id"], state, None, {
        "exchange_id": str(order["orderId"]), "filled": str(filled),
        "rejected": status == "REJECTED" and "executedQty" in order and not filled,
    })


async def reconcile(env, client, row, view):
    if row["action"] == "STOP":
        return await reconcile_stop(env, client, row, view)
    if row["action"] == "LEVERAGE":
        current = exchange_leverages(view).get(row["symbol"])
        if current == row["payload"]["leverage"]:
            await asyncio.to_thread(commands.transition, env, row["id"], "CONFIRMED")
        elif millis() - datetime.fromisoformat(row["updated_at"]).timestamp() * 1000 > 90_000:
            await asyncio.to_thread(commands.transition, env, row["id"], "UNCONFIRMED", "核对时交易所杠杆与请求不符")
        return
    try:
        order = await client.query(row["symbol"], row["id"])
        await record_order(env, row, order)
    except EXCHANGE_ERRORS as exc:
        if exc.code not in {-2013, -2011}:
            raise
        in_open = any(
            r.get("clientOrderId") == row["id"] and r.get("symbol") == row["symbol"]
            for r in (view.get("open_orders") or [])
        )
        if (
            not in_open
            and row["status"] in ("SENDING", "UNKNOWN")
            and millis() - datetime.fromisoformat(row["updated_at"]).timestamp() * 1000 > MISSING_ORDER_GRACE_MS
        ):
            await asyncio.to_thread(
                commands.transition, env, row["id"], "FAILED", "订单未到达交易所（核对超时）"
            )


async def manual_leverage(env, client, leader, row, symbols, current):
    lifetime = 900_000 if row["payload"].get("batch_id") else 120_000
    if millis() - datetime.fromisoformat(row["created_at"]).timestamp() * 1000 > lifetime:
        await asyncio.to_thread(commands.transition, env, row["id"], "EXPIRED", "手动请求已过期", expected="QUEUED")
        return
    if row["symbol"] not in symbols:
        await asyncio.to_thread(commands.transition, env, row["id"], "BLOCKED", "合约暂不可用", expected="QUEUED")
        return
    if not await _claim(leader, commands.claim_leverage, env, row["id"]):
        return
    if current.get(row["symbol"]) == row["payload"]["leverage"]:
        await asyncio.to_thread(commands.transition, env, row["id"], "CONFIRMED")
        return
    if not await _admit_claimed(leader, env, row["id"]):
        return
    try:
        response = await client.set_leverage(row["symbol"], row["payload"]["leverage"])
        ok = response.get("symbol") == row["symbol"] and response.get("leverage") == row["payload"]["leverage"]
        status = "ACCEPTED" if row["payload"].get("automatic") else "CONFIRMED"
        await asyncio.to_thread(commands.transition, env, row["id"], status if ok else "UNKNOWN")
    except EXCHANGE_ERRORS as exc:
        await asyncio.to_thread(commands.transition, env, row["id"], "UNKNOWN" if exc.uncertain else "FAILED", str(exc))


def _liquidation_quantity(rules, symbol, abs_amt):
    """Chunk liquidation quantity by MARKET_LOT_SIZE/LOT_SIZE maxQty so large positions don't fail with -4005."""
    rule = next((r for r in (rules or []) if isinstance(r, dict) and r.get("symbol") == symbol), None)
    if not rule:
        return abs_amt
    try:
        fmap = filters(rule)
        lot = fmap.get("MARKET_LOT_SIZE") or fmap.get("LOT_SIZE")
        if not lot:
            return abs_amt
        max_qty = D(lot.get("maxQty", "0"))
        step = D(lot.get("stepSize", "0"))
        if max_qty > 0 and abs_amt > max_qty:
            chunk = (max_qty / step).to_integral_value(rounding=ROUND_FLOOR) * step if step > 0 else max_qty
            if chunk > 0:
                return chunk
    except (ValueError, ArithmeticError, KeyError):
        pass
    return abs_amt


async def liquidate_account(env, client, leader, view, rules, pending, risk_state):
    """Cancel all open orders/algos and close every non-zero position while liquidation mode is active."""
    locked = {r["symbol"] for r in pending if r["action"] != "LEVERAGE" and r["status"] != "WORKING"}
    working_stops = {r["id"]: r for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}

    # 1. Cancel open algo orders (protective stops & conditional orders)
    for algo in view.get("open_algos") or []:
        symbol = algo.get("symbol")
        algo_id = algo.get("algoId")
        if not symbol or not algo_id or symbol in locked:
            continue
        client_algo_id = algo.get("clientAlgoId")
        claimed_stop = False
        if client_algo_id in working_stops:
            if not await _claim(leader, commands.claim_stop_cancel, env, client_algo_id):
                continue
            claimed_stop = True
        if not await _admit_claimed(leader, env, client_algo_id if claimed_stop else None):
            return False
        try:
            await client.cancel_stop(str(algo_id))
            return True
        except EXCHANGE_ERRORS as exc:
            if exc.code in {418, 429, -1003}:
                raise
            if exc.code in {-2011, -2013}:
                if claimed_stop:
                    await asyncio.to_thread(commands.transition, env, client_algo_id, "CANCELED", str(exc))
                continue
            logger.warning("Drawdown liquidation cancel_stop failed: %s %s %s", env, symbol, exc)

    # 2. Cancel open normal orders so nothing reopens positions or blocks reduce-only closes
    for order in view.get("open_orders") or []:
        symbol = order.get("symbol")
        order_id = order.get("orderId")
        if not symbol or not order_id or symbol in locked:
            continue
        if not await leader.renew():
            return False
        cancel_fn = getattr(client, "cancel", None)
        if not callable(cancel_fn):
            break
        try:
            await cancel_fn(symbol, str(order_id), False)
            return True
        except EXCHANGE_ERRORS as exc:
            if exc.code in {418, 429, -1003}:
                raise
            if exc.code in {-2011, -2013}:
                continue
            logger.warning("Drawdown liquidation cancel failed: %s %s %s", env, symbol, exc)

    # 3. Close every non-zero position (supports one-way BOTH and hedge-mode LONG/SHORT)
    held = risk.non_zero_positions(view.get("positions"))
    pending_trade = [
        r for r in pending if r["action"] in ("MARKET", "LIQUIDATE", "STOP") and r["status"] in commands.PENDING
    ]
    if not held:
        if not pending_trade and not (view.get("open_orders") or []) and not (view.get("open_algos") or []):
            await asyncio.to_thread(risk.complete_liquidation, env, risk.parse_equity(view))
        return False

    return await _submit_liquidation(env, client, leader, held, rules, locked, risk_state)


async def _submit_liquidation(env, client, leader, held, rules, locked, risk_state):
    trigger_iso = risk_state.get("triggered_at") or risk_state.get("risk_updated_at")
    trigger_tag = int(datetime.fromisoformat(trigger_iso).timestamp() * 1000) if trigger_iso else millis()
    trigger_tag = risk_state.get("manual_revision", trigger_tag)
    for pos in sorted(held, key=lambda p: (p["symbol"], p.get("positionSide", "BOTH"))):
        symbol = pos["symbol"]
        if symbol in locked:
            continue
        amt = D(pos["positionAmt"])
        close_qty = _liquidation_quantity(rules, symbol, abs(amt))
        pos_side = pos.get("positionSide", "BOTH")
        if pos_side == "LONG":
            side = "SELL"
        elif pos_side == "SHORT":
            side = "BUY"
        else:
            side = "SELL" if amt > 0 else "BUY"
        order = {
            "symbol": symbol,
            "type": "MARKET",
            "side": side,
            "positionSide": pos_side,
            "quantity": format(close_qty, "f"),
            "newOrderRespType": "RESULT",
        }
        if pos_side == "BOTH":
            order["reduceOnly"] = "true"
        leg = f"{pos_side}:{close_qty.normalize()}"
        payload = {"weight": "0", "reduce_only": True, "order": order}
        if risk_state.get("manual_revision"):
            payload["manual_close"] = True
        key = await _claim(leader, commands.claim_liquidation_order, env, trigger_tag, symbol, leg, payload)
        if not key:
            continue
        if not await _admit_claimed(leader, env, key):
            return False
        try:
            result = await client.submit({**order, "newClientOrderId": key})
        except EXCHANGE_ERRORS as exc:
            await asyncio.to_thread(
                commands.transition, env, key, "UNKNOWN" if exc.uncertain else "FAILED", str(exc)
            )
            if risk_state.get("manual_revision") and exc.code in {418, 429, -1003}:
                raise
        except ValueError as exc:
            await asyncio.to_thread(commands.transition, env, key, "FAILED", str(exc))
        else:
            await record_order(env, {"id": key, "symbol": symbol}, result)
        return True
    return False


async def expedite_close(env, client, leader, rules, bind_account):
    """Run a bounded manual exit before history reconciliation. Only a full sync can declare flat."""
    state = await asyncio.to_thread(risk.risk_summary, env)
    if not state.get("manual_revision") or state["manual_revision"] > millis():
        return
    leader.check()
    await client.sync_clock()
    balances = await client.balances()
    alias = next((b["accountAlias"] for b in balances if b.get("accountAlias")), None)
    await asyncio.to_thread(bind_account, alias)
    leader.check()
    rules = rules or await client.rules()
    supported = usdt_perpetual_symbols(rules)
    started = millis()
    # Finish the order reads before sizing. A stop may have filled during the previous sync.
    orders = await client.open_orders()
    leader.check()
    algos = await client.open_orders(True)
    leader.check()
    positions = risk.non_zero_positions(await client.positions())
    pending = await asyncio.to_thread(commands.active_commands, env)
    locked = {r["symbol"] for r in pending if r["action"] != "LEVERAGE" and r["status"] != "WORKING"}
    stops = {r["id"]: r for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}
    opened = {(a["symbol"], a.get("clientAlgoId")) for a in algos}
    # A missing stop could have spawned a child order. Reconcile it before touching that contract.
    locked.update(r["symbol"] for key, r in stops.items() if (r["symbol"], key) not in opened)
    symbols = sorted(({r["symbol"] for r in positions + orders + algos} & supported) - locked)

    async def close_symbol(symbol):
        # Keep protective stops until ordinary orders can no longer change exposure.
        refreshed = False
        for order in orders:
            if order["symbol"] != symbol:
                continue
            if not await leader.renew():
                return
            await client.cancel(symbol, str(order["orderId"]), False)
            refreshed = True
        for algo in algos:
            if algo["symbol"] != symbol:
                continue
            stop = stops.get(algo.get("clientAlgoId"))
            if stop:
                expected = stop["payload"].get("exchange_id")
                if stop["symbol"] != symbol or (expected and str(expected) != str(algo["algoId"])):
                    return
                if not await _claim(leader, commands.claim_stop_cancel, env, stop["id"]):
                    return
            if not await _admit_claimed(leader, env, stop["id"] if stop else None):
                return
            await client.cancel_stop(str(algo["algoId"]))
            refreshed = True
            if stop:
                # Resolve actualOrderId too. A cancel acknowledgement alone is not proof of cancellation.
                canceling = {**stop, "status": "CANCELING", "updated_at": utc_isoformat(utc_now())}
                await reconcile_stop(env, client, canceling, {"open_algos": []})
                if any(r["symbol"] == symbol and r["action"] == "STOP" and r["id"] == stop["id"]
                       for r in await asyncio.to_thread(commands.active_commands, env)):
                    return
        leader.check()
        latest = positions
        if refreshed or millis() - started > 5000:
            latest = risk.non_zero_positions(await client.positions(symbol))
        held = [p for p in latest if p["symbol"] == symbol]
        if held:
            await _submit_liquidation(env, client, leader, held, rules, set(), state)

    # Drain each wave before propagating errors. Never abandon an admitted exchange write.
    for offset in range(0, len(symbols), CLOSE_CONCURRENCY):
        leader.check()
        if millis() - started > 90_000:
            break
        chunk = symbols[offset:offset + CLOSE_CONCURRENCY]
        results = await join_owned(asyncio.gather(*(close_symbol(s) for s in chunk), return_exceptions=True))
        for symbol, result in zip(chunk, results, strict=True):
            if isinstance(result, EXCHANGE_ERRORS) and result.code not in {418, 429, -1003}:
                logger.warning("Manual close awaiting reconciliation: %s %s %s", env, symbol, result.code)
            elif isinstance(result, BaseException):
                raise result


async def run_risk_guard(env, client, leader, view, rules):
    """Reconcile exchange commands and execute pending account liquidations."""
    if millis() - view.get("sync_started", millis()) > 90_000:
        return {"liquidating": False, "acted": False, "pending": None}
    pending = await asyncio.to_thread(commands.active_commands, env)
    for row in pending:
        if isinstance(leader, ExecutionGate):
            leader.check()
        if row["status"] != "QUEUED":
            await reconcile(env, client, row, view)
    if isinstance(leader, ExecutionGate):
        leader.check()
    previous_trades = {row["id"] for row in pending if row["action"] in ("MARKET", "LIQUIDATE", "STOP")}
    # Refresh active commands after reconciliation so finished orders/cancels don't stall liquidation or trading.
    pending = await asyncio.to_thread(commands.active_commands, env)
    if view.get("complete") is False:
        return {"liquidating": False, "acted": False, "pending": None}
    risk_state = await asyncio.to_thread(risk.risk_summary, env)
    if risk_state.get("liquidating"):
        if revision := risk_state.get("manual_revision"):
            # A sync started before the request or a newly reconciled fill can predate the actual position.
            if view.get("sync_started", 0) < revision or previous_trades.difference(row["id"] for row in pending):
                return {"liquidating": True, "acted": True, "pending": pending}
            # Writes are owned by expedite_close. Never trade twice from the post-batch snapshot.
            if pending or view.get("positions") or view.get("open_orders") or view.get("open_algos"):
                return {"liquidating": True, "acted": False, "pending": pending}
        acted = await liquidate_account(env, client, leader, view, rules, pending, risk_state)
        still_liquidating = bool((await asyncio.to_thread(risk.risk_summary, env)).get("liquidating"))
        return {"liquidating": still_liquidating, "acted": acted, "pending": pending}
    return {"liquidating": False, "acted": False, "pending": pending}


async def run_cycle(env, client, leader, view, rules, *, guard=None):
    if isinstance(leader, ExecutionGate):
        leader.check()
    if guard is None:
        guard = await run_risk_guard(env, client, leader, view, rules)
    pending = guard["pending"]
    if pending is None:
        return False
    if guard["liquidating"] or guard["acted"]:
        return guard["acted"]
    # A receipt from a retired period can only be reconciled. Keep its symbol
    # unavailable to any active model until the exchange reports a terminal result.
    reconciling = {r["symbol"] for r in pending if r["payload"].get("reconcile_only")}
    pending = [r for r in pending if not r["payload"].get("reconcile_only")]
    # An automatic write that was queued but never claimed must pass today's price, order and margin checks again.
    automatic = {r["id"] for r in pending if r["action"] == "LEVERAGE" and r["status"] == "QUEUED"
                 and r["payload"].get("automatic")}
    for row in pending:
        if row["id"] not in automatic:
            continue
        if exchange_leverages(view).get(row["symbol"]) == row["payload"]["leverage"]:
            await asyncio.to_thread(commands.transition, env, row["id"], "CONFIRMED", expected="QUEUED")
        elif millis() - datetime.fromisoformat(row["created_at"]).timestamp() * 1000 > 120_000:
            await asyncio.to_thread(commands.transition, env, row["id"], "EXPIRED", "策略杠杆请求已过期", expected="QUEUED")
    pending = [r for r in pending if r["id"] not in automatic]
    locked = reconciling | {r["symbol"] for r in pending if r["status"] != "WORKING"}
    order_locks = reconciling | {r["symbol"] for r in pending if r["action"] != "LEVERAGE" and r["status"] != "WORKING"}
    ours = {r["id"] for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}
    other_algos = [a for a in view["open_algos"] if a.get("clientAlgoId") not in ours]

    queued = [r for r in pending if r["action"] == "LEVERAGE" and r["status"] == "QUEUED"]
    pending = [r for r in pending if r["status"] != "QUEUED" or r["action"] != "LEVERAGE"]

    async def process_queued():
        if not queued:
            return False
        tradable = {r["symbol"] for r in rules if r.get("status") == "TRADING"}
        strategy_symbols = tradable.intersection(view.get("strategy_symbols", []))
        current = exchange_leverages(view)
        # Each write changes only its own contract; refresh the account between small groups.
        for row in queued[:4]:
            if millis() - view.get("sync_started", millis()) > 90_000:
                break
            scoped = row["payload"].get("batch_id")
            symbols = strategy_symbols if scoped else tradable
            await manual_leverage(env, client, leader, row, symbols, current)
        return True

    model = await asyncio.to_thread(commands.model_state, env)
    if not model or (env == "live" and not model["enabled"]) or not 0 <= millis() - model["evaluated"] <= 90_000:
        return await process_queued()
    config = view.get("configuration", {})
    if config.get("dualSidePosition") is not False or config.get("canTrade") is not True:
        return await process_queued()
    state = await asyncio.to_thread(commands.portfolio_state, env, model, view["positions"], order_locks)
    if state is None:
        return await process_queued()
    book, done, released = state
    owned = book.owned
    for symbol in sorted(book.invalid - order_locks):
        await asyncio.to_thread(commands.record_block, env, model, symbol, "等待策略指令、成交和净仓核对")
    order_locks.update(book.invalid)
    if not model["enabled"] and not owned and not any(r["action"] == "STOP" for r in pending):
        return await process_queued()
    protect = set(owned) | {r["symbol"] for r in pending if r["action"] == "STOP"}
    for symbol in sorted(protect - order_locks, key=lambda s: (s not in book.released, s)):
        if isinstance(leader, ExecutionGate):
            leader.check()
        try:
            if await maintain_stop(env, client, leader, view, rules, model, owned, pending, symbol):
                return True
        except (ValueError, ArithmeticError, KeyError) as exc:
            logger.warning("Portfolio stop unavailable: %s %s %s", env, symbol, exc)
    mode = model.get("leverage_mode", "fixed")
    pool = CATALOG[model["strategy"]]["declared_symbols"]
    targets = {s: t for s, t in model["targets"].items() if s in pool and s not in released}
    cap = min(6, FLEX_GROSS_CAP[model["strategy"]])
    if mode == "flexible":
        cap *= model.get("book_multiplier", 1.0)
    room = leverage_parameters(model["strategy"])["margin_room"]
    weight_scale = flexible_weight_scale(targets, cap, room) if mode == "flexible" else D(1)
    sym_filled_rev = {}
    if owned and any("qty_revision" in target for target in targets.values()):
        sym_filled_rev = await asyncio.to_thread(commands.filled_revisions, env, model["period"])
    total = D(view["account"]["totalMarginBalance"])
    budget = entry_budget(view, owned)

    def sizing_equity(symbol):
        entry = book.entries.get(symbol, {})
        base = D(entry.get("sizing_equity") or entry.get("equity") or budget)
        return base * book.remaining_scale.get(symbol, D(1))

    leverages = exchange_leverages(view)
    # Reductions release capital before opening additional legs. A reversal is two independently reconciled orders.
    def priority(symbol):
        weight = D(targets.get(symbol, {}).get("weight", 0))
        current = owned.get(symbol, D(0))
        ref = D(targets.get(symbol, {}).get("price", 0))
        leverage = targets.get(symbol, {}).get("leverage") if mode == "flexible" else leverages.get(symbol)
        weight *= weight_scale
        trim = targets.get(symbol, {}).get("reduce_fraction") or (
            leverage is not None and abs(current * ref) > abs(weight * sizing_equity(symbol) * leverage)
        )
        return (0 if current and (current * weight <= 0 or trim) else 1, symbol)

    for symbol in sorted(set(targets) | set(owned), key=priority):
        if isinstance(leader, ExecutionGate):
            leader.check()
        if symbol in order_locks:
            continue
        try:
            target = targets.get(symbol, {})
            weight = D(target.get("weight", 0)) * weight_scale
            net = position_amount(view["positions"], symbol)
            actual = owned.get(symbol, D(0))
            if net and not actual:
                await asyncio.to_thread(commands.record_block, env, model, symbol, "交易所持仓与策略成交记录不一致")
                continue
            closing = bool(actual and actual * weight <= 0)
            if queued and not closing:
                continue
            mixed = net != actual
            equity = sizing_equity(symbol)
            if not closing and (equity <= 0 or mixed or total <= 0):
                continue
            if not closing and (target.get("qty_revision") or model["revision"]) <= book.reduced.get(symbol, -1):
                continue
            if symbol in locked and not closing:
                continue
            root = commands.exchange_key(env, model["period"], model["revision"], symbol, "target")
            if root in done:
                continue
            if any(r["symbol"] == symbol for r in view["open_orders"] + other_algos):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "该合约有其他挂单")
                continue
            rule = contract_rule(rules, symbol)
            quote = await client.quote(symbol)
            price = D(quote["price"])
            if price <= 0 or abs(millis() - int(quote["time"])) > 60_000:
                continue
            leverage = leverages.get(symbol)
            if mode == "flexible" and weight and actual * weight >= 0:
                level = target.get("leverage")
                if type(level) is not int or not 1 <= level <= 20:
                    raise ValueError("等待策略发布有效杠杆")
                leverage = min(level, symbol_cap(symbol))
            if target.get("guarded") and weight and not closing:
                if not actual:
                    continue
                if mode == "flexible" and leverages.get(symbol):
                    leverage = min(leverage, leverages[symbol])
            qty_rev = target.get("qty_revision")
            quantity_filled = (actual * weight > 0 and qty_rev is not None
                               and sym_filled_rev.get(symbol, 0) >= int(qty_rev))
            confirmed = leverages.get(symbol)
            flexible_target = mode == "flexible" and bool(weight) and not closing
            if quantity_filled and (not flexible_target or confirmed == leverage):
                continue
            # A trim-first fill can outlive its portfolio revision when another symbol changes.
            # Its quantity is final, but a still-current leverage instruction needs reconciliation.
            rebalance = flexible_target and target.get("rebalance", False)
            hold_quantity = flexible_target and actual and (quantity_filled or target.get("hold_quantity"))
            resizing = dict(
                rebalance=rebalance, guarded=target.get("guarded"), reduce_fraction=target.get("reduce_fraction")
            )
            if hold_quantity:
                delta, reducing, leg = D(0), False, "target"
            else:
                delta, reducing, leg = order_delta(actual, weight, equity, price, rule, leverage, mode, **resizing)
            can_increase = model["enabled"] and symbol not in model.get("entry_blocked", ())
            if not reducing and not can_increase:
                continue
            if commands.exchange_key(env, model["period"], model["revision"], symbol, leg) in done:
                continue
            effective_rev = int(qty_rev) if qty_rev is not None else model["revision"]
            fresh = effective_rev >= model["activated"] and 0 <= millis() - effective_rev <= 180_000
            if not delta and (not flexible_target or confirmed == leverage):
                continue
            if not reducing and not fresh:
                await asyncio.to_thread(commands.record_block, env, model, symbol, "等待策略下一次决策")
                continue
            price_ok = closing or not weight or abs(price / D(target["price"]) - 1) <= D(".02")
            if not reducing and not price_ok:
                await asyncio.to_thread(commands.record_block, env, model, symbol, "交易所报价偏离模型参考价超过 2%")
                continue
            adjust = flexible_target and can_increase and fresh and price_ok
            latest = await client.positions()
            if position_amount(latest, symbol) != net:
                continue
            if adjust and (not reducing or confirmed != leverage):
                try:
                    leverage = await safe_target_leverage(
                        client, rule, target, symbol, leverage, weight, equity, price, actual, latest,
                    )
                    if not hold_quantity:
                        delta, reducing, leg = order_delta(
                            actual, weight, equity, price, rule, leverage, mode, **resizing
                        )
                    adjust = confirmed != leverage
                    if adjust or (delta and not reducing):
                        increase = abs(delta) * price if not reducing else D(0)
                        check_flexible_budget(view["account"], total, latest, symbol, actual, price, leverage, increase, cap, room)
                except (ValueError, ArithmeticError, KeyError):
                    if not reducing:
                        raise
                    # The partial trim releases collateral even if repricing the entire holding cannot yet fit.
                    adjust, leverage, leg = False, confirmed, "trim_before_leverage"
            else:
                adjust = False
                if delta and not reducing:
                    check_margin(view["account"], total, latest, abs(delta) * price / leverage)
            if not delta and not adjust:
                continue
            if delta and not reducing and target.get("stop_price") is not None:
                await check_entry_stop(client, symbol, rule, target["stop_price"], delta, price, actual, latest)
            order = {"symbol": symbol, "type": "MARKET", "side": "BUY" if delta > 0 else "SELL",
                     "positionSide": "BOTH", "quantity": format(abs(delta), "f"), "newOrderRespType": "RESULT"}
            if reducing:
                order["reduceOnly"] = "true"
            if delta:
                validate_order(rule, order, price)
            if any(r["symbol"] == symbol and r.get("clientAlgoId") not in ours
                   for r in await client.open_orders() + await client.open_orders(True)):
                continue
            if adjust:
                row = await _claim(leader, commands.queue_auto_leverage, env, model, symbol, leverage)
                if row:
                    await manual_leverage(env, client, leader, row, set(pool), leverages)
                    return True
                continue
            payload = {"weight": str(weight), "equity": str(total), "sizing_equity": str(equity), "leverage": leverage,
                       "reference": str(price), "confirmed_leverage": confirmed,
                       "reduce_only": reducing, "order": order}
            key = await _claim(leader, commands.claim_order, env, model, symbol, leg, payload)
            if not key:
                continue
            if not await _admit_claimed(leader, env, key):
                return False
            try:
                result = await client.submit({**order, "newClientOrderId": key})
            except EXCHANGE_ERRORS as exc:
                await asyncio.to_thread(commands.transition, env, key, "UNKNOWN" if exc.uncertain else "FAILED",
                                        str(exc), {"rejected": not exc.uncertain})
            except ValueError as exc:
                await asyncio.to_thread(commands.transition, env, key, "FAILED", str(exc))
            else:
                await record_order(env, {"id": key, "symbol": symbol}, result)
            return True
        except EXCHANGE_ERRORS as exc:
            if exc.code not in {-1121, -1122, -4140}:
                raise
            await asyncio.to_thread(commands.record_block, env, model, symbol, f"合约不可交易 ({exc.code})")
        except (ValueError, ArithmeticError, KeyError) as exc:
            await asyncio.to_thread(commands.record_block, env, model, symbol, str(exc))
    return await process_queued()


async def reconcile_stop(env, client, row, view):
    opened = next((r for r in view["open_algos"] if r.get("clientAlgoId") == row["id"]
                   and r["symbol"] == row["symbol"]), None)
    if opened and row["status"] == "WORKING":
        return
    try:
        order = opened or await client.query(row["symbol"], row["id"], algo=True)
    except EXCHANGE_ERRORS as exc:
        if exc.code not in {-2013, -2011}:
            raise
        if (
            not opened
            and row["status"] in ("SENDING", "UNKNOWN", "CANCELING")
            and millis() - datetime.fromisoformat(row["updated_at"]).timestamp() * 1000 > MISSING_ORDER_GRACE_MS
        ):
            next_state = "CANCELED" if row["status"] == "CANCELING" else "FAILED"
            await asyncio.to_thread(
                commands.transition, env, row["id"], next_state, "条件单未找到（核对超时）"
            )
        return
    if order.get("symbol") != row["symbol"] or order.get("clientAlgoId") != row["id"]:
        return
    status = order.get("algoStatus")
    details = {"exchange_id": str(order["algoId"])}
    state = "UNKNOWN"
    if status == "NEW":
        state = "WORKING"
    elif status in {"REJECTED", "EXPIRED", "CANCELED"}:
        state = status
    if order.get("actualOrderId") and str(order["actualOrderId"]) != "0":
        child = await client.order_by_id(row["symbol"], order["actualOrderId"])
        if child.get("symbol") != row["symbol"] or str(child["orderId"]) != str(order["actualOrderId"]):
            return
        state = child["status"] if child["status"] in {"FILLED", "CANCELED", "EXPIRED", "REJECTED"} else "ACCEPTED"
        filled = D(child["executedQty"])
        if filled < 0 or (state == "FILLED" and not filled):
            return
        details.update(child_id=str(child["orderId"]), filled=str(filled))
    await asyncio.to_thread(commands.transition, env, row["id"], state, None, details)


def _rounded_stop_trigger(rule, stop, actual):
    limits = filters(rule)["PRICE_FILTER"]
    tick = D(limits["tickSize"])
    low, high = D(limits.get("minPrice", 0)), D(limits.get("maxPrice", 0))
    if not tick.is_finite() or tick <= 0:
        raise ValueError("合约价格步长无效")
    trigger = (D(stop) / tick).to_integral_value(rounding=ROUND_CEILING if actual > 0 else ROUND_FLOOR) * tick
    if not trigger.is_finite() or trigger <= 0 or (low and trigger < low) or (high and trigger > high):
        raise ValueError("策略止损价超出合约价格范围")
    return trigger


async def check_entry_stop(client, symbol, rule, stop, delta, price, actual, positions):
    """Validate the same tick-rounded MARK_PRICE trigger that protection will submit."""
    trigger = _rounded_stop_trigger(rule, stop, delta)
    if not price.is_finite() or (price - trigger) * delta <= 0:
        raise ValueError("交易所报价已触及策略止损价")
    if actual:
        mark = D(active_position(positions, symbol)["markPrice"])
    else:
        premium = await client.funding(symbol)
        if premium.get("symbol") != symbol or abs(millis() - int(premium.get("time") or 0)) > 60_000:
            raise ValueError("等待同步最新标记价格")
        mark = D(premium["markPrice"])
    if not mark.is_finite() or mark <= 0 or (mark - trigger) * delta <= 0:
        raise ValueError("标记价格已触及策略止损价")


def _mark_price_for(view, symbol):
    for pos in view.get("positions") or []:
        if pos.get("symbol") == symbol and pos.get("markPrice"):
            try:
                val = D(pos["markPrice"])
                if val > 0:
                    return val
            except (ValueError, ArithmeticError):
                pass
    return None


async def maintain_stop(env, client, leader, view, rules, model, owned, pending, symbol):
    working = {r["symbol"]: r for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}
    net = position_amount(view["positions"], symbol)
    actual = owned.get(symbol, D(0))
    if actual * net <= 0 or abs(actual) > abs(net):
        actual = D(0)
    current = working.get(symbol)
    target = model["targets"].get(symbol, {})
    stop = target.get("stop_price")
    if current:
        order = current["payload"]["order"]
        correct_side = (actual > 0 and order["side"] == "SELL") or (actual < 0 and order["side"] == "BUY")
        need_replace = not (correct_side and abs(actual) == D(order["quantity"]) and owned.get(symbol) == actual)
        if net != actual and actual * D(target.get("weight", 0)) <= 0:
            need_replace = True
        if not need_replace and stop and actual:
            try:
                rule = contract_rule(rules, symbol)
                desired_trigger = _rounded_stop_trigger(rule, stop, actual)
                cur_trigger = D(order["triggerPrice"])
                tighter = (actual > 0 and desired_trigger > cur_trigger) or (actual < 0 and desired_trigger < cur_trigger)
                mark = _mark_price_for(view, symbol)
                safe_side = (
                    mark is not None
                    and (
                        (actual > 0 and desired_trigger < mark * (D(1) - STOP_REPLACE_MARK_BUFFER))
                        or (actual < 0 and desired_trigger > mark * (D(1) + STOP_REPLACE_MARK_BUFFER))
                    )
                )
                if tighter and safe_side and cur_trigger > 0:
                    need_replace = abs(desired_trigger - cur_trigger) / cur_trigger >= STOP_REPLACE_MIN_DIFF
            except (ValueError, ArithmeticError, KeyError):
                pass
        if not need_replace:
            return False
        if await _claim(leader, commands.claim_stop_cancel, env, current["id"]):
            if not await _admit_claimed(leader, env, current["id"]):
                return False
            try:
                await client.cancel_stop(current["payload"]["exchange_id"])
            except EXCHANGE_ERRORS as exc:
                if exc.code in {-2011, -2013}:
                    await asyncio.to_thread(commands.transition, env, current["id"], "CANCELED", str(exc))
                else:
                    logger.warning("Portfolio stop cancel failed: %s %s %s", env, symbol, exc)
            return True
    elif stop and actual and owned.get(symbol) == actual and D(target["weight"]) * actual > 0:
        if any(r["symbol"] == symbol for r in pending + view["open_algos"] + view["open_orders"]):
            return False
        rule = contract_rule(rules, symbol)
        trigger = _rounded_stop_trigger(rule, stop, actual)
        mark = _mark_price_for(view, symbol)
        if mark is not None and ((actual > 0 and trigger >= mark) or (actual < 0 and trigger <= mark)):
            await asyncio.to_thread(commands.record_block, env, model, symbol, "标记价格已触及止损价，无法挂保护单")
            return False
        order = {"symbol": symbol, "algoType": "CONDITIONAL", "type": "STOP_MARKET", "reduceOnly": "true",
                 "positionSide": "BOTH", "workingType": "MARK_PRICE", "side": "SELL" if actual > 0 else "BUY",
                 "quantity": format(abs(actual), "f"), "triggerPrice": format(trigger, "f")}
        if position_amount(await client.positions(), symbol) != net:
            return False
        leg = f"stop:{actual.normalize()}:{trigger.normalize()}"
        payload = {"order": order, "weight": target["weight"], "reduce_only": True}
        key = await _claim(leader, commands.claim_order, env, model, symbol, leg, payload, protection=True)
        if not key:
            return False
        if not await _admit_claimed(leader, env, key):
            return False
        try:
            result = await client.protect({**order, "clientAlgoId": key})
        except EXCHANGE_ERRORS as exc:
            await asyncio.to_thread(commands.transition, env, key, "UNKNOWN" if exc.uncertain else "FAILED", str(exc))
        except ValueError as exc:
            await asyncio.to_thread(commands.transition, env, key, "FAILED", str(exc))
        else:
            if result.get("clientAlgoId") == key and result.get("symbol") == symbol:
                await asyncio.to_thread(commands.transition, env, key, "ACCEPTED", None,
                                        {"exchange_id": str(result["algoId"])})
        return True
    return False
