"""Execute one committed portfolio across venues, reconciling each write before any subsequent order."""
import asyncio
import logging
import time
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR

from finance_analysis.crypto_strategy import commands
from finance_analysis.integrations.crypto.binance_demo import DemoError
from finance_analysis.integrations.crypto.binance_live import LiveReadError
from finance_analysis.paper_trade.strategy import D, contract_rule, filters, sized_quantity, validate_order

logger = logging.getLogger(__name__)
EXCHANGE_ERRORS = (DemoError, LiveReadError)


def millis():
    return time.time_ns() // 1_000_000


def position_amount(positions, symbol):
    rows = [p for p in positions if p["symbol"] == symbol and D(p["positionAmt"])]
    if any(p["positionSide"] != "BOTH" for p in rows):
        raise ValueError("ONE_WAY_MODE_REQUIRED")
    return sum((D(p["positionAmt"]) for p in rows), D(0))


def order_delta(actual, weight, equity, price, rule):
    target = sized_quantity(rule, abs(weight) * equity, price) if weight else D(0)
    if weight < 0:
        target = -target
    opposite = actual * target < 0
    delta = -actual if opposite else target - actual
    reducing = actual * delta < 0
    leg = "exit" if opposite else "target"
    return delta, reducing, leg


async def record_order(env, row, order):
    if order.get("clientOrderId") != row["id"] or order.get("symbol") != row["symbol"]:
        return
    status = order.get("status")
    if status == "FILLED" and D(order.get("executedQty", 0)) <= 0:
        return
    state = {"FILLED": "FILLED", "CANCELED": "CANCELED", "EXPIRED": "EXPIRED",
             "EXPIRED_IN_MATCH": "EXPIRED", "REJECTED": "FAILED"}.get(status, "ACCEPTED")
    await asyncio.to_thread(commands.transition, env, row["id"], state, None, {
        "exchange_id": str(order["orderId"]), "filled": str(D(order.get("executedQty", "0"))),
    })


async def reconcile(env, client, row, view):
    if row["action"] == "STOP":
        return await reconcile_stop(env, client, row, view)
    if row["action"] == "LEVERAGE":
        current = next((r.get("leverage") for r in view.get("symbol_config", []) if r["symbol"] == row["symbol"]), None)
        if current is not None and int(current) == row["payload"]["leverage"]:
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


async def manual_leverage(env, client, leader, row, symbols, current):
    lifetime = 900_000 if row["payload"].get("batch_id") else 120_000
    if millis() - datetime.fromisoformat(row["created_at"]).timestamp() * 1000 > lifetime:
        await asyncio.to_thread(commands.transition, env, row["id"], "EXPIRED", "手动请求已过期", expected="QUEUED")
        return
    if row["symbol"] not in symbols:
        await asyncio.to_thread(commands.transition, env, row["id"], "BLOCKED", "合约暂不可用", expected="QUEUED")
        return
    if not await leader.renew() or not await asyncio.to_thread(commands.claim_leverage, env, row["id"]):
        return
    if current.get(row["symbol"]) == row["payload"]["leverage"]:
        await asyncio.to_thread(commands.transition, env, row["id"], "CONFIRMED")
        return
    try:
        response = await client.set_leverage(row["symbol"], row["payload"]["leverage"])
        ok = response.get("symbol") == row["symbol"] and response.get("leverage") == row["payload"]["leverage"]
        await asyncio.to_thread(commands.transition, env, row["id"], "CONFIRMED" if ok else "UNKNOWN")
    except EXCHANGE_ERRORS as exc:
        await asyncio.to_thread(commands.transition, env, row["id"], "UNKNOWN" if exc.uncertain else "FAILED", str(exc))


async def tradable_session(client, rule):
    if rule.get("underlyingType") == "COIN":
        return True
    schedule = await client.schedule()
    sessions = schedule.get("marketSchedules", {}).get(rule.get("underlyingType"), {}).get("sessions", [])
    return any(s["startTime"] <= millis() < s["endTime"] and s["type"] in {
        "REGULAR", "PRE_MARKET", "AFTER_MARKET", "OVERNIGHT",
    } for s in sessions)


