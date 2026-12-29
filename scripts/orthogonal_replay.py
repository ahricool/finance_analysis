"""Replay R3_11 with the FA engine. From FA root: python -B scripts/orthogonal_replay.py DISCOVERY_ROOT."""

from datetime import date, timedelta
import gzip
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from export_performance import OUTPUT, dump, write_stock

REASONS = {
    "超跌止损": "SL",
    "市场门控退出": "gate_off",
    "超跌止盈": "tp",
    "反弹收复MA5": "rebound",
    "达到持有期限": "time",
}


def simulate(x, spec, batch, instruments):
    from finance_analysis.stock_strategies import orthogonal as model
    from finance_analysis.stock_strategies.engine import advance, initial_state
    from finance_analysis.stock_strategies.features import DailyInputs

    dates = list(map(date.fromisoformat, x.d))
    ix = {code: j for j, code in enumerate(x.codes)}
    benchmark = x.codes[x.b]
    state = initial_state()
    daily, fills, signals = [], [], {}
    for i in range(x.start, len(dates)):
        d = dates[i]
        nd = dates[i + 1] if i + 1 < len(dates) else d + timedelta(days=1)
        obs = model.snapshot(batch, i)
        plan = state["plan"] or {}
        needed = set(state["positions"]) | {v["code"] for v in plan.get("candidates", [])}
        needed.update(obs["scores"])
        needed.add(benchmark)
        features, prices = {}, {}
        for k in needed:
            j = ix[k]
            features[k] = dict(
                close=x.c[i, j],
                valid=x.valid[i, j],
                high=x.h[i, j],
                open=x.o[i, j],
                previous_close=x.c[i - 1, j],
                ma5=x.ma[5][i, j],
                atr=x.atr[i, j],
            )
            prices[k] = {x.d[i - 1]: x.c[i - 1, j]}
            if k in state["positions"]:
                anchor = state["positions"][k]["mark_date"]
                prices[k][anchor] = x.c[x.d.searchsorted(anchor), j]
        data = DailyInputs(
            "CN",
            d,
            nd,
            d.month != nd.month,
            features,
            instruments,
            (),
            (),
            (),
            prices=prices,
            trends={"orthogonal": obs},
            benchmark=benchmark,
        )
        cash = state["cash"]
        state, row = advance(spec, state, data, dates[x.start])
        value = sum(p["quantity"] * p["mark"] for p in state["positions"].values())
        daily.append(
            dict(
                date=str(d),
                nav=row["nav"],
                cash=state["cash"],
                position_value=value,
                book={s: p["quantity"] for s, p in state["positions"].items()},
            )
        )
        for f in row["payload"]["fills"]:
            buy = f["action"] == "BUY"
            cash -= (f["amount"] if buy else -f["amount"]) + f["fee"]
            fills.append(
                dict(
                    date=str(d),
                    signal=f["signal_date"],
                    code=f["code"],
                    quantity=f["quantity"],
                    leg=f["leg"],
                    side=f["action"],
                    price=f["price"],
                    fee=f["fee"],
                    notional=f["amount"],
                    cash=cash,
                    reason="entry" if buy else "/".join(REASONS[v] for v in f["reasons"]),
                )
            )
            if buy:
                signals[str(d), f["code"]] = (f["entry_score"], f["factor_bucket"], plan["market"]["regime"])
    return daily, fills, signals


def metrics(r, url):
    result = {
        key: r[key]
        for key in (
            "cagr_pct",
            "sharpe",
            "calmar",
            "final_nav",
            "avg_hold_days",
            "avg_hold_sessions",
            "buys",
            "etf_buys",
            "top5_removed_cagr_pct",
            "ret_2022_pct",
            "ret_2023_pct",
            "ret_2024_pct",
            "ret_2025_pct",
            "ret_2026_pct",
        )
    }
    result.update(
        research_url=url,
        maxdd_pct=r["dd_pct"],
        fills=r["fills_count"],
        closed_trades=r["trades"],
        avg_daily_trades=r["trades_per_day"],
        t2_cagr_pct=r["T2_cagr_pct"],
        t2_maxdd_pct=r["T2_dd_pct"],
        u10_cagr_pct=r["U10_cagr_pct"],
        double_cost_cagr_pct=r["S20_cagr_pct"],
        ew4_cagr_pct=r["EW4_cagr_pct"],
        ew4_maxdd_pct=r["EW4_dd_pct"],
        ew4_sharpe=r["EW4_sharpe"],
        ew4_calmar=r["EW4_calmar"],
    )
    for field in ("daily_hold_jaccard", "both_active_hold_jaccard", "daily_ret_corr", "same_day_buy_overlap"):
        result["max_" + field] = max(r[f"{peer}_{field}"] for peer in ("H1", "H2", "CN1_v2"))
    return result


