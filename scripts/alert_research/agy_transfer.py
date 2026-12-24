"""Evaluate the same hypotheses on every remaining complete panel in the source archive."""

from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import pandas as pd

from agy_experiments import experiments, summarize
from agy_features import calculate
from contract_events import CACHE, OUT, SOURCE, load, replay
from contract_metrics import prepare

OTHER = ("CL", "SNDK", "SPCX")


def build(sym):
    calculate(sym)
    replay(sym)
    replay(sym, True)
    events = prepare(sym)
    parts = pd.concat(list(experiments(sym, events)), ignore_index=True)
    parts.to_parquet(CACHE / f"transfer-{sym}.parquet", index=False)
    x = load(sym)[1]
    return dict(
        symbol=sym + "USDT",
        bars=len(x),
        zero_quote=int((x[:, 4] == 0).sum()),
        sha256=sha256((SOURCE / f"{sym}USDT.parquet").read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    with ProcessPoolExecutor(max_workers=3) as pool:
        pd.DataFrame(list(pool.map(build, OTHER))).to_csv(OUT / "agy-transfer-inputs.csv", index=False)
    frame = pd.concat([pd.read_parquet(CACHE / f"transfer-{sym}.parquet") for sym in OTHER], ignore_index=True)
    summarize(frame, prefix="agy-transfer")
