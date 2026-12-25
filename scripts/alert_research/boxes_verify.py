"""Independent checks of strict FA boxes, clock causality and alignment of outcome calculations."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
from boxes import (
    CUTS,
    INPUT,
    LENGTHS,
    NAMES,
    OUT,
    T,
    candidates,
    load,
    outcomes,
    triggers,
)

from finance_analysis.integrations.market_data.realtime_state.models import CandleState
from finance_analysis.intraday_options.opportunities import calculate_opportunities
from finance_analysis.intraday_options.rules import StartPolicy
from finance_analysis.intraday_options.structure import box


def mark(symbol, x, i):
    t = datetime.fromtimestamp(int((T[0] + i) * 60), UTC)
    return CandleState(
        symbol, t, *(Decimal(str(a)) for a in x[i, :4]), 1, None, None, True, t + timedelta(minutes=1), "frozen"
    )


def seed(x, length):
    high = pd.Series(x[:, 1]).rolling(length).max().shift().to_numpy()
    low = pd.Series(x[:, 2]).rolling(length).min().shift().to_numpy()
    return candidates(x, length, 20, high, low)


def expand(rows, through):
    return {(int(row[k]), k, int(row[2])) for row in rows for k in range(2) if 0 <= row[k] < through}


def verify(symbol, x):
    rng = np.random.default_rng(20261225)
    summary = {"geometry": 0, "geom_diff": 0, "event_samples": 0, "event_diff": 0, "prefix_tests": 0, "metric_tests": 0}
    seeds = seed(x, 30)
    for label in (0, 1, 2):
        subset = seeds[seeds[:, 4] == label]
        for j in rng.choice(len(subset), min(50, len(subset)), replace=False):
            i, side, level, scale, g = subset[j]
            bars = [mark(symbol, x, m) for m in range(int(i) - 30, int(i))]
            bounds = box(bars, bars[-1].bar_time)
            summary["geometry"] += 1
            if bool(bounds) != (g == 0):
                summary["geom_diff"] += 1
            if bounds:
                np.testing.assert_allclose(
                    [bounds["atr"], bounds["upper" if side == 1 else "lower"]], [scale, level], atol=1e-10, rtol=1e-10
                )
    original = triggers(x, seeds, 0, 0.2, 2)
    expanded = expand(original, len(x))
    sample = set(rng.choice(np.arange(1440, len(x) - 61), 20, replace=False))
    for k in (0, 1):
        subset = original[:, k]
        valid = subset[(subset >= 1440) & (subset < len(x) - 61)]
        sample.update(rng.choice(valid, min(40, len(valid)), replace=False))
    cfg = StartPolicy(
        pivot_enabled=False, midday_wave_enabled=False, continuation_enabled=False, recovery_enabled=False
    )
    for i in sorted(sample):
        bars = [mark(symbol, x, m) for m in range(i - 119, i + 1)]
        expected = {
            (i, int(b["kind"] == "box_retest"), 1 if b["direction"] == "bullish" else -1)
            for b in calculate_opportunities(bars, cfg)["branches"]
            if b["confirmed_at"] == (bars[-1].bar_time + timedelta(minutes=1)).isoformat()
        }
        got = {event for event in expanded if event[0] == i}
        summary["event_samples"] += 1
        summary["event_diff"] += int(expected != got)
    # Truncate the archive, including a cut on an actual trigger, then recompute the prefix.
    for length in LENGTHS:
        full = seed(x, length)
        point = int(full[len(full) // 2, 0]) + 1
        trunc = seed(x[:point], length)
        np.testing.assert_array_equal(trunc, full[full[:, 0] < point])
        for g in range(3):
            pre = triggers(x[:point], trunc, g, 0.2, 2)
            post = triggers(x, full, g, 0.2, 2)
            assert expand(pre, point) == expand(post, point)
            summary["prefix_tests"] += 1
    for k in (0, 1):
        rows = outcomes(x, original, k, CUTS)
        used = rows[rows[:, 2] == 1]
        assert np.all(np.diff(used[:, 0]) >= 60)
        direction = dict(zip(original[:, k].astype(int), original[:, 2]))
        for row in used:
            i = int(row[0])
            op = x[i + 1, 0]
            side = direction[i]
            for j, n in enumerate((5, 15, 60)):
                _, hi, lo, close, _ = x[i + 1 : i + 1 + n].T
                signed = side * (close / op - 1) * 1e4
                best, worst = (hi, lo) if side > 0 else (lo, hi)
                peak = np.maximum.accumulate(np.r_[0, side * (best / op - 1) * 1e4])[1:]
                dd = (peak - side * (worst / op - 1) * 1e4).max()
                travel = np.abs(np.diff(np.r_[0, signed])).sum()
                eff = signed[-1] / travel if travel else 0.0
                np.testing.assert_allclose(row[3 + 5 * j : 7 + 5 * j], [signed[-1], signed[-1] > 0, eff, dd], atol=1e-8)
                summary["metric_tests"] += 1
    return summary


if __name__ == "__main__":
    result = []
    for name in NAMES:
        result.append(dict(symbol=name, **verify(name, load(INPUT / f"{name}.parquet"))))
        print(result[-1], flush=True)
    pd.DataFrame(result).to_csv(OUT / "boxes-verification.csv", index=False)
