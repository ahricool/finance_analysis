"""Durable per-account exchange commands; a send must be claimed before exchange I/O."""
from decimal import Decimal
import uuid

from sqlalchemy import Numeric, func, or_, select

from finance_analysis.core.time import coerce_aware_utc, utc_isoformat, utc_now
from finance_analysis.crypto_strategy import ownership, venue_model
from finance_analysis.crypto_strategy.catalog import CATALOG, execution_round
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_strategy import (
    ContractExecution as Command,
    ContractRiskState,
    CryptoStrategyPeriod as Period,
)
from finance_analysis.database.repositories import live_trade, paper_trade, strategy_periods

PENDING = ("QUEUED", "SENDING", "UNKNOWN", "ACCEPTED", "CANCELING")
TRACKED = (*PENDING, "WORKING")
LIQUIDATION_RETRY_SECONDS = 15
LIQUIDATION_MARKET_CLOSED_RETRY_SECONDS = 60
STOP_RETRY_BACKOFF_SECONDS = (15, 60, 180, 300)
STOP_MAX_RETRIES = 6
EXIT_RETRY_BACKOFF_SECONDS = (15, 60, 180)


def scope(env):
    return {"paper": paper_trade, "live": live_trade}[env].session_scope()


def control(session, env):
    return (paper_trade.locked_trade_control if env == "paper" else live_trade.locked_control)(session)


def selection(session, env):
    return session.scalar(select(Period).where(Period.environment == env, Period.ended_at.is_(None)))


def as_dict(row):
    return {k: getattr(row, k) for k in (
        "id", "environment", "symbol", "action", "revision", "status", "reason", "payload", "period_id",
    )} | {"created_at": utc_isoformat(row.created_at), "updated_at": utc_isoformat(row.updated_at)}


def recent(env):
    with scope(env) as session:
        return [as_dict(r) for r in session.scalars(select(Command).where(
            Command.environment == env, Command.action.not_in(("LEVERAGE_BATCH", "CLOSE_ALL")),
        ).order_by(Command.created_at.desc()).limit(100))]


def queue_leverage(env, symbol, leverage, request_id, actor):
    if type(leverage) is not int or not 1 <= leverage <= 10:
        raise ValueError("杠杆倍数必须是 1 至 10 的整数")
    with scope(env) as session:
        switch = control(session, env)
        if switch.leverage_mode != "fixed":
            raise ValueError("灵活模式由策略设定杠杆")
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        if risk_row and risk_row.liquidating:
            raise ValueError("账户正在执行风控清仓，请等待全部平仓核对完成后再调整杠杆")
        key = uuid.uuid5(uuid.NAMESPACE_URL, f"{env}:leverage:{request_id}").hex
        row = session.get(Command, key)
        payload = {"leverage": leverage, "actor_id": actor}
        if row:
            if row.symbol != symbol or row.payload != payload:
                raise ValueError("请求标识已用于其他操作")
        else:
            if session.scalar(select(Command.id).where(
                Command.environment == env, Command.action == "LEVERAGE",
                or_(Command.symbol == symbol, Command.payload["batch_id"].as_string().is_not(None)),
                Command.status.in_(PENDING),
            ).limit(1)):
                raise ValueError("已有待核对的杠杆调整")
            now = utc_now()
            row = Command(id=key, environment=env, symbol=symbol, action="LEVERAGE", payload=payload,
                          status="QUEUED", created_at=now, updated_at=now)
            session.add(row)
        return as_dict(row)


def active_commands(env):
    with scope(env) as session:
        return [as_dict(r) for r in session.scalars(select(Command).where(
            Command.environment == env, Command.status.in_(TRACKED),
        ).order_by(Command.created_at))]


