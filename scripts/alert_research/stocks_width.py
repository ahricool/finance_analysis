"""Matched-clock width test. A price channel isolates lookback, it is not FA's full box setup."""

import hashlib
from stocks import HORIZONS, OUT, SOURCE, np, pd, sliding_window_view
from stocks_summary import stats


def paths(x, rows, minutes, side):
    entry = x[rows, minutes + 1, 0, None]
    p = x[rows[:, None], minutes[:, None] + np.arange(1, 61)]
    side = side[:, None]
    returns = (p[:, :, 3] / entry - 1) * side * 1e4
    peaks = np.maximum.accumulate(
        np.maximum(1, 1 + (np.where(side > 0, p[:, :, 1], p[:, :, 2]) / entry - 1) * side), axis=1
    )
    drawdown = (1 - (1 + (np.where(side > 0, p[:, :, 2], p[:, :, 1]) / entry - 1) * side) / peaks) * 1e4
    for t in HORIZONS:
        yield {
            f"ret{t}": returns[:, t - 1],
            f"delay{t}": (p[:, t - 1, 3] / p[:, 1, 0] - 1) * side[:, 0] * 1e4,
            f"positive{t}": (returns[:, :t] > 0).mean(axis=1) * 100,
            f"eff{t}": returns[:, t - 1]
            / np.maximum(np.abs(np.diff(returns[:, :t], axis=1, prepend=0)).sum(axis=1), 1e-12),
            f"dd{t}": drawdown[:, :t].max(axis=1),
        }


def scan(file, external):
    with np.load(file) as f:
        dates, symbols, minutes, panel = f["dates"], f["symbols"], f["minutes"], f["bars"]
    if external:
        with np.load(SOURCE / "panels/seen.npz") as f:
            keep = ~np.isin(symbols, f["symbols"])
        panel, symbols = panel[:, :, keep], symbols[keep]
    day = np.repeat(dates, len(symbols))
    symbol = np.tile(symbols, len(dates))
    x = panel.transpose(0, 2, 1, 3).reshape(len(day), panel.shape[1], 5).astype(float)
    o, h, l, c, v = x.transpose(2, 0, 1)
    good = np.isfinite(x).all(2) & (l > 0) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c)) & (v > 0)
    good &= np.arange(x.shape[1])[None, :] < np.repeat(minutes, len(symbols))[:, None]
    good[(day > "2026-11-17") | ((symbol == "SPCX.US") & (day < "2026-06-12"))] = False
    valid = sliding_window_view(good, 301, axis=1).all(-1)

    # First eligible signal is the close of bar 241, last is bar 330.
    def prior(a, width):
        return sliding_window_view(a[:, 240 - width : -61], width, axis=1)

    tr = np.maximum(h[:, 1:], c[:, :-1]) - np.minimum(l[:, 1:], c[:, :-1])
    scale = prior(np.pad(tr, ((0, 0), (1, 0))), 20).mean(-1)
    close = c[:, 240:-60]
    for width in (15, 30, 60, 120, 240):
        hi, lo = prior(h, width).max(-1), prior(l, width).min(-1)
        for factor in (0.0, 0.2, 0.5):
            side = (close > hi + scale * factor).astype(int) - (close < lo - scale * factor).astype(int)
            active = (side != 0) & valid & (scale > 0)
            first = np.argmax(active, axis=1)
            rows, j = np.nonzero(active & (np.arange(active.shape[1])[None, :] >= first[:, None] + 60))
            initial = np.flatnonzero(active.any(1))
            extra = np.r_[True, rows[1:] != rows[:-1]] if len(rows) else np.array([], dtype=bool)
            rows, j = np.r_[initial, rows[extra]], np.r_[first[initial], j[extra]]
            data = dict(day=day[rows], symbol=symbol[rows], width=width, buffer_atr=factor)
            for fields in paths(x, rows, j + 240, side[rows, j]):
                data.update(fields)
            yield pd.DataFrame(data)


if __name__ == "__main__":
    for external in (False, True):
        prefix = "stocks_external" if external else "stocks"
        manifest = pd.read_csv(OUT / f"{prefix}_inputs.csv")
        chunks = []
        for item in manifest.itertuples():
            file = SOURCE.parent / item.path
            assert hashlib.sha256(file.read_bytes()).hexdigest() == item.sha256
            chunks.extend(scan(file, external))
        df = pd.concat(chunks, ignore_index=True)
        df["period"] = np.where(df.day < "2026-06", "train", np.where(df.day < "2026-09", "validation", "late"))
        summary = []
        for (width, factor), events in df.groupby(["width", "buffer_atr"]):
            for name, part in [("full", events), *events.groupby("period")]:
                summary.append(dict(width=width, buffer_atr=factor, **stats(part, "channel", name)))
        pd.DataFrame(summary).to_csv(OUT / f"{prefix}_width.csv", index=False, float_format="%.5f")
