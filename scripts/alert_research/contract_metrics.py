"""Event-level paths, entry screens, 24h context and stop sensitivity. No portfolio assumptions."""

import numpy as np
import pandas as pd
from numba import njit

from contract_events import CACHE, CUTS, KINDS, OUT, SYMS, load

MULT = np.array([0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0])
PERIODS = ["train", "valid", "late"]


@njit(cache=True)
def paths(x, indices, sides, stops, trend_dir):
    values = np.zeros((len(indices), 19 + len(MULT) * 6))
    for ix in range(len(indices)):
        i = indices[ix]
        d = sides[ix]
        ref = x[i, 3]
        entry = x[i + 1, 0]
        risk = abs(ref - stops[ix])
        out = values[ix]
        peak = 1.0
        maxdd = travel = prev = pos = 0.0
        for j in range(1, 61):
            o, h, l, c, _ = x[i + j]
            pnl = d * (c / entry - 1)
            peak = max(peak, 1 + d * ((h if d == 1 else l) / entry - 1))
            worst = 1 + d * ((l if d == 1 else h) / entry - 1)
            maxdd = max(maxdd, 1 - worst / peak)
            travel += abs(pnl - prev)
            prev = pnl
            pos += int(pnl > 0)
            if j == 5 or j == 15 or j == 60:
                k = 0 if j == 5 else 6 if j == 15 else 12
                out[k] = pnl * 10000
                out[k + 1] = maxdd * 10000
                out[k + 2] = pnl / travel if travel > 0 else 0.0
                out[k + 3] = pos / j * 100
                out[k + 4] = int(pnl > 0) * 100
                out[k + 5] = d * (c / x[i + 2, 0] - 1) * 10000
        out[18] = risk / ref * 1e4
        for m in range(len(MULT)):
            dist = risk * MULT[m]
            peak = 1.0
            maxdd = 0.0
            stop = -risk
            live = True
            for j in range(1, 61):
                o, h, l, c, _ = x[i + j]
                peak = max(peak, 1 + d * ((h if d == 1 else l) / entry - 1))
                adverse = l if d == 1 else h
                maxdd = max(maxdd, 1 - (1 + d * (adverse / entry - 1)) / peak)
                hit = d * (adverse - ref) <= stop
                p = c if j == 60 else x[i + j + 1, 0]
                ret = d * (p / entry - 1) * 1e4
                dd = max(maxdd, 1 - (1 + ret / 1e4) / peak) * 1e4
                k = 19 + 6 * m
                if live and (hit or trend_dir[i + j] != d or j == 60):
                    out[k + 3] = ret
                    out[k + 4] = dd
                    out[k + 5] = j
                    live = False
                if hit or j == 60:
                    out[k] = ret
                    out[k + 1] = dd
                    out[k + 2] = j
                    break
                if d * (c - ref) >= dist:
                    stop = max(stop, d * (c - ref) - dist)
    return values


def prepare(sym, prefix=""):
    ms, x = load(sym)
    df = pd.read_parquet(CACHE / f"{prefix}{sym}.parquet").reset_index(drop=True)
    i = df.i.to_numpy()
    # Timestamp is the first executable next opening. Purge across every split.
    t = ms[i] + 60000
    period = np.searchsorted(CUTS, t, side="right") - 1
    keep = (period < 3) & (t + 3600000 <= CUTS[np.minimum(period + 1, 3)]) & (x[i, 4] > 0)
    df = df[keep].copy().reset_index(drop=True)
    df["symbol"] = sym
    df["period"] = period[keep]
    df["day"] = t[keep] // 86400000
    df["hour"] = t[keep] // 3600000 % 24
    i = df.i.to_numpy()
    price = pd.Series(x[:, 3])
    q = pd.Series(x[:, 4])
    df["rvol"] = x[i, 4] / np.maximum(q.shift().rolling(60).mean().values[i], 1)
    high = pd.Series(x[:, 1]).rolling(1440).max().values[i]
    low = pd.Series(x[:, 2]).rolling(1440).min().values[i]
    df["edge"] = 0.5 + df.d * ((x[i, 3] - low) / np.maximum(high - low, 1e-12) - 0.5)
    df["rv"] = np.log(price).diff().pow(2).rolling(1439).sum().pow(0.5).values[i] * 100
    df["day_move"] = df.d * (x[i, 3] / x[i - 1439, 3] - 1)
    for n in [60, 240, 480, 960]:
        df[f"move{n}"] = df.d * (x[i, 3] / x[i - n, 3] - 1)
    data = paths(x, i, df.d.to_numpy(), df.stop.to_numpy(), np.load(CACHE / f"{sym}.npy")[:, 1])
    cols = [f"{a}{h}" for h in (5, 15, 60) for a in ("ret", "dd", "eff", "pos", "win", "delay")] + ["risk"]
    cols.extend(f"{a}{m}" for m in MULT for a in ("trail", "mdd", "hold", "trendExit", "trendDD", "trendHold"))
    return pd.concat([df, pd.DataFrame(data, columns=cols)], axis=1)


