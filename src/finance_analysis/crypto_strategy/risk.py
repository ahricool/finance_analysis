"""Account-level mandatory risk controls for Paper and Live contract trading.

Enforces two invariants across both venues:
1. Enabling automatic trading requires a fresh, complete exchange snapshot with zero open positions,
   and resets the high-water mark (`peak_equity`) to the account's current equity.
2. While automatic trading is enabled, if account equity draws down more than 15% from `peak_equity`,
   the circuit breaker atomically disables automatic trading, persists and pushes an alert notification,
   and enters durable full-liquidation mode until all open orders and positions are closed.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.core.time import coerce_aware_utc, utc_isoformat, utc_now
from finance_analysis.crypto_strategy import commands
from finance_analysis.database.models.crypto_strategy import (
    ContractExecution,
    ContractRiskState,
    CryptoStrategyPeriod as Period,
)
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl, LiveTradeControlEvent
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperTradeControl,
)
from finance_analysis.database.models.user import User
from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.notification.service import NotificationService

logger = logging.getLogger(__name__)

DRAWDOWN_LIMIT = Decimal("0.15")
DRAWDOWN_LIMIT_PCT = "15"
SNAPSHOT_MAX_AGE_SECONDS = 90
CLOCK_SKEW_TOLERANCE_SECONDS = 5
ENV_LABELS = {
    "paper": "Paper Trade 模拟账户",
    "live": "Live Trade 实盘账户",
}


def _parse_decimal(raw) -> Decimal | None:
    if raw is None:
        return None
    try:
        val = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return val if val.is_finite() else None


def parse_equity(view: dict | None) -> Decimal | None:
    if not isinstance(view, dict):
        return None
    account = view.get("account")
    if not isinstance(account, dict):
        return None
    return _parse_decimal(account.get("totalMarginBalance"))


def non_zero_positions(positions: list[dict] | None) -> list[dict]:
    active: list[dict] = []
    for row in positions or []:
        if not isinstance(row, dict):
            continue
        amt = _parse_decimal(row.get("positionAmt"))
        if amt is not None and amt != 0:
            active.append(row)
    return active


def _locked_risk_state(session, env: str) -> ContractRiskState:
    now = utc_now()
    session.execute(
        insert(ContractRiskState)
        .values(environment=env, liquidating=False, updated_at=now)
        .on_conflict_do_nothing(index_elements=["environment"])
    )
    row = session.get(ContractRiskState, env, with_for_update=True)
    assert row is not None
    return row


def _risk_dict(row: ContractRiskState | None) -> dict:
    return {
        "peak_equity": str(row.peak_equity) if row and row.peak_equity is not None else None,
        "peak_observed_at": utc_isoformat(row.peak_observed_at) if row and row.peak_observed_at else None,
        "drawdown_limit_pct": DRAWDOWN_LIMIT_PCT,
        "triggered_at": utc_isoformat(row.triggered_at) if row and row.triggered_at else None,
        "trigger_equity": str(row.trigger_equity) if row and row.trigger_equity is not None else None,
        "trigger_drawdown": str(row.trigger_drawdown) if row and row.trigger_drawdown is not None else None,
        "liquidating": bool(row and row.liquidating),
        "risk_updated_at": utc_isoformat(row.updated_at) if row and row.updated_at else None,
    }


def risk_summary(env: str) -> dict:
    with commands.scope(env) as session:
        return _risk_dict(session.get(ContractRiskState, env))


def control_with_risk(env: str) -> dict:
    """Read trading switch and risk state in one transaction to avoid torn reads."""
    ctrl_model = PaperTradeControl if env == "paper" else LiveTradeControl
    with commands.scope(env) as session:
        ctrl = session.get(ctrl_model, 1)
        risk_row = session.get(ContractRiskState, env)
        return {
            "enabled": bool(ctrl.enabled) if ctrl else False,
            "updated_at": utc_isoformat(ctrl.updated_at) if ctrl and ctrl.updated_at else None,
            **_risk_dict(risk_row),
        }


def _latest_snapshot(session, env: str):
    model = PaperAccountSnapshot if env == "paper" else LiveAccountSnapshot
    return session.scalar(select(model).order_by(model.id.desc()).limit(1))


def require_fresh_flat_snapshot(session, env: str, now, *, action_label: str = "开启自动交易") -> tuple[dict, Decimal]:
    snapshot = _latest_snapshot(session, env)
    if not snapshot or not isinstance(snapshot.payload, dict) or not snapshot.payload.get("complete"):
        raise ValueError(f"请等待最新完整账户快照后再{action_label}")
    synced_raw = snapshot.payload.get("synced_at")
    if not isinstance(synced_raw, str) or not synced_raw.strip():
        raise ValueError(f"账户同步快照时间缺失，请等待重新核对后再{action_label}")
    try:
        synced = coerce_aware_utc(datetime.fromisoformat(synced_raw))
    except ValueError:
        raise ValueError(f"账户同步快照时间无效，请等待重新核对后再{action_label}") from None
    age = (now - synced).total_seconds()
    if not (-CLOCK_SKEW_TOLERANCE_SECONDS <= age <= SNAPSHOT_MAX_AGE_SECONDS):
        raise ValueError(f"账户快照已过期，请等待重新核对后再{action_label}")
    held = non_zero_positions(snapshot.payload.get("positions"))
    if held:
        syms = sorted({str(p.get("symbol", "")).strip() for p in held if p.get("symbol")})
        detail = f"（{'、'.join(syms)}）" if syms else ""
        raise ValueError(f"当前账户非空仓{detail}，请先全部平仓后再{action_label}")
    open_orders = [r for r in (snapshot.payload.get("open_orders") or []) if isinstance(r, dict)]
    open_algos = [r for r in (snapshot.payload.get("open_algos") or []) if isinstance(r, dict)]
    if open_orders or open_algos:
        syms = sorted({str(r.get("symbol", "")).strip() for r in open_orders + open_algos if r.get("symbol")})
        detail = f"（{'、'.join(syms)}）" if syms else ""
        raise ValueError(f"当前账户仍有未成交挂单或条件单{detail}，请先全部撤销后再{action_label}")
    equity = parse_equity(snapshot.payload)
    if equity is None or equity <= 0:
        raise ValueError(f"当前账户权益不可用，无法{action_label}")
    return snapshot.payload, equity


def set_trading_control(env: str, enabled: bool, actor_id: int | None = None) -> dict:
    """Atomically toggle Paper/Live trading switch with flat-position check and peak reset on enable."""
    with commands.scope(env) as session:
        # Canonical lock order: control first, ContractRiskState second.
        control = commands.control(session, env)
        risk_row = _locked_risk_state(session, env)
        now = utc_now()
        if enabled:
            if risk_row.liquidating:
                raise ValueError("账户正在执行风控清仓，请等待全部平仓核对完成后再开启")
            if control.enabled:
                return {
                    "enabled": True,
                    "updated_at": utc_isoformat(control.updated_at) if control.updated_at else None,
                    **_risk_dict(risk_row),
                }
            _, equity = require_fresh_flat_snapshot(session, env, now, action_label="开启自动交易")
            pending_cmd = session.scalar(
                select(ContractExecution.id)
                .where(
                    ContractExecution.environment == env,
                    ContractExecution.action.in_(("MARKET", "LIQUIDATE", "STOP")),
                    ContractExecution.status.in_(commands.TRACKED),
                )
                .limit(1)
            )
            if pending_cmd:
                raise ValueError("仍有待核对的委托，请等待核对完成后再开启自动交易")
            control.enabled = True
            control.updated_at = now
            if env == "live":
                session.add(
                    LiveTradeControlEvent(
                        actor_id=int(actor_id or 0),
                        previous=False,
                        enabled=True,
                        changed_at=now,
                    )
                )
            # Roll over the active strategy period only if it has prior fills (or open owned qty),
            # so `owned_quantities` starts cleanly at `{}` on the verified flat account.
            # If the active period has zero fills (e.g. just rolled over by `complete_liquidation`),
            # refresh its start baseline in place so disabled-downtime deposits/withdrawals are never booked as PnL.
            period = commands.selection(session, env)
            if period is not None:
                period_fills = commands.fills(session, env, period.id)
                prior_owned = commands.owned_quantities(period_fills)
                if prior_owned or (period_fills and risk_row.triggered_at is not None):
                    period.end_equity = equity
                    period.ended_at = now
                    session.flush()
                    session.add(
                        Period(
                            environment=env,
                            strategy=period.strategy,
                            actor_id=int(actor_id or period.actor_id),
                            started_at=now,
                            start_equity=equity,
                        )
                    )
                elif not period_fills:
                    period.started_at = now
                    period.start_equity = equity
                    period.actor_id = int(actor_id or period.actor_id)
            # Manual enable always starts a fresh high-water mark from current flat equity.
            risk_row.peak_equity = equity
            risk_row.peak_observed_at = now
            risk_row.triggered_at = None
            risk_row.trigger_equity = None
            risk_row.trigger_drawdown = None
            risk_row.liquidating = False
            risk_row.notified_at = None
            risk_row.updated_at = now
        else:
            prev = control.enabled
            if prev:
                control.enabled = False
                control.updated_at = now
                if env == "live":
                    session.add(
                        LiveTradeControlEvent(
                            actor_id=int(actor_id or 0),
                            previous=prev,
                            enabled=False,
                            changed_at=now,
                        )
                    )
        return {
            "enabled": bool(control.enabled),
            "updated_at": utc_isoformat(control.updated_at) if control.updated_at else None,
            **_risk_dict(risk_row),
        }


def _persist_circuit_breaker_notifications(
    session,
    env: str,
    peak: Decimal,
    equity: Decimal,
    drawdown: Decimal,
    positions: list[dict],
    strategy_name: str | None,
    now,
) -> list[tuple[int, str, str, str]]:
    label = ENV_LABELS.get(env, env)
    dd_pct = (drawdown * Decimal(100)).quantize(Decimal("0.01"))
    title = f"{label} · 回撤超 15% 熔断（-{dd_pct}%）已自动清仓并关闭策略开关"
    pos_lines = []
    for p in positions:
        amt = _parse_decimal(p.get("positionAmt")) or Decimal(0)
        side = "多" if amt > 0 else "空"
        pos_lines.append(
            f"- {p.get('symbol')} {side} {abs(amt)} · 均价 {p.get('entryPrice', '—')} · 浮盈亏 {p.get('unRealizedProfit', '—')} USDT"
        )
    lines = [
        title,
        f"触发时间 {utc_isoformat(now)}",
        f"当前策略 {strategy_name or '未指定'}",
        f"最高权益 {peak:.2f} USDT → 当前权益 {equity:.2f} USDT（回撤 -{dd_pct}%，阈值 15.00%）",
        "已自动执行：关闭策略交易总开关，撤销未成交委托，并提交全部持仓的仅减仓市价清仓单。",
        "待确认全部平仓且空仓后，手动重新开启开关将从开启时刻重新计算最高点。",
        "触发时持仓",
        *(pos_lines or ["空仓"]),
    ]
    content = "\n".join(lines)
    admin_ids: list[int | None] = list(
        session.scalars(select(User.id).where(User.role == "admin").order_by(User.id))
    )
    targets: list[int | None] = admin_ids if admin_ids else [None]
    dedup_base = f"crypto-drawdown-breaker:{env}:{int(now.timestamp() * 1000)}"
    messages: list[tuple[int, str, str, str]] = []
    for uid in targets:
        row = Notification(
            uid=uid,
            title=title,
            content=content,
            message_type="risk",
            route_type="alert",
            severity="error",
        )
        session.add(row)
        session.flush()
        messages.append((row.id, title, content, dedup_base))
    return messages


def push_drawdown_alerts(messages: list[tuple[int, str, str, str]]) -> None:
    if not messages:
        return
    # Push once to Telegram group topic even if persisted for multiple admin users.
    first_id, title, content, dedup_key = messages[0]
    try:
        NotificationService().push_existing(
            content,
            notification_id=first_id,
            title=title,
            topic=TelegramTopic.FILLS,
            route_type="alert",
            severity="error",
            dedup_key=dedup_key,
            cooldown_key=dedup_key,
        )
    except Exception:
        logger.exception("回撤熔断通知外部推送失败")


def evaluate_drawdown(env: str, view: dict) -> tuple[dict, list[tuple[int, str, str, str]]]:
    """Update peak equity and trip the 15% drawdown circuit breaker atomically if breached."""
    if not isinstance(view, dict) or view.get("complete") is False:
        return _risk_dict(None), []
    equity = parse_equity(view)
    with commands.scope(env) as session:
        # Canonical lock order: control first, ContractRiskState second (prevents AB-BA deadlocks).
        control = commands.control(session, env)
        risk_row = _locked_risk_state(session, env)
        if risk_row.liquidating:
            return _risk_dict(risk_row), []
        if not control.enabled or equity is None:
            return _risk_dict(risk_row), []
        now = utc_now()
        if risk_row.peak_equity is None or risk_row.peak_equity <= 0:
            if equity > 0:
                risk_row.peak_equity = equity
                risk_row.peak_observed_at = now
                risk_row.updated_at = now
            return _risk_dict(risk_row), []
        if equity > risk_row.peak_equity:
            risk_row.peak_equity = equity
            risk_row.peak_observed_at = now
            risk_row.updated_at = now
            return _risk_dict(risk_row), []

        drawdown = (risk_row.peak_equity - equity) / risk_row.peak_equity
        if drawdown <= DRAWDOWN_LIMIT:
            return _risk_dict(risk_row), []

        # Breach > 15%: disable switch, enter durable liquidation, persist notification atomically.
        control.enabled = False
        control.updated_at = now
        if env == "live":
            session.add(LiveTradeControlEvent(actor_id=0, previous=True, enabled=False, changed_at=now))
        period = commands.selection(session, env)
        risk_row.triggered_at = now
        risk_row.trigger_equity = equity
        risk_row.trigger_drawdown = drawdown
        risk_row.liquidating = True
        risk_row.notified_at = now
        risk_row.updated_at = now
        held = non_zero_positions(view.get("positions"))
        messages = _persist_circuit_breaker_notifications(
            session,
            env,
            risk_row.peak_equity,
            equity,
            drawdown,
            held,
            period.strategy if period else None,
            now,
        )
        return _risk_dict(risk_row), messages


def complete_liquidation(env: str, equity: Decimal | None = None) -> None:
    with commands.scope(env) as session:
        commands.control(session, env)
        risk_row = _locked_risk_state(session, env)
        if risk_row.liquidating:
            now = utc_now()
            risk_row.liquidating = False
            risk_row.updated_at = now
            # Roll over any active strategy period immediately on flat completion so
            # owned_quantities resets cleanly to {} and pre-liquidation equity is isolated.
            period = commands.selection(session, env)
            if period is not None and equity is not None and equity > 0:
                period.end_equity = equity
                period.ended_at = now
                session.flush()
                session.add(
                    Period(
                        environment=env,
                        strategy=period.strategy,
                        actor_id=period.actor_id,
                        started_at=now,
                        start_equity=equity,
                    )
                )
