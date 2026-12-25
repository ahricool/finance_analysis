"""Frozen review hypotheses. No runtime imports of this research module."""

import numpy as np
import pandas as pd
from numba import njit

from contract_checks import uncertainty
from contract_events import CACHE, OUT, SYMS, load, window
from contract_metrics import PERIODS, prepare, thin


@njit(cache=True)
def regimes(x):
    # Distinguish neutral (0) from conflict (2), which both map to 0 in the directional baseline.
    states = np.zeros((len(x), 3))
    for i in range(60, len(x)):
        a, b, c = [window(x, i, n)[1] for n in (15, 30, 60)]
        if b and (b == c or (a == b and c == 0)):
            direction = b
        elif min(a, b, c) < 0 < max(a, b, c):
            direction = 2.0
        else:
            direction = 0.0
        states[i, 0], states[i, 1], states[i, 2] = direction, b, c
    return states


def identify(df, x, features):
    """Only consult earlier deaths. A later failure cannot veto an earlier signal."""
    df = df.loc[df.ext.eq(0)].sort_values(["i", "risk", "k"]).copy()
    df["pid"] = df.anchor * 10 + df.k.replace({3: 2, 5: 4})
    df = df.drop_duplicates(["d", "pid"])
    failed = []
    prior = []
    flags = []
    for r in df.itertuples():
        i, d = r.i, r.d
        failed = [f for f in failed if f[0] >= i - 30]
        prior = [p for p in prior if p[0] >= i - 20]
        veto = any(
            j < i and sign == d and abs(level - r.level) <= 1.5 * atr and d * (x[i, 3] - extreme) < 0.5 * atr
            for j, sign, level, atr, extreme in failed
        )
        last_opposite = max((p[0] for p in prior if p[1] != d), default=-1)
        # Keep checking the frozen invalidation level throughout the relay window,
        # even when the original, shorter-lived notification has already expired.
        relay = r.k >= 3 and any(
            last_opposite < j <= i - 2
            and sign == d
            and k < 3
            and d * (x[i, 3] - level) >= 0
            and np.all(d * (x[j + 1 : i + 1, 2 if d > 0 else 1] - stop) >= 0)
            for j, sign, k, stop, level in prior
        )
        # A confirmed branch can be invalidated only before expiry. Use its frozen level.
        for j in range(i + 1, min(r.expiry, len(x))):
            if d * (x[j, 2 if d > 0 else 1] - r.stop) < 0:
                extreme = x[r.trigger_i : j + 1, 1].max() if d > 0 else x[r.trigger_i : j + 1, 2].min()
                failed.append((j, d, r.level, features.atr.iat[j], extreme))
                break
        prior.append((i, d, r.k, r.stop, r.level))
        flags.append((not veto, relay))
    df["clear"], df["relay"] = np.asarray(flags, dtype=bool).reshape(-1, 2).T
    # Include other processes on the same close independent of row order.
    counts = (
        df.groupby(["i", "d"]).size().unstack(fill_value=0).reindex(index=range(len(x)), columns=[-1, 1], fill_value=0)
    )
    recent = counts.rolling(6, min_periods=1).sum()
    df["single_side"] = [recent[-d].iat[i] == 0 for i, d in zip(df.i, df.d)]
    df["multiple"] = [recent[d].iat[i] >= 2 for i, d in zip(df.i, df.d)]
    return df


def gated(df, x, f):
    i = df.i.to_numpy()
    start = df.trigger_i.to_numpy()
    side = df.d.to_numpy()
    o, h, l, c, q = x.T
    with np.errstate(invalid="ignore", divide="ignore"):
        z = side * (c[i] - f.vwap.values[i]) / (c[i] * f.sigma.values[i])
        cr = f.tr60.values[start] / f.tr24.values[i]
        flow = np.where(df.two, (q[i] + q[i - 1]) / 2, q[i])
        body = side * (c[i] - o[i]) / (h[i] - l[i])
        mask = (
            (z >= 0)
            & (z <= 2.5)
            & (cr <= 1.15)
            & (f.q60.values[start] > 0)
            & (flow >= 1.5 * f.q60.values[start])
            & (body >= 0.45)
        )
    return df[mask]


