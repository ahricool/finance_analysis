"""Offline replay against immutable discovery panels. Never import these adapters in the application."""

from datetime import date, timedelta
import gzip
import json
import sys
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd


def research_reason(fill, tag, cn):
    if fill["action"] == "BUY":
        if cn:
            return "entry"
        if fill["leg"] == "park":
            return "safe"
        return {"P3S_04": "sp_amihud_gap", "P2R_08": "pb_dd20_amihud_sp"}[tag]
    labels = {
        "超跌止损": "SL",
        "市场门控退出": "gate_off" if cn else "market",
        "超跌止盈": "tp",
        "反弹收复MA5": "rebound",
        "收盘跌破此前ATR跟踪线": "ATR",
        "跌破前20日低点": "low20",
        "达到持有期限": "time" if cn else "max_hold",
        "停泊趋势失效": "sellpark",
        "股票机会恢复": "need_cash",
        "回踩收复MA20": "ma20",
        "回踩止盈": "tp15",
        "账户回撤触发清仓与暂停": "dd",
        "月末跌出前8": "rank",
        "超出目标敞口，退出最弱持仓": "trim",
        "跌破峰值减3倍ATR": "atr3.0",
        "跌破峰值减4倍ATR": "atr4.0",
    }
    return "/".join(labels[k] for k in fill["reasons"])