def transition(env, key, status, reason=None, result=None, *, expected=None):
    with scope(env) as session:
        row = session.get(Command, key, with_for_update=True)
        if not row or row.environment != env or row.status not in TRACKED or (expected and row.status != expected):
            return
        # Detached exchange receipts survive retirement only until a terminal result.
        if row.payload.get("reconcile_only") and status not in TRACKED:
            session.delete(row)
            return
        if result and row.action in {"MARKET", "STOP"}:
            for field in ("exchange_id", "child_id"):
                known = row.payload.get(field)
                if known and field in result and str(result[field]) != str(known):
                    return
            # A stale terminal receipt must never erase an already confirmed partial fill.
            if "filled" in result:
                previous = Decimal(row.payload.get("filled", "0"))
                if Decimal(result["filled"]) < previous:
                    result = {**result, "filled": str(previous), "rejected": False}
        row.status, row.reason, row.updated_at = status, reason, utc_now()
        if result:
            row.payload = {**row.payload, **result}


def release_unsent(env, key):
    """Undo only a fresh claim refused before exchange I/O. Never called by reconciliation."""
    with scope(env) as session:
        row = session.get(Command, key, with_for_update=True)
        if not row or row.environment != env or row.payload.get("reconcile_only"):
            return
        if row.action == "STOP" and row.status == "CANCELING":
            row.status, row.updated_at = "WORKING", utc_now()
        elif row.status == "SENDING":
            if row.action == "LEVERAGE":
                row.status, row.updated_at = "QUEUED", utc_now()
            elif row.action in ("MARKET", "STOP", "LIQUIDATE"):
                # These claims inserted a new reservation. Keeping a terminal row
                # would consume its deterministic ID or a protection retry.
                session.delete(row)


def allocation_targets(allocation, mode):
    if mode == "flexible" and "flexible_targets" in allocation:
        return allocation["flexible_targets"]
    return allocation.get("targets", {})


def _auto_leverage_current(session, env, switch, period_id, revision, symbol, expected_stop) -> bool | None:
    """None defers an unsent instruction until the next full price and margin check."""
    period = selection(session, env)
    if not switch.enabled or switch.leverage_mode != "flexible" or not period or period.id != period_id:
        return False
    if symbol not in CATALOG[period.strategy]["declared_symbols"]:
        return False
    account = venue_model.account_for(session, period)
    allocation = account.allocation if account else {}
    if not allocation or allocation.get("revision") != revision:
        return False
    target = allocation_targets(allocation, "flexible").get(symbol, {})
    if target and (target.get("stop_price") != expected_stop or symbol in allocation.get("entry_blocked", ())):
        return None
    stamp = target.get("qty_revision", revision)
    since = max(coerce_aware_utc(switch.updated_at), coerce_aware_utc(period.started_at))
    risk = session.get(ContractRiskState, env, with_for_update=True)
    return (not (risk and risk.liquidating) and bool(target) and stamp >= int(since.timestamp() * 1000)
            and 0 <= utc_now().timestamp() * 1000 - stamp <= 180_000)


def _budget_write_pending(session, env):
    # An outstanding increase or a sent leverage change can consume the same free collateral.
    return session.scalar(select(Command.id).where(
        Command.environment == env, Command.status.in_(PENDING),
        ((Command.action == "MARKET") & Command.payload["reduce_only"].as_boolean().is_not(True))
        | ((Command.action == "LEVERAGE") & (Command.status != "QUEUED") & Command.payload["automatic"].as_boolean().is_(True)),
    ).limit(1))


def queue_auto_leverage(env, model, symbol, value):
    if type(value) is not int or not 1 <= value <= 20:
        raise ValueError("无效策略杠杆")
    with scope(env) as session:
        switch = control(session, env)
        stop = model["targets"].get(symbol, {}).get("stop_price")
        if not _auto_leverage_current(session, env, switch, model["period"], model["revision"], symbol, stop):
            return None
        key = exchange_key(env, model["period"], model["revision"], symbol, f"leverage:{value}")
        existing = session.get(Command, key)
        if existing:
            if existing.status != "QUEUED":
                return None
            # An unsent request has just passed the current price and margin checks again.
            existing.payload = {**existing.payload, "stop_price": stop}
            return as_dict(existing)
        if _budget_write_pending(session, env) or session.scalar(select(Command.id).where(
            Command.environment == env, Command.symbol == symbol, Command.status.in_(PENDING),
        ).limit(1)):
            return None
        now = utc_now()
        row = Command(id=key, environment=env, period_id=model["period"], revision=model["revision"], symbol=symbol,
                      action="LEVERAGE", status="QUEUED",
                      payload={"automatic": True, "leverage": value, "stop_price": stop},
                      created_at=now, updated_at=now)
        session.add(row)
        return as_dict(row)


