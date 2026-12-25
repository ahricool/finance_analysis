"""Offline export. Run uv run python scripts/export_performance.py DISCOVERY_ROOT from the FA repository root."""

from pathlib import Path
import json
import csv
import tempfile
import subprocess
import sys
import numpy as np
import pandas as pd

OUTPUT = Path("src/finance_analysis/performance/ledgers")
REASONS = {
    1: "策略信号",
    2: "金字塔加仓",
    20: "初始止损",
    21: "锁盈止损",
    22: "追踪止损",
    23: "提前退出",
    24: "分批止盈",
    3: "金字塔加仓",
    4: "强平",
    5: "再平衡",
}


FIELDS = (
    "opened closed symbol quantity entry exit gross fee funding slippage mfe mae leverage "
    "entry_reason exit_reason regime name entry_score factor_bucket"
).split()
STOCKS = {
    "CN": dict(
        cn_dual20_s2_tilt65="H1_p5_b35_f1_B",
        cn_allmarket_20cm_bonus="H2_s2_w65_b35_A",
        cn_allmarket_p60_n5="CN1_v2_br40",
        cn_largecap_s2_150m="H4_all_s2_B",
    ),
    "US": dict(
        regression_dd20="regression_dd20",
        us_resid_reg_5="Resid_reg_5",
        us_ndx100_p60_s4="P60_ndx_4",
        us_high52w_reg_5="High52_5",
    ),
}


def export_stocks(run):
    for market, mapping in STOCKS.items():
        zone, folder = ("Asia/Shanghai", "cn") if market == "CN" else ("America/New_York", "us/final4")
        for key, stem in mapping.items():
            data = pd.read_parquet(run / folder / "ledgers" / f"{market.lower()}_{stem}.parquet")
            for column in ("opened", "closed"):
                data[column] = [pd.Timestamp(f"{day} 09:30", tz=zone).value // 1_000_000 for day in data[column]]
            np.testing.assert_allclose(data.net, data.gross - data.fee, atol=1e-6)
            data["leverage"] = 1
            data["funding"] = data["slippage"] = 0
            data.sort_values("closed", kind="stable")[FIELDS].to_csv(OUTPUT / f"{market}-{key}-fixed.csv", index=False)


def bucket(score):
    if abs(score) >= 1:
        return "强信号(|s|≥1.0)"
    return "中信号(0.5–1.0)" if abs(score) >= 0.5 else "常规信号(<0.5)"


def export(panel, trades, key, mode, benchmark, events):
    """Allocate carry and entry costs to reductions; funding precedes fills at a bar boundary."""
    rows = []
    for (symbol, _sleeve), group in trades.groupby(["symbol", "sleeve"]):
        j = list(panel.symbols).index(symbol)
        valid = panel.valid[:, j]
        close = pd.Series(np.where(valid, panel.c[:, j], np.nan)).ffill().to_numpy()
        settlements = events[events.symbol == symbol]
        carry = np.zeros(len(close))
        np.add.at(carry, panel.ms.searchsorted(settlements.ms), settlements.unit_cash)
        qty = basis = funding = mfe = mae = 0.0
        last = 0
        for fill in group.itertuples():
            t = panel.ms.searchsorted(fill.ms)
            dq, px = fill.signed_qty, fill.price
            slip = abs(dq) * abs(px - px / (1 + np.sign(dq) * 0.00015))
            if qty:
                funding += qty * carry[last + 1 : t + 1].sum()
                # Only completed bars. Never use a stop bar's post-exit high/low.
                prices = close[last:t][valid[last:t]]
                ret = np.sign(qty) * (np.append(prices, px) / basis - 1)
                mfe, mae = max(mfe, ret.max()), min(mae, ret.min())
            last = t
            if not qty:
                score = fill.entry_score
                basis, opened, leverage, reason = px, fill.ms, fill.leverage, fill.reason
                fees, slippage, funding, mfe, mae = 0.0, 0.0, 0.0, 0.0, 0.0
            if qty * dq >= 0:
                basis = (qty * basis + dq * px) / (qty + dq)
                fees += fill.fee
                slippage += slip
            else:
                fraction = abs(dq / qty)
                assert fraction <= 1.0000001
                assert abs(fill.realized_pnl + dq * (px - basis)) < 1e-5
                rows.append(
                    [
                        opened,
                        fill.ms,
                        symbol,
                        -dq,
                        basis,
                        px,
                        fill.realized_pnl,
                        fees * fraction + fill.fee,
                        funding * fraction,
                        slippage * fraction + slip,
                        mfe,
                        mae,
                        leverage,
                        REASONS[reason],
                        REASONS[fill.reason],
                        benchmark.get(opened // 86400000, "未知"),
                        "",
                        score,
                        bucket(score),
                    ]
                )
                fees *= 1 - fraction
                funding *= 1 - fraction
                slippage *= 1 - fraction
            qty += dq
            if abs(qty * px) < 1e-6:
                qty = 0.0
    path = OUTPUT / f"{key}-{mode}.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(FIELDS)
        for row in sorted(rows, key=lambda r: r[1]):
            writer.writerow(row)
    check_csv(path, pd.DataFrame(sorted(rows, key=lambda r: r[1]), columns=FIELDS))


def check_csv(path, expected):
    actual = pd.read_csv(path, float_precision="round_trip", keep_default_na=False)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True, check_dtype=False)


def regimes(panel):
    prices = pd.Series(np.where(panel.valid[:, 0], panel.c[:, 0], np.nan), index=panel.ms // 86400000)
    moves = prices.groupby(level=0).last().shift(1).pct_change(20, fill_method=None).dropna()
    return {day: "上涨" if move >= 0.03 else "下跌" if move <= -0.03 else "震荡" for day, move in moves.items()}


EVOLUTION = "2026-12-22-evolution-3markets"
PERP = {
    "AD402": (12, "perp_gk_exp_ccgk_early_8h_1x"),
    "M01": (4, "perp_macro_squeeze_8h_1x"),
    "Y107": (7, "perp_vchan_semivol_8h_1x"),
}
US = {
    "M2": (4, "us_sp500_idio_beta_s4"),
    "T1": (5, "us_ndx_amihud_idio_s4"),
    "Y3_7": (7, "us_ndx_rvol_accel_idio_s4"),
    "AD1_6": (12, "us_ndx_amihud_upvol_barbell_s4"),
}


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False, default=lambda n: n.item()) + "\n")


