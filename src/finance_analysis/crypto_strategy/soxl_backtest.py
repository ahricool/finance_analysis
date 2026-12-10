"""Replay chronological SOXL minute rows at their open, revealing OHLC only after close."""
from itertools import groupby

from finance_analysis.crypto_strategy.soxl_history import prior_context, session_summary
from finance_analysis.crypto_strategy.soxl_micro_flag import DEFAULT, SYMBOL, State, bounds, evaluate_step, trading_day
from finance_analysis.paper_trade.strategy import D, MINUTE


def run_backtest(bars_1m, daily_rth_atr=None, cfg=DEFAULT, *, fee_bps=0):
    """Optional date->Context mapping must describe only the preceding sessions."""
    state = State()
    trades, changes, summaries = [], [], {}
    gross = net = D(1)
    fee = D(fee_bps) / 10_000
    if fee < 0:
        raise ValueError("Expected a non-negative fee")
    previous_ts = -1
    for day, group in groupby(bars_1m, lambda row: trading_day(row["timestamp"])):
        rows = {}
        session = bounds(day)
        ctx = daily_rth_atr.get(day) if daily_rth_atr is not None else prior_context(day, summaries)
        for row in group:
            now = row["timestamp"]
            if now <= previous_ts or now % MINUTE:
                raise ValueError("Expected unique chronological 1m bars")
            previous_ts = now
            if row.get("symbol", SYMBOL) != SYMBOL:
                raise ValueError("Expected SOXLUSDT minutes")
            if row.get("closed") is not True:
                continue
            # A zero-volume minute has no executable opening print.
            price = D(row["open"]) if D(row["volume"]) > 0 else None
            if price is not None and price <= 0:
                raise ValueError("Expected a positive opening print")
            decision = evaluate_step(state, rows, now, price, ctx, cfg)
            if decision.reason or (state.stage != decision.state.stage and decision.target_weight) or (
                decision.state.pending_exit and not state.pending_exit
            ):
                changes.append((now, decision.target_weight, decision.state.stop, decision.reason))
            if decision.reason == "MICRO_FLAG":
                trades.append(dict(opened=now, side=decision.target_weight, entry=decision.fill))
            elif decision.reason:
                trade = trades[-1]
                ratio = decision.fill / trade["entry"]
                pnl = trade["side"] * (ratio - 1)
                gross *= 1 + pnl
                net *= 1 + pnl - fee * (1 + ratio)
                trade.update(closed=now, exit=decision.fill, reason=decision.reason)
            state = decision.state
            rows[now] = row
        if session and daily_rth_atr is None:
            summaries[day] = session_summary(day, rows.values())
    return dict(trades=trades, changes=changes, gross_return=gross - 1, net_return=net - 1, state=state)


if __name__ == "__main__":
    import argparse
    from dataclasses import asdict
    import json

    parser = argparse.ArgumentParser(description="Replay chronological closed SOXLUSDT 1m candles (JSON Lines)")
    parser.add_argument("minutes", help="UTF-8 JSONL in FA minute format")
    parser.add_argument("--fee-bps", type=D, default=0, help="taker fee per side, in basis points")
    args = parser.parse_args()
    with open(args.minutes, encoding="utf-8") as source:
        report = run_backtest((json.loads(line) for line in source if line.strip()), fee_bps=args.fee_bps)
    report["state"] = asdict(report["state"])
    print(json.dumps(report, default=str, ensure_ascii=False))