def claim_leverage(env, key):
    with scope(env) as session:
        switch = control(session, env)
        row = session.get(Command, key, with_for_update=True)
        if not row or row.environment != env or row.status != "QUEUED":
            return False
        if row.payload.get("automatic"):
            current = _auto_leverage_current(
                session, env, switch, row.period_id, row.revision, row.symbol, row.payload.get("stop_price"),
            )
            if current is False:
                row.status, row.reason, row.updated_at = "BLOCKED", "策略或账户设置已变化", utc_now()
                return False
            if current is None or _budget_write_pending(session, env):
                return False
        if row.payload.get("batch_id") or row.payload.get("automatic"):
            period = selection(session, env)
            pool = CATALOG[period.strategy]["declared_symbols"] if period else ()
            if row.symbol not in pool or not session.scalar(select(FuturesContract.symbol).where(
                FuturesContract.symbol == row.symbol,
            ).with_for_update(read=True)):
                row.status, row.reason, row.updated_at = "BLOCKED", "合约已移出策略池", utc_now()
                return False
        row.status, row.updated_at = "SENDING", utc_now()
        return True


def model_state(env):
    with scope(env) as session:
        period = selection(session, env)
        if not period:
            return None
        account = venue_model.account_for(session, period)
        if not account or not account.allocation:
            return None
        switch = session.get(paper_trade.PaperTradeControl if env == "paper" else live_trade.LiveTradeControl, 1)
        since = coerce_aware_utc(period.started_at)
        if switch and switch.updated_at:
            since = max(since, coerce_aware_utc(switch.updated_at))
        allocation = account.allocation
        pool = CATALOG[period.strategy]["declared_symbols"]
        targets = {
            symbol: {"leverage": 1, "flexible_eligible": "leverage" in t, **t}
            for symbol, t in allocation_targets(allocation, switch.leverage_mode if switch else "fixed").items() if symbol in pool
        }
        return {**allocation, "targets": targets, "leverage_mode": switch.leverage_mode if switch else "fixed",
                "enabled": bool(switch and switch.enabled), "period": period.id, "strategy": period.strategy,
                "evaluated": account.evaluated, "activated": int(since.timestamp() * 1000)}


def exchange_key(env, period, revision, symbol, leg):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"portfolio:{env}:{period}:{revision}:{symbol}:{leg}").hex


def record_block(env, model, symbol, reason):
    """Keep one diagnostic per leg/revision; reevaluation can still submit the target."""
    key = exchange_key(env, model["period"], model["revision"], symbol, "check")
    with scope(env) as session:
        control(session, env)
        row = session.get(Command, key)
        if row is None:
            now = utc_now()
            target = model["targets"].get(symbol, {})
            session.add(Command(id=key, environment=env, period_id=model["period"], revision=model["revision"],
                                symbol=symbol, action="CHECK", status="BLOCKED", reason=reason[:128],
                                payload={"weight": target.get("weight", "0")}, created_at=now, updated_at=now))
        elif row.reason != reason[:128]:
            row.reason, row.updated_at = reason[:128], utc_now()


def fills(session, env, period=None):
    query = select(Command).where(Command.environment == env, Command.action.in_(("MARKET", "STOP")))
    if period is not None:
        query = query.where(Command.period_id == period)
    return list(session.scalars(query))


def period_book(session, period, rows):
    return ownership.replay(rows, strategy_periods.records(session, period, rows, funding=False))