def compare_previous_adv(x, spec, batch, instruments, fills, threshold):
    """Sensitivity only. An extra signal-minus-one filter is absent from the frozen T+1 execution."""
    scores, market = batch
    prior = pd.DataFrame(x.raw_adv[:, : len(instruments)], columns=scores.columns).shift()
    mask = prior >= threshold
    excluded = [f for f in fills if f["side"] == "BUY" and not mask.at[x.d.searchsorted(f["signal"]), f["code"]]]
    days, other, _ = simulate(x, spec, (scores.where(mask), market), instruments)
    nav = np.array([v["nav"] for v in days])
    years = ((date.fromisoformat(days[-1]["date"]) - date.fromisoformat(days[0]["date"])).days + 1) / 365.25
    print(
        "Extra prior ADV20 filter:",
        len(excluded),
        "excluded buys,",
        len(other),
        "fills,",
        f"CAGR {(nav[-1] / nav[0]) ** (1 / years) - 1:.6%}, DD {(nav / np.maximum.accumulate(nav) - 1).min():.6%}",
    )


def replay(root):
    if not __debug__:
        raise RuntimeError("Replay requires assertions")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from finance_analysis.stock_strategies import orthogonal as model
    from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES, INITIAL_CAPITAL

    spec = next(s for s in ACTIVE_STRATEGIES if s.family == model.MR)
    tag = spec.source_id("CN")
    runs = root / "data/runs"
    folder = runs / model.ROUND / "cn_r3"
    summary = json.loads((folder / "summary.json").read_bytes())
    r = summary["saved_results"][tag]
    path = folder / "winners_ledgers.json.gz"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == summary["files"][path.name]["sha256"]
    with gzip.open(path) as f:
        frozen = json.load(f)
    assert frozen["capital"] == INITIAL_CAPITAL and frozen["fee_per_side"] == model.COST
    account = frozen["accounts"][tag]
    # Only the panel loader is shared. No research scores, candidates or holdings enter the FA simulation.
    sys.path.insert(0, str(runs / "2026-12-26-orthogonal-high-cagr/cn"))
    import run_pass1 as source

    x = source.panel()
    codes = x.codes[: len(x.pools["all"])]
    assert len(codes) == 3800
    names = pd.read_parquet(source.UNIV).drop_duplicates("code").set_index("code").name.dropna().to_dict()
    instruments = {k: dict(type="STOCK", name=names.get(k)) for k in codes}
    raw = {
        k: pd.DataFrame(arr[:, : len(codes)], columns=codes)
        for k, arr in (("open", x.o), ("close", x.c), ("amount", x.a))
    }
    raw["benchmark"] = pd.DataFrame(np.broadcast_to(x.c[:, x.b, None], raw["close"].shape), columns=codes)
    batch = model.panels(raw)
    daily, fills, signals = simulate(x, spec, batch, instruments)
    assert len(daily) == len(account["daily"]) == 1015
    assert len(fills) == len(account["fills"]) == r["fills_count"]
    for actual, expected in zip(fills, account["fills"], strict=True):
        assert actual == expected, (actual, expected)
    for actual, expected in zip(daily, account["daily"], strict=True):
        assert actual == expected, (actual, expected)
    assert daily[-1]["nav"] == r["final_nav"]
    error = max(abs(a[k] - b[k]) for a, b in zip(daily, account["daily"]) for k in ("nav", "cash"))
    print(
        tag, len(daily), "sessions, max NAV/cash error", error, "CNY,", len(fills), "fills, 0 differences", flush=True
    )
    compare_previous_adv(x, spec, batch, instruments, fills, model.ADV)
    rows = [dict(v, symbol=v["code"]) for v in fills]
    df = write_stock(x, rows, spec.key, "CN", names, lambda buy, j: signals[buy["date"], buy["symbol"]])
    assert len(df) == r["trades"]
    target = OUTPUT.parent / "research.json"
    catalog = json.loads(target.read_bytes())
    catalog[spec.key] = metrics(r, spec.describe("CN")["metadata"]["research_url"])
    dump(target, catalog)


if __name__ == "__main__":
    replay(Path(sys.argv[1]).resolve())