def aggregate(df, cooldown=False):
    """Accept only coherent minutes. Distinct directions have separate optional cooldowns."""
    df = df.sort_values(["i", "risk"])
    df = df[df.groupby("i").d.transform("nunique") == 1].copy()
    df["median_stop"] = df.groupby("i").stop.transform("median")
    df = df.drop_duplicates("i")
    if cooldown:
        last = {1: -100, -1: -100}
        keep = []
        for i, d in zip(df.i, df.d):
            keep.append(i - last[d] >= 15)
            if keep[-1]:
                last[d] = i
        df = df.loc[keep]
    return df


@njit(cache=True)
def hour_scale(x, i):
    values = np.empty(24)
    for b in range(24):
        start = i - 1440 + b * 60
        h = x[start : start + 60, 1].max()
        l = x[start : start + 60, 2].min()
        if b:
            h = max(h, x[start - 1, 3])
            l = min(l, x[start - 1, 3])
        values[b] = h - l
    return np.median(values)


@njit(cache=True)
def protection(x, states, indices, sides, median_stops, updates, lo, hi, delayed):
    results = np.empty((len(indices), 7))
    for n, i in enumerate(indices):
        d = sides[n]
        entry = x[i + 1, 0]
        distance = d * (x[i, 3] - median_stops[n])
        scale = hour_scale(x, i)
        risk = min(hi * scale, max(lo * scale, distance))
        if d * (entry - median_stops[n]) <= 0 or risk <= 0:
            results[n] = np.nan
            continue
        stop = -risk
        peak = 1.0
        dd = 0.0
        opposite = lost = 0
        for j in range(1, 61):
            o, h, l, c, _ = x[i + j]
            gap = d * (o - entry)
            favorable = d * ((h if d > 0 else l) - entry)
            adverse = d * ((l if d > 0 else h) - entry)
            hit = gap <= stop or adverse <= stop
            if gap > stop or delayed:
                peak = max(peak, 1 + favorable / entry)
                low = adverse if delayed else max(adverse, stop)
                dd = max(dd, 1 - (1 + low / entry) / peak)
            direction, b, s = states[i + j]
            opposite = opposite + 1 if direction == -d else 0
            lost = lost + 1 if b != d and s != d else 0
            if hit or opposite >= 2 or lost >= 3 or j == 60:
                price = c if j == 60 else x[i + j + 1, 0]
                pnl = d * (price - entry)
                if hit and not delayed:
                    pnl = min(gap, stop)
                dd = max(dd, 1 - (1 + pnl / entry) / peak)
                results[n, 0] = pnl / entry * 10000
                results[n, 1] = dd * 10000
                results[n, 2] = j
                results[n, 3] = risk / entry * 10000
                results[n, 4] = int(hit)
                results[n, 5] = int(j == 1)
                results[n, 6] = int(0.15 * risk / entry >= 0.0008)
                break
            update = updates[int(d > 0), i + j]
            if np.isfinite(update) and d * (c - update) >= lo * scale:
                stop = max(stop, d * (update - entry))
            gain = d * (c - entry)
            if gain >= 1.8 * risk:
                stop = max(stop, gain - 0.8 * risk)
            elif gain >= risk:
                stop = max(stop, 0.15 * risk)
    return results


