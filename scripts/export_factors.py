"""Offline only. Rebuild frozen daily panels for Pearson IC, quintiles and rank correlations."""

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src/finance_analysis/factors"
ROUND = "2026-12-22-high-cagr-factors"
EVOLUTION = "2026-12-22-evolution-3markets"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "src"))


def panels(run, market, tmp):
    """Keep research imports and any JIT cache outside the read-only archive."""
    from finance_analysis.factors.evolution import KEYS, equities
    from finance_analysis.factors.perp_evolution import panels as hourly_panels

    from finance_analysis.factors import orthogonal

    evolution = run.parent / EVOLUTION / market.lower()
    if market == "CN":
        sys.path.insert(0, str(run / "cn"))
        import run_cn_high_cagr as cn

        x = cn.build_panel()
        ix = np.flatnonzero((x.d >= "2022-10-10") & (x.d <= "2026-12-11"))
        scores = {}
        for key in cn.DEFINITIONS:
            if key != "breadth50":
                z, a = cn.diagnostic_panel(x, key, ix)
                scores[key] = (a, x.o[ix, z])
        scores["breadth50"] = (x.breadth[ix, None], x.o[ix, x.b, None])
        dates, prices, count = x.d[ix], x.c[ix, x.b], len(x.codes)
        del x
        sys.path.insert(0, str(evolution / "round_9"))
        import run_round9 as audit

        x = audit.build_panel()
        n = len(x.s)
        raw = {
            k: pd.DataFrame(getattr(x, col)[:, :n])
            for k, col in zip("open high low close volume amount".split(), "ohlcva")
        }
        raw["benchmark"] = pd.DataFrame(np.broadcast_to(x.c[:, x.b, None], x.liquid.shape))
        values = equities(raw, market)
        for k in KEYS[market]:
            v = values[k].to_numpy()
            ref = x.f.get("R9X4_fuse" if k == "r9x4_fuse" else k)
            if ref is not None:
                np.testing.assert_allclose(v, ref, atol=1e-9, err_msg=k)
            scores[k] = (np.where(x.liquid[ix], v[ix], np.nan), x.o[ix, :n])
        for k in orthogonal.keys(market):
            v = orthogonal.calculate(k, raw).to_numpy()
            scores[k] = (np.where(x.liquid[ix], v[ix], np.nan), x.o[ix, :n])
        return dates, prices, scores, count
    if market == "US":
        sys.path.insert(0, str(run / "us"))
        import run_us_high_cagr as us

        x = us.load()
        ix = np.flatnonzero((x.d >= us.START) & (x.d <= us.END))
        cols = x.masks["trend"]
        op = x.o[ix][:, cols]
        scores = {k: (np.where(x.eligible[ix][:, cols], a[ix][:, cols], np.nan), op) for k, a in x.factors.items()}
        scores["spy_ma200_regime"] = (x.up[ix, None].astype(float), x.o[ix, x.j["SPY.US"], None])
        subset = x.masks["ndx"][cols]
        scores = {k: (*v, subset) for k, v in scores.items()}
        sys.path.insert(0, str(evolution / "round_12"))
        import run_us_round12 as audit
        from run_us_round7 import load_raw_ohlcv

        z = audit.load()
        assert list(x.codes[: x.n]) == list(z.codes[: x.n])
        raw = {
            k: pd.DataFrame(a[:, : x.n]) for k, a in zip("open high low close volume amount".split(), load_raw_ohlcv(z))
        }
        raw["benchmark"] = pd.DataFrame(np.broadcast_to(z.c[:, z.j["SPY.US"], None], raw["close"].shape))
        values = equities(raw, market)
        for k in KEYS[market]:
            v = values[k].to_numpy()
            np.testing.assert_allclose(v, z.F[k][:, : x.n], atol=1e-9, err_msg=k)
            scores[k] = (np.where(z.eligible[ix, : x.n], v[ix], np.nan), op, subset)
        for k in orthogonal.keys(market):
            v = orthogonal.calculate(k, raw).to_numpy()
            scores[k] = (np.where(z.eligible[ix, : x.n], v[ix], np.nan), op, subset)
        return x.d[ix], x.spy[ix], scores, x.n

    # Copy Python modules and the required reference receipt. bootstrap.py locates its dependencies relative to this tree.
    for folder in (run, run.parent / "2026-12-21-three-markets-4x3"):
        dest = tmp / folder.name / "perp"
        dest.mkdir(parents=True)
        if folder != run:
            shutil.copyfile(folder / "perp/r2_research_v2_export.json", dest / "r2_research_v2_export.json")
        for module in (folder / "perp").glob("*.py"):
            shutil.copyfile(module, dest / module.name)
    sys.path.insert(0, str(tmp / ROUND / "perp"))
    import factors

    p, _ = factors.d.load_2026_1m()
    feats, decision, close = factors.features(p)
    ix = np.flatnonzero((decision >= factors.d.START_2026 + 86400000) & (decision <= factors.d.END_2026))
    dates = pd.to_datetime(decision[ix] - 86400000, unit="ms").strftime("%Y-%m-%d").to_numpy()
    rows = p.ms.searchsorted(decision[ix])
    op = np.where(p.valid[rows], p.o[rows], np.nan)
    h = factors.c.hourly(p)
    raw = {
        k: pd.DataFrame(getattr(h, col + "_1h")).where(h.valid_1h)
        for k, col in zip("open high low close".split(), "ohlc")
    }
    raw["funding_rate"] = pd.DataFrame(h.ann_fr_1h)
    for k, v in hourly_panels(raw).items():
        feats[k] = v.to_numpy()[h.ms.searchsorted(decision) - 1]
    raw["amount"] = pd.DataFrame(h.q).where(h.valid)
    raw["taker_buy_turnover"] = pd.DataFrame(h.bq).where(h.valid)
    raw["funding_event"] = pd.DataFrame(h.fr)
    for k in orthogonal.keys(market):
        feats[k] = orthogonal.calculate(k, raw).to_numpy()[h.ms.searchsorted(decision) - 1]
    return dates, close[ix, 0], {k: (v[ix], op, close[ix]) for k, v in feats.items()}, len(p.symbols)


