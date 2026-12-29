"""Windows are strictly left-closed, right-open on exchange sessions."""

from bisect import bisect_left, bisect_right, insort
from math import fsum, isfinite


def quantile(sorted_values, q):
    rank = (len(sorted_values) - 1) * q
    i = int(rank)
    return sorted_values[i] + (rank - i) * (sorted_values[i + 1] - sorted_values[i])


def indicators(days, a, b):
    anchor = None
    history = []
    windows = {n: [] for n in (252, 756, 1260)}
    points = []
    for day in days:
        x, y = a.get(day), b.get(day)
        ratio = x / y if all(v is not None and isfinite(v) and v > 0 for v in (x, y)) else None
        raw = ratio
        if ratio:
            anchor = anchor or ratio
            ratio /= anchor
        row = dict(day=str(day), a=x, b=y, raw=raw, ratio=ratio)
        for n in (1, 5, 20, 60):
            before = history[-n] if len(history) >= n else None
            row[f"change{n}"] = ratio / before - 1 if ratio and before else None
        for n in (20, 60, 120, 250):
            line = history[-n:]
            row[f"ma{n}"] = fsum(line) / n if len(line) == n and None not in line else None
        for q in (20, 50, 80):
            row[f"p{q}"] = quantile(windows[252], q / 100) if len(windows[252]) == 252 else None
        for n, window in windows.items():
            row[f"rank{n // 252}"] = bisect_right(window, ratio) / n if ratio and len(window) == n else None
            if len(history) >= n and history[-n]:
                window.pop(bisect_left(window, history[-n]))
            if ratio:
                insort(window, ratio)
        history.append(ratio)
        points.append(row)
    return points


def bounds(row, rule, cfg):
    if rule in ("staged", "fixed"):
        return cfg["lower"], cfg["upper"]
    if rule == "trend":
        ma = row["ma120"]
        return (ma * 0.98, ma * 1.02) if ma else (None, None)
    return row["p20"], row["p80"]
