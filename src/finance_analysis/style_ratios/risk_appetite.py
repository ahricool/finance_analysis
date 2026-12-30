"""Pure session-aligned calculations. None always occupies its original session."""

from bisect import bisect_right
from math import fsum, isfinite, log, sqrt, tanh

from .rotation_config import RISK


def ratio(a, b):
    if a and b and a > 0 and b > 0:
        value = a / b
        if isfinite(value) and value > 0:
            return value
    return None


def change(series, i, n=20):
    value = ratio(series[i], series[i - n]) if i >= n else None
    return value - 1 if value else None


def component(q, direction):
    returns = []
    streak = 0
    for i, value in enumerate(q):
        streak = streak + 1 if value else 0
        score = None
        reason = "gap" if not value else "history"
        if streak >= RISK.volatility + 2:
            # Exclude today's return. The last 60 observations require 61 prior prices.
            sample = returns[-RISK.volatility :]
            mean = fsum(sample) / len(sample)
            sigma = max(sqrt(fsum((r - mean) ** 2 for r in sample) / (len(sample) - 1)), RISK.floor)
            z = direction * fsum(w * (log(value) - log(q[i - h])) / (sigma * sqrt(h)) for h, w in RISK.trends)
            score = 50 + 50 * tanh(z / RISK.scale)
            reason = None
        returns.append(log(value) - log(q[i - 1]) if streak > 1 else None)
        yield dict(score=score, change20=change(q, i), change60=change(q, i, 60), reason=reason)


def aggregate(weights, rows):
    valid = tuple(i for i, row in enumerate(rows) if row["score"] is not None)
    coverage = sum(weights[i] for i in valid)
    reason = "coverage" if coverage < RISK.minimum_pct else "count" if len(valid) < RISK.minimum_count else None
    for i, row in enumerate(rows):
        weight = None if reason else weights[i] / coverage if i in valid else 0
        row.update(effective=weight, contribution=weight * (row["score"] - 50) if weight else None)
    # Algebraically 50 + sum(contributions). Divide once so exact band edges
    # are not pushed into the lower band by separately normalized weights.
    score = None if reason else fsum(weights[i] * rows[i]["score"] for i in valid) / coverage
    states = ("strong_defense", "defense", "neutral", "attack", "strong_attack")
    return (
        dict(
            score=score,
            state=states[bisect_right(RISK.boundaries, score)] if score is not None else None,
            coverage=coverage / 100,
            count=len(valid),
            reason=reason,
        ),
        valid,
    )


def composite(weights, series):
    history, members = [], []
    for i, rows in enumerate(zip(*series, strict=True)):
        day, valid = aggregate(weights, rows)
        for n in RISK.changes:
            before = history[i - n]["score"] if i >= n else None
            day[f"delta{n}"] = day["score"] - before if day["score"] is not None and before is not None else None
            day[f"changed{n}"] = valid != members[i - n] if i >= n else None
        for j, row in enumerate(rows):
            row.update(delta5=None, weight_delta=None)
            if day["delta5"] is not None:
                old = series[j][i - 5]
                row.update(
                    delta5=(row["contribution"] or 0) - (old["contribution"] or 0),
                    weight_delta=row["effective"] - old["effective"],
                )
        history.append(day)
        members.append(valid)
    return history
