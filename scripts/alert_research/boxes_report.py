"""Aggregate the predefined box grid. Selection uses the June–August subset only."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from boxes import (
    CUTS,
    FAMILIES,
    FIELDS,
    GEOMETRY,
    INPUT,
    KEYS,
    LENGTHS,
    NAMES,
    OUT,
    PARAMS,
    STAGES,
    T,
    load,
    signals_for,
)


def parameters(idx):
    length, period, group, buffer, closes, shape = PARAMS[idx]
    return [length, period, GEOMETRY[group], buffer, closes, FAMILIES[shape]]


def metrics(data):
    # Condition on available events, but expose the symbol count for under-covered variants.
    counts = data[:, 0]
    active = counts > 0
    if not active.any():
        return {"n": 0, "symbols": 0, "min_n": 0}
    x = data[active, 1 : 1 + len(FIELDS)] / counts[active, None]
    agg = dict(zip(FIELDS, x.mean(axis=0)))
    score = (agg["bp5"] + agg["bp15"] + agg["bp60"]) / 3 - 0.05 * agg["dd60"] + 5 * agg["eff60"]
    agg.update(
        n=int(counts.sum()),
        symbols=int(active.sum()),
        min_n=int(counts.min()),
        score=score,
        positive=int((x[:, 10] > 0).sum()),
        over_cost=int((x[:, 10] > 8).sum()),
        median_symbol_bp60=np.median(x[:, 10]),
        all_n=int(data[:, -4].sum()),
    )
    agg.update(zip(("all_bp5", "all_bp15", "all_bp60"), (data[active, -3:] / data[active, -4:-3]).mean(axis=0)))
    agg.update(zip(("pooled_bp5", "pooled_bp15", "pooled_bp60"), data[:, [1, 6, 11]].sum(axis=0) / counts.sum()))
    return agg


def summarize(data):
    all_rows = []
    for idx in range(len(PARAMS)):
        row = {"id": idx, **dict(zip(KEYS, parameters(idx)))}
        all_rows.append({**row, **metrics(data[:, idx])})
    return pd.DataFrame(all_rows)


def select(frame):
    eligible = frame[(frame.n >= 300) & (frame.min_n >= 10)]
    winners = eligible.sort_values("score", ascending=False, kind="stable").drop_duplicates("shape")
    return winners.id.tolist()


def interval(sample, stage):
    # Resample whole days jointly across every contract, preserving within-day co-movement.
    length = (CUTS[stage + 1] - CUTS[stage]) // 1440
    days = (sample.i.to_numpy().astype(int) + 1 - CUTS[stage]) // 1440
    cols = pd.Categorical(sample.symbol).codes
    counts = np.zeros((length, cols.max() + 1), dtype=float)
    sums = counts.copy()
    np.add.at(counts, (days, cols), 1)
    np.add.at(sums, (days, cols), sample.bp60.to_numpy())
    rng = np.random.default_rng(20261225)
    weights = rng.multinomial(length, np.full(length, 1.0 / length), size=3000)
    denom = weights @ counts
    valid = (denom > 0).all(axis=1)
    if valid.sum() < 2500:
        return np.nan, np.nan
    values = ((weights[valid] @ sums) / denom[valid]).mean(axis=1)
    return np.quantile(values, [0.025, 0.975])


def detail(idx, series, data, selected):
    stage_rows, by_symbol, by_month = [], [], []
    raw = pd.concat(series, ignore_index=True)
    raw["month"] = pd.to_datetime(T[0] + raw.i.astype(int) + 1, unit="m", utc=True).dt.month
    for phase, label in enumerate(STAGES):
        block = raw[(raw.phase == phase) & (raw.keep == 1)]
        tags = dict(id=idx, stage=label, selected=int(idx in selected), **dict(zip(KEYS, parameters(idx))))
        expected = metrics(data[:, idx, phase])
        assert len(block) == expected["n"]
        if not len(block):
            continue
        grouped = block.groupby("symbol", observed=True)
        means = grouped[FIELDS].mean()
        np.testing.assert_allclose(means.mean(axis=0).to_numpy(), [expected[k] for k in FIELDS], atol=1e-9)
        expected["ex_best_symbol"] = means.bp60.drop(means.bp60.idxmax()).mean()
        lo, hi = interval(block, phase)
        expected.update(
            ci_low=lo,
            ci_high=hi,
            p95_dd60=block.dd60.quantile(0.95),
            worst_dd60=block.dd60.max(),
            worst_bp60=block.bp60.min(),
            median_bp60=block.bp60.median(),
        )
        for side in (0, 1):
            cut = block[block.long == side]
            prefix = "long" if side else "short"
            expected[prefix + "_n"] = len(cut)
            expected[prefix + "_bp60"] = cut.groupby("symbol").bp60.mean().mean()
        live = block[(block.zero_entry == 0) & (block.zero_exit60 == 0)]
        expected["traded_bp60"] = live.groupby("symbol").bp60.mean().mean()
        stage_rows.append({**tags, **expected})
        for symbol, row in means.iterrows():
            by_symbol.append({**tags, "symbol": symbol, "n": int(grouped.size()[symbol]), **row.to_dict()})
        for month, sub in block.groupby("month"):
            by_month.append(
                {**tags, "month": month, "n": len(sub), **sub.groupby("symbol")[FIELDS].mean().mean(axis=0).to_dict()}
            )
    return stage_rows, by_symbol, by_month


def write(table, path):
    table.to_csv(path, index=False, float_format="%.5g")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--work", type=Path, default=Path("/tmp/fa-alert-boxes-run"))
    args = parser.parse_args()
    data = np.stack([np.load(args.work / (s + ".npy")) for s in NAMES])
    train = summarize(data[:, :, 0])
    winners = select(train)
    print("Exploration winners", winners, flush=True)
    focus = sorted(
        set(winners)
        | {PARAMS.index((n, 20, 0, 0.2, 2, k)) for n in LENGTHS for k in range(2)}
        | {PARAMS.index((n, 20, g, 0.2, 2, k)) for n in (30, 240, 480, 960) for k in range(2) for g in (1, 2)}
    )
    for idx in winners:
        f = PARAMS[idx][-1]
        for other in PARAMS:
            if other[-1] == f and sum(a != v for a, v in zip(PARAMS[idx], other)) == 1:
                focus.append(PARAMS.index(other))
    # Retrospective diagnostics only. The apparent holdout standouts never enter the ranking.
    focus = sorted(set(focus) | {758, 764, 766, 836, 109})
    full = []
    for phase, stage in enumerate(STAGES):
        frame = train if not phase else summarize(data[:, :, phase])
        frame.insert(1, "stage", stage)
        full.append(frame)
    grid = pd.concat(full, ignore_index=True)
    write(grid, args.out / "boxes-grid.csv")
    print(
        grid.loc[
            (grid.id.isin(winners + [PARAMS.index((n, 20, 0, 0.2, 2, 0)) for n in LENGTHS])),
            ["id", "stage", *KEYS, "n", "symbols", "bp5", "bp15", "bp60", "dd60", "over_cost"],
        ].to_string(index=False),
        flush=True,
    )
    outputs = {idx: [] for idx in focus}
    for symbol in NAMES:
        x = load(args.input / (symbol + ".parquet"))
        for idx, rows in signals_for(x, focus):
            table = pd.DataFrame(rows, columns=["i", "phase", "keep", *FIELDS])
            table["symbol"] = symbol
            outputs[idx].append(table)
    tables = ([], [], [])
    for idx, series in outputs.items():
        ledger = pd.concat(series, ignore_index=True)
        ledger["entry_ms"] = (T[0] + ledger.i.astype(int) + 1) * 60000
        ledger.to_parquet(args.work / f"events-{idx}.parquet", index=False)
        for destination, body in zip(tables, detail(idx, series, data, winners)):
            destination.extend(body)
    for records, name in zip(tables, ("focus", "symbols", "months")):
        write(pd.DataFrame(records), args.out / f"boxes-{name}.csv")
    print("Detailed selections", len(focus), flush=True)


if __name__ == "__main__":
    main()