def label_exchange_records(env, view, orders, trades):
    with scope(env) as session:
        rows = [row for row in fills(session, env) if not row.payload.get("reconcile_only")]
        liq_rows = list(session.scalars(select(Command).where(Command.environment == env, Command.action == "LIQUIDATE")))
        period = selection(session, env) if rows else None
        active = [r for r in rows if period and r.period_id == period.id]
        book = period_book(session, period, active) if view and active else ownership.Book()
        all_rows = rows + liq_rows
        ids = {(r.symbol, r.id): r for r in all_rows}
        filled = {
            (r.symbol, str(r.payload["exchange_id"])): r
            for r in all_rows
            if r.payload.get("exchange_id") and r.action in ("MARKET", "LIQUIDATE")
        }
        filled.update({(r.symbol, str(r.payload["child_id"])): r for r in rows if r.payload.get("child_id")})
        open_orders = (view or {}).get("open_orders", []) + (view or {}).get("open_algos", [])
        for order in orders + open_orders:
            row = ids.get((order["symbol"], order.get("clientOrderId") or order.get("clientAlgoId")))
            if row:
                order["source"] = "MANUAL_CLOSE" if row.payload.get("manual_close") else "STRATEGY"
                order["strategy_type"] = row.payload["strategy"]
        for trade in trades:
            row = filled.get((trade["symbol"], str(trade.get("orderId"))))
            if row:
                source = "MANUAL_CLOSE" if row.payload.get("manual_close") else "STRATEGY"
                trade.update(source=source, strategy_type=row.payload["strategy"], intent_id=row.id)
        if view:
            for position in view.get("positions", []):
                symbol, amount = position["symbol"], Decimal(position["positionAmt"])
                owned = book.owned.get(symbol, Decimal(0))
                position["source"] = "EXTERNAL"
                if symbol in book.invalid or (symbol in book.net and not book.matches(symbol, amount)):
                    position["source"] = "UNKNOWN"
                    continue
                if owned:
                    position["source"] = "STRATEGY" if owned == amount else "MIXED"
                position.update(strategyAmt=str(owned), externalAmt=str(amount - owned))


def owned_quantities(rows):
    """Command-only audit totals. Use period_book for actual remaining ownership."""
    totals = {}
    for row in rows:
        qty = Decimal(row.payload.get("filled", "0"))
        if qty:
            side = row.payload["order"]["side"]
            totals[row.symbol] = totals.get(row.symbol, Decimal(0)) + (qty if side == "BUY" else -qty)
    return {sym: qty for sym, qty in totals.items() if qty}


def _exit_retry_due(row, now):
    # A timeout that was eventually marked FAILED is not evidence of rejection.
    data = row.payload
    if row.action != "MARKET" or row.status != "FAILED" or not data.get("rejected"):
        return False
    if not data.get("reduce_only") or Decimal(data.get("filled", "0")) != 0:
        return False
    if data.get("leg") != "exit" and Decimal(data.get("weight", "1")) != 0:
        return False
    attempt = data.get("exit_retry", 0)
    if not isinstance(attempt, int) or not 0 <= attempt < len(EXIT_RETRY_BACKOFF_SECONDS):
        return False
    return (now - coerce_aware_utc(row.updated_at)).total_seconds() >= EXIT_RETRY_BACKOFF_SECONDS[attempt]


def portfolio_state(env, model, positions, locked):
    with scope(env) as session:
        period = selection(session, env)
        if not period or period.id != model["period"]:
            return None
        rows = fills(session, env, period.id)
        now = utc_now()
        done = {
            r.payload.get("retry_of", r.id)
            for r in rows
            if r.revision == model["revision"] and not _exit_retry_due(r, now)
        }
        book = period_book(session, period, rows)
        amounts = {p["symbol"]: Decimal(p["positionAmt"]) for p in positions if Decimal(p["positionAmt"])}
        book.invalid.update(s for s in book.net if not book.matches(s, amounts.get(s, 0)))
        exits = {s: r for s, r in book.released.items()
                 if s not in locked and s not in book.invalid and s in model["targets"]
                 and model.get("manual_exits", {}).get(s, -1) < r.timestamp}
        if exits:
            control(session, env)
            current = selection(session, env)
            if not current or current.id != period.id:
                return None
            venue_model.release(session, current, exits)

        return book, done, set(exits)


