"""Theory advances only on the session after confirmation, independently of ETF availability."""

from .indicators import bounds

ACTIONS = {"A": "转入 A", "B": "转入 B", "start": "开始定投 A", "stop": "停投", "half": "减半 A"}


def candidates(rule, side, lo, hi, stop):
    if rule == "staged":
        return {
            None: [("start", lo, False)],
            "B": [("start", lo, False)],
            "start": [("stop", stop, True)],
            "stop": [("half", hi, True)],
            "half": [("B", hi, False)],
        }[side]
    up = rule in ("momentum", "trend")
    options = [("B" if up else "A", lo, False), ("A" if up else "B", hi, True)]
    return [o for o in options if o[0] != side]


def signals(points, rule, cfg, next_day=None):
    days = cfg["confirm"]
    counts = {}
    events = []
    side = pending = None
    rows = []
    for i, p in enumerate(points):
        if pending:
            side = pending
            pending = None
        lo, hi = bounds(p, rule, cfg)
        r = p["ratio"]
        ready = r is not None and lo is not None
        options = candidates(rule, side, lo, hi, cfg.get("stop"))
        if rule == "staged" and side == "start":
            options.append(("half", hi, True))
        for action, line, above in options:
            hit = ready and (r > line if above else r < line)
            counts[action] = min(days, counts.get(action, 0) + 1) if hit else 0
        choices = options[:1] if rule == "staged" else options
        action, line, above = min(choices, key=lambda o: (-counts[o[0]], abs(o[1] - r) if ready else 0))
        progress = counts[action]
        reason = f"{'高于' if above else '低于'} {line:.6g}" if ready else "历史不足或交易日缺口"
        if progress == days:
            pending = action
            planned = points[i + 1]["day"] if i + 1 < len(points) else next_day
            events.append(
                dict(
                    day=p["day"],
                    planned=planned,
                    executed=None,
                    action=action,
                    ratio=r,
                    lower=lo,
                    upper=hi,
                    reason=f"连续 {days} 日{reason}",
                    status="待执行",
                )
            )
            carry = counts.get("half", 0) if action == "stop" else 0
            counts = {"half": carry}
        stage = "缺数" if not ready else "待执行" if pending else "确认中" if progress else "观察"
        rows.append(
            dict(
                **p,
                lower=lo,
                upper=hi,
                stage=stage,
                side=side,
                direction=action if ready else None,
                progress=progress,
                remaining=days - progress,
                reason=reason,
                line=line,
                distance=line - r if ready else None,
                distance_pct=line / r - 1 if ready else None,
            )
        )
    return rows, events