def stocks(folder, market, write_stock):
    from finance_analysis.stock_strategies import orthogonal as model
    from finance_analysis.stock_strategies.engine import advance, initial_state
    from finance_analysis.stock_strategies.features import DailyInputs
    from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES

    sys.path.insert(0, str(folder))
    cn = market == "CN"
    if cn:
        import run_pass3 as run

        x = run.p1.panel()
        names_path = run.p1.UNIV
        x.ix = {k: i for i, k in enumerate(x.codes)}
        x.lo = x.start
        codes = x.codes[: len(x.pools["all"])]
        ledger = json.loads(gzip.decompress((folder / "winners_ledgers.json.gz").read_bytes()))["accounts"]
        benchmark = run.p1.BENCH
        members = []
    else:
        import pass3_boost as run

        x = run.p.load()
        run.p.prepare(x)
        names_path = run.p.p1.INP / "universes.parquet"
        codes = list(np.array(x.codes)[x.m["trend"]])
        members = list(np.array(x.codes)[x.m["sp500_ex_ndx"]])
        ledger = pd.read_parquet(folder / "winners_fills.parquet")
        trades = pd.read_parquet(folder / "winners_trades.parquet")
        positions = pd.read_parquet(folder / "winners_positions.parquet")
        benchmark = "SPY.US"
    names = pd.read_parquet(names_path).drop_duplicates("code").set_index("code").name.dropna().to_dict()
    instruments = {k: dict(type="STOCK", name=names.get(k)) for k in codes}
    raw = {
        key: pd.DataFrame(arr[:, : len(codes)], columns=codes)
        for key, arr in zip(("open", "close", "high", "low", "amount"), (x.o, x.c, x.h, x.l, x.a if cn else x.amt))
    }
    if cn:
        raw["benchmark"] = pd.DataFrame(np.broadcast_to(x.c[:, x.b, None], raw["close"].shape), columns=codes)
    else:
        raw["volume"] = pd.DataFrame(x.v[:, : len(codes)], columns=codes)
    batch = model.panels(raw, market, members=members)
    navs = pd.read_parquet(folder / "winners_daily_nav.parquet")
    dates = list(map(date.fromisoformat, x.d))
    for spec in ACTIVE_STRATEGIES:
        if spec.family not in model.IDS or market not in spec.markets:
            continue
        tag = spec.source_id(market)
        ref = navs[navs["strategy" if cn else "id"] == tag]
        np.testing.assert_array_equal(ref.date, x.d[x.lo:])
        state = initial_state()
        actual, fills, signals, book_rows = [], [], {}, []
        for i in range(x.lo, len(dates)):
            d = dates[i]
            nd = dates[i + 1] if i + 1 < len(dates) else d + timedelta(days=1)
            obs = model.snapshot(batch, i)
            plan = state["plan"] or {}
            needed = set(state["positions"]) | {v["code"] for v in plan.get("candidates", [])}
            needed.update(obs[spec.family])
            needed.add(benchmark)
            if not cn:
                needed.update(["QQQ.US", *model.evo.MACRO])
            features, prices = {}, {}
            for k in needed:
                j = x.ix[k]
                c = x.c[i, j]
                f = features[k] = dict(
                    close=c,
                    valid=np.isfinite(c),
                    high=x.h[i, j],
                    open=x.o[i, j],
                    previous_close=x.c[i - 1, j],
                    ma20=x.ma[20][i, j],
                    atr=x.atr[i, j],
                )
                if cn:
                    f.update(ma5=x.ma[5][i, j], low20=x.low20[i, j])
                else:
                    f.update(
                        atr=x.atr[i, j] * c,
                        ma100=x.ma[100][i, j],
                        ma150=x.ma[150][i, j],
                        ma200=x.ma[200][i, j],
                        return20=c / x.c[i - 20, j] - 1,
                        mom60=c / x.c[i - 60, j] - 1,
                    )
                prices[k] = {x.d[i - 1]: x.c[i - 1, j]}
                if k in state["positions"]:
                    anchor = state["positions"][k]["mark_date"]
                    prices[k][anchor] = x.c[x.d.searchsorted(anchor), j]
            data = DailyInputs(
                market,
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
            state, row = advance(spec, state, data, dates[x.lo])
            actual.append((row["nav"], state["cash"]))
            if cn:
                book = ledger[tag]["daily"][i - x.lo]["book"]
                assert {s: p["quantity"] for s, p in state["positions"].items()} == book, (
                    tag,
                    d,
                    book,
                    state["positions"],
                    plan["candidates"][:2],
                    plan["market"],
                )
            else:
                for symbol, pos in state["positions"].items():
                    book_rows.append(
                        dict(
                            date=str(d),
                            symbol=symbol,
                            quantity=pos["quantity"],
                            mark=pos["mark"],
                            entry_price=pos["entry_price"],
                            entry_date=pos["opened_date"],
                            park=pos["leg"] == "park",
                        )
                    )
            for f in row["payload"]["fills"]:
                fills.append(
                    dict(
                        symbol=f["code"],
                        date=str(d),
                        side=f["action"],
                        price=f["price"],
                        quantity=f["quantity"],
                        fee=f["fee"],
                        signal_date=f["signal_date"],
                        reason="/".join(f["reasons"]),
                        research_reason=research_reason(f, tag, cn),
                    )
                )
                if f["action"] == "BUY":
                    signals[str(d), f["code"]] = (f["entry_score"], f["factor_bucket"], plan["market"]["regime"])
        expected = (
            pd.DataFrame(ledger[tag]["fills"]).rename(columns={"code": "symbol", "signal": "signal_date"})
            if cn
            else ledger[ledger.id == tag]
        )
        observed = pd.DataFrame(fills)
        for field in ("date", "symbol", "side", "signal_date", "price", "quantity", "fee"):
            np.testing.assert_array_equal(observed[field], expected[field], err_msg=f"{tag} {field}")
        np.testing.assert_array_equal(observed.research_reason, expected.reason, err_msg=tag)
        errors = np.max(abs(np.asarray(actual) - ref[["nav", "cash"]].values), axis=0)
        assert max(errors) < 1e-7, (tag, errors)
        df = write_stock(x, fills, spec.key, market, names, lambda buy, j: signals[buy["date"], buy["symbol"]])
        if not cn:
            book = pd.DataFrame(book_rows)
            keys = ["date", "symbol"]
            pd.testing.assert_frame_equal(
                book.set_index(keys).sort_index(),
                positions[positions.id == tag][book.columns].set_index(keys).sort_index(),
                check_exact=True,
                check_dtype=False,
            )
            closed = trades[trades.id == tag]
            np.testing.assert_array_equal(df.symbol, closed.symbol)
            np.testing.assert_allclose(df.gross - df.fee, closed.pnl, atol=1e-7, rtol=0)
        print(tag, len(ref), "NAV/cash", errors, "exact fills", len(fills), flush=True)


def combination(folder, summary):
    overlap = json.loads((folder / "overlap_audit.json").read_bytes())
    if folder.name == "cn":
        stats = summary["portfolios"]["metrics"]["New_Pass3_EW4"]
        matrices = overlap["matrices"]
    elif folder.name == "us":
        stats = summary["portfolios"]["recent"]["new_ew4"]
        matrices = overlap["winner"]["matrices"]
    else:
        stats = summary["trial"]["daily_equal"]
        matrices = overlap["trial"]
    data = {"ew4_" + key: stats[key] for key in ("cagr_pct", "sharpe", "calmar")}
    data["ew4_maxdd_pct"] = -abs(next(stats[k] for k in ("max_dd_pct", "maxdd_pct", "dd_pct") if k in stats))
    for field in ("daily_hold_jaccard", "both_active_hold_jaccard", "daily_ret_corr", "same_day_buy_overlap"):
        # Five unique comparisons involving a replacement. Exclude the unchanged anchor pair.
        data["max_" + field] = max(matrices[field][i][j] for i in range(2, 4) for j in range(i))
    return data


def stock_metrics(run, target, dump):
    from finance_analysis.stock_strategies import orthogonal as model
    from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES

    catalog = json.loads(target.read_bytes())
    for spec in ACTIVE_STRATEGIES:
        if spec.family not in model.IDS:
            continue
        tag = model.IDS[spec.family]
        market = spec.markets[0].lower()
        folder = run / market
        summary = json.loads((folder / f"{market}_orthogonal_summary.json").read_bytes())
        data = combination(folder, summary)
        if market == "cn":
            r = summary["winners"][tag]["S10"]
            data.update(
                maxdd_pct=r["dd_pct"],
                avg_daily_trades=r["trades_per_day"],
                t2_cagr_pct=r["T2_cagr_pct"],
                t2_maxdd_pct=r["T2_dd_pct"],
                u10_cagr_pct=r["U10_cagr_pct"],
                top5_removed_cagr_pct=r["top5_removed_cagr_pct"],
            )
        else:
            r = next(summary[k]["metrics"] for k in ("slot3", "slot4") if summary[k]["spec"]["id"] == tag)
            data.update(
                {
                    k: r[k]
                    for k in (
                        "maxdd_pct",
                        "avg_daily_trades",
                        "t2_cagr_pct",
                        "t2_maxdd_pct",
                        "long_cagr_pct",
                        "long_maxdd_pct",
                    )
                }
            )
        data.update({k: r[k] for k in ("cagr_pct", "sharpe", "calmar", "avg_hold_days")})
        catalog[spec.key] = data
    dump(target, catalog)


def live_parameters():
    """Read the actual selections in the application environment, independent of discovery's packages."""
    from finance_analysis.crypto_strategy import catalog, orthogonal
    from finance_analysis.crypto_strategy.flexible_leverage import CLUSTERS

    result = {}
    for key in orthogonal.PARAMS:
        conf = catalog.config(key)
        policy = conf["leverage_parameters"]
        result[key] = dict(
            symbols=conf["declared_symbols"],
            clusters=[CLUSTERS[s] for s in conf["declared_symbols"]],
            parameters=dict(
                pool=conf["scope_symbol"],
                eval_h=conf["eval_minutes"] / 60,
                top_k=conf["top_k"],
                cluster_cap=conf["cluster_cap"],
                entry_th=conf["entry_th"],
                hold_th=conf["hold_th"],
                inc_bonus=conf["incumbent_bonus"],
                max_slot_1x=conf["max_slot_weight"],
                require_hold_align=conf["require_hold_align"],
                sl=float(conf["sl_r"]),
                cap=conf["max_stop"],
                tp=catalog.TP[key][0],
                t1_trig=float(conf["t1_trig_r"]),
                t1_lock=float(conf["t1_lock_r"]),
                t2=float(conf["t2_trig_r"]),
                trail=float(conf["trail_r"]),
                cooldown_bars=conf["cooldown_minutes"],
                stall_bars=conf["stall_minutes"],
                stall_min_r=conf["stall_min_r"],
                budget=policy["risk_budget_sl"],
                gross=catalog.FLEX_GROSS_CAP[key],
                room=policy["margin_room"],
                lev_full=policy["brake_full"],
                bt_bph=conf["bt_bph"],
                d_ref_mult=conf["sizing_multiple"],
                target_vol_1x=conf["target_port_vol"],
                mfe_gb_trig=catalog.EVOLUTION_GIVEBACK[0],
                lev_min=policy["brake_floor"],
            ),
        )
    return result


def perp(folder, work, target, export, regimes, dump):
    """Run the pinned minute matcher with FA scores and validated FA exit/sizing parameters."""
    import types
    from finance_analysis.crypto_strategy import orthogonal as model

    sys.path.insert(0, str(folder))
    path = folder / "common_harness.py"
    source = (
        path.read_text()
        .replace('str(R / ".jit")', 'str(work / ".jit")')
        .replace('os.environ["TMPDIR"] = str(R)', 'os.environ["TMPDIR"] = str(work)')
    )
    harness = types.ModuleType("common_harness")
    harness.__file__ = str(path)
    harness.work = work
    sys.modules[harness.__name__] = harness
    exec(compile(source, str(path), "exec"), vars(harness))
    import run_pass6_and_audit as run
    import stats

    app = Path(__file__).resolve().parents[1] / ".venv/bin/python"
    live = json.loads(subprocess.check_output([app, "-B", __file__]))
    src = harness.load()
    summary = json.loads((folder / "perp_orthogonal_summary.json").read_bytes())
    catalog = json.loads(target.read_bytes())
    for key, p in model.PARAMS.items():
        tag = p["id"]
        cfg = run.execution(run.CONFIGS[tag])
        for name, value in live[key]["parameters"].items():
            actual = getattr(cfg, name, 0.40 if name == "target_vol_1x" else None)
            assert actual == value, (tag, name, value, actual)
        b = harness.prepare(src, cfg.pool, run.build_features_p5)
        np.testing.assert_array_equal(b.q.symbols, live[key]["symbols"])
        np.testing.assert_array_equal(b.q.clusters, live[key]["clusters"])
        h = b.h
        raw = {
            k: pd.DataFrame(getattr(h, col), index=h.ms, dtype=float).where(h.valid)
            for k, col in zip(("close", "high", "low", "amount", "taker_buy_turnover"), ("c", "h", "l", "q", "bq"))
        }
        raw["funding_event"] = pd.DataFrame(h.fr, index=h.ms)
        sig = tuple(np.ascontiguousarray(v, dtype=float) for v in model.signals(key, raw))
        for actual, ref in zip(sig, run.signal(b.f, run.CONFIGS[tag]), strict=True):
            np.testing.assert_array_equal(actual, ref)
        print(tag, "exact hourly scores", len(h.ms), len(b.q.symbols), flush=True)
        m = summary["audited_metrics"][tag]
        data = dict(
            flexible_avg_leverage=m["avg_lev"],
            flexible_max_leverage=int(m["max_lev"]),
            flexible_liquidations=m["liqs"],
            historical_max_dd_pct={},
            windows_3_5_10d={},
            h2_oos_flexible_return_pct=m["h2_ret_pct"],
            h2_oos_flexible_max_dd_pct=m["h2_dd_pct"],
            historical_cagr_pct=m["y5_flex_cagr_pct"],
            historical_liquidations=m["y5_flex_liqs"],
            peak_margin_pct=m["peak_margin_pct"],
            intrabar_margin_pct=m["intrabar_margin_pct"],
            avg_hold_hours=m["avg_hold_hours"],
            avg_hold_days=m["avg_hold_days"],
            avg_daily_trades=m["avg_daily_trades"],
            double_cost_cagr_pct=m["cost2x_cagr_pct"],
            **combination(folder, summary),
        )
        for mode, label, field, prefix in (
            ("1x", "fixed", "fixed_1x", "base1x_"),
            ("flex", "flexible", "flexible", ""),
        ):
            r = run.simulate_p5(b, cfg, mode, sig=sig)
            stem = folder / "audited/ledgers" / f"1m_{mode}_{tag}"
            frozen = pd.read_parquet(stem.with_suffix(".parquet"))
            for col, y in zip(
                ("ms", "symbol", "signed_qty", "price", "reason", "lev"),
                (r[23], np.array(b.q.symbols)[r[24]], r[25] * r[26], r[27], r[30], r[31]),
                strict=True,
            ):
                np.testing.assert_array_equal(frozen[col], y)
            days = pd.read_parquet(str(stem) + "_days.parquet")
            ends = np.r_[np.flatnonzero(np.diff(b.ms // 86400000)), len(b.ms) - 1]
            np.testing.assert_array_equal(days.day, b.ms[ends] // 86400000)
            np.testing.assert_array_equal(days.equity, r[33][ends, 0])
            np.testing.assert_array_equal(days.wallet, r[39][ends])
            frozen["sleeve"] = 0
            frozen["fee"], frozen["realized_pnl"], frozen["leverage"] = r[28], r[29], r[31]
            frozen["entry_score"] = sig[0][b.hr[b.ms.searchsorted(r[23])], r[24]]
            export(b.q, frozen, key, label, regimes(b.q), src[1])
            for metric in ("cagr_pct", "max_dd_pct", "sharpe", "calmar", "return_pct"):
                data[field + "_" + metric] = m[prefix + metric]
            data["historical_max_dd_pct"][field] = m["y5_" + mode + "_" + ("max_dd_pct")]
            data["windows_3_5_10d"][field] = stats.windows(b.ms, r[33], 1)
            print(tag, mode, len(b.ms), "minutes", len(days), "exact days", len(frozen), "exact fills", flush=True)
        data["core_factors"] = [k for k, row in model.factors.DEFINITIONS.items() if "contract/" + key in row[-1]]
        catalog[key] = data
    dump(target, catalog)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    print(json.dumps(live_parameters()))