async def run_cycle(env, client, leader, view, rules):
    if millis() - view.get("sync_started", millis()) > 90_000:
        return False
    pending = await asyncio.to_thread(commands.active_commands, env)
    locked = {r["symbol"] for r in pending if r["status"] != "WORKING"}
    ours = {r["id"] for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}
    other_algos = [a for a in view["open_algos"] if a.get("clientAlgoId") not in ours]
    for row in pending:
        if row["status"] != "QUEUED":
            await reconcile(env, client, row, view)
    queued = [r for r in pending if r["action"] == "LEVERAGE" and r["status"] == "QUEUED"]
    if queued:
        tradable = {r["symbol"] for r in rules if r.get("status") == "TRADING"}
        strategy_symbols = tradable.intersection(view.get("strategy_symbols", []))
        current = {r["symbol"]: int(r["leverage"]) for r in view.get("symbol_config", []) if r.get("leverage")}
        # Each write changes only its own contract; refresh the account between small groups.
        for row in queued[:4]:
            if millis() - view.get("sync_started", millis()) > 90_000:
                break
            symbols = strategy_symbols if row["payload"].get("batch_id") else tradable
            await manual_leverage(env, client, leader, row, symbols, current)
        return True

    model = await asyncio.to_thread(commands.model_state, env)
    if not model or (env == "live" and not model["enabled"]) or not 0 <= millis() - model["evaluated"] <= 90_000:
        return False
    config = view.get("configuration", {})
    if config.get("dualSidePosition") is not False or config.get("canTrade") is not True:
        return False
    owned, done, frozen_equity = await asyncio.to_thread(commands.execution_state, env, model["period"], model["revision"])
    for symbol in sorted(set(owned) | {r["symbol"] for r in pending if r["action"] == "STOP"}):
        try:
            if await maintain_stop(env, client, leader, view, rules, model, owned, pending, symbol):
                return True
        except (ValueError, ArithmeticError, KeyError) as exc:
            logger.warning("Portfolio stop unavailable: %s %s %s", env, symbol, exc)
    targets = model["targets"]
    equity = D(frozen_equity or view["account"]["totalMarginBalance"])
    if equity <= 0:
        return False
    # Reductions release capital before opening additional legs. A reversal is two independently reconciled orders.
    def priority(symbol):
        weight = D(targets.get(symbol, {}).get("weight", 0))
        current = owned.get(symbol, D(0))
        ref = D(targets.get(symbol, {}).get("price", 0))
        return (0 if current and (current * weight <= 0 or abs(current * ref) > abs(weight * equity)) else 1, symbol)

    for symbol in sorted(set(targets) | set(owned), key=priority):
        if symbol in locked:
            continue
        try:
            target = targets.get(symbol, {})
            weight = D(target.get("weight", 0))
            actual = position_amount(view["positions"], symbol)
            if actual != owned.get(symbol, D(0)):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "交易所持仓与策略成交记录不一致")
                continue
            root = commands.exchange_key(env, model["period"], model["revision"], symbol, "target")
            if root in done:
                continue
            if any(r["symbol"] == symbol for r in view["open_orders"] + other_algos):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "该合约有其他挂单")
                continue
            rule = contract_rule(rules, symbol)
            if not await tradable_session(client, rule):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "合约当前处于非交易时段")
                continue
            quote = await client.quote(symbol)
            price = D(quote["price"])
            if price <= 0 or abs(millis() - int(quote["time"])) > 60_000:
                continue
            delta, reducing, leg = order_delta(actual, weight, equity, price, rule)
            if not reducing and not model["enabled"]:
                continue
            if not delta or commands.exchange_key(env, model["period"], model["revision"], symbol, leg) in done:
                continue
            if not reducing and (model["revision"] < model["activated"] or millis() - model["revision"] > 180_000):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "等待策略下一次决策")
                continue
            if not reducing and abs(price / D(target["price"]) - 1) > D(".02"):
                await asyncio.to_thread(commands.record_block, env, model, symbol, "交易所报价偏离模型参考价超过 2%")
                continue
            order = {"symbol": symbol, "type": "MARKET", "side": "BUY" if delta > 0 else "SELL",
                     "positionSide": "BOTH", "quantity": format(abs(delta), "f"), "newOrderRespType": "RESULT"}
            if reducing:
                order["reduceOnly"] = "true"
            validate_order(rule, order, price)
            latest = await client.positions()
            if position_amount(latest, symbol) != actual:
                continue
            if not reducing:
                gross = sum((abs(owned[p["symbol"]]) * D(p.get("markPrice") or targets[p["symbol"]]["price"])
                             for p in latest if p["symbol"] in owned), D(0))
                if gross + abs(delta) * price > min(equity, D(view["account"]["totalMarginBalance"])):
                    await asyncio.to_thread(commands.record_block, env, model, symbol, "等待释放组合仓位额度")
                    continue
            if any(r["symbol"] == symbol and r.get("clientAlgoId") not in ours
                   for r in await client.open_orders() + await client.open_orders(True)):
                continue
            if not await leader.renew():
                return False
            payload = {"weight": str(weight), "equity": str(equity), "reduce_only": reducing, "order": order}
            key = await asyncio.to_thread(commands.claim_order, env, model, symbol, leg, payload)
            if not key:
                continue
            try:
                result = await client.submit({**order, "newClientOrderId": key})
                await record_order(env, {"id": key, "symbol": symbol}, result)
            except EXCHANGE_ERRORS as exc:
                await asyncio.to_thread(commands.transition, env, key, "UNKNOWN" if exc.uncertain else "FAILED", str(exc))
            return True
        except EXCHANGE_ERRORS as exc:
            if exc.code not in {-1121, -1122, -4140}:
                raise
            await asyncio.to_thread(commands.record_block, env, model, symbol, f"合约不可交易 ({exc.code})")
        except (ValueError, ArithmeticError, KeyError) as exc:
            await asyncio.to_thread(commands.record_block, env, model, symbol, str(exc))
    return False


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
        details.update(child_id=str(child["orderId"]), filled=str(D(child["executedQty"])))
    await asyncio.to_thread(commands.transition, env, row["id"], state, None, details)


