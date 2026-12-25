"""Closed-minute lifecycle of a shared, assumed position after an opportunity alert."""

from datetime import datetime, timedelta

from .alert_window import Minute, context_24h, pack_history, recovery_history, replay_candles
from .rules import policy


def alert_candidates(opportunities):
    """Only newly confirmed events from this closed minute, including non-primary shapes."""
    if not opportunities or opportunities["reference"]:
        return []
    at = opportunities["as_of"]
    candidates = []
    for branch in opportunities["branches"]:
        if branch.get("superseded_by") or branch.get("breakout_rejection"):
            continue
        if branch["status"] == "confirmed" and branch.get("confirmed_at") == at:
            candidates.append(branch)
    return candidates


def observation(opportunities, bars, trend, windows, *, minutes: list[Minute], structure=None):
    end = datetime.fromisoformat(opportunities["as_of"])
    if not minutes or minutes[-1][0] * 60 != end.timestamp():
        return None
    candles = [[opportunities["as_of"], *minutes[-1][1:]]]
    if not opportunities["reference"] and policy().recovery_enabled:
        local = [b for b in opportunities["branches"] if b["kind"] != "trend_recovery"]
        opportunities = {**opportunities, "branches": local + recovery_history(minutes)}
    candidates = alert_candidates(opportunities)
    # Freeze summary fields from the very same close as the signals, never a later cache snapshot.
    context = {}
    if candidates:
        if structure is None:
            from .structure import calculate_structure
            structure = calculate_structure(bars, opening=bars[0].bar_time)
        context = {
            "context_24h": context_24h(minutes),
            "structure": {k: structure.get(k) for k in ("kind", "phase", "oversold", "reference")},
            "summary": {k: trend.get(k) for k in ("score", "direction", "state")},
            "windows": [{k: w.get(k) for k in ("minutes", "score", "direction", "data_status")} for w in windows],
        }
    return {
        **context,
        "at": opportunities["as_of"],
        "trend": trend["direction"] if all(w["data_status"] == "ready" for w in windows) else None,
        "candles": candles,
        "history_24h": pack_history(minutes),
        "signals": [{k: branch.get(k) for k in (
            "structure_id", "kind", "direction", "status", "trigger", "invalidation",
            "quality_score", "confirmed_at", "expires_at",
        )} for branch in candidates],
    }


def protect(position, sample, since):
    """Replay late bars against the stop in force before each close.

    Retain only changes. A revision cannot relax a previously published stop,
    and a ratchet at a later close must never apply to an earlier low or high.
    """
    sign = 1 if position["direction"] == "bullish" else -1
    changes = dict(position.get("stop_history") or [(since, position["stop"])])
    start = min(changes)
    stop = changes[start]
    candles = {at: (low, high, close) for at, low, high, close in replay_candles(sample, start) if at > start}
    cutoff = (datetime.fromisoformat(sample["at"]) - timedelta(days=1)).isoformat()
    history = [(start, stop)]
    for at in sorted(changes.keys() | candles.keys()):
        if at in candles:
            low, high, close = candles[at]
            extreme = low if sign == 1 else high
            if sign * (extreme - stop) <= 0:
                return {"reason": "触及保护位", "at": at, "stop": stop}
            if sign * (close - position["entry"]) >= position["risk"]:
                tighter = close - sign * position["risk"]
                if sign * (tighter - stop) > 0:
                    stop = tighter
        if at in changes and sign * (changes[at] - stop) > 0:
            stop = changes[at]
        if at <= cutoff:
            history = [(at, stop)]
        elif history[-1][1] != stop:
            history.append((at, stop))
    position.update(stop=stop, stop_history=history)
    return None


def open_position(direction, signals, close, at):
    stops = [s["invalidation"] for s in signals]
    if direction == "bullish":
        stop = min((level for level in stops if level < close), default=None)
    else:
        stop = max((level for level in stops if level > close), default=None)
    if stop is None:
        return None
    return {"direction": direction, "entry": close, "opened_at": at, "stop": stop,
            "risk": abs(close - stop), "structures": {}, "non_aligned_bars": 0}


TREND_EXITS = {"neutral": "趋势转震荡", "conflict": "趋势转分歧", "bullish": "趋势转多", "bearish": "趋势转空"}
OPPOSITE_TREND = {"bullish": "bearish", "bearish": "bullish"}
NON_ALIGNED_EXIT_BARS = 3


