"""Closed-minute lifecycle of a shared, assumed position after an opportunity alert."""

from datetime import timedelta

from .analysis_window import observed


def alert_candidates(opportunities):
    """Only new events from this closed minute, including non-primary shapes."""
    if not opportunities or opportunities["reference"]:
        return []
    at = opportunities["as_of"]
    candidates = []
    for branch in opportunities["branches"]:
        if branch.get("superseded_by") or branch.get("breakout_rejection"):
            continue
        event_at = {"confirmed": branch.get("confirmed_at"), "extended": branch.get("extended_at")}
        if branch["status"] in event_at and event_at[branch["status"]] == at:
            candidates.append(branch)
    return candidates


def observation(opportunities, bars, trend, windows):
    valid = [b for b in bars if b.is_valid() and b.confirmed and not b.partial and not b.sampled and observed(b)]
    if not valid or valid[-1].bar_time != bars[-1].bar_time:
        return None
    # Carry observed extremes for protection checks after a restart or a missed update.
    candles = [[(b.bar_time + timedelta(minutes=1)).isoformat(), float(b.low), float(b.high), float(b.close)]
               for b in valid]
    return {
        "at": opportunities["as_of"],
        "trend": trend["direction"] if all(w["data_status"] == "ready" for w in windows) else None,
        "candles": candles,
        "signals": [{k: branch.get(k) for k in (
            "structure_id", "kind", "direction", "status", "trigger", "invalidation",
            "quality_score", "breakout_alert_score", "breakout_alert_context", "breakout_alert_reason",
            "confirmed_at", "expires_at",
        )} for branch in alert_candidates(opportunities)],
    }


def protect(position, candles, since):
    """Apply the preceding close's stop before ratcheting it using the new close."""
    sign = 1 if position["direction"] == "bullish" else -1
    for at, low, high, close in candles:
        if at <= since:
            continue
        extreme = low if sign == 1 else high
        stop = position["stop"]
        if sign * (extreme - stop) <= 0:
            return {"reason": "触及保护位", "at": at, "stop": stop}
        if sign * (close - position["entry"]) >= position["risk"]:
            tighter = close - sign * position["risk"]
            if sign * (tighter - stop) > 0:
                position["stop"] = tighter
    return None


def open_position(direction, signals, close, at):
    stops = [s["invalidation"] for s in signals]
    if direction == "bullish":
        stop = max((level for level in stops if level < close), default=None)
    else:
        stop = min((level for level in stops if level > close), default=None)
    if stop is None:
        return None
    return {"direction": direction, "entry": close, "opened_at": at, "stop": stop,
            "risk": abs(close - stop), "structures": {}}


TREND_EXITS = {"neutral": "趋势转震荡", "conflict": "趋势转分歧", "bullish": "趋势转多", "bearish": "趋势转空"}


def transition(previous, sample):
    """Return updated state and at most one combined tracking event per symbol/minute."""
    previous = previous or {}
    at = sample["at"]
    since = previous.get("as_of", "")
    last_event = previous.get("last_event") or {}
    # A quote can recover after the risk-only reading for this same closed candle.
    if at < since or (at == since and (last_event.get("at") == at or not sample["signals"])):
        return previous, None
    position = previous.get("position")
    if position:
        position = {**position, "structures": dict(position["structures"])}
    prior_direction = position and position["direction"]
    close = sample["candles"][-1][3]
    trend = sample["trend"]
    retired = {key: end for key, end in previous.get("retired", {}).items() if end > at}
    # A corrected historical candle can move a replayed confirmation to a later minute.
    # Remember stages by structure until expiry, independently of the current position.
    seen = {key: end for key, end in previous.get("seen", {}).items() if end > at}
    signals = []
    for signal in sample["signals"]:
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
    exit_event = None
    if position:
        exit_event = protect(position, sample["candles"], since)
        reasons = [exit_event["reason"]] if exit_event else []
        if conflict:
            reasons.append("同分钟多空形态冲突")
        elif directions - {prior_direction}:
            reasons.append("出现反向形态")
        # The alert establishes the assumed direction, including entries made before trend warmup.
        if trend and trend != prior_direction:
            reasons.append(TREND_EXITS[trend])
        if reasons:
            exit_event = {**(exit_event or {"at": at}), "reason": "、".join(reasons), "direction": prior_direction}
            exit_event.update(entry=position["entry"], opened_at=position["opened_at"])
            retired.update(position["structures"])
            position = None

    action = None
    if conflict:
        action = "多空冲突，观察"
    elif active:
        direction = active[0]["direction"]
        if exit_event and (direction == prior_direction or trend in {"neutral", "conflict"}):
            action = "风险优先，观察"
        elif position:
            action = "继续跟踪"
        else:
            position = open_position(direction, active, close, at)
            action = "开始跟踪" if position else "已越过失效位，观察"
    elif signals:
        action = "旧形态延伸，维持现状"

    if position:
        for s in active:
            position["structures"][s["structure_id"]] = s["expires_at"]
            stop = s["invalidation"]
            if position["direction"] == "bullish" and position["stop"] < stop < close:
                position["stop"] = stop
            if position["direction"] == "bearish" and close < stop < position["stop"]:
                position["stop"] = stop
        position["structures"] = {key: end for key, end in position["structures"].items() if end > at}
    elif signals:
        retired.update({s["structure_id"]: s["expires_at"] for s in signals})

    state = {"as_of": at, "position": position, "seen": seen, "retired": retired,
             "last_event": previous.get("last_event"), "last_exit": exit_event or previous.get("last_exit")}
    if not signals and not exit_event:
        return state, None
    event = {"at": at, "action": action, "exit": exit_event, "signals": signals, "price": close}
    state["last_event"] = event
    return state, event
