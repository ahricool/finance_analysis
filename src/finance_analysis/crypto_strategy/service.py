"""Serialize switches with the existing account control and freeze equity boundaries."""
from decimal import Decimal
from itertools import pairwise

from sqlalchemy import select

from finance_analysis.core.time import utc_isoformat, utc_now
from finance_analysis.crypto_strategy import commands, risk, venue_model
from finance_analysis.crypto_strategy.period_performance import settled_profit
from finance_analysis.crypto_strategy.catalog import (
    ACTIVE_CATALOG,
    CATALOG,
    INTERVAL_SECONDS,
    config,
    require_selectable,
    strategy_metadata,
    strategy_rules,
)
from finance_analysis.database.models.crypto_strategy import ContractRiskState, CryptoStrategyPeriod as Period
from finance_analysis.database.repositories import live_trade, paper_trade


def active(session, environment):
    return session.scalar(select(Period).where(Period.environment == environment, Period.ended_at.is_(None)))


def switch(environment, strategy, actor):
    if strategy not in CATALOG or environment not in ("paper", "live"):
        raise ValueError("未知策略或交易环境")
    require_selectable(strategy)
    with paper_trade.session_scope() as session:
        lock = paper_trade.locked_trade_control if environment == "paper" else live_trade.locked_control
        lock(session)
        risk_row = session.get(ContractRiskState, environment, with_for_update=True)
        if risk_row and risk_row.liquidating:
            raise ValueError("账户正在执行风控清仓，请等待全部平仓核对完成后再切换")
        previous = active(session, environment)
        if previous and previous.strategy == strategy:
            return
        now = utc_now()
        payload, equity = risk.require_fresh_flat_snapshot(session, environment, now, action_label="切换策略")
        if payload.get("configuration", {}).get("dualSidePosition") is not False:
            raise ValueError("策略要求单向持仓模式")
        unresolved = session.scalar(select(commands.Command.id).where(
            commands.Command.environment == environment,
            commands.Command.action.in_(("MARKET", "LIQUIDATE", "STOP", "LEVERAGE")),
            commands.Command.status.in_(commands.TRACKED),
        ).limit(1))
        if unresolved:
            raise ValueError("仍有待核对的策略委托")
        if previous:
            venue_model.retire(session, previous)
            previous.end_equity, previous.ended_at = equity, now
            session.flush()
        session.add(
            Period(environment=environment, strategy=strategy, actor_id=actor, started_at=now, start_equity=equity)
        )


def switch_history(environment):
    """Use the outgoing settlement: enabling trading can later reset the incoming baseline."""
    with commands.scope(environment) as session:
        periods = session.execute(
            select(Period.id, Period.strategy, Period.ended_at, Period.end_equity)
            .where(Period.environment == environment)
            .order_by(Period.id)
        )
        return [
            {
                "id": current.id,
                "time": utc_isoformat(previous.ended_at),
                "equity": str(previous.end_equity),
                "from_name": CATALOG.get(previous.strategy, {}).get("name", previous.strategy),
                "to_name": CATALOG.get(current.strategy, {}).get("name", current.strategy),
            }
            for previous, current in pairwise(periods)
            if previous.strategy != current.strategy
            and previous.ended_at is not None
            and previous.end_equity is not None
        ]


def overview():
    with paper_trade.session_scope() as session:
        items = {
            k: dict(
                v,
                key=k,
                selectable=k in ACTIVE_CATALOG,
                parameters=config(k),
                metadata=strategy_metadata(k),
                rules=strategy_rules(k),
                periods=[],
                paper=None,
                live=None,
            )
            for k, v in {**ACTIVE_CATALOG, **CATALOG}.items()
        }
        selected = {"paper": None, "live": None}
        for r in session.scalars(select(Period).order_by(Period.id.desc())):
            if r.strategy not in items:
                continue
            item = items[r.strategy]
            pnl = None if r.ended_at is None else settled_profit(session, r)
            item["periods"].append(dict(environment=r.environment, start=r.started_at, end=r.ended_at, profit=pnl,
                                        start_equity=r.start_equity, end_equity=r.end_equity))
            if r.ended_at is None:
                selected[r.environment] = r.strategy
            elif pnl is not None:
                item[r.environment] = (item[r.environment] or Decimal(0)) + pnl
        visible = [item for k, item in items.items() if item["selectable"] or k in selected.values()]
        return {"items": visible, "selected": selected, "interval_seconds": INTERVAL_SECONDS}
