"""Reproduce the multiscale alert experiment from frozen Binance USD-M minute bars."""

import argparse
from hashlib import sha256
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
from numba import njit

INPUT = Path("/Volumes/Twinkle/code/finance_discovery/data/runs/2026-11-26-binance-perps/minutes")
OUT = Path(__file__).resolve().parents[2] / "docs/alert-research"
NAMES = [s + "USDT" for s in ["BTC", "ETH", "SOL", "ZEC", "XAU", "XAG", "QQQ", "SOXL", "NVDA", "MU"]]
LENGTHS = (15, 30, 60, 120, 240, 480, 960, 1425)
GEOMETRY = ("strict", "scaled", "channel")
FAMILIES = ("breakout", "retest")
PARAMS = list(product(LENGTHS, (10, 20), range(3), (0.1, 0.2, 0.5, 0.8), (1, 2, 3), range(2)))
KEYS = ["length", "atr", "geometry", "buffer", "closes", "shape"]
HORIZONS = (5, 15, 60)
FIELDS = [f"{name}{h}" for h in HORIZONS for name in ("bp", "win", "eff", "dd", "late")]
FIELDS += ["zero_entry", "zero_exit60", "long"]
DATES = ("2026-05-31", "2026-06-01", "2026-09-01", "2026-10-01", "2026-11-26")
STAGES = ("train", "validation", "holdout")
T = np.array([pd.Timestamp(s, tz="UTC").timestamp() // 60 for s in DATES], dtype=np.int64)
CUTS = T[1:] - T[0]


@njit
def candidates(x, length, period, upper, lower):
    """Freeze the pre-trigger state only when a closing price clears a prior extreme."""
    _, hi, lo, close, _ = x.T
    logc = np.log(close)
    out = np.empty((len(close), 5))
    count = 0
    for i in range(length, len(close)):
        if close[i] <= upper[i] and close[i] >= lower[i]:
            continue
        side = 1 if close[i] > upper[i] else -1
        level = upper[i] if side == 1 else lower[i]
        n = min(period, length)
        # FA averages true ranges in Decimal before casting. Preserve exact ticks until the division.
        ticks = round(hi[i - n] * 1e8) - round(lo[i - n] * 1e8)
        for j in range(i - n + 1, i):
            ticks += round(max(hi[j], close[j - 1]) * 1e8) - round(min(lo[j], close[j - 1]) * 1e8)
        scale = ticks / (1e8 * n)
        if scale <= 0 or side * (close[i] - level) <= 0.1 * scale:
            continue
        # Membership is nested: strict ⊂ scaled ⊂ channel.
        group = 2
        if upper[i] - lower[i] >= 2 * scale:
            travel = cov = 0.0
            scale_factor = max(1.0, (length / 30.0) ** 0.5)
            first_h = first_l = first_h2 = first_l2 = -1
            touches_h = touches_l = touches_h2 = touches_l2 = False
            start = i - length
            for j in range(start, i):
                if j > start:
                    travel += abs(logc[j] - logc[j - 1])
                cov += (j - start - (length - 1) / 2.0) * (logc[j] - logc[start])
                if upper[i] - hi[j] <= 0.3 * scale:
                    if first_h < 0:
                        first_h = j
                    touches_h |= j - first_h >= 3
                if lo[j] - lower[i] <= 0.3 * scale:
                    if first_l < 0:
                        first_l = j
                    touches_l |= j - first_l >= 3
                if upper[i] - hi[j] <= 0.3 * scale * scale_factor**0.5:
                    if first_h2 < 0:
                        first_h2 = j
                    touches_h2 |= j - first_h2 >= 3
                if lo[j] - lower[i] <= 0.3 * scale * scale_factor**0.5:
                    if first_l2 < 0:
                        first_l2 = j
                    touches_l2 |= j - first_l2 >= 3
            drift = abs(cov) * 12.0 * close[i - 1] / (length**2 - 1)
            eff = abs(logc[i - 1] - logc[start]) / travel if travel > 0 else 0.0
            if touches_h and touches_l and drift <= scale and eff <= 0.25:
                group = 0
            elif touches_h2 and touches_l2 and drift <= scale * scale_factor and eff <= 0.35:
                group = 1
        out[count] = (float(i), float(side), level, scale, float(group))
        count += 1
    return out[:count].copy()


@njit
def triggers(x, seeds, geometry, buffer, closes):
    """Keep a frozen level for 15 minutes per side, including a failed attempt."""
    _, hi, lo, close, _ = x.T
    free = np.zeros(2, dtype=np.int64)
    result = np.zeros((len(seeds), 3), dtype=np.int64)
    count = 0
    for start, side, level, scale, group in seeds:
        i = int(start)
        idx = 0 if side > 0 else 1
        if group > geometry or i < free[idx] or side * (close[i] - level) <= buffer * scale:
            continue
        free[idx] = i + 15
        streak, confirmed, retest, touch = 0, -1, -1, False
        for j in range(i, min(i + 15, len(close))):
            extreme = lo[j] if side > 0 else hi[j]
            depth = side * (extreme - level) / scale
            if j > i and side * (extreme - (level - side * 0.75 * scale)) < 0:
                break
            if confirmed >= 0 and not touch:
                if depth > 0.3 or depth < -0.75:
                    continue
                touch, streak = True, 0
            streak = streak + 1 if side * (close[j] - level) > buffer * scale else 0
            if streak >= closes:
                if confirmed < 0:
                    confirmed = j
                else:
                    retest = j
                    break
        if confirmed >= 0:
            result[count] = (confirmed, retest, int(side))
            count += 1
    return result[:count]


@njit
def outcomes(x, signals, which, cuts):
    """Columns: signal row, stage, retained, then FIELDS in their declared order."""
    op, hi, lo, close, trades = x.T
    events = np.empty((len(signals), 21))
    count = 0
    next_free = 0
    for row in signals:
        i, side = row[which], row[2]
        # Phase assignment by entry time, embargo the final 60 minutes for late-entry sensitivity.
        k = i + 1
        phase = np.searchsorted(cuts, k, side="right") - 1
        if phase < 0 or phase > 2 or k + 60 >= cuts[phase + 1]:
            continue
        # Never use future activity to admit or reject a signal. Mark zero-trade prices separately.
        retained = i >= next_free
        if retained:
            next_free = i + 60
        events[count, 0:3] = (i, phase, int(retained))
        entry = prev = op[k]
        peak = travel = dd = 0.0
        offset = 3
        for j in range(k, k + 60):
            gain = (close[j] / entry - 1) * side * 1e4
            top = ((hi[j] if side > 0 else lo[j]) / entry - 1) * side * 1e4
            bottom = ((lo[j] if side > 0 else hi[j]) / entry - 1) * side * 1e4
            peak = max(peak, top)
            dd = max(dd, peak - bottom)
            travel += abs(close[j] - prev)
            prev = close[j]
            if j - k in (4, 14, 59):
                eff = side * (close[j] - entry) / travel if travel else 0.0
                late = side * (close[j + 1] / op[k + 1] - 1) * 1e4
                events[count, offset : offset + 5] = (gain, (1.0 if gain > 0 else 0.0), eff, dd, late)
                offset += 5
        events[count, 18:21] = (
            (1.0 if trades[k] == 0 else 0.0),
            (1.0 if trades[k + 59] == 0 else 0.0),
            (1.0 if side > 0 else 0.0),
        )
        count += 1
    return events[:count]


def load(path):
    frame = pd.read_parquet(path, filters=[("ms", ">=", int(T[0] * 60000)), ("ms", "<", int(T[-1] * 60000))])
    np.testing.assert_array_equal(frame.ms, np.arange(T[0], T[-1]) * 60000)
    x = np.ascontiguousarray(frame[["open", "high", "low", "close", "trades"]].to_numpy(dtype=np.float64))
    op, hi, lo, close, trades = x.T
    assert np.array_equal(np.round(x[:, :4] * 1e8) / 1e8, x[:, :4])
    assert np.isfinite(x).all() and (lo > 0).all() and (trades >= 0).all()
    assert (hi >= np.maximum(op, close)).all() and (lo <= np.minimum(op, close)).all()
    return x


def signals_for(x, wanted=None):
    idx = 0
    for length in LENGTHS:
        hi = pd.Series(x[:, 1]).rolling(length).max().shift().to_numpy()
        lo = pd.Series(x[:, 2]).rolling(length).min().shift().to_numpy()
        for period in (10, 20):
            seeds = None
            for g, buffer, closes in product(range(3), (0.1, 0.2, 0.5, 0.8), (1, 2, 3)):
                if wanted is None or idx in wanted or idx + 1 in wanted:
                    if seeds is None:
                        seeds = candidates(x, length, period, hi, lo)
                    signals = triggers(x, seeds, g, buffer, closes)
                    for which in (0, 1):
                        if wanted is None or idx + which in wanted:
                            yield idx + which, outcomes(x, signals, which, CUTS)
                idx += 2


def aggregate(x):
    # All events are kept for a paired overlap sensitivity comparison.
    result = np.zeros((len(PARAMS), 3, 1 + len(FIELDS) + 4))
    for idx, events in signals_for(x):
        for phase in range(3):
            sub = events[events[:, 1] == phase]
            keep = sub[sub[:, 2] == 1]
            if len(keep):
                result[idx, phase] = [len(keep), *keep[:, 3:].sum(axis=0), len(sub), *sub[:, [3, 8, 13]].sum(axis=0)]
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--work", type=Path, default=Path("/tmp/fa-alert-boxes-run"))
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    stats = []
    for symbol in NAMES:
        path = args.input / (symbol + ".parquet")
        x = load(path)
        stats.append([symbol, len(x), (x[:, 4] == 0).sum(), sha256(path.read_bytes()).hexdigest()])
        result = aggregate(x)
        np.save(args.work / (symbol + ".npy"), result)
        print(symbol, "ready", flush=True)
    pd.DataFrame(stats, columns=["symbol", "bars", "zero_trades", "file_sha256"]).to_csv(
        args.out / "boxes-inputs.csv", index=False
    )


if __name__ == "__main__":
    main()
