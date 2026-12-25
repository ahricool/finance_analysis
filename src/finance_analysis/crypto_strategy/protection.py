"""Shared fixed/flexible scale-out and monotone price protection."""

from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.paper_trade.strategy import D, MINUTE
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa

from .catalog import (
    EVOLUTION,
    EVOLUTION_GIVEBACK,
    CORR_SWING,
    GIVEBACK,
    TP,
    TP_FRACTION,
    TRADFI,
    TURTLE,
    TURTLE_TRAIL,
    config,
)


def protected(profile, stage=0):
    return stage >= 1 or profile.get("stage", 0) >= 1 or bool(profile.get("tp1_done"))


def partial_price(strategy, side, entry, risk, peak):
    trigger, lock = TP[strategy]
    price = entry + side * D(trigger) * risk
    if side * (peak - price) >= 0:
        return price, entry + side * D(lock) * risk
    return None


def scale_out(session, account, trade, profile, price, now, quote_time):
    fraction = D(TP_FRACTION)
    quantity = trade.quantity * fraction
    profit = quantity * (price - trade.entry)
    session.add(
        SimulationTrade(
            strategy=account.strategy,
            symbol=trade.symbol,
            opened=trade.opened,
            entry=trade.entry,
            quantity=quantity,
            closed=now,
            exit=price,
            reason="PARTIAL_TP1",
            profit=profit,
            performance=trade.performance,
            profile=dict(profile, exit_quote_time=quote_time),
            stage=trade.stage,
        )
    )
    trade.quantity -= quantity
    account.realized += profit
    if "flex_units" in profile:
        profile["flex_units"] = str(D(profile["flex_units"]) * (1 - fraction))
    profile.update(tp1_done=True, tp1_time=now, tp1_price=str(price))


def observations(snap, opened, profile, now, quote):
    """Each completed post-fill minute once, followed by the latest validated mark."""
    last = max(opened - 1, int(profile.get("peak_bar", -1)))
    bars = (
        fa.parse_candle(row)
        for row in snap.get("bars") or ()
        if isinstance(row, dict)
        and row.get("closed")
        and isinstance(row.get("timestamp"), int)
        and last < row["timestamp"] <= now - MINUTE
    )
    for bar in sorted((b for b in bars if b), key=lambda b: b[0]):
        if last < bar[0] <= now - MINUTE and bar[6] > 0:
            last = bar[0]
            profile["peak_bar"] = last
            yield True, last, D(bar[1]), D(bar[2]), D(bar[3])
    if quote:
        mark = D(quote["price"])
        yield False, int(quote["timestamp"]), mark, mark, mark


def monitor(session, account, trade, strategy, snap, quote, now, levels=None):
    """Check the old stop before touching the favorable extreme. Never replay a tick stop into its own bar."""
    p = dict(trade.profile)
    p.pop("meso_ext", None)
    side = 1 if trade.quantity > 0 else -1
    entry = D(p.get("anchor", trade.entry))
    risk = D(p["entry_r"]) if strategy == TURTLE else entry * D(p["r_unit"])
    stop = D(p["stop_price"]) if p.get("stop_price") else fa.candidate_stop_price(p, trade.stage, entry, trade.quantity)
    peak = D(p.get("peak_price", entry))

    def tighter(value):
        return fa.tighten_stop_price(stop, value, side)

    cap = entry * (1 - side * D(config(strategy)["max_stop"])) if strategy in (TRADFI, CORR_SWING, *EVOLUTION) else None
    if cap is not None:
        stop = tighter(cap)
    stall = EVOLUTION.get(strategy, {}).get("stall")
    for bar, stamp, opening, high, low in observations(snap, trade.opened, p, now, quote):
        active = D(p.get("bar_stop", stop)) if bar else stop
        if bar and cap is not None:
            active = fa.tighten_stop_price(active, cap, side)
        if levels and stamp >= levels[0]:
            stop = tighter(levels[1].trail(side))
            active = fa.tighten_stop_price(active, levels[1].trail(side), side)
        adverse = low if side > 0 else high
        stalled = (
            stall and trade.stage == 0 and stamp >= trade.opened + stall * MINUTE
            and side * (opening - entry) < D(EVOLUTION[strategy]["stall_r"]) * risk
        )
        if stalled or side * (adverse - active) <= 0:
            price = min(opening, active) if side > 0 else max(opening, active)
            trade.closed, trade.exit = now, opening if stalled else price
            trade.reason = (
                "CHANNEL_STOP" if strategy == TURTLE else ("INITIAL_STOP", "RATCHET_LOCK", "RATCHET_TRAIL")[trade.stage]
            )
            if stalled:
                trade.reason = "STALL_EXIT"
            trade.profit = trade.quantity * (trade.exit - trade.entry)
            account.realized += trade.profit
            p.update(exit_quote_time=stamp, stop_price=str(stop))
            trade.profile = p
            return True
        if not bar and p.get("tick_minute") != stamp // MINUTE:
            p.update(tick_minute=stamp // MINUTE, bar_stop=str(stop))
        peak = max(peak, high) if side > 0 else min(peak, low)
        gain = side * (peak - entry) / risk
        if strategy in TP and not p.get("tp1_done"):
            partial = partial_price(strategy, side, entry, risk, peak)
            if partial:
                price, lock = partial
                scale_out(session, account, trade, p, price, now, stamp + MINUTE - 1 if bar else stamp)
                trade.stage = max(trade.stage, 1)
                stop = tighter(lock)
        if strategy == TURTLE:
            start, width, slope, floor = map(D, TURTLE_TRAIL)
            if gain >= start:
                stop = tighter(peak - side * max(floor, width - slope * (gain - start)) * risk)
                trade.stage = 2
        else:
            if gain * risk >= entry * D(p["tier1_trigger"]):
                stop = tighter(entry * (1 + side * D(p["tier1_lock"])))
                trade.stage = max(trade.stage, 1)
            if gain * risk >= entry * D(p["tier2_trigger"]):
                climax = False
                if strategy == CORR_SWING:
                    end = stamp + MINUTE if bar else stamp // MINUTE * MINUTE
                    extension = fa.trailing_meso_extension(snap.get("bars") or [], end)
                    climax = extension is not None and extension >= 3.2
                stop = tighter(peak - side * entry * D(p["trail_dist"]) * (D(".7") if climax else 1))
                trade.stage = 2
            trigger, giveback, minimum = map(D, EVOLUTION_GIVEBACK if strategy in EVOLUTION else GIVEBACK)
            if strategy in (CORR_SWING, *EVOLUTION) and gain >= trigger:
                stop = tighter(entry + side * max(minimum, (1 - giveback) * gain) * risk)
                trade.stage = 2
        if bar:
            p["bar_stop"] = str(stop)
    trade.profile = dict(p, stop_price=str(stop), peak_price=str(peak))
    return False