def number(value, precision=9):
    return round(float(value), precision) if value is not None and np.isfinite(value) else None


def scaled(value):
    return None if value is None else value / 10000


def benchmark(dates, closes):
    nav = closes / closes[0]
    assert np.isfinite(nav).all()
    ledger = [
        dict(day=day, nav=number(v), turnover=int(i == 0), positions=1, cost=0)
        for i, (day, v) in enumerate(zip(dates, nav, strict=True))
    ]
    return dict(
        total=number(nav[-1] - 1),
        drawdown=number((nav / np.maximum.accumulate(nav) - 1).min()),
        blocked=0,
        stale=0,
        remaining=1,
        ledger=ledger,
    )


def pearson(a, b):
    valid = np.isfinite(a) & np.isfinite(b)

    def centered(v):
        z = np.where(valid, v, 0)
        return np.where(valid, z - (z.sum(1) / valid.sum(1).clip(min=1))[:, None], 0)

    x, y = centered(a), centered(b)
    denom = np.sqrt((x * x).sum(1) * (y * y).sum(1))
    return np.divide((x * y).sum(1), denom, out=np.full(len(x), np.nan), where=denom > 1e-15)


def correlation(scores, train):
    keys = list(scores)
    ranks = [pd.DataFrame(scores[k][0][train]).rank(axis=1).to_numpy() for k in keys]
    matrix = [[None] * len(keys) for _ in keys]
    for i, a in enumerate(ranks):
        for j, b in enumerate(ranks[: i + 1]):
            if a.shape != b.shape or a.shape[1] == 1:
                continue  # timing or disjoint ETF/stock universes
            common = np.isfinite(a) & np.isfinite(b)
            if not np.array_equal(np.isfinite(a), np.isfinite(b)):
                x, y = [pd.DataFrame(np.where(common, v, np.nan)).rank(axis=1).to_numpy() for v in (a, b)]
            else:
                x, y = a, b
            matrix[i][j] = matrix[j][i] = number(pd.Series(pearson(x, y)).mean())
    return dict(keys=keys, matrix=matrix, trials=[])