def transition(previous, sample):
    """Return updated state and at most one combined tracking event per symbol/minute."""
    previous = previous or {}
    at = sample["at"]
    since = previous.get("as_of") or ""
    last_event = previous.get("last_event") or {}
    # A quote can recover after the risk-only reading for this same closed candle.
    same_event = last_event if last_event.get("at") == at else {}
    already_sent = previous.get("notified_at") == at or bool(same_event.get("signals"))
    same_open = (previous.get("position") or {}).get("opened_at") == at
    if at < since or same_open or (at == since and not previous.get("position")
                                  and (already_sent or not sample["signals"])):
        return previous, None
    position = previous.get("position")
    if position:
        position = {**position, "structures": dict(position["structures"])}
    # A risk-only reading may already have retired the position on this close.
    # Carry its exit into the later signal without reopening against risk priority.
    prior_exit = same_event.get("exit")
    prior_direction = position["direction"] if position else (prior_exit or {}).get("direction")
    close = sample["candles"][-1][3]
    trend = sample["trend"]
    retired = {key: end for key, end in previous.get("retired", {}).items() if end > at}
    # A corrected historical candle can move a replayed confirmation to a later minute.
    # Remember stages by structure until expiry, independently of the current position.
    seen = {key: end for key, end in previous.get("seen", {}).items() if end > at}
    signals = []
    for signal in (() if already_sent else sample["signals"]):
        identity = signal["structure_id"]
        stage = f"{identity}:{signal['status']}"
        if stage in seen or signal["expires_at"] <= at:
            continue
        signals.append(signal)
        seen[stage] = signal["expires_at"]
        seen[f"{identity}:confirmed"] = signal["expires_at"]
    active = [s for s in signals if s["structure_id"] not in retired]
    directions = {s["direction"] for s in active}
    conflict = len(directions) > 1
    exit_event = prior_exit
    if position:
        exit_event = protect(position, sample, since)
        reasons = [exit_event["reason"]] if exit_event else []
        if conflict:
            reasons.append("同分钟多空形态冲突")
        elif directions - {prior_direction}:
            reasons.append("出现反向形态")
        # Opposite trend ends tracking immediately; neutral/conflict must persist for
        # NON_ALIGNED_EXIT_BARS consecutive closed minutes so entries during a neutral
        # background are not immediately terminated on the very next bar.
        if trend == OPPOSITE_TREND[prior_direction]:
            reasons.append(TREND_EXITS[trend])
        elif trend in {"neutral", "conflict"}:
            if at > since:
                position["non_aligned_bars"] = int(position.get("non_aligned_bars", 0)) + 1
            if int(position.get("non_aligned_bars", 0)) >= NON_ALIGNED_EXIT_BARS:
                reasons.append(TREND_EXITS[trend])
        elif trend == prior_direction:
            position["non_aligned_bars"] = 0
        if reasons:
            exit_event = {**(exit_event or {"at": at}), "reason": "、".join(reasons), "direction": prior_direction}
            exit_event.update(entry=position["entry"], opened_at=position["opened_at"])
            retired.update(position["structures"])
            position = None

    action = None
    newly_opened = False
    if conflict:
        action = "多空冲突，观察"
    elif active:
        direction = active[0]["direction"]
        if exit_event and (direction == prior_direction or trend in {"neutral", "conflict"}):
            action = "风险优先，观察"
        elif position:
            action = "继续跟踪"
        elif trend == OPPOSITE_TREND[direction]:
            action = "逆势形态，观察"
        else:
            position = open_position(direction, active, close, at)
            newly_opened = position is not None
            action = "开始跟踪" if position else "已越过失效位，观察"
    elif signals:
        action = "旧形态延伸，维持现状"

    if position:
        for s in active:
            position["structures"][s["structure_id"]] = s["expires_at"]
            if not newly_opened:
                stop = s["invalidation"]
                if position["direction"] == "bullish" and position["stop"] < stop < close:
                    position["stop"] = stop
                if position["direction"] == "bearish" and close < stop < position["stop"]:
                    position["stop"] = stop
        history = position.setdefault("stop_history", [])
        if not history or history[-1][1] != position["stop"]:
            history.append((at, position["stop"]))
        position["structures"] = {key: end for key, end in position["structures"].items() if end > at}
    elif signals:
        retired.update({s["structure_id"]: s["expires_at"] for s in signals})

    state = {"as_of": at, "notified_at": at if signals or already_sent else previous.get("notified_at"),
             "position": position, "seen": seen, "retired": retired,
             "last_event": previous.get("last_event"), "last_exit": exit_event or previous.get("last_exit")}
    if not signals and not exit_event:
        return state, None
    event = {"at": at, "action": action, "exit": exit_event, "signals": signals, "price": close}
    state["last_event"] = event
    return state, event
