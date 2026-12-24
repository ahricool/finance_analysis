"""Offline vectorized counterpart of FA's six rolling setups for continuous 1m panels.

Accept only complete UTC panels. Translate setup indices into FA thresholds, keep
first confirmation/extension only, then sample-check against the actual module.
"""

from pathlib import Path
import os

import numpy as np
import pandas as pd
from numba import njit

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/alert-research"
CACHE = Path(os.getenv("ALERT_CACHE", "/tmp/fa-alert-research"))
SOURCE = Path(
    os.getenv("ALERT_SOURCE", "/Volumes/Twinkle/code/finance_discovery/data/runs/2026-11-26-binance-perps/minutes")
)
SYMS = "BTC ETH SOL ZEC XAU XAG QQQ SOXL NVDA MU".split()
KINDS = "pivot_breakout midday_wave_breakout box_breakout box_retest trend_recovery trend_continuation".split()
CUTS = np.array(
    [pd.Timestamp(t, tz="UTC").value // 10**6 for t in ("2026-06-01", "2026-09-01", "2026-10-01", "2026-11-26")]
)
DAY = 1440


def load(sym):
    data = pd.read_parquet(
        SOURCE / (sym + "USDT.parquet"),
        columns=["ms", "open", "high", "low", "close", "quote"],
        filters=[("ms", ">=", int(CUTS[0] - 86400000)), ("ms", "<", int(CUTS[-1]))],
    )
    assert np.array_equal(data.ms.values, np.arange(CUTS[0] - 86400000, CUTS[-1], 60000))
    x = np.ascontiguousarray(data.iloc[:, 1:].values, dtype=float)
    assert np.isfinite(x).all() and (x[:, :4] > 0).all() and (x[:, 4] >= 0).all()
    assert (x[:, 1] >= np.maximum(x[:, 0], x[:, 3])).all() and (x[:, 2] <= np.minimum(x[:, 0], x[:, 3])).all()
    return data.ms.values, x


@njit(cache=True)
def window(x, i, n):
    """FA window_score on a contiguous time grid."""
    start = i - n + 1
    y0 = np.log(x[start, 0])
    net = np.log(x[i, 3]) - y0
    side = np.sign(net)
    total = squares = cov = tr = travel = largest = peak = adv = 0.0
    run = duration = 0
    prev = x[start, 0]
    for j in range(start, i + 1):
        _, h, l, c, _ = x[j]
        y = np.log(c) - y0
        distance = abs(np.log(c) - np.log(prev))
        travel += distance
        largest = max(largest, distance)
        tr += max(np.log(h / l), abs(np.log(h / prev)), abs(np.log(l / prev)))
        prev = c
        total += y
        squares += y * y
        cov += y * (j - start + 1 - n / 2)
        peak = max(peak, y * side)
        dd = peak - y * side
        adv = max(adv, dd)
        run = run + 1 if dd > 1e-10 else 0
        duration = max(duration, run)
    var = squares - total * total / (n + 1)
    r2 = min(1.0, cov * cov / (var * n * (n + 1) * (n + 2) / 12)) if var > 1e-18 else 0.0
    eff = min(1.0, abs(net) / travel) if travel > 1e-12 else 0.0
    scale = tr / np.sqrt(n)
    strength = abs(net) / scale if scale > 1e-12 else 0.0
    bad = adv / scale if scale > 1e-12 else 0.0
    smooth = 0.7 * (1 - min(1.0, bad)) + 0.3 * (1 - duration / n)
    value = (30 * r2 + 30 * eff + 25 * min(1.0, strength / 2) + 15 * smooth) * min(
        1.0, abs(net) / 0.0005, strength / 0.6
    )
    if (
        abs(net) < 0.0002
        or strength < 0.35
        or eff < 0.15
        or cov * side <= 0
        or (largest >= 0.6 * travel and (np.log(x[i, 3]) - np.log(x[i - 5, 3])) * side < abs(net) * 0.15)
    ):
        side = 0.0
        value = min(value, 35.0)
    return round(value, 2), side


@njit(cache=True)
def trend(x):
    out = np.zeros((len(x), 2))
    for i in range(59, len(x)):
        p, b = window(x, i, 15)
        q, m = window(x, i, 30)
        r, l = window(x, i, 60)
        val = (p * 0.3 + q * 0.45 + r * 0.25) * (0.4 + 0.6 * abs(0.3 * b + 0.45 * m + 0.25 * l))
        d = 0.0
        if m and (m == l or (b == m and l == 0)):
            d = m
            if b != m:
                val = min(val, 65.0)
        elif min(b, m, l) < 0 and max(b, m, l) > 0:
            val = min(val, 55.0)
        else:
            val = min(val, 35.0)
        out[i, 0] = round(val, 2)
        out[i, 1] = d
    return out


@njit(cache=True)
def metrics(logs, start, end):
    n = end - start
    total = squares = cov = path = 0.0
    for j in range(start, end):
        y = logs[j] - logs[start]
        total += y
        squares += y * y
        cov += y * (j - start - (n - 1) / 2)
        if j > start:
            path += abs(logs[j] - logs[j - 1])
    slope = cov / (n * (n * n - 1) / 12)
    var = squares - total * total / n
    return (
        slope,
        min(1.0, slope * cov / var) if var > 0 else 0.0,
        abs(logs[end - 1] - logs[start]) / path if path else 0.0,
    )


@njit(cache=True)
def touches(a, level, tolerance):
    ids = np.where(np.abs(a - level) <= tolerance)[0]
    return len(ids) >= 2 and ids[-1] - ids[0] >= 3


@njit(cache=True)
def seeds(x):
    # (start, kind, side, level, ATR, stop, structure quality, expiry)
    result = []
    c = x[:, 3]
    logs = np.log(c)
    tr = np.round(np.maximum(x[:, 1], np.roll(c, 1)) - np.minimum(x[:, 2], np.roll(c, 1)), 10)
    for side in (1, -1):
        edge = x[:, 1] if side == 1 else x[:, 2]
        opposite = x[:, 2] if side == 1 else x[:, 1]
        next_wave = next_box = next_cont = 0
        pivot_by_minute = np.zeros(len(x), dtype=np.bool_)
        for i in range(65, len(x)):
            # A pivot is frozen after two right-hand closes. More recent crossed pivots own the minute.
            k = i - 3
            if side * edge[k] >= max(side * edge[k - 2], side * edge[k - 1]) and side * edge[k] > max(
                side * edge[k + 1], side * edge[k + 2]
            ):
                scale = tr[i - 20 : i].mean()
                if scale > 0:
                    for j in range(i, min(i + 30, len(x))):
                        if (c[j] - edge[k]) * side > 0.15 * scale:
                            pivot_by_minute[j] = True
                            break
            # A backward scan at crossing identifies the latest unconsumed level.
            if pivot_by_minute[i]:
                for a in range(k, k - 30, -1):
                    level = edge[a]
                    if side * level >= max(side * edge[a - 2], side * edge[a - 1]) and side * level > max(
                        side * edge[a + 1], side * edge[a + 2]
                    ):
                        scale = tr[a - 17 : a + 3].mean()
                        if scale > 0 and side * (c[i] - level) > 0.15 * scale:
                            untouched = True
                            for j in range(a + 3, i):
                                if side * (c[j] - level) > 0.15 * scale:
                                    untouched = False
                            if untouched:
                                result.append((i, 0, side, level, scale, level - side * 0.75 * scale, 75.0, i + 5))
                                break
            if i >= next_wave:
                hi = x[i - 60 : i, 1].max()
                lo = x[i - 60 : i, 2].min()
                level = hi if side == 1 else lo
                if (
                    side * (c[i] - level) > 0
                    and 0.012 <= (hi - lo) / c[i - 1] <= 0.05
                    and metrics(logs, i - 60, i)[2] <= 0.55
                ):
                    scale = tr[i - 20 : i].mean()
                    if scale > 0 and side * (c[i] - level) > 0.2 * scale:
                        result.append((i, 1, side, level, scale, level - side * 1.15 * scale, 75.0, i + 10))
                        next_wave = i + 10
            scale = round(tr[i - 19 : i].sum() + x[i - 20, 1] - x[i - 20, 2], 10) / 20
            if scale <= 0:
                continue
            slope, r2, eff = metrics(logs, i - 30, i)
            if i >= next_box and eff <= 0.25 and abs(slope) * 30 * c[i - 1] <= scale:
                high = x[i - 30 : i, 1]
                low = x[i - 30 : i, 2]
                hi = high.max()
                lo = low.min()
                level = hi if side == 1 else lo
                if (
                    hi - lo >= 2 * scale
                    and (c[i] - level) * side > 0.2 * scale
                    and touches(high, hi, 0.3 * scale)
                    and touches(low, lo, 0.3 * scale)
                ):
                    result.append((i, 2, side, level, scale, level - side * 0.75 * scale, 100 * (1 - eff), i + 15))
                    next_box = i + 15
            if slope * side <= 0 or r2 < 0.6 or eff < 0.35:
                continue
            if side * (c[i - 1] - c[i - 30]) >= scale:
                ema = c[i - 30]
                for j in range(i - 29, i):
                    ema += (c[j] - ema) * 2 / 21
                if (
                    side * (c[i - 1] - ema) >= 0.5 * scale
                    and side * (opposite[i] - ema) <= 0.3 * scale
                    and side * (c[i - 1] - opposite[i]) >= 0.25 * scale
                ):
                    result.append((i, 4, side, ema, scale, ema - side * 0.75 * scale, 50 * (r2 + eff), i + 15))
            if i < next_cont or i + 2 >= len(x):
                continue
            scale = tr[i - 20 : i].mean()
            if not (
                scale > 0
                and side * (c[i - 1] - c[i - 30]) >= 1.5 * scale
                and side * (c[i - 1] - c[i - 3]) >= 0.5 * scale
                and side * (c[i - 1] - c[i - 2]) > 0
                and side * (c[i - 2] - c[i - 3]) > 0
                and side * (c[i] - c[i - 1]) <= 0
            ):
                continue
            hi = x[i : i + 3, 1].max()
            lo = x[i : i + 3, 2].min()
            extreme = lo if side == 1 else hi
            level = hi if side == 1 else lo
            if (
                (hi - lo) <= 1.5 * scale
                and 0 <= side * (c[i - 1] - extreme) <= 1.2 * scale
                and side * (c[i + 2] - c[i]) <= 0.25 * scale
                and side * extreme >= (side * opposite[i - 5 : i]).min()
            ):
                result.append((i + 2, 5, side, level, scale, extreme - side * 0.1 * scale, 50 * (r2 + eff), i + 12))
                next_cont = i + 4
                for j in range(i + 3, min(i + 6, len(x))):
                    if (opposite[j] - extreme) * side < -0.1 * scale:
                        break
                    if (c[j] - level) * side > 0.15 * scale:
                        next_cont = j + 2
                        break
    return result


@njit(cache=True)
def recovery_owner(x, logs, tr, side, now):
    first = now - 1439
    prior = anchor = -1
    c = x[:, 3]
    for i in range(first + 15, now + 1):
        start = max(first, i - 30)
        slope, r2, eff = metrics(logs, start, i)
        if slope * side <= 0 or r2 < 0.6 or eff < 0.35:
            continue
        a = max(start, i - 20)
        scale = round(tr[a + 1 : i].sum() + x[a, 1] - x[a, 2], 10) / (i - a)
        if scale <= 0 or side * (c[i - 1] - c[start]) < scale:
            continue
        ema = c[start]
        for j in range(start + 1, i):
            ema += (c[j] - ema) * 2 / 21
        extreme = x[i, 2 if side == 1 else 1]
        if (
            side * (c[i - 1] - ema) < 0.5 * scale
            or side * (extreme - ema) > 0.3 * scale
            or side * (c[i - 1] - extreme) < 0.25 * scale
        ):
            continue
        if prior < 0:
            anchor = i
        for j in range(i, max(i - 7, prior + 3 if prior >= 0 else first + 2), -1):
            if (
                (c[j - 1] - c[j - 2]) * side > 0
                and (c[j - 2] - c[j - 3]) * side > 0
                and (c[j] - c[j - 1]) * side <= 0
                and (c[j - 1] - c[j - 3]) * side >= 0.5 * scale
                and (j == i or (c[j + 1 : i + 1] * side).max() <= side * c[j - 1])
            ):
                anchor = j
                prior = i
                break
        if prior < 0:
            prior = i
    return prior, anchor


def replay(sym, normalized=False):
    import sys
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from functools import lru_cache

    sys.path.append(str(ROOT / ".venv/lib/python3.13/site-packages"))
    from finance_analysis.intraday_options.opportunities import new_branch, advance
    from finance_analysis.intraday_options.rules import StartPolicy

    ms, x = load(sym)
    summary = np.load(CACHE / f"{sym}.npy") if normalized else trend(x)
    if not normalized:
        np.save(CACHE / f"{sym}.npy", summary)
    cfg = StartPolicy()
    start = datetime.fromtimestamp(ms[0] / 1000, timezone.utc)
    minute = timedelta(minutes=1)

    @lru_cache(256)
    def bar(i):
        t = start + i * minute
        o, h, l, c, _ = x[i]
        return SimpleNamespace(
            open=float(o),
            high=float(h),
            low=float(l),
            close=float(c),
            bar_time=t,
            received_at=t + minute,
            source="archive",
        )

    if normalized:
        from agy_features import wave_seeds

        scales = pd.read_parquet(CACHE / f"pre-{sym}.parquet")
        triggers = sorted(wave_seeds(x, scales))
    else:
        triggers = sorted(seeds(x))
    superseded = {}
    following = {}
    for t in reversed(triggers):
        i, k, d = t[:3]
        if k == 5:
            superseded[i, k, d] = following.get((k, d), len(x))
            following[k, d] = i
    logs = np.log(x[:, 3])
    tr = np.round(np.maximum(x[:, 1], np.roll(x[:, 3], 1)) - np.minimum(x[:, 2], np.roll(x[:, 3], 1)), 10)
    output = []

    def scan(i, k, d, level, scale, stop, quality, end, parent=None):
        first = i - 2 if k == 5 else i
        b = new_branch(KINDS[k], d, level, scale, bar(i), bar(first).bar_time, quality)
        b["invalidation"] = stop
        if k == 5:
            b.update(
                structure_start=bar(i - 2).bar_time.isoformat(),
                structure_end=(bar(i).bar_time + minute).isoformat(),
                triggered_at=None,
            )
        retested = False
        for j in range(i, min(end, superseded.get((i, k, d), len(x)), len(x))):
            before = b["confirmed_at"]
            advance(b, [bar(z) for z in range(j - 4, j + 1)], cfg)
            if b["status"] in ("expired", "invalidated") or b.get("breakout_rejection"):
                break
            if k == 2 and before and not retested:
                depth = (x[j, 2 if d == 1 else 1] - level) * d / scale
                if -0.75 <= depth <= 0.3:
                    scan(j, 3, d, level, scale, stop, quality, end, i)
                    retested = True
            stage = b["status"]
            if stage not in ("confirmed", "extended"):
                continue
            if b.get(stage + "_at") == (bar(j).bar_time + minute).isoformat():
                anchor = parent if parent is not None else first
                if k == 4:
                    if j < 1439:
                        continue
                    owner, anchor = recovery_owner(x, logs, tr, d, j)
                    if owner != i:
                        continue
                output.append(
                    (
                        j,
                        k,
                        d,
                        int(stage == "extended"),
                        b["quality_score"],
                        stop,
                        scale,
                        b["distance_atr"],
                        i,
                        level,
                        anchor,
                        end,
                        b.get("confirmation_method") == "two_closes",
                    )
                )
            if stage == "extended" and k != 2:
                break

    for t in triggers:
        scan(*t)
    df = pd.DataFrame(
        output, columns="i k d ext quality stop atr distance trigger_i level anchor expiry two".split()
    ).sort_values(["i", "k", "d"])
    df = df[df.i >= DAY - 1].copy()
    df["trend"], df["dir"] = summary[df.i.values].T
    prefix = "normalized-" if normalized else ""
    df.to_parquet(CACHE / f"{prefix}{sym}.parquet", index=False)
    print(sym, len(df), df.groupby("k").size().to_dict(), flush=True)


def run():
    from concurrent.futures import ProcessPoolExecutor

    CACHE.mkdir(exist_ok=True, parents=True)
    with ProcessPoolExecutor(max_workers=3) as pool:
        list(pool.map(replay, SYMS))