def metric(market, key, panel, dates, ix, h, stats, daily, pool):
    perp = market == "PERP"
    timing = key in ("breadth50", "spy_ma200_regime")
    n = len(ix) - h - int(not perp)
    rows = ix[:n]
    x, op = panel[:2]
    a = x[rows]
    y = panel[2][rows + h] / op[rows] - 1 if perp else op[rows + h + 1] / op[rows + 1] - 1
    if pool == "ndx" and not timing:
        a, y = a[:, panel[2]], y[:, panel[2]]
    y = np.where(np.isfinite(y), y, np.nan)
    regimes = stats.get("regime_ic") or stats.get("btc_regime_ic") or {}
    if market == "US":
        regimes = {k: v["rank_ic"] for k, v in regimes.items()}
    if timing:
        a, y = pd.Series(a[:, 0]), pd.Series(y[:, 0])
        ic = a.corr(y)
        track = a.rolling(63).corr(y).where(a.rolling(63).std() > 0)
        groups = np.full((n, 5), np.nan)
        state = daily.timing_bucket.to_numpy() if key == "breadth50" else 2 * a.to_numpy() - 1
        for side, j in ((1, 4), (-1, 0)):
            groups[state == side, j] = y.to_numpy()[state == side]
    else:
        track = pd.Series(pearson(a, y))
        ic = track.mean()
        # Fractionally split ties across equal-mass quintiles, on the signal date.
        df = pd.DataFrame(a)
        count = df.count(axis=1).to_numpy()[:, None]
        left = df.rank(axis=1, method="min").to_numpy() - 1
        right = df.rank(axis=1, method="max").to_numpy()
        groups = np.full((n, 5), np.nan)
        for j in range(5):
            overlap = np.minimum(right, count * (j + 1) / 5) - np.maximum(left, count * j / 5)
            w = np.where(np.isfinite(y) & np.isfinite(a), overlap.clip(min=0) / (right - left), 0)
            groups[:, j] = np.nansum(y * w, axis=1) / w.sum(1)
    if not daily.empty:
        assert np.array_equal(daily.date.to_numpy(), dates[rows])
        col = "rank_ic" if market == "US" else "ic"
        assert np.isclose(daily[col].mean(), stats["rank_ic"], atol=1e-8)
    size = 12 if market == "US" else 22
    curve = [
        dict(day=dates[rows[i]], ic=number(track.iloc[i], 6), groups=[number(v, 7) for v in groups[i]])
        for i in np.linspace(0, n - 1, min(n, size), dtype=int)
    ]
    positive = stats["positive_ic_pct"]
    return dict(
        horizon=h,
        ic=number(ic),
        rank_ic=stats.get("time_series_rank_ic_spy", stats["rank_ic"]),
        icir=stats["icir"],
        positive=None if positive is None else positive / 100,
        periods=stats.get("valid_ic_days", stats.get("n_ic", stats.get("days"))),
        eligible=int(np.isfinite(a).sum()),
        paired=int((np.isfinite(a) & np.isfinite(y)).sum()),
        groups=[number(v) for v in pd.DataFrame(groups).mean()],
        spread=scaled(stats[{"CN": "q5_q1_spread_bps", "US": "q5_q1_bps", "PERP": "spread_bps"}[market]]),
        net=scaled(stats["net_spread_bps" if perp else "net_spread_10bp_bps"]),
        turnover=stats["turnover"],
        regimes=regimes,
        curve=curve,
    )


