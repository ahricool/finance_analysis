"""Check adverse path execution, signal prefix invariance, and the frozen baseline."""

import numpy as np
import pandas as pd
from agy_experiments import identify, protection
from contract_events import CACHE, OUT, SYMS, load


def verify():
    raw = pd.read_parquet(CACHE / "events.parquet")
    # Cut future candles and events. Later invalidations cannot change an earlier rejection or relay.
    rng = np.random.default_rng(20261225)
    for sym in SYMS:
        _, x = load(sym)
        f = pd.read_parquet(CACHE / f"pre-{sym}.parquet")
        data = raw[raw.symbol.eq(sym) & raw.i.ge(1440)]
        for end in rng.integers(2000, len(x) - 120, size=20):
            local = data[data.i.between(end - 120, end + 60)]
            full = identify(local, x, f)
            partial = identify(local[local.i <= end], x[: end + 1], f.iloc[: end + 1])
            pd.testing.assert_frame_equal(full[full.i <= end], partial)
    # Symmetric initial stop, adverse opening gap and next-bar ratchet.
    for d in (1, -1):
        x = np.tile([100.0, 101.0, 99.0, 100.0, 10.0], (1502, 1))
        states = np.full((len(x), 3), d, dtype=float)
        args = (
            x,
            states,
            np.array([1440]),
            np.array([d]),
            np.array([100.0 - 2 * d]),
            np.full((2, len(x)), np.nan),
            0.35,
            1.0,
            False,
        )
        x[1442, 0] = 100.0 - 3 * d
        x[1442, 2 if d > 0 else 1] = 100.0 - 4 * d
        assert np.allclose(protection(*args)[0, :3], [-300, 10000 * (1 - 97 / 101), 2])
        x[1442, :4] = [100.0, 101.0, 99.0, 100.0]
        x[1441, 3] = 100.0 + 2 * d
        x[1441, 1 if d > 0 else 2] = 100.0 + 2 * d
        x[1442, 0] = 100.0 + d
        assert np.allclose(protection(*args)[0, [0, 2]], [30, 2])
    a = pd.read_csv(OUT / "agy-results.csv")
    b = pd.read_csv(OUT / "contract-screens.csv")
    metrics = ["n", "ret5", "ret15", "ret60", "dd60", "pos60", "eff60"]
    pd.testing.assert_frame_equal(
        a.query("label=='raw' and asset=='all'").set_index("period")[metrics].sort_index(),
        b.query("kind=='all_shapes' and screen=='all'").set_index("period")[metrics].sort_index(),
    )
    print("200 prefix checks, four stop checks and three baseline periods passed")


if __name__ == "__main__":
    verify()