def export_perp(root, work):
    """Use R12's inherited R4/R7 code and verify every field of every archived fill."""
    path = root / "perp/round_12"
    sys.path.insert(0, str(path))
    import types

    run = types.ModuleType("replay")
    source = (path / "run.py").read_text().replace('str(R/".jit")', 'str(work/".jit")').replace("str(R)", "str(work)")
    run.work = work
    exec(compile(source, str(path / "run.py"), "exec"), vars(run))
    import stats
    from finance_analysis.factors import perp_evolution as fa

    src = run.load()
    b = run.prepare(src, "LEAD15")
    h = b.h
    raw = {
        k: pd.DataFrame(getattr(h, col + "_1h")).where(h.valid_1h)
        for k, col in zip("open high low close".split(), "ohlc")
    }
    raw["funding_rate"] = pd.DataFrame(h.ann_fr_1h)
    features = fa.features(raw)
    benchmark = regimes(b.q)
    target = OUTPUT.parents[1] / "crypto_strategy/research_v2.json"
    source = root.parent / "2026-12-22-high-cagr-factors/perp"
    catalog = json.loads((source / "perp_research_v3_export.json").read_bytes())
    for id, (n, key) in PERP.items():
        folder = root / f"perp/round_{n}"
        cfg = next(x for x in json.loads((folder / "configs.json").read_bytes()) if x["id"] == id)
        x = types.SimpleNamespace(**cfg)
        signals = run.signal(b.f, x)
        local = {"AD402": fa.early, "M01": fa.squeeze, "Y107": fa.union}[id](features)
        for a, y in zip(signals, (*local, features.risk24), strict=True):
            np.testing.assert_array_equal(a, y.fillna(0).to_numpy())
        metrics = pd.read_csv(folder / "metrics.csv", float_precision="round_trip")
        metrics = metrics[metrics.id == id].set_index(["early", "mode"])
        flex = metrics.loc[(False, "flex")]
        hist = metrics.loc[(True, "flex")]
        data = dict(
            flexible_avg_leverage=flex.avg_lev,
            flexible_max_leverage=int(flex.max_lev),
            flexible_liquidations=int(flex.cross_liqs + flex.iso_liqs),
            historical_max_dd_pct={},
            windows_3_5_10d={},
            h2_oos_flexible_return_pct=flex.h2_ret_pct,
            h2_oos_flexible_max_dd_pct=flex.h2_dd_pct,
            historical_cagr_pct=hist.cagr_pct,
            historical_liquidations=int(hist.cross_liqs + hist.iso_liqs),
            peak_margin_pct=flex.peak_margin_pct,
            intrabar_margin_pct=flex.intrabar_margin_pct,
            avg_hold_hours=flex.avg_hold_hours,
            avg_daily_trades=flex.trades_per_day,
            double_cost_cagr_pct=json.loads((folder / "audit.json").read_bytes())["cost_sensitivity"][id]["2x"][
                "cagr_pct"
            ],
        )
        for mode, label, field in [("1x", "fixed", "fixed_1x"), ("flex", "flexible", "flexible")]:
            r = run.simulate(b, x, mode, sig=signals)
            frozen = pd.read_parquet(folder / f"ledgers/1m_{mode}_{id}.parquet")
            for col, y in zip(
                ("ms", "symbol", "signed_qty", "price", "reason", "lev"),
                (r[23], np.array(b.q.symbols)[r[24]], r[25] * r[26], r[27], r[30], r[31]),
                strict=True,
            ):
                np.testing.assert_array_equal(frozen[col], y)
            frozen["sleeve"] = 0
            frozen["fee"], frozen["realized_pnl"], frozen["leverage"] = r[28], r[29], r[31]
            frozen["entry_score"] = signals[0][b.hr[b.ms.searchsorted(r[23])], r[24]]
            export(b.q, frozen, key, label, benchmark, src[1])
            row = metrics.loc[(False, mode)]
            for metric in ["cagr_pct", "max_dd_pct", "sharpe", "calmar", "return_pct"]:
                data[field + "_" + metric] = row[metric]
            data["historical_max_dd_pct"][field] = metrics.loc[(True, mode), "max_dd_pct"]
            data["windows_3_5_10d"][field] = stats.windows(b.ms, r[33], 1)
            print(id, mode, len(frozen), flush=True)
        catalog[key] = data
    key = "tradfi_trend_recovery_4h_1x"
    cash, events = src[:2]
    for mode, label in [("1x", "fixed"), ("flex", "flexible")]:
        trades = pd.read_parquet(source / f"ledgers/trades_perp-2_1m_{mode}.parquet")
        assert trades.strategy.eq(key).all()
        export(cash, trades, key, label, regimes(cash), events)

    def grid(panel, cost):
        frame = pd.read_csv(source / f"grid_{panel}.csv", float_precision="round_trip")
        return frame[(frame.id == "T11") & (frame["mode"] == "flex") & (frame.cost_mult == cost)].iloc[0]

    hist, flex = grid("5y", 1), grid("1m", 1)
    catalog[key].update(
        historical_cagr_pct=hist.cagr_pct,
        historical_liquidations=int(hist.cross_liqs + hist.iso_liqs),
        peak_margin_pct=100 * flex.peak_margin,
        intrabar_margin_pct=100 * flex.intrabar_margin,
        avg_hold_hours=flex.avg_hold_hours,
        avg_daily_trades=flex.avg_daily_trades,
        double_cost_cagr_pct=grid("1m", 2).cagr_pct,
    )
    from finance_analysis.factors.registry import REGISTRY

    for key in [key, *(v[1] for v in PERP.values())]:
        catalog[key]["core_factors"] = [f.key for f in REGISTRY.values() if "contract/" + key in f.strategies]
    dump(target, catalog)


