"""SOXL P11 decisions for a single XNYS session. All timestamps are UTC milliseconds."""
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo

from finance_analysis.market_stream.session import session_bounds
from finance_analysis.paper_trade.strategy import D, MINUTE

SYMBOL = "SOXLUSDT"
KEY = "soxl_us_open_micro_flag_1x"
NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Parameters:
    min_imp: Decimal = D(".015")
    min_eff: Decimal = D(".45")
    min_gap_dir: Decimal = D("-.005")
    max_sl_pct: Decimal | None = D(".04")


DEFAULT = Parameters()


@lru_cache(maxsize=512)
def bounds(day):
    session = session_bounds("US", day)
    return tuple(int(t.timestamp() * 1000) for t in session) if session else None


def trading_day(stamp):
    return datetime.fromtimestamp(stamp / 1000, NY).date()


@dataclass(frozen=True)
class Candle:
    stamp: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    turnover: Decimal


def candle(row, opening):
    if row.get("closed") is not True:
        return None
    try:
        ts = int(row["timestamp"])
        o, h, l, c, v = (D(row[k]) for k in ("open", "high", "low", "close", "volume"))
        if ts % MINUTE or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0:
            return None
        # Trim only a detached wick, preserving a genuine leveraged opening body.
        if ts == opening:
            if h - max(o, c) > o * D(".08"):
                h = max(o, c)
            if min(o, c) - l > o * D(".08"):
                l = min(o, c)
        raw = row.get("turnover")
        if raw is None:
            raw = row.get("quote_volume")
        turnover = D(raw) if raw is not None else (h + l + c) * v / 3
        if turnover < 0 or (v == 0) != (turnover == 0):
            return None
        if ts == opening and not l * v <= turnover <= h * v:
            turnover = (h + l + c) * v / 3
        return Candle(ts, o, h, l, c, v, turnover)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None


@dataclass(frozen=True)
class Context:
    prev_close: Decimal
    atr_pct: Decimal


@dataclass(frozen=True)
class State:
    session: int = 0
    phase: str = "WAITING"
    side: int = 0
    checked: int = 0
    opened: int = 0
    entry: str = "0"
    atr: str = "0"
    stop: str = "0"
    stage: int = 0
    last_bar: int = 0
    pending_exit: str = ""
    partial_best: str = ""


@dataclass(frozen=True)
class Decision:
    state: State
    reason: str = ""
    fill: Decimal | None = None

    @property
    def target_weight(self):
        return self.state.side if self.state.phase == "ENTERED" and not self.state.pending_exit else 0


def opening_setup(rows, opening, end, ctx, cfg):
    """Replay only the visible prefix; a missed breakout cannot become a later entry."""
    path = volume = turnover = D(0)
    recent = []
    pullbacks = side = 0
    previous = anchor = None
    for ts in range(opening, end, MINUTE):
        bar = candle(rows.get(ts, {}), opening)
        if bar is None:
            return "WAITING_BARS", 0
        n = (ts - opening) // MINUTE
        if not bar.volume:
            if n < 12:
                return "DISQUALIFIED", 0
            # Require three actual consecutive traded minutes for the breakout boundary.
            recent = []
            continue
        if previous is None:
            previous = anchor = bar.open
        path += abs(bar.close - previous)
        previous = bar.close
        volume += bar.volume
        turnover += bar.turnover
        vwap = turnover / volume
        if n == 11:
            impulse = bar.close / anchor - 1
            side = 1 if impulse > 0 else -1
            if (abs(impulse) < cfg.min_imp or not path or abs(bar.close - anchor) < cfg.min_eff * path
                    or (bar.close - vwap) * side <= 0 or (anchor / ctx.prev_close - 1) * side < cfg.min_gap_dir):
                return "DISQUALIFIED", 0
        elif n >= 13:
            if (bar.close - vwap) * side < -D(".005") * vwap:
                return "INVALIDATED", 0
            body = (bar.close - bar.open) * side
            if body < 0:
                pullbacks += 1
            elif body > 0 and pullbacks >= 2 and len(recent) == 3 and (bar.close - vwap) * side > 0:
                level = max(b.high for b in recent) if side > 0 else min(b.low for b in recent)
                if (bar.close - level) * side > 0:
                    return ("READY", side) if ts + MINUTE == end else ("EXPIRED", 0)
        recent = [*recent[-2:], bar]
    return ("ARMED", side) if side else ("WAITING", 0)