def filled_revisions(env, period):
    """Latest fully FILLED MARKET revision per symbol in this period (for untouched-symbol anti-drift)."""
    with scope(env) as session:
        rows = session.execute(
            select(Command.symbol, func.max(Command.revision))
            .where(
                Command.environment == env,
                Command.period_id == period,
                Command.action == "MARKET",
                Command.status == "FILLED",
                Command.revision.is_not(None),
                Command.payload["filled"].as_string().cast(Numeric) > 0,
            )
            .group_by(Command.symbol)
        )
        return dict(rows.all())


def claim_order(env, model, symbol, leg, payload, *, protection=False):
    """Serialize against account switch, risk state, strategy selection and concurrent claims."""
    with scope(env) as session:
        switch = control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        if risk_row and risk_row.liquidating:
            return None
        period = selection(session, env)
        if not period or period.id != model["period"]:
            return None
        account = venue_model.account_for(session, period)
        if not account or (account.allocation or {}).get("revision") != model["revision"]:
            return None
        now = utc_now()
        if not payload["reduce_only"] or protection:
            # Stop-only updates intentionally keep the same allocation revision.
            target = allocation_targets(account.allocation, switch.leverage_mode).get(symbol, {})
            checked = model.get("targets", {}).get(symbol, {})
            if target.get("stop_price") != checked.get("stop_price"):
                return None
        if not payload["reduce_only"]:
            if switch.leverage_mode != model.get("leverage_mode", "fixed") or symbol not in CATALOG[period.strategy]["declared_symbols"]:
                return None
            if not target or symbol in account.allocation.get("entry_blocked", ()):
                return None
            effective_rev = int(target.get("qty_revision") or model["revision"])
            allowed_since = max(coerce_aware_utc(period.started_at), coerce_aware_utc(switch.updated_at))
            if not switch.enabled or effective_rev < int(allowed_since.timestamp() * 1000):
                return None
            if (now.timestamp() * 1000 - effective_rev) > 180_000:
                return None
            if _budget_write_pending(session, env):
                return None
        if env == "live" and not switch.enabled:
            return None
        blocking = TRACKED if protection else PENDING
        blockers = select(Command.id).where(Command.environment == env, Command.symbol == symbol, Command.status.in_(blocking))
        if protection:
            blockers = blockers.where(or_(Command.action != "LEVERAGE", Command.status != "QUEUED"))
        if payload["reduce_only"] and not protection and (leg in ("exit", "trim_before_leverage") or Decimal(payload.get("weight", 1)) == 0):
            blockers = blockers.where(Command.action != "LEVERAGE")
        if session.scalar(blockers.limit(1)):
            return None
        key = exchange_key(env, period.id, model["revision"], symbol, leg)
        existing = session.get(Command, key)
        if existing is not None and not protection:
            if not payload["reduce_only"] or (leg != "exit" and Decimal(payload["weight"]) != 0):
                return None
            if switch.leverage_mode != model.get("leverage_mode", "fixed"):
                return None
            # Recheck every attempt under the control lock. Never reuse an exchange order ID.
            root = key
            for attempt in range(1, len(EXIT_RETRY_BACKOFF_SECONDS) + 1):
                previous_order = existing.payload["order"]
                if (
                    not _exit_retry_due(existing, now)
                    or previous_order["side"] != payload["order"]["side"]
                    or Decimal(payload["order"]["quantity"]) > Decimal(previous_order["quantity"])
                ):
                    return None
                key = exchange_key(env, period.id, model["revision"], symbol, f"{leg}:r{attempt}")
                existing = session.get(Command, key)
                if existing is None:
                    payload = {**payload, "retry_of": root, "exit_retry": attempt}
                    break
            else:
                return None
        elif existing is not None:
            # Allow bounded retry of a protective stop that failed with zero fill (e.g. transient -2021).
            prior_stops = list(session.scalars(select(Command).where(
                Command.environment == env,
                Command.period_id == period.id,
                Command.revision == model["revision"],
                Command.symbol == symbol,
                Command.action == "STOP",
            ).order_by(Command.created_at.desc())))
            if len(prior_stops) >= STOP_MAX_RETRIES:
                return None
            latest = prior_stops[0] if prior_stops else existing
            if latest.status not in ("FAILED", "REJECTED", "CANCELED", "EXPIRED") or Decimal(latest.payload.get("filled", "0")) != 0:
                return None
            cooldown = STOP_RETRY_BACKOFF_SECONDS[min(max(len(prior_stops) - 1, 0), len(STOP_RETRY_BACKOFF_SECONDS) - 1)]
            if (now - coerce_aware_utc(latest.updated_at)).total_seconds() < cooldown:
                return None
            key = exchange_key(env, period.id, model["revision"], symbol, f"{leg}:r{len(prior_stops)}")
            if session.get(Command, key) is not None:
                return None
        session.add(Command(id=key, environment=env, period_id=period.id, revision=model["revision"],
                            symbol=symbol, action="STOP" if protection else "MARKET", status="SENDING", created_at=now, updated_at=now,
                            payload={**payload, "strategy": period.strategy,
                                     "version": execution_round(period.strategy),
                                     "leg": leg, "mode": switch.leverage_mode}))
        return key


