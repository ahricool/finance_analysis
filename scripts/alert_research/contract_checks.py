"""Synchronously resample UTC days across contracts and check path calculations from raw bars."""

import numpy as np
import pandas as pd

from contract_events import CACHE, CUTS, KINDS, OUT, SYMS, load


def uncertainty(events):
    days = np.arange(CUTS[2] // 86400000, CUTS[3] // 86400000)
    weights = np.random.default_rng(20261225).multinomial(len(days), np.full(len(days), 1 / len(days)), 5000)
    pooled = events.groupby(["day", "symbol"]).ret60.agg(["sum", "size"]).unstack().reindex(days).fillna(0)
    totals = weights @ pooled["sum"].to_numpy()
    counts = weights @ pooled["size"].to_numpy()
    # Only use draws that still include the entire set of represented contracts.
    valid = np.all(counts > 0, axis=1)
    if valid.sum() < 1000:
        return dict(draws=valid.sum(), ci_low=np.nan, ci_high=np.nan)
    left, right = np.quantile((totals[valid] / counts[valid]).mean(axis=1), [0.025, 0.975])
    return dict(draws=valid.sum(), ci_low=left, ci_high=right)


def run():
    rng = np.random.default_rng(1212)
    arrays = {sym: load(sym)[1] for sym in SYMS}
    results = []
    for kind in KINDS + ["all_shapes"]:
        events = pd.read_parquet(CACHE / f"{kind}-late.parquet")
        means = events.groupby("symbol").ret60.mean()
        assert events.groupby("symbol").i.diff().dropna().min() >= 60
        sample = events.iloc[rng.choice(len(events), min(100, len(events)), replace=False)]
        for row in sample.itertuples():
            bars = arrays[row.symbol][row.i + 1 : row.i + 61]
            path = np.c_[bars[:, 1:3] if row.d > 0 else bars[:, 2:0:-1], bars[:, 3]].ravel()
            equity = np.r_[1, 1 + row.d * (path / bars[0, 0] - 1)]
            drawdown = 1 - equity / np.maximum.accumulate(equity)
            for h in (5, 15, 60):
                assert abs(getattr(row, f"dd{h}") - 10000 * drawdown[: 3 * h + 1].max()) < 1e-7
                assert abs(getattr(row, f"ret{h}") - 10000 * (equity[3 * h] - 1)) < 1e-7
        results.append(
            dict(
                kind=kind,
                n=len(events),
                checks=len(sample),
                ret60=means.mean(),
                **uncertainty(events),
                best=means.idxmax(),
                without_best=means.drop(means.idxmax()).mean(),
                worst_dd=events.dd60.max(),
                dd95=events.dd60.quantile(0.95),
            )
        )
    frame = pd.DataFrame(results)
    frame.to_csv(OUT / "contract-checks.csv", index=False, float_format="%.5f")
    print(frame.round(2).to_string(index=False))


if __name__ == "__main__":
    run()