def protect(state, bar):
    """Use the stop active at the start of the bar, including gap-through fills."""
    side, stop = state.side, D(state.stop)
    adverse, best = (bar.low, bar.high) if side > 0 else (bar.high, bar.low)
    if (adverse - stop) * side <= 0:
        price = min(stop, bar.open) if side > 0 else max(stop, bar.open)
        return _exit(state, "RATCHET_LOCK" if state.stage else "STOP_LOSS", price)
    return Decision(replace(_lock_profit(state, best), last_bar=bar.stamp))


def _lock_profit(state, best):
    side, entry, atr = state.side, D(state.entry), D(state.atr)
    mfe = side * (best / entry - 1)
    stage = 2 if mfe >= D("1.2") * atr else 1 if mfe >= D(".5") * atr else 0
    if stage <= state.stage:
        return state
    lock = D(".60") if stage == 2 else D(".08")
    return replace(state, stage=stage, stop=str(entry * (1 + side * lock * atr)))


def _exit(state, reason, price):
    if price is None:
        return Decision(replace(state, pending_exit=reason))
    return Decision(replace(state, phase="DONE", pending_exit=""), reason, price)


def evaluate_step(state, rows, now, price, ctx, cfg=DEFAULT):
    """rows indexed by minute open; price is a fresh tick at/after this minute's open, or None."""
    end = now // MINUTE * MINUTE
    session = bounds(trading_day(now))
    opening, closing = session or (0, 0)
    if state.phase == "ENTERED":
        if state.pending_exit:
            return _exit(state, state.pending_exit, price)
        if state.partial_best:
            if end > state.opened:
                state = replace(_lock_profit(state, D(state.partial_best)), partial_best="")
            elif price is not None and (price - D(state.partial_best)) * state.side > 0:
                state = replace(state, partial_best=str(price))
        # Catch up missed closed bars in order, never using a pre-fill extreme or post-EOD bar.
        held_close = bounds(trading_day(state.opened))[1] - 10 * MINUTE
        first = max(state.last_bar + MINUTE, ((state.opened + MINUTE - 1) // MINUTE) * MINUTE)
        for ts in range(first, min(end, held_close), MINUTE):
            bar = candle(rows.get(ts, {}), state.session)
            if bar and bar.volume:
                decision = protect(state, bar)
                if decision.reason:
                    return decision
                state = decision.state
        if price is not None and (price - D(state.stop)) * state.side <= 0:
            return _exit(state, "RATCHET_LOCK" if state.stage else "STOP_LOSS", price)
        if now >= held_close:
            return _exit(state, "EOD_CLOSE", price)
        return Decision(state)

    if state.session != opening:
        state = State(session=opening)
    if session and end >= min(opening + 90 * MINUTE, closing - 60 * MINUTE) and state.phase in {
        "ARMED", "READY", "WAITING", "WAITING_BARS", "WAITING_RTH_HISTORY",
    }:
        return Decision(replace(state, phase="EXPIRED"))
    if not session or end < opening + 12 * MINUTE:
        return Decision(state)
    if state.phase in {"DONE", "DISQUALIFIED", "INVALIDATED", "EXPIRED"}:
        return Decision(state)
    if ctx is None or ctx.prev_close <= 0 or ctx.atr_pct <= 0:
        return Decision(replace(state, phase="WAITING_RTH_HISTORY"))
    if state.checked != end or state.phase == "WAITING_BARS":
        phase, side = opening_setup(rows, opening, end, ctx, cfg)
        state = replace(state, checked=end, phase=phase, side=side)
    if state.phase != "READY" or price is None:
        return Decision(state)
    distance = D("1.2") * ctx.atr_pct
    if cfg.max_sl_pct is not None:
        distance = min(distance, cfg.max_sl_pct)
    return Decision(replace(state, phase="ENTERED", opened=now, entry=str(price), atr=str(ctx.atr_pct),
                            partial_best=str(price) if now % MINUTE else "",
                            stop=str(price * (1 - state.side * distance))), "MICRO_FLAG", price)
