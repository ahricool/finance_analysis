"""Create private messages from reconciled fills, independently of trade execution."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select

from finance_analysis.core.time import coerce_aware_utc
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
    for row in sorted(pending, key=lambda r: (r.timestamp, int(r.exchange_id))):
        t = row.payload
        title = f"{label} · {actions[row.symbol, row.exchange_id]} {row.symbol}"
        at = datetime.fromtimestamp(row.timestamp / 1000, timezone.utc).isoformat()
        content = (f"{title}\n成交时间 {at}\n成交价 {t['price']} · 数量 {t['qty']} · {t['side']}\n"
                   f"订单 {t.get('orderId', '—')} · 成交 {row.exchange_id}\n"
                   f"本笔已实现盈亏 {t.get('realizedPnl', '—')} USDT · 手续费 {t.get('commission', '—')} "
                   f"{t.get('commissionAsset') or ''}\n{summary}")
        message = Notification(uid=user.id, message_type="trade",
                               route_type="alert", severity="info", title=title, content=content)
        session.add_all([message, TradeAlertReceipt(scope=scope, symbol=row.symbol, fill_id=row.exchange_id)])
        session.flush()
        messages.append((user.id, message.id, content, f"{scope}:{row.symbol}:{row.exchange_id}"))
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
