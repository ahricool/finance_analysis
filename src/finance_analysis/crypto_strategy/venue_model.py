"""Detach a venue's decision state after a manual exit without changing the public simulation."""

import logging
from copy import deepcopy
from decimal import Decimal as D

from sqlalchemy import delete, select

from finance_analysis.crypto_strategy import soxl_sqbox
from finance_analysis.crypto_strategy.catalog import DUAL_ALPHA_BETA, SOXL_SQBOX
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationFunding, SimulationTrade
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod

logger = logging.getLogger(__name__)


def key(period):
    return f"venue:{period.id}"


def account_for(session, period):
    return session.get(SimulationAccount, key(period)) or session.get(SimulationAccount, period.strategy)


def _copy(row, **overrides):
    return type(row)(**{c.name: deepcopy(getattr(row, c.name)) for c in row.__table__.columns
                        if c.name != "id" and c.name not in overrides}, **overrides)


def release(session, period, exits):
    """Caller holds the control lock. Consume each confirmed exit at most once, including after restart."""
    if not exits:
        return
    ledger = key(period)
    account = session.get(SimulationAccount, ledger, with_for_update=True)
    if not account:
        source = session.get(SimulationAccount, period.strategy, with_for_update=True)
        if not source or not source.allocation:
            return
        account = _copy(source, strategy=ledger)
        session.add(account)
        session.flush()
        # Copy recent exits too, to preserve cooldowns and quote watermarks.
        for trade in session.scalars(select(SimulationTrade).where(
            SimulationTrade.strategy == period.strategy,
            (SimulationTrade.closed.is_(None)) | (SimulationTrade.closed >= source.evaluated - 7 * 86400_000),
        ).order_by(SimulationTrade.id)):
            session.add(_copy(trade, strategy=ledger))
        session.flush()
    allocation = deepcopy(account.allocation)
    consumed = allocation.setdefault("manual_exits", {})
    state = deepcopy(account.signal_state or {})
    for symbol, row in exits.items():
        if consumed.get(symbol, -1) >= row.timestamp:
            continue
        price = D(str(row.payload["price"]))
        if not price.is_finite() or price <= 0:
            raise ValueError("无效的手动平仓成交价")
        consumed[symbol] = row.timestamp
        removed = False
        for trade in session.scalars(select(SimulationTrade).where(
            SimulationTrade.strategy == ledger, SimulationTrade.symbol == symbol, SimulationTrade.closed.is_(None),
        )):
            if trade.opened <= row.timestamp:
                removed = True
                trade.closed, trade.exit, trade.reason = row.timestamp, price, "MANUAL_EXIT"
                trade.profit = trade.quantity * (price - trade.entry)
                account.realized += trade.profit
                if period.strategy == SOXL_SQBOX:
                    state = soxl_sqbox.settle_external_close(state, trade, price)
        if period.strategy == DUAL_ALPHA_BETA:
            for sleeve in state.get("sleeves", {}).values():
                pos = sleeve["positions"].get(symbol)
                if pos and pos["opened"] <= row.timestamp:
                    removed = True
                    sleeve["positions"].pop(symbol)
                    pnl = D(pos["qty"]) * (price - D(pos["entry"]))
                    sleeve["realized"] = str(D(sleeve["realized"]) + pnl)
        for prefix in ("", "flexible_"):
            targets = allocation.get(prefix + "targets", {})
            target = targets.get(symbol, {})
            if removed or (target.get("qty_revision") or allocation["revision"]) <= row.timestamp:
                targets.pop(symbol, None)
                allocation.get(prefix + "quantities", {}).pop(symbol, None)
    account.allocation, account.signal_state = allocation, state


def advance_detached(session, strategy, snapshots, now):
    from finance_analysis.crypto_strategy.simulation import advance_portfolio, publish_allocation

    # One normal transaction per strategy. Never publish private decisions to the simulation or another venue.
    for period in session.scalars(select(CryptoStrategyPeriod).where(
        CryptoStrategyPeriod.strategy == strategy, CryptoStrategyPeriod.ended_at.is_(None),
    )):
        ledger = key(period)
        if session.get(SimulationAccount, ledger) is None:
            continue
        try:
            # A failed private decision must not roll back the public simulation or the other venue.
            with session.begin_nested():
                if session.get(SimulationAccount, ledger, with_for_update=True) is not None:
                    advance_portfolio(session, strategy, snapshots, now, ledger=ledger)
                    publish_allocation(session, strategy, now, ledger=ledger)
        except Exception:
            logger.exception("Venue decision failed for period %s", period.id)


def retire(session, period):
    ledger = key(period)
    if session.get(SimulationAccount, ledger, with_for_update=True):
        for model in (SimulationTrade, SimulationFunding, SimulationAccount):
            session.execute(delete(model).where(model.strategy == ledger))
