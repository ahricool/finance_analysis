"""One explicit account adjustment with an immutable strategy universe and independently reconciled legs."""
from datetime import datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands
from finance_analysis.crypto_strategy.catalog import CATALOG
from finance_analysis.crypto_strategy.risk import require_fresh_snapshot
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_strategy import ContractExecution as Command, ContractRiskState
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot, PaperTradeControl


def exchange_leverages(view):
    """Confirmed per-contract multiples, including exchange settings outside the FA slider range."""
    values = {}
    for row in view.get("symbol_config") or []:
        raw = str(row.get("leverage", ""))
        if raw.isascii() and raw.isdecimal() and int(raw) > 0:
            values[row["symbol"]] = int(raw)
    return values


def declared_symbols(session, env):
    period = commands.selection(session, env)
    return CATALOG[period.strategy]["declared_symbols"] if period and period.strategy in CATALOG else ()


def registered_strategy_symbols(session, env, tradable):
    eligible = set(tradable).intersection(declared_symbols(session, env))
    if not eligible:
        return []
    return sorted(session.scalars(select(FuturesContract.symbol).where(FuturesContract.symbol.in_(eligible))))


def account_settings(session, env):
    model = LiveAccountSnapshot if env == "live" else PaperAccountSnapshot
    view = session.scalar(select(model.payload).order_by(model.id.desc()).limit(1)) or {}
    symbols = set(view.get("tradable_symbols", view.get("demo_symbols", [])))
    confirmed = exchange_leverages(view)
    settings = {symbol: confirmed.get(symbol) for symbol in symbols}
    strategy_symbols = registered_strategy_symbols(session, env, symbols)
    stamp = view.get("synced_at")
    fresh = bool(stamp and view.get("complete") and 0 <= (utc_now() - datetime.fromisoformat(stamp)).total_seconds() <= 90)
    return settings, strategy_symbols, fresh


def child_id(batch, symbol):
    return uuid5(NAMESPACE_URL, f"{batch}:{symbol}").hex


def batch_result(session, batch):
    if batch is None:
        return None
    keys = [child_id(batch.id, s) for s in batch.payload["symbols"]]
    rows = session.execute(select(Command.symbol, Command.status, Command.reason).where(
        Command.environment == batch.environment, Command.id.in_(keys),
    ).order_by(Command.symbol)).all()
    return {"request_id": batch.payload["request_id"], "leverage": batch.payload["leverage"],
            "items": [dict(symbol=s, status=state, reason=reason) for s, state, reason in rows]}


def _snapshot(session, env):
    settings, symbols, fresh = account_settings(session, env)
    latest = session.scalar(select(Command).where(Command.environment == env, Command.action == "LEVERAGE_BATCH")
                            .order_by(Command.created_at.desc()).limit(1))
    ctrl = session.get(LiveTradeControl if env == "live" else PaperTradeControl, 1)
    return {"leverage_mode": ctrl.leverage_mode if ctrl else "fixed", "declared_symbols": declared_symbols(session, env),
            "leverages": settings, "strategy_symbols": symbols, "fresh": fresh, "leverage_batch": batch_result(session, latest)}


def snapshot(env):
    with commands.scope(env) as session:
        return _snapshot(session, env)


def queue_batch(env, value, symbols, request_id, actor):
    if type(value) is not int or not 1 <= value <= 10:
        raise ValueError("杠杆倍数必须是 1 至 10 的整数")
    with commands.scope(env) as session:
        ctrl = commands.control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        if risk_row and risk_row.liquidating:
            raise ValueError("账户正在执行风控清仓，请等待全部平仓核对完成后再调整杠杆")
        key = uuid5(NAMESPACE_URL, f"{env}:leverage-batch:{request_id}").hex
        payload = {"actor_id": actor, "request_id": str(request_id), "leverage": value, "symbols": sorted(symbols)}
        previous = session.get(Command, key)
        if previous:
            if previous.payload != payload:
                raise ValueError("请求标识已用于其他操作")
            return batch_result(session, previous)
        if ctrl.leverage_mode != "fixed":
            raise ValueError("灵活模式由策略设定杠杆")
        _, current, fresh = account_settings(session, env)
        if not fresh or not current:
            raise ValueError("请等待账户快照和策略合约池刷新")
        if payload["symbols"] != current:
            raise ValueError("策略合约池已变化，请刷新后重新确认")
        if session.scalar(select(Command.id).where(Command.environment == env, Command.action == "LEVERAGE",
                                                   Command.status.in_(commands.PENDING)).limit(1)):
            raise ValueError("该账户已有待核对的杠杆调整")
        now = utc_now()
        batch = Command(id=key, action="LEVERAGE_BATCH", environment=env, symbol="*", status="RECORDED",
                        payload=payload, created_at=now, updated_at=now)
        session.add(batch)
        for symbol in current:
            session.add(Command(id=child_id(key, symbol), action="LEVERAGE", environment=env, symbol=symbol,
                                status="QUEUED", payload={"batch_id": key, "actor_id": actor, "leverage": value},
                                created_at=now, updated_at=now))
        session.flush()
        return batch_result(session, batch)


def set_leverage_mode(env, mode, actor):
    if mode not in ("fixed", "flexible"):
        raise ValueError("未知杠杆模式")
    with commands.scope(env) as session:
        ctrl = commands.control(session, env)
        if ctrl.leverage_mode != mode:
            risk = session.get(ContractRiskState, env, with_for_update=True)
            if risk and risk.liquidating:
                raise ValueError("账户正在执行风控清仓")
            unresolved = session.scalar(select(Command.id).where(
                Command.environment == env, Command.status.in_(commands.TRACKED),
            ).limit(1))
            if unresolved:
                raise ValueError("仍有待核对的委托或杠杆调整")
            now = utc_now()
            view = require_fresh_snapshot(session, env, now, action_label="切换杠杆模式")
            if view.get("open_orders") or view.get("open_algos"):
                raise ValueError("交易所仍有未完成委托")
            ctrl.leverage_mode, ctrl.updated_at = mode, now
            session.add(Command(id=uuid4().hex, environment=env, symbol="*", action="LEVERAGE_MODE",
                                status="CONFIRMED", payload={"actor_id": actor, "leverage_mode": mode},
                                created_at=now, updated_at=now))
        return _snapshot(session, env)
