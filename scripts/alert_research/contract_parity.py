"""Compare stratified minute samples with FA's complete 120-bar setup replay and 24h statistics."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import numpy as np
import pandas as pd

from contract_events import CACHE, OUT, SYMS, KINDS, load
from finance_analysis.integrations.market_data.realtime_state.models import CandleState
from finance_analysis.intraday_options.opportunities import calculate_opportunities
from finance_analysis.intraday_options.opportunity_tracking import alert_candidates
from finance_analysis.intraday_options.scoring import trend_summary
from finance_analysis.intraday_options.rules import StartPolicy
from finance_analysis.intraday_options.alert_window import context_24h, recovery_history


def run():
    rows = []
    rng = np.random.default_rng(20261225)
    for sym in SYMS:
        times, x = load(sym)
        df = pd.read_parquet(CACHE / f"{sym}.parquet")
        trend = np.load(CACHE / f"{sym}.npy")
        ids = set(rng.choice(np.arange(1600, len(x) - 61), 24, replace=False))
        for _, part in df.groupby(["k", "ext"]):
            ids.update(rng.choice(part.i, min(5, len(part)), replace=False))
        groups = {i: g for i, g in df[df.i.isin(ids)].groupby("i")}
        rv = np.log(pd.Series(x[:, 3])).diff().pow(2).rolling(1439).sum().pow(0.5) * 100
        for i in sorted(ids):
            bars = []
            for j in range(i - 119, i + 1):
                t = datetime.fromtimestamp(times[j] / 1000, UTC)
                bars.append(
                    CandleState(
                        sym + "USDT",
                        t,
                        *(Decimal(str(a)) for a in x[j, :4]),
                        1,
                        None,
                        None,
                        True,
                        t + timedelta(minutes=1),
                        "archive",
                    )
                )
            summary = trend_summary(bars, bars[0].bar_time)[0]
            direction = {"bullish": 1, "bearish": -1}.get(summary["direction"], 0)
            minutes = [(int(times[j] // 60000) + 1, *x[j, [2, 1, 3]]) for j in range(i - 1439, i + 1)]
            inputs = calculate_opportunities(bars, StartPolicy())
            inputs["branches"] = [e for e in inputs["branches"] if e["kind"] != "trend_recovery"] + recovery_history(
                minutes
            )
            real = alert_candidates(inputs)
            expected = sorted(
                (
                    KINDS.index(e["kind"]),
                    1 if e["direction"] == "bullish" else -1,
                    int(e["status"] == "extended"),
                    e["quality_score"],
                )
                for e in real
            )
            got = sorted((e.k, e.d, e.ext, e.quality) for e in groups[i].itertuples()) if i in groups else []
            context = context_24h(minutes)
            rows.append(
                [
                    sym,
                    int(times[i]),
                    expected == got,
                    summary["score"] == trend[i, 0] and direction == trend[i, 1],
                    abs(context["realized_volatility_pct"] - rv[i]) < 1e-8,
                    str(expected),
                    str(got),
                ]
            )
        print(sym, len(rows), sum(not r[2] for r in rows), flush=True)
    checks = pd.DataFrame(rows, columns="symbol ms shapes trend volatility expected got".split())
    checks.to_csv(OUT / "contract-parity.csv", index=False)
    assert not checks.empty and checks[["shapes", "trend", "volatility"]].all().all()


if __name__ == "__main__":
    run()