def write_stock(x, fills, key, market, names, signal):
    opened = {}
    rows = []
    zone = "Asia/Shanghai" if market == "CN" else "America/New_York"

    def stamp(day):
        return pd.Timestamp(f"{day} 09:30", tz=zone).value // 1000000

    for item in fills:
        symbol = item["symbol"]
        if item["side"] == "BUY":
            assert symbol not in opened
            opened[symbol] = item
            continue
        buy = opened.pop(symbol)
        assert item["quantity"] == buy["quantity"]
        idx = x.codes.index(symbol)
        i, j = x.d.searchsorted([buy["date"], item["date"]])
        price = buy["price"]
        score, group, regime = signal(buy, idx)
        assert np.isfinite(score)
        moves = np.r_[price, x.c[i:j, idx], item["price"]] / price - 1
        rows.append(
            [
                stamp(buy["date"]),
                stamp(item["date"]),
                symbol,
                item["quantity"],
                price,
                item["price"],
                item["quantity"] * (item["price"] - price),
                buy["fee"] + item["fee"],
                0,
                0,
                np.nanmax(moves),
                np.nanmin(moves),
                1,
                buy["reason"],
                item["reason"],
                regime,
                names.get(symbol) or "名称暂缺",
                score,
                group,
            ]
        )
    df = pd.DataFrame(rows, columns=FIELDS)
    path = OUTPUT / f"{market}-{key}-fixed.csv"
    df.to_csv(path, index=False)
    check_csv(path, df)
    print(key, len(df), flush=True)
    return df


