"""Create private messages from reconciled fills, independently of trade execution."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, or_, select, tuple_

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveExchangeRecord
from finance_analysis.database.models.notification import Notification, TradeAlertPreference, TradeAlertReceipt
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot, PaperExchangeRecord
from finance_analysis.database.models.user import User
from finance_analysis.database.session import DatabaseManager
from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.notification.service import NotificationService

VENUES = {
    "paper": ("Paper Trade 模拟账户", PaperExchangeRecord, PaperAccountSnapshot),
    "live": ("Live Trade 实盘账户", LiveExchangeRecord, LiveAccountSnapshot),
}


def action(before, after):
    if before * after < 0:
        return "平多并开空" if before > 0 else "平空并开多"
    long = (before or after) > 0
    if abs(after) > abs(before):
        return "开多" if long else "开空"
    return "平多" if long else "平空"


def account_summary(view, realized):
    account = view["account"]
    unrealized = account.get("totalUnrealizedProfit")
    total = realized + Decimal(unrealized) if unrealized is not None else None
    lines = [
        f"账户快照 {view['synced_at']}",
        f"账户权益 {account.get('totalMarginBalance', '—')} USDT",
        f"累计总收益 {total if total is not None else '—'} USDT（已同步已实现净收益 {realized}，浮盈亏 {unrealized or '—'}）",
        "当前持仓",
    ]
    for p in view["positions"]:
        side = "多" if Decimal(p["positionAmt"]) > 0 else "空"
        lines.append(f"{p['symbol']} {side} {abs(Decimal(p['positionAmt']))} · 均价 {p.get('entryPrice', '—')} "
                     f"· 标记价 {p.get('markPrice', '—')} · 浮盈亏 {p.get('unRealizedProfit', '—')} USDT")
    if not view["positions"]:
        lines.append("空仓")
    return "\n".join(lines)


def _batches(session, scope, record, pending, cutoff):
    """Keep receipt identity per fill, but report one summary per order or manual close request."""
    orders = defaultdict(list)
    for row in sorted(pending, key=lambda r: (r.timestamp, int(r.exchange_id))):
        order_id = row.payload.get("orderId")
        key = str(order_id) if order_id is not None else f"fill-{row.exchange_id}"
        orders[row.symbol, key].append(row)
    facts = {(r.symbol, r.exchange_id): r.payload for r in session.scalars(select(record).where(
        record.kind == "order", tuple_(record.symbol, record.exchange_id).in_(list(orders)),
    ))}
    # Match the exchange order or its durable client ID (including a recovered ambiguous send).
    c = ContractExecution
    candidates = select(c.revision).where(
        c.environment == scope, c.action == "LIQUIDATE", c.payload["manual_close"].as_boolean().is_(True),
        or_(c.id.in_([o["clientOrderId"] for o in facts.values() if o.get("clientOrderId")]),
            tuple_(c.symbol, c.payload["exchange_id"].as_string()).in_(list(orders))),
    )
    commands = session.scalars(select(c).where(
        c.environment == scope, c.action == "LIQUIDATE", c.revision.in_(candidates),
        c.payload["manual_close"].as_boolean().is_(True),
    ))
    manual = {}
    incomplete = set()
    for cmd in commands:
        manual[cmd.symbol, cmd.id] = cmd.revision
        if cmd.payload.get("exchange_id"):
            key = cmd.symbol, str(cmd.payload["exchange_id"])
            manual[key] = cmd.revision
            # Some symbols' history or stable snapshots can lag the already committed FILLED receipt.
            qty = sum(Decimal(r.payload["qty"]) for r in orders.get(key, []))
            if qty < Decimal(cmd.payload.get("filled") or 0):
                incomplete.add(cmd.revision)
    risk = session.get(ContractRiskState, scope) if manual else None
    active = int(coerce_aware_utc(risk.updated_at).timestamp() * 1000) if risk and risk.liquidating else None
    groups = defaultdict(list)
    for (symbol, number), rows in orders.items():
        order = facts.get((symbol, number), {})
        revision = manual.get((symbol, number)) or manual.get((symbol, order.get("clientOrderId")))
        # Wait for the final snapshot across all symbols. A prolonged exit still reports progress.
        if revision and (revision == active or revision in incomplete) and cutoff - revision < 90_000:
            continue
        if not revision and order and cutoff - rows[0].timestamp < 30_000:
            # The order and its fills can be committed by different WS/REST transactions.
            qty = sum(Decimal(r.payload["qty"]) for r in rows)
            if order.get("status") in ("NEW", "PARTIALLY_FILLED") or qty < Decimal(order.get("executedQty") or 0):
                continue
        group = f"close:{revision}" if revision else f"order:{symbol}:{number}"
        groups[group].append(rows)
    return groups


def _total(rows, field):
    if any(row.payload.get(field) is None for row in rows):
        return "—"
    return str(sum(Decimal(row.payload[field]) for row in rows))


def _order_line(rows, actions):
    first = rows[0]
    trade = first.payload
    directions = [actions[first.symbol, r.exchange_id] for r in rows]
    direction = directions[0]
    if len(set(directions)) > 1:
        direction = "平空并开多" if trade["side"] == "BUY" else "平多并开空"
    quantity = sum(Decimal(r.payload["qty"]) for r in rows)
    value = sum(Decimal(r.payload["price"]) * Decimal(r.payload["qty"]) for r in rows)
    average = format(value / quantity, ".10f").rstrip("0").rstrip(".") if quantity else "—"
    assets = defaultdict(list)
    for row in rows:
        assets[row.payload.get("commissionAsset") or ""].append(row)
    fees = "、".join(f"{_total(part, 'commission')} {asset}".strip() for asset, part in assets.items())
    name = f"{direction} {first.symbol}"
    fill_info = f"成交 {first.exchange_id}" if len(rows) == 1 else f"{len(rows)} 笔成交"
    info = (f"均价 {average} · 数量 {quantity} · {trade['side']}\n"
            f"订单 {trade.get('orderId', '—')} · {fill_info}\n"
            f"已实现盈亏 {_total(rows, 'realizedPnl')} USDT · 手续费 {fees}")
    return name, info


def prepare(session, scope):
    label, record, snapshot = VENUES[scope]
    pref = session.get(TradeAlertPreference, scope, with_for_update=True)
    if pref is None:
        return []
    user = session.get(User, pref.uid)
    if user is None or user.role != "admin":
        return []
    view = session.scalar(select(snapshot.payload).order_by(snapshot.id.desc()).limit(1))
    if not view or not view.get("complete") or not view.get("sync_started"):
        return []
    start = int(coerce_aware_utc(pref.enabled_at).timestamp() * 1000) + 1
    cutoff = view["sync_started"]
    reconciled = int(datetime.fromisoformat(view["last_reconciled_at"]).timestamp() * 1000)
    # If fills overlapped the snapshot reads, wait for the next stable position for that symbol.
    busy = select(record.symbol).where(record.kind == "trade", record.timestamp.between(cutoff, reconciled))
    received = select(TradeAlertReceipt.fill_id).where(
        TradeAlertReceipt.scope == scope, TradeAlertReceipt.symbol == record.symbol,
        TradeAlertReceipt.fill_id == record.exchange_id,
    ).exists()
    eligible = select(record).where(record.kind == "trade", record.timestamp >= start,
                                    record.timestamp < cutoff, record.symbol.not_in(busy))
    pending = list(session.scalars(eligible.where(~received)))
    if not pending:
        return []
    batches = _batches(session, scope, record, pending, cutoff)
    if not batches:
        return []
    # Walk backwards from known positions. Include previously reported fills when a late fill arrives.
    first = min(r.timestamp for r in pending)
    symbols = {r.symbol for r in pending}
    fills = session.scalars(eligible.where(record.timestamp >= first, record.symbol.in_(symbols)))
    positions = defaultdict(Decimal, {
        (p["symbol"], p["positionSide"]): Decimal(p["positionAmt"]) for p in view["positions"]
    })
    actions = {}
    for row in sorted(fills, key=lambda r: (r.timestamp, int(r.exchange_id)), reverse=True):
        trade = row.payload
        key = (row.symbol, trade.get("positionSide", "BOTH"))
        after = positions[key]
        before = after - Decimal(trade["qty"]) * (1 if trade["side"] == "BUY" else -1)
        actions[row.symbol, row.exchange_id] = action(before, after)
        positions[key] = before
    income = record.payload
    net = session.scalar(select(func.sum(cast(income["income"].as_string(), Numeric))).where(
        record.kind == "income", record.timestamp < cutoff, income["asset"].as_string() == "USDT",
        income["incomeType"].as_string().in_(["REALIZED_PNL", "COMMISSION", "FUNDING_FEE"]),
    )) or Decimal(0)
    summary = account_summary(view, net)
    messages = []
    for group, orders in batches.items():
        rows = [r for order in orders for r in order]
        details = [_order_line(order, actions) for order in orders]
        if group.startswith("close:"):
            title = f"{label} · 一键平仓 · {len(orders)} 单 / {len(rows)} 笔成交"
            body = "\n".join(f"{name} · {info}" for name, info in details)
            body += f"\n合计已实现盈亏 {_total(rows, 'realizedPnl')} USDT"
        else:
            title = f"{label} · {details[0][0]}"
            body = details[0][1]
        at = datetime.fromtimestamp(max(r.timestamp for r in rows) / 1000, timezone.utc).isoformat()
        content = f"{title}\n成交时间 {at}\n{body}\n{summary}"
        message = Notification(uid=user.id, message_type="trade",
                               route_type="alert", severity="info", title=title, content=content)
        session.add(message)
        session.add_all(TradeAlertReceipt(scope=scope, symbol=r.symbol, fill_id=r.exchange_id) for r in rows)
        session.flush()
        # Late fills are a separate delta and must not be suppressed by the original push cooldown.
        key = f"{scope}:{group}:{rows[0].symbol}:{rows[0].exchange_id}"
        messages.append((user.id, message.id, content, key))
    return messages


def dispatch(scope):
    db = DatabaseManager.get_instance()
    with db.session_scope() as session:
        # Fill attribution, income and position marks must use the same database snapshot.
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        messages = prepare(session, scope)
    for uid, message_id, content, key in messages:
        with db.get_session() as session:
            user = session.get(User, uid)
            if user:
                session.expunge(user)
        if user and user.role == "admin":
            NotificationService().push_existing(content, notification_id=message_id, topic=TelegramTopic.FILLS,
                                                route_type="alert", dedup_key=key, cooldown_key=key)