def claim_liquidation_order(env, trigger_tag, symbol, leg, payload):
    """Durably claim a reduce-only emergency liquidation order for a previously recorded liquidation."""
    with scope(env) as session:
        control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        if not risk_row or not risk_row.liquidating:
            return None
        if payload.get("manual_close") and int(coerce_aware_utc(risk_row.updated_at).timestamp() * 1000) != trigger_tag:
            return None
        if session.scalar(select(Command.id).where(
            Command.environment == env,
            Command.symbol == symbol,
            Command.action.in_(("MARKET", "LIQUIDATE", "STOP")),
            Command.status.in_(PENDING),
        ).limit(1)):
            return None
        now = utc_now()
        prior = list(session.scalars(select(Command).where(
            Command.environment == env,
            Command.revision == trigger_tag,
            Command.symbol == symbol,
            Command.action == "LIQUIDATE",
        ).order_by(Command.created_at.desc())))
        pos_side = (payload.get("order") or {}).get("positionSide", "BOTH")
        same_side_prior = [r for r in prior if (r.payload.get("order") or {}).get("positionSide", "BOTH") == pos_side]
        if same_side_prior:
            latest = same_side_prior[0]
            if latest.status in ("FAILED", "CANCELED", "EXPIRED") and Decimal(latest.payload.get("filled", "0")) == 0:
                cooldown = (
                    LIQUIDATION_MARKET_CLOSED_RETRY_SECONDS
                    if "-4140" in (latest.reason or "")
                    else LIQUIDATION_RETRY_SECONDS
                )
                if (now - coerce_aware_utc(latest.updated_at)).total_seconds() < cooldown:
                    return None
        attempt = len(prior)
        key = exchange_key(env, 0, trigger_tag, symbol, f"liq:{leg}:{attempt}")
        if session.get(Command, key) is not None:
            return None
        session.add(Command(
            id=key,
            environment=env,
            period_id=None,
            revision=trigger_tag,
            symbol=symbol,
            action="LIQUIDATE",
            status="SENDING",
            created_at=now,
            updated_at=now,
            reason="管理员一键平仓" if payload.get("manual_close") else (
                "回撤超 15% 熔断清仓" if risk_row.triggered_at else "系统强制清仓（旧框架退役）"
            ),
            payload={**payload, "liquidate": True, "strategy": "RISK_LIQUIDATION"},
        ))
        return key


def claim_stop_cancel(env, key):
    with scope(env) as session:
        switch = control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        row = session.get(Command, key, with_for_update=True)
        if not row or row.environment != env or row.action != "STOP" or row.status != "WORKING":
            return False
        if env == "live" and not switch.enabled and not (risk_row and risk_row.liquidating):
            return False
        row.status, row.updated_at = "CANCELING", utc_now()
        return True
