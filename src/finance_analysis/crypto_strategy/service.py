"""Serialize switches with the existing account control and freeze equity boundaries."""
from datetime import timezone
from decimal import Decimal

from sqlalchemy import select

from finance_analysis.core.time import utc_now
from finance_analysis.crypto_strategy import commands
from finance_analysis.crypto_strategy.catalog import (
    CATALOG,
    INTERVAL_SECONDS,
    config,
    strategy_metadata,
    strategy_rules,
)
from finance_analysis.database.models.crypto_strategy import ContractRiskState, CryptoStrategyPeriod as Period
from finance_analysis.database.models.live_trade import LiveAccountSnapshot
from finance_analysis.database.models.paper_trade import PaperAccountSnapshot, PaperIntent, PaperStrategy
from finance_analysis.database.repositories import live_trade, paper_trade


def active(session, environment):
    return session.scalar(select(Period).where(Period.environment == environment, Period.ended_at.is_(None)))


def retire_legacy_entries(session, view, now):
    pending = select(PaperIntent.id).where(PaperIntent.status.in_(commands.PENDING + (
        "SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED",
    ))).limit(1)
    if session.scalar(pending):
        raise ValueError("仍有待核对的委托，请稍后切换")
    for row in session.scalars(select(PaperStrategy).with_for_update()):
        if any(p["symbol"] == row.symbol and p.get("source") not in {"EXTERNAL", "CONFLICT", "FA_MANUAL"} and Decimal(str(p["positionAmt"]))
               for p in view.get("positions", [])):
            raise ValueError("旧策略仍有持仓，请在平仓后切换")
        row.enabled, row.status, row.updated_at = False, "LEGACY_EXIT_ONLY", now


def switch(environment, strategy, actor):
    if strategy not in CATALOG or environment not in ("paper", "live"):
        raise ValueError("未知策略或交易环境")
    with paper_trade.session_scope() as session:
        lock = paper_trade.locked_trade_control if environment == "paper" else live_trade.locked_control
        lock(session)
        risk_row = session.get(ContractRiskState, environment, with_for_update=True)
        if risk_row and risk_row.liquidating:
            raise ValueError("账户正在执行回撤熔断清仓，请等待全部平仓核对完成后再切换")
        previous = active(session, environment)
        if previous and previous.strategy == strategy:
            return
        model = PaperAccountSnapshot if environment == "paper" else LiveAccountSnapshot
        snapshot = session.scalar(select(model).order_by(model.id.desc()).limit(1))
        now = utc_now()
        if not snapshot or not snapshot.payload.get("complete") or not (
            0 <= (now - snapshot.observed_at.replace(tzinfo=timezone.utc)).total_seconds() <= 90
        ):
            raise ValueError("请等待最新完整账户快照后再切换")
        amount = snapshot.payload.get("account", {}).get("totalMarginBalance")
        if amount is None or not Decimal(str(amount)).is_finite():
            raise ValueError("账户权益不可用")
        equity = Decimal(str(amount))
        if snapshot.payload.get("configuration", {}).get("dualSidePosition") is not False:
            raise ValueError("策略要求单向持仓模式")
        unresolved = session.scalar(select(commands.Command.id).where(
            commands.Command.environment == environment,
            commands.Command.action.in_(("MARKET", "LIQUIDATE", "STOP")),
            commands.Command.status.in_(commands.TRACKED),
        ).limit(1))
        if unresolved:
            raise ValueError("仍有待核对的策略委托")
        owned = commands.owned_quantities(commands.fills(session, environment, previous.id)) if previous else {}
        if any(p["symbol"] in owned and Decimal(str(p["positionAmt"])) for p in snapshot.payload.get("positions", [])):
            raise ValueError("当前策略仍有持仓，请在平仓后切换")
        if environment == "paper":
            retire_legacy_entries(session, snapshot.payload, now)
        if previous:
            previous.end_equity, previous.ended_at = equity, now
            session.flush()
        session.add(
            Period(environment=environment, strategy=strategy, actor_id=actor, started_at=now, start_equity=equity)
        )


def overview():
    with paper_trade.session_scope() as session:
        items = {
            k: dict(
                v,
                key=k,
                parameters=config(k),
                metadata=strategy_metadata(k),
                rules=strategy_rules(k),
                periods=[],
                paper=None,
                live=None,
            )
            for k, v in CATALOG.items()
        }
        selected = {"paper": None, "live": None}
        for r in session.scalars(select(Period).order_by(Period.id.desc())):
            if r.strategy not in items:
                continue
            item = items[r.strategy]
            pnl = None if r.end_equity is None else r.end_equity - r.start_equity
            item["periods"].append(dict(environment=r.environment, start=r.started_at, end=r.ended_at, profit=pnl,
                                        start_equity=r.start_equity, end_equity=r.end_equity))
            if pnl is None:
                selected[r.environment] = r.strategy
            else:
                item[r.environment] = (item[r.environment] or Decimal(0)) + pnl
        return {"items": list(items.values()), "selected": selected, "interval_seconds": INTERVAL_SECONDS}
