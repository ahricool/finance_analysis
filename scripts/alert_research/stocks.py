"""Regular-session US equity alert replay. Run from the FA root with .venv/bin/python."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[var] = "1"

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from finance_analysis.integrations.market_data.realtime_state.models import CandleState
from finance_analysis.intraday_options import opportunities as op
from finance_analysis.intraday_options.opportunity_tracking import alert_candidates
from finance_analysis.intraday_options.rules import StartPolicy
from finance_analysis.intraday_options.scoring import trend_summary
from finance_analysis.intraday_options.structure import observed_atr

SOURCE = Path("/Volumes/Twinkle/code/finance_discovery/data/runs/2026-11-18-hourly-alpha")
OUT = Path("docs/alert-research")
CACHE = Path("/tmp/fa-alert-stocks-events")
RULES = StartPolicy()
ONE = dt.timedelta(minutes=1)
NY = ZoneInfo("America/New_York")
HORIZONS = (5, 15, 60)
MULTIPLES = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0)


def offers(x, bars):
    """Prefilter seeds on contiguous data. Confirmations, scores and extensions use FA advance()."""
    n = len(x)
    assert n <= 1440 and bars[-1].bar_time - bars[0].bar_time == (n - 1) * ONE
    _, h, l, c, _ = x.T
    by_kind = {}

    def add(k, s, i, branch):
        by_kind.setdefault((k, s), {})[i] = branch

    # Confirmed pivots use two bars to the right. If several cross at once take the latest pivot.
    for side, y in ((1, h), (-1, -l)):
        w = sliding_window_view(y, 5)
        candidates = np.flatnonzero((w[:, 2] >= w[:, :2].max(1)) & (w[:, 2] > w[:, 3:].max(1))) + 4
        for freeze in candidates:
            if freeze < RULES.pivot_atr_minimum:
                continue
            trigger = side * y[freeze - 2]
            future = c[freeze + 1 : freeze + 1 + RULES.level_minutes]
            if not np.any((future - trigger) * side > 0):
                continue
            scale, _ = observed_atr(bars[max(0, freeze - 20) : freeze + 1], period=20, minimum=10)
            if not scale:
                continue
            crossed = np.flatnonzero((future - trigger) * side > op.RULES["pivot_breakout"].confirm_atr * scale)
            if len(crossed):
                i = freeze + 1 + crossed[0]
                k = "pivot_breakout"
                add(k, side, i, op.new_branch(k, side, trigger, scale, bars[i], bars[freeze - 4].bar_time, 75))

    # Price must have crossed the prior boundary to trigger either range setup.
    for kind, minimum, width in (("box_breakout", 15, 30), ("midday_wave_breakout", 30, 60)):
        for side, y in ((1, h), (-1, -l)):
            peaks = np.maximum.accumulate(y)
            peaks[width - 1 :] = sliding_window_view(y, width).max(1)
            candidates = np.flatnonzero(c[1:] * side > peaks[:-1]) + 1
            free = minimum
            for i in candidates:
                if i < free:
                    continue
                prior = bars[max(0, i - width) : i]
                trigger = side * peaks[i - 1]
                if kind == "box_breakout":
                    box = op.box(prior, prior[-1].bar_time)
                    if not box:
                        continue
                    scale = box["atr"]
                    q = 100 * (1 - op.metrics(prior)[2])
                else:
                    length = len(prior)
                    ratio = (h[i - length : i].max() - l[i - length : i].min()) / c[i - 1]
                    if not RULES.midday_min_width_pct <= ratio <= RULES.midday_max_width_pct:
                        continue
                    if op.metrics(prior)[2] > RULES.midday_max_efficiency:
                        continue
                    scale, _ = observed_atr(prior, period=20, minimum=10)
                    q = 75
                if scale and (c[i] - trigger) * side > op.RULES[kind].confirm_atr * scale:
                    add(kind, side, i, op.new_branch(kind, side, trigger, scale, bars[i], prior[0].bar_time, q))
                    free = i + op.RULES[kind].lifetime

    # A common necessary condition for a recovery or continuation is path efficiency >= 0.35.
    path = np.cumsum(np.abs(np.diff(np.log(c), prepend=np.log(c[0]))))
    idx = np.arange(n)
    start = np.maximum(0, idx - 29)
    viable = (np.abs(np.log(c / c[start])) + 1e-11 >= 0.35 * (path - path[start])) & (idx >= 14)
    predecessor = {}
    for last in np.flatnonzero(viable):
        i = last + 1
        if i >= n:
            continue
        prior = bars[start[last] : i]
        slope, stability, efficiency = op.metrics(prior)
        if stability < 0.6 or efficiency < 0.35:
            continue
        side = 1 if slope > 0 else -1
        if i + 2 < n:
            details, _ = op.setup(bars[start[last] : i + 3], side)
            if details:
                k = "trend_continuation"
                branch = op.new_branch(
                    k,
                    side,
                    details["trigger"],
                    details["atr"],
                    bars[i + 2],
                    bars[i].bar_time,
                    details.pop("structure_quality"),
                )
                branch.update(details, triggered_at=None)
                add(k, side, i + 2, branch)
        scale = op.atr(prior)
        if not scale or (c[last] - c[start[last]]) * side < scale:
            continue
        ema = c[start[last]]
        for price in c[start[last] + 1 : i]:
            ema += 2 / 21 * (price - ema)
        extreme = l[i] if side == 1 else h[i]
        if (
            (c[last] - ema) * side < 0.5 * scale
            or (extreme - ema) * side > 0.3 * scale
            or (c[last] - extreme) * side < 0.25 * scale
        ):
            continue
        anchor = op.pullback_anchor(bars[i - 9 : i + 1], side, since=predecessor.get(side), scale=scale)
        if not anchor and side in predecessor:
            continue
        predecessor[side] = (bars[i].bar_time + ONE).isoformat()
        k = "trend_recovery"
        add(k, side, i, op.new_branch(k, side, ema, scale, bars[i], prior[0].bar_time, 50 * (stability + efficiency)))
    return by_kind


def signals(x, bars):
    emitted = {}

    def check(b, j):
        op.advance(b, bars[max(0, j - 35) : j + 1], RULES)
        if b["status"] in {"invalidated", "expired"}:
            return False
        when = (bars[j].bar_time + ONE).isoformat()
        if j >= 14 and alert_candidates({"as_of": when, "reference": False, "branches": [b]}):
            emitted.setdefault(j, []).append(b.copy())
        return True

    for (k, s), candidates in offers(x, bars).items():
        seeds = sorted(candidates)
        prev = None
        for z, i in enumerate(seeds):
            b = candidates[i]
            end = min(len(bars), i + op.RULES[k].lifetime)
            if k == "trend_recovery" and z + 1 < len(seeds):
                end = min(end, seeds[z + 1])
            if k == "trend_continuation" and prev:
                if b["structure_start"] <= max(prev["structure_end"], prev.get("triggered_at") or prev["started_at"]):
                    continue
            prev = b
            for j in range(i, end):
                if not check(b, j):
                    break
                if k != "box_breakout" or not b["confirmed_at"] or j == i:
                    continue
                if b["confirmed_at"] >= (bars[j].bar_time + ONE).isoformat() or b.get("retested"):
                    continue
                depth = ((x[j, 2] if s == 1 else x[j, 1]) - b["trigger"]) * s / b["atr"]
                if -0.75 <= depth <= 0.3:
                    b["retested"] = True
                    r = op.new_branch(
                        "box_retest", s, b["trigger"], b["atr"], bars[j], bars[i].bar_time, b["components"]["structure"]
                    )
                    r["expires_at"] = b["expires_at"]
                    for a in range(j, end):
                        if not check(r, a):
                            break
    return emitted


def path_metrics(row, x, side, close, stop):
    entry = x[0, 0]
    pnl = (x[:, 3] / entry - 1) * side * 1e4
    bad = x[:, 2 if side == 1 else 1]
    good = x[:, 1 if side == 1 else 2]
    # Conservative within-minute ordering for drawdown only.
    peak = np.maximum.accumulate(np.maximum(1, 1 + side * (good / entry - 1)))
    drawdown = 1e4 * (1 - (1 + side * (bad / entry - 1)) / peak)
    risk = abs(close - stop)
    row["risk_bp"] = 1e4 * risk / close
    for t in HORIZONS:
        row[f"ret{t}"] = pnl[t - 1]
        row[f"delay{t}"] = side * (x[t - 1, 3] / x[1, 0] - 1) * 1e4
        row[f"dd{t}"] = drawdown[:t].max()
        row[f"positive{t}"] = (pnl[:t] > 0).mean() * 100
        row[f"eff{t}"] = pnl[t - 1] / max(np.abs(np.diff(pnl[:t], prepend=0)).sum(), 1e-12)
    # Exit on next opening after a breach, never at an unexecutable intra-minute stop price.
    ratchet = np.maximum.accumulate((x[:, 3] - close) * side)
    prior = np.r_[0.0, ratchet[:-1]]
    peak_to_exit = 1e4 * (1 - (1 + (x[1:, 0] / entry - 1) * side) / peak[:-1])
    worst = np.maximum.accumulate(drawdown)
    for mult in MULTIPLES:
        stop_progress = np.where(prior >= risk * mult, prior - risk * mult, -risk)
        hits = np.flatnonzero((bad - close) * side <= stop_progress)
        hit = hits[0] + 1 if len(hits) else 60
        row[f"hit_{mult}"] = hit
        row[f"dd_{mult}"] = max(worst[hit - 1], peak_to_exit[hit - 1] if hit < 60 else 0)
        row[f"exit_{mult}"] = side * (x[hit, 0] / entry - 1) * 1e4 if hit < 60 else pnl[-1]


def process(file):
    started = time.monotonic()
    out = []
    checked = bad = valid = 0
    with np.load(file) as f:
        dates, symbols, minutes, panel = f["dates"], f["symbols"], f["minutes"], f["bars"]
    external = file.name.startswith("iwf-next")
    if external:
        with np.load(SOURCE / "panels/seen.npz") as reference:
            separate = ~np.isin(symbols, reference["symbols"])
        panel = panel[:, :, separate]
        symbols = symbols[separate]
        keep = dates <= "2026-11-17"
        dates, panel, minutes = dates[keep], panel[keep], minutes[keep]
    for d, day in enumerate(dates):
        stamp = dt.datetime.fromisoformat(str(day) + "T09:30").replace(tzinfo=NY).astimezone(dt.UTC)
        times = [stamp + i * ONE for i in range(int(minutes[d]))]
        for z, symbol in enumerate(symbols):
            if symbol == "SPCX.US" and day < "2026-06-12":
                continue  # Earlier use of this ticker refers to another security.
            prices = panel[d, : len(times), z]
            o, h, l, c, v = prices.T
            good = np.isfinite(prices).all(1) & (l > 0) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c)) & (v > 0)
            valid += int(good.sum())
            splits = np.flatnonzero(np.diff(np.r_[False, good, False]))
            for left, right in splits.reshape(-1, 2):
                if right - left < 75:
                    continue
                x = prices[left:right]
                bars = [
                    CandleState(
                        str(symbol),
                        t,
                        *(Decimal(str(float(a))) for a in vals[:4]),
                        int(vals[4]),
                        None,
                        "regular",
                        True,
                        t + ONE,
                    )
                    for t, vals in zip(times[left:right], x)
                ]
                events = signals(x, bars)
                # Check a deterministic selection of triggered and random timestamps against the full FA pipeline.
                if checked < 40 and events:
                    j = (
                        sorted(events)[(checked * 7) % len(events)]
                        if checked % 4
                        else 14 + (checked * 11) % (len(x) - 14)
                    )
                    direct = alert_candidates(op.calculate_opportunities(bars[: j + 1], RULES))
                    ident = lambda b: (b["kind"], b["direction"], b["status"], b["quality_score"])
                    checked += 1
                    bad += int(sorted(map(ident, direct)) != sorted(map(ident, events.get(j, []))))
                for j, choices in events.items():
                    if j < 14 or j + 60 >= len(x):
                        continue
                    start = max(0, j - 59)
                    trend, _ = trend_summary(bars[start : j + 1], bars[start].bar_time)
                    prev_vol = np.median(x[max(0, j - 20) : j, 4])
                    for b in choices:
                        side = 1 if b["direction"] == "bullish" else -1
                        row = dict(
                            day=str(day),
                            symbol=str(symbol),
                            minute=int(j + left + 1),
                            kind=b["kind"],
                            side=side,
                            stage=b["status"],
                            quality=b["quality_score"],
                            trend=trend["score"],
                            aligned=b["direction"] == trend["direction"],
                            ready=j >= 59,
                            volume=x[j, 4] / prev_vol,
                        )
                        path_metrics(row, x[j + 1 : j + 61], side, x[j, 3], b["invalidation"])
                        out.append(row)
    out_file = CACHE / (file.stem + ".parquet")
    pd.DataFrame(out).to_parquet(out_file, index=False)
    result = dict(
        path=str(file.relative_to(SOURCE.parent)),
        sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
        first=str(dates[0]),
        last=str(dates[-1]),
        sessions=len(dates),
        symbols=len(symbols),
        valid=valid,
        events=len(out),
        checked=checked,
        different=bad,
    )
    (CACHE / (file.stem + ".json")).write_text(json.dumps(result))
    print(file.name, result, "%.1fs" % (time.monotonic() - started), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, default=2, choices=[1, 2])
    parser.add_argument("--external", action="store_true")
    args = parser.parse_args()
    files = [SOURCE / "panels/seen.npz"] + [SOURCE / f"raw/2026-{m:02d}.npz" for m in range(1, 9)]
    if args.external:
        files = sorted((SOURCE.parent / "2026-11-21-selective-win-rate/pool").glob("iwf-next-2026-*.npz"))
        assert len(files) == 11
    CACHE.mkdir(exist_ok=True)
    with ProcessPoolExecutor(args.jobs) as pool:
        list(pool.map(process, files))