def experiments(sym, raw):
    _, x = load(sym)
    f = pd.read_parquet(CACHE / f"pre-{sym}.parquet")
    states = regimes(x)
    raw = raw[raw.i >= 1440].copy()
    assert (np.where(states[raw.i, 0] == 2, 0, states[raw.i, 0]) == raw.dir).all()
    events = identify(raw, x, f)
    norm = prepare(sym, "normalized-")
    norm = norm[norm.ext.eq(0)]
    safe = lambda df: df[(states[df.i, 0] == df.d) | (states[df.i, 0] == 0)]
    clean = safe(events)
    strict = events[
        (states[events.i, 0] == events.d) & (states[events.i, 1] != -events.d) & (states[events.i, 2] != -events.d)
    ]
    brk = clean[clean.k < 3]
    scaled = pd.concat([brk[brk.k != 1], safe(norm)], ignore_index=True)
    eligible = clean[clean.clear & clean.single_side]
    tests = {
        "raw": (raw, False),
        "confirmed": (raw[raw.ext.eq(0)], False),
        "process": (events, False),
        "clean_3A": (clean, False),
        "strict_3B": (strict, False),
        "breakouts": (brk, False),
        "wave": (brk[brk.k == 1], False),
        "wave_scaled": (safe(norm), False),
        "scaled_width": (scaled, False),
        "gate_only": (gated(brk, x, f), True),
        "A": (gated(scaled, x, f), True),
        "B_clear": (clean[clean.clear], False),
        "B_relay": (eligible[eligible.relay], True),
        "B_multiple": (eligible[eligible.multiple], True),
        "B_combined": (eligible[eligible.relay | eligible.multiple], True),
        "B_isolated": (eligible[~(eligible.relay | eligible.multiple)], True),
    }
    for label, (df, cooldown) in tests.items():
        collapsed = aggregate(df, cooldown)
        updates = np.full((2, len(x)), np.nan)
        for direction in (1, -1):
            matching = collapsed[collapsed.d == direction]
            updates[int(direction > 0), matching.i] = matching.median_stop.values
        for period, group in collapsed.groupby("period"):
            part = group[thin(group.i.to_numpy())].copy()
            part["label"] = label
            part["count"] = len(group)
            yield part
            if label in ("clean_3A", "strict_3B", "A", "B_combined"):
                for lo in (0.35, 0.50):
                    for hi in (1.0, 1.25):
                        for delayed in (False, True):
                            a = part.copy()
                            grid = protection(
                                x, states, a.i.values, a.d.values, a.median_stop.values, updates, lo, hi, delayed
                            )
                            a[["result", "drawdown", "minutes", "R", "stopped", "flash", "covers8"]] = grid
                            a["label"] = f"{label}_{lo}_{hi}_" + ("next" if delayed else "stop")
                            yield a


def main():
    raw = pd.read_parquet(CACHE / "events.parquet")
    parts = []
    for sym in SYMS:
        parts.extend(experiments(sym, raw[raw.symbol == sym]))
        print(sym, flush=True)
    full = pd.concat(parts, ignore_index=True)
    full.to_parquet(CACHE / "agy.parquet", index=False)
    summarize(full)


def summarize(full, prefix="agy"):
    full = full.copy()
    full["asset"] = np.select(
        [full.symbol.isin(SYMS[:4]), full.symbol.isin(SYMS[4:6] + ["CL"])],
        ["crypto", "commodity"],
        default="equity_perp",
    )
    metrics = [
        "ret5",
        "ret15",
        "ret60",
        "win60",
        "eff60",
        "pos60",
        "dd5",
        "dd15",
        "dd60",
        "delay60",
        "trail1.0",
        "trendExit1.0",
        "trendDD1.0",
        "trendHold1.0",
        "result",
        "drawdown",
        "minutes",
        "R",
        "stopped",
        "flash",
        "covers8",
    ]
    full["old_flash"] = full["trendHold1.0"].eq(1)
    metrics.append("old_flash")
    rows = []
    symbols = []
    for (label, period), part in full.groupby(["label", "period"]):
        custom = label.endswith(("_stop", "_next"))
        active = part.dropna(subset=["result"]) if custom else part
        col = "result" if custom else "ret60"
        dd = "drawdown" if custom else "dd60"
        base = dict(label=label, period=PERIODS[period])
        detail = active.groupby("symbol")[metrics].mean()
        for symbol, row in detail.iterrows():
            symbols.append(dict(**base, symbol=symbol, n=int((active.symbol == symbol).sum()), **row.to_dict()))
        for asset, y in [("all", active), *active.groupby("asset")]:
            means = y.groupby("symbol")[metrics].mean()
            value = means[col].mean()
            record = dict(
                **base,
                asset=asset,
                n=len(y),
                symbols=len(means),
                **means.mean().to_dict(),
                positive8=(means[col] > 8).sum(),
                net2=value - 2,
                net8=value - 8,
                net16=value - 16,
                dd95=y[dd].quantile(0.95),
                ddmax=y[dd].max(),
                avg_loss=y.loc[y[col] < 0, col].mean(),
                win=(y[col] > 0).mean(),
                median=y[col].median(),
            )
            if asset == "all":
                record.update(raw=part.groupby("symbol")["count"].first().sum(), skipped=len(part) - len(active))
                if period == 2:
                    record.update(uncertainty(y.assign(ret60=y[col])))
            rows.append(record)
    pd.DataFrame(rows).to_csv(OUT / f"{prefix}-results.csv", index=False, float_format="%.5f")
    pd.DataFrame(symbols).to_csv(OUT / f"{prefix}-symbols.csv", index=False, float_format="%.5f")


if __name__ == "__main__":
    main()