async def maintain_stop(env, client, leader, view, rules, model, owned, pending, symbol):
    working = {r["symbol"]: r for r in pending if r["action"] == "STOP" and r["status"] == "WORKING"}
    actual = position_amount(view["positions"], symbol)
    current = working.get(symbol)
    target = model["targets"].get(symbol, {})
    stop = target.get("stop_price")
    if current:
        order = current["payload"]["order"]
        correct_side = (actual > 0 and order["side"] == "SELL") or (actual < 0 and order["side"] == "BUY")
        if correct_side and abs(actual) == D(order["quantity"]) and owned.get(symbol) == actual:
            return False
        if await leader.renew() and await asyncio.to_thread(commands.claim_stop_cancel, env, current["id"]):
            await client.cancel_stop(current["payload"]["exchange_id"])
            return True
    elif stop and actual and owned.get(symbol) == actual and D(target["weight"]) * actual > 0:
        if any(r["symbol"] == symbol for r in pending + view["open_algos"] + view["open_orders"]):
            return False
        rule = contract_rule(rules, symbol)
        tick = D(filters(rule)["PRICE_FILTER"]["tickSize"])
        trigger = (D(stop) / tick).to_integral_value(rounding=ROUND_CEILING if actual > 0 else ROUND_FLOOR) * tick
        order = {"symbol": symbol, "algoType": "CONDITIONAL", "type": "STOP_MARKET", "reduceOnly": "true",
                 "positionSide": "BOTH", "workingType": "MARK_PRICE", "side": "SELL" if actual > 0 else "BUY",
                 "quantity": format(abs(actual), "f"), "triggerPrice": format(trigger, "f")}
        if not await leader.renew() or position_amount(await client.positions(), symbol) != actual:
            return False
        leg = f"stop:{actual.normalize()}:{trigger.normalize()}"
        payload = {"order": order, "weight": target["weight"], "reduce_only": True}
        key = await asyncio.to_thread(commands.claim_order, env, model, symbol, leg, payload, protection=True)
        if not key:
            return False
        try:
            result = await client.protect({**order, "clientAlgoId": key})
            if result.get("clientAlgoId") == key and result.get("symbol") == symbol:
                await asyncio.to_thread(commands.transition, env, key, "ACCEPTED", None,
                                        {"exchange_id": str(result["algoId"])})
        except EXCHANGE_ERRORS as exc:
            await asyncio.to_thread(commands.transition, env, key, "UNKNOWN" if exc.uncertain else "FAILED", str(exc))
        return True
    return False