def export(run, market, panel):
    from finance_analysis.factors.registry import REGISTRY

    dates, closes, scores, count = panel
    folder = run / market.lower()
    path = folder / f"{market.lower()}_factor_diagnostics.json"
    diag = json.loads(path.read_bytes())
    parquet = folder / "factor_daily.parquet"
    daily = pd.read_parquet(parquet).rename(columns={"signal_day": "date"})
    from finance_analysis.factors.evolution import KEYS

    from finance_analysis.factors import orthogonal

    digest = hashlib.sha256(
        (OUTPUT / "orthogonal.py").read_bytes()
        + (OUTPUT / "high_cagr.py").read_bytes()
        + (OUTPUT / "evolution.py").read_bytes()
        + (OUTPUT / "perp_evolution.py").read_bytes()
        + path.read_bytes()
        + parquet.read_bytes()
        + (folder / "inputs.json").read_bytes()
    ).hexdigest()
    perp = market == "PERP"
    split = "2026-07-01" if perp else "2025-01-01"
    horizons = [1, 3, 5] if perp else [1, 5, 10, 20]
    parts = dict(train=np.flatnonzero(dates < split), test=np.flatnonzero(dates >= split))
    items = []
    for key, values in scores.items():
        item = dict(key=key, members=[key])
        for pool in ["trend", "ndx"] if market == "US" else ["main"]:
            target = item if pool != "ndx" else item.setdefault("ndx", {})
            for phase, ix in parts.items():
                target[phase] = []
                if key in KEYS[market] or key in orthogonal.keys(market):
                    from finance_analysis.factors.evaluation import evaluate

                    a, op = values[:2]
                    if pool == "ndx":
                        a, op = a[:, values[2]], op[:, values[2]]
                    # PERP decision is the open immediately following the completed UTC day.
                    price = pd.DataFrame(op, index=dates)
                    if perp:
                        price = price.shift(1)
                    metrics = evaluate(
                        pd.DataFrame(a, index=dates).iloc[ix],
                        price.iloc[ix],
                        horizons=horizons,
                        cost=5.5 if perp else 10,
                    )
                    for result in metrics:
                        curve = result["curve"]
                        result["curve"] = [curve[i] for i in np.linspace(0, len(curve) - 1, 10, dtype=int)]
                    target[phase] = metrics
                    continue
                for h in horizons:
                    day = daily[(daily.factor == key) & (daily.split == phase) & (daily.horizon == h)]
                    if perp:
                        stats = next(
                            s for s in diag["rows"] if (s["split"], s["factor"], s["horizon"]) == (phase, key, h)
                        )
                    elif market == "US":
                        stats = diag["pools"][pool][phase][key][str(h)]
                        day = day[day.pool == pool]
                    else:
                        stats = diag[phase][key][str(h)]
                    target[phase].append(metric(market, key, values, dates, ix, h, stats, day, pool))
        m = item["test"][0]
        item["conclusion"] = f"验证段 Rank IC {m['rank_ic']:+.4f}。" if m["rank_ic"] is not None else "有效截面不足。"
        if m["net"] is not None:
            item["conclusion"] += f"计费后平均差额 {m['net']:+.3%}。"
        else:
            item["conclusion"] += "基准择时仅报告时序相关，截面价差与换手无定义。"
        items.append(item)
    benchmark_name, notes = {
        "CN": (
            "510300.SH - 华泰柏瑞沪深300ETF",
            "回踩为 ETF 连续代理，突破为避涨停二值，最大涨幅按原始正向。广度按63期滚动评价。",
        ),
        "US": ("SPY.US - SPDR 标普500 ETF", "ATR 占比取正，新高分母为最高价。开关为全段时序秩相关。"),
        "PERP": ("BTCUSDT", "按小时研究模型取 UTC 日末值，含实际资金费，风险因子按混合尺度。最后一天为完整 UTC 日。"),
    }[market]
    warning = (
        f"{dates[0]} 至 {dates[-1]}，{split} 起验证。静态标的池存在幸存者偏差，多日收益重叠，已见样本不构成独立盲测。"
        f"基准按 {benchmark_name} 分段收盘持有，不计成本。原有指标沿用研究统计。新增因子按次期开盘至开盘评估，分组不拆并列，不含资金费。{notes}"
    )
    data = dict(
        id=digest[:32],
        digest=digest,
        created=datetime.fromisoformat(orthogonal.ROUND[:10]).replace(tzinfo=UTC).isoformat(),
        market=market,
        environment=dict(round=orthogonal.ROUND, python=sys.version.split()[0], pandas=pd.__version__),
        catalog=[REGISTRY[k].metadata() for k in scores],
        plan=dict(
            start=dates[0],
            split=split,
            cost=5.5 if perp else 10,
            horizons=horizons,
            keys=list(scores),
            params={k: REGISTRY[k].params for k in scores},
            hypothesis="观察信号与下一期开盘后收益的关系，检验成本及市场环境的影响。",
        ),
        result=dict(
            items=items,
            warning=warning,
            correlation=correlation(scores, parts["train"]),
            benchmark={k: benchmark(dates[ix], closes[ix]) for k, ix in parts.items()},
            audit=dict(
                first=dates[0],
                last=dates[-1],
                sessions=len(dates),
                observed=int(np.isfinite(closes).sum()),
                symbol_count=count,
                row_count=len(daily),
                missing=[],
                warnings=[notes],
                sources={"factor_daily": len(daily)},
            ),
        ),
    )
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(payload) >= 800000:
        raise ValueError((market, len(payload)))
    # The research environment does not install FA's Pydantic version.
    subprocess.run(
        [
            ROOT / ".venv/bin/python",
            "-c",
            "import json,sys; from finance_analysis.interfaces.api.v1.schemas.factors import Record; "
            "Record.model_validate(json.load(sys.stdin))",
        ],
        input=payload,
        check=True,
        cwd=ROOT,
    )
    (OUTPUT / f"round_{market}.json").write_bytes(payload + b"\n")
    print(market, len(payload), flush=True)


if __name__ == "__main__":
    np.seterr(divide="ignore", invalid="ignore")
    archive = Path(sys.argv[1]).resolve() / "data/runs" / ROUND
    for name in sys.argv[2:] or ("CN", "US", "PERP"):
        with tempfile.TemporaryDirectory() as work:
            export(archive, name, panels(archive, name, Path(work)))