@njit(cache=True)
def thin(indices):
    keep = np.zeros(len(indices), dtype=np.bool_)
    next_i = -1
    for j, i in enumerate(indices):
        if i >= next_i:
            keep[j] = True
            next_i = i + 60
    return keep


def screens(f):
    yield "all", np.ones(len(f), dtype=bool)
    yield "confirm", f.ext == 0
    yield "extended", f.ext == 1
    yield "long", f.d == 1
    yield "short", f.d == -1
    for threshold in (50, 60, 70, 75, 80, 85, 90):
        yield f"quality{threshold}", f.quality >= threshold
    aligned = f.dir == f.d
    yield "aligned", aligned
    for threshold in (25, 35, 45, 55, 65, 75):
        yield f"trend{threshold}", f.trend >= threshold
        yield f"aligned{threshold}", aligned & (f.trend >= threshold)
    for q in (60, 75, 85):
        for t in (35, 55, 65):
            yield f"q{q}_aligned{t}", (f.quality >= q) & aligned & (f.trend >= t)
    for q in (1, 2, 4):
        yield f"volume{q}", f.rvol >= q
    for q in (0.6, 0.8, 0.95):
        yield f"edge{q}", f.edge >= q
    for q in (1, 2, 4):
        yield f"volatility{q}", f.rv >= q
    for col in ("day_move", "move60", "move240", "move480", "move960"):
        yield col, f[col] > 0
    for q in (0.5, 1.0, 1.5):
        yield f"distance{q}", f.distance >= q
    for start in (0, 6, 12, 18):
        yield f"UTC{start}", (f.hour >= start) & (f.hour < start + 6)
    yield "volume2_aligned", (f.rvol >= 2) & aligned
    yield "volume2_edge", (f.rvol >= 2) & (f.edge >= 0.8)
    yield "volume2_confirm", (f.rvol >= 2) & (f.ext == 0)
    yield "lowrisk", f.risk <= 10
    yield "highrisk", f.risk >= 30


def run():
    frames = [prepare(s) for s in SYMS]
    data = pd.concat(frames, ignore_index=True)
    data.to_parquet(CACHE / "events.parquet", index=False)
    print("Raw", len(data), flush=True)
    results = []
    detail = []
    stops = []
    metrics = [f"{a}{h}" for h in (5, 15, 60) for a in ("ret", "dd", "eff", "pos", "win", "delay")] + ["risk"]
    for k, kind in enumerate(KINDS + ["all_shapes"]):
        f = data[data.k == k] if k < 6 else data
        # One directional observation per symbol/close. Skip two-sided conflicts, take nearest protection.
        f = f.sort_values(["symbol", "period", "i", "risk"])
        for label, mask in screens(f):
            selected = f.loc[mask]
            if selected.empty:
                continue
            key = selected.i.to_numpy() + selected.symbol.map({s: j for j, s in enumerate(SYMS)}).to_numpy() * 1000000
            conflict = pd.Series(key).duplicated(keep=False).values
            if conflict.any():
                both = selected[conflict].groupby(["symbol", "i"]).d.transform("nunique")
                selected = selected.drop(both[both > 1].index).drop_duplicates(["symbol", "i"])
            for period, x in selected.groupby("period", sort=False):
                base = dict(kind=kind, screen=label, period=PERIODS[period], raw=len(x))
                ids = x.i.to_numpy() + x.symbol.map({s: j for j, s in enumerate(sorted(SYMS))}).to_numpy() * 1000000
                part = x[thin(ids)]
                means = part.groupby("symbol")[metrics].mean()
                stats = means.mean().to_dict()
                stats.update(
                    n=len(part),
                    symbols=len(means),
                    positive8=(means.ret60 > 8).sum(),
                    dd95=part.dd60.quantile(0.95),
                    median60=part.ret60.median(),
                    raw60=x.ret60.mean(),
                )
                for cost in (1, 4, 8):
                    stats[f"net{2 * cost}"] = stats["ret60"] - 2 * cost
                results.append(dict(**base, **stats))
                if label == "all":
                    for s, row in means.iterrows():
                        detail.append(dict(**base, symbol=s, n=(part.symbol == s).sum(), **row.to_dict()))
                    for m in MULT:
                        attrs = ["trail", "mdd", "hold", "trendExit", "trendDD", "trendHold"]
                        cols = [a + str(m) for a in attrs]
                        values = part.groupby("symbol")[cols].mean()
                        stops.append(
                            dict(
                                **base,
                                n=len(part),
                                mult=m,
                                **dict(zip(attrs, values.mean())),
                                positive8=(values[cols[0]] > 8).sum(),
                                dd95=part[cols[1]].quantile(0.95),
                            )
                        )
                    if period == 2:
                        part.to_parquet(CACHE / f"{kind}-late.parquet", index=False)
        print(kind, len(results), flush=True)
    for name, rows in [("screens", results), ("symbols", detail), ("stops", stops)]:
        pd.DataFrame(rows).to_csv(OUT / f"contract-{name}.csv", index=False, float_format="%.5f")


if __name__ == "__main__":
    run()
