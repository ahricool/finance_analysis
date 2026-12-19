"""Shared venue controls and completion of previously requested account liquidations."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from finance_analysis.core.time import coerce_aware_utc, utc_isoformat, utc_now
from finance_analysis.crypto_strategy import commands, venue_model
from finance_analysis.crypto_strategy.catalog import require_selectable
from finance_analysis.database.models.crypto_strategy import (
    ContractExecution,
    ContractRiskState,
    CryptoStrategyPeriod as Period,
)
from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveTradeControl, LiveTradeControlEvent
from finance_analysis.database.models.paper_trade import (
    PaperAccountSnapshot,
    PaperTradeControl,
)

SNAPSHOT_MAX_AGE_SECONDS = 90
CLOCK_SKEW_TOLERANCE_SECONDS = 5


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


def _risk_dict(row: ContractRiskState | None) -> dict:
    return {
        "triggered_at": utc_isoformat(row.triggered_at) if row and row.triggered_at else None,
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
            "liquidating": bool(risk_row and risk_row.liquidating),
        }


def _latest_snapshot(session, env: str):
    model = PaperAccountSnapshot if env == "paper" else LiveAccountSnapshot
    return session.scalar(select(model).order_by(model.id.desc()).limit(1))


def require_fresh_snapshot(session, env: str, now, *, action_label: str) -> dict:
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
    return snapshot.payload


def require_fresh_flat_snapshot(session, env: str, now, *, action_label: str = "开启自动交易") -> tuple[dict, Decimal]:
    payload = require_fresh_snapshot(session, env, now, action_label=action_label)
    held = non_zero_positions(payload.get("positions"))
    if held:
        syms = sorted({str(p.get("symbol", "")).strip() for p in held if p.get("symbol")})
        detail = f"（{'、'.join(syms)}）" if syms else ""
        raise ValueError(f"当前账户非空仓{detail}，请先全部平仓后再{action_label}")
    open_orders = [r for r in (payload.get("open_orders") or []) if isinstance(r, dict)]
    open_algos = [r for r in (payload.get("open_algos") or []) if isinstance(r, dict)]
    if open_orders or open_algos:
        syms = sorted({str(r.get("symbol", "")).strip() for r in open_orders + open_algos if r.get("symbol")})
        detail = f"（{'、'.join(syms)}）" if syms else ""
        raise ValueError(f"当前账户仍有未成交挂单或条件单{detail}，请先全部撤销后再{action_label}")
    equity = parse_equity(payload)
    if equity is None or equity <= 0:
        raise ValueError(f"当前账户权益不可用，无法{action_label}")
    return payload, equity


def set_trading_control(env: str, enabled: bool, actor_id: int | None = None) -> dict:
    """Atomically toggle Paper/Live trading switch with a fresh flat snapshot on enable."""
    with commands.scope(env) as session:
        # Canonical lock order: control first, ContractRiskState second.
        control = commands.control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        now = utc_now()
        if enabled:
            if risk_row and risk_row.liquidating:
                raise ValueError("账户正在执行风控清仓，请等待全部平仓核对完成后再开启")
            if control.enabled:
                return {
                    "enabled": True,
                    "updated_at": utc_isoformat(control.updated_at) if control.updated_at else None,
                    "liquidating": False,
                }
            period = commands.selection(session, env)
            if period is not None:
                require_selectable(period.strategy)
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
            if period is not None:
                period_fills = commands.fills(session, env, period.id)
                book = commands.period_book(session, period, period_fills)
                predates_liquidation = (
                    risk_row and risk_row.triggered_at
                    and coerce_aware_utc(period.started_at) <= coerce_aware_utc(risk_row.triggered_at)
                )
                if book.owned or book.invalid or (period_fills and predates_liquidation):
                    venue_model.retire(session, period)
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
            "liquidating": bool(risk_row and risk_row.liquidating),
        }


def complete_liquidation(env: str, equity: Decimal | None = None) -> None:
    with commands.scope(env) as session:
        commands.control(session, env)
        risk_row = session.get(ContractRiskState, env, with_for_update=True)
        if risk_row and risk_row.liquidating:
            now = utc_now()
            risk_row.liquidating = False
            risk_row.updated_at = now
            # Roll over any active strategy period immediately on flat completion so
            # owned_quantities resets cleanly to {} and pre-liquidation equity is isolated.
            period = commands.selection(session, env)
            if period is not None and equity is not None and equity > 0:
                venue_model.retire(session, period)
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
