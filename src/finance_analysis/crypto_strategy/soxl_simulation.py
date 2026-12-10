"""Project the shared P11 decision onto the transactional simulation ledger."""
from dataclasses import asdict

from finance_analysis.crypto_strategy.soxl_micro_flag import KEY, SYMBOL, State, evaluate_step
from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.paper_trade.strategy import D, MINUTE


def advance(session, account, snapshot, quote, trade, equity, now, tradable):
    state = State(**(account.signal_state or {}))
    minute = now // MINUTE * MINUTE
    price = D(quote["price"]) if quote and int(quote["timestamp"]) >= minute else None
    rows = {r["timestamp"]: r for r in snapshot.get("bars", ())}
    decision = evaluate_step(state, rows, now, price, snapshot.get("rth_context"))
    if decision.reason == "MICRO_FLAG":
        if equity <= 0 or not tradable(session, SYMBOL):
            return
        trade = SimulationTrade(strategy=KEY, symbol=SYMBOL, opened=now, entry=price,
                                quantity=decision.target_weight * equity / price, stage=0)
        session.add(trade)
    state = decision.state
    if trade is not None:
        profile = dict(trade.profile or {})
        if quote:
            profile.update(mark_price=str(quote["price"]), mark_time=int(quote["timestamp"]))
        profile.update(stop_price=state.stop, daily_atr_pct=state.atr)
        trade.profile, trade.stage = profile, state.stage
        if decision.reason and not decision.target_weight:
            trade.closed, trade.exit, trade.reason = now, decision.fill, decision.reason
            trade.profit = trade.quantity * (trade.exit - trade.entry)
            account.realized += trade.profit
    account.decision = state.checked or None
    account.signal_state = asdict(state)
    account.status = state.pending_exit or ("RUNNING" if state.phase == "WAITING" else state.phase)