def evolution_stocks(root):
    sys.path.insert(0, str(root / "us/round_12"))
    import run_us_round12 as us
    import gzip

    names = (
        pd.read_parquet(us.r1.INP / "universes.parquet")
        .drop_duplicates("code")
        .set_index("code")
        .name.dropna()
        .to_dict()
    )
    x = us.load()
    info = {}
    for id, (n, key) in US.items():
        folder = root / f"us/round_{n}"
        row = pd.read_csv(folder / "grid_results.csv", index_col="id", float_precision="round_trip").loc[id]
        info[key] = {
            k: row[k]
            for k in (
                "cagr_pct",
                "maxdd_pct",
                "sharpe",
                "calmar",
                "long_cagr_pct",
                "long_maxdd_pct",
                "long_sharpe",
                "t2_cagr_pct",
                "t2_maxdd_pct",
                "avg_hold_days",
                "avg_daily_trades",
            )
        }
        if n == 12:
            nav = pd.read_parquet(folder / "top3_daily_nav.parquet")
            assert len(nav[nav.id == id]) == 1048
            np.testing.assert_array_equal(nav[nav.id == id].nav, nav[nav.id == "AD1_1"].nav)

        def signal(buy, j):
            t = x.d.searchsorted(buy["signal_date"])
            group = "ret60" if buy["reason"] == "safe" else row.factor
            return x.F[group][t, j], group, "RISK_ON" if x.gates[row.gate][0][t] else "RISK_OFF"

        fills = pd.read_parquet(folder / "top3_fills.parquet")
        df = write_stock(x, fills[fills.id == id].to_dict("records"), key, "US", names, signal)
        trades = pd.read_parquet(folder / "top3_trades.parquet")
        np.testing.assert_allclose(df.gross - df.fee, trades[trades.id == id].net, atol=1e-6)
    del x
    folder = root / "cn/round_9"
    sys.path.insert(0, str(folder))
    import run_round9 as cn

    x = cn.build_panel()
    key = "cn_dual20_amihud_idio_s2"
    id = "AA1_03_dual_6040_a20_mh8"
    with gzip.open(folder / "s10_journals.jsonl.gz") as file:
        journal = next(z for z in map(json.loads, file) if z["strategy"] == id)

    def cn_signal(buy, j):
        t = x.d.searchsorted(buy["signal"])
        group = buy["leg"]
        score = (
            x.f["R9X4_fuse"][t, j]
            if group == "stock"
            else (x.fs if group == "force" else x.fa_park_score)[t, j - len(x.s)]
        )
        return (
            score,
            "r9x4_fuse" if group == "stock" else group,
            {-1: "RISK_OFF", 0: "NEUTRAL", 1: "RISK_ON"}[x.etf_state[t]],
        )

    df = write_stock(
        x,
        [dict(f, symbol=f["code"], reason=f["leg"] if f["side"] == "BUY" else f["reason"]) for f in journal["fills"]],
        key,
        "CN",
        names,
        cn_signal,
    )
    assert "159565.SZ" not in set(df.symbol)
    prev = pd.read_csv(
        root.parent / "2026-12-22-high-cagr-factors/cn/cn_grid_results.csv", float_precision="round_trip"
    )
    locked = prev[(prev.period == "FULL") & (prev.cost == "S10")].set_index("strategy")
    for k, tag in {**STOCKS["CN"], key: id}.items():
        if tag.startswith("H4"):
            continue
        row = (
            pd.read_csv(folder / "grid_results.csv", index_col="strategy", float_precision="round_trip").loc[id]
            if k == key
            else locked.loc[tag]
        )
        info[k] = {m: row[m] for m in ("cagr_pct", "sharpe", "calmar")}
        info[k].update(
            maxdd_pct=row.dd_pct,
            avg_hold_days=row.avg_hold_days,
            avg_daily_trades=row.trades_per_day if k == key else row.avg_daily_trades,
        )
        if k == key:
            info[k].update(
                u10_cagr_pct=row.U10_cagr_pct,
                top5_removed_cagr_pct=row.top5_removed_cagr_pct,
                max_corr=row.max_corr_survivors,
                t2_cagr_pct=row.T2_cagr_pct,
                t2_maxdd_pct=row.T2_dd_pct,
            )
        else:
            stress = prev[(prev.period == "FULL") & (prev.strategy == tag)].set_index("cost")
            info[k].update(
                t2_cagr_pct=stress.loc["T+2", "cagr_pct"],
                t2_maxdd_pct=stress.loc["T+2", "dd_pct"],
                double_cost_cagr_pct=stress.loc["S20", "cagr_pct"],
            )
    target = OUTPUT.parent / "research.json"
    dump(target, {**json.loads(target.read_bytes()), **info})


def main(root):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(OUTPUT.parents[2].resolve()))
    if "legacy" not in sys.argv:
        import orthogonal_replay as replay
        from finance_analysis.factors.orthogonal import ROUND

        run = root / "data/runs" / ROUND
        if "perp" in sys.argv:
            with tempfile.TemporaryDirectory() as work:
                target = OUTPUT.parents[1] / "crypto_strategy/research_v2.json"
                replay.perp(run / "perp", Path(work), target, export, regimes, dump)
        elif "stocks" in sys.argv:
            for market in ("CN", "US"):
                replay.stocks(run / market.lower(), market, write_stock)
            replay.stock_metrics(run, OUTPUT.parent / "research.json", dump)
        else:
            for env, kind in ((Path(".venv"), "stocks"), (root / ".research-venv", "perp")):
                subprocess.run([env / "bin/python", "-B", __file__, root, kind], check=True)
        return
    run = root / "data/runs" / EVOLUTION
    if "stocks" not in sys.argv:
        with tempfile.TemporaryDirectory() as work:
            export_perp(run, Path(work))
    if "perp" not in sys.argv:
        export_stocks(run.parent / "2026-12-22-high-cagr-factors")
        evolution_stocks(run)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
