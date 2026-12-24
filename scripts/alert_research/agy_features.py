"""Trailing, strictly pre-signal scales for the independent review experiments."""

import numpy as np
import pandas as pd
from numba import njit
from contract_events import CACHE, SYMS, load


@njit(cache=True)
def robust(log_returns):
    sigma = np.zeros(len(log_returns) + 1)
    for i in range(1440, len(sigma)):
        r = log_returns[i - 1440 : i - 1]
        sigma[i] = np.median(np.abs(r - np.median(r))) * 1.4826 * np.sqrt(60)
    return sigma


def calculate(sym):
    _, x = load(sym)
    o, h, l, c, q = (pd.Series(v) for v in x.T)
    tr = np.maximum(h, c.shift()) - np.minimum(l, c.shift())
    # The archived panels do not have base volume. Approximate from typical price.
    vwap = q.rolling(1440).sum().shift() / (3 * q / (h + l + c)).rolling(1440).sum().shift()
    result = pd.DataFrame(
        dict(
            sigma=robust(np.diff(np.log(c.to_numpy()))),
            vwap=vwap,
            width=(h.rolling(60).max() - l.rolling(60).min()).shift() / c.shift(),
            tr60=tr.rolling(60).median().shift(),
            tr24=tr.rolling(1439).median().shift(),
            q60=q.rolling(60).median().shift(),
            atr=tr.rolling(20).mean().shift(),
        )
    )
    result.to_parquet(CACHE / f"pre-{sym}.parquet", index=False)
    print(sym, flush=True)


if __name__ == "__main__":
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(max_workers=4) as pool:
        list(pool.map(calculate, SYMS))


def wave_seeds(x, features):
    from contract_events import metrics

    logs = np.log(x[:, 3])
    wr = (features.width / features.sigma).to_numpy()
    active = {1: 0, -1: 0}
    for i in np.flatnonzero((wr >= 0.50) & (wr <= 1.80)):
        scale = features.atr.iat[i]
        if not scale > 0:
            continue
        for d in (1, -1):
            level = x[i - 60 : i, 1].max() if d == 1 else x[i - 60 : i, 2].min()
            if i >= active[d] and d * (x[i, 3] - level) > 0.2 * scale and metrics(logs, i - 60, i)[2] <= 0.55:
                yield (i, 1, d, level, scale, level - d * 1.15 * scale, 75.0, i + 10)
                active[d] = i + 10


def normalized_wave():
    from concurrent.futures import ProcessPoolExecutor
    from contract_events import replay

    with ProcessPoolExecutor(max_workers=3) as pool:
        list(pool.map(replay, SYMS, [True] * len(SYMS)))
