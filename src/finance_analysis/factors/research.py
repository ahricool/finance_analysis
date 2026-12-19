"""Reproducible experiment on frozen FA daily observations or enriched Qlib source frames."""

from hashlib import sha256
from pathlib import Path
import platform

import numpy as np
import pandas as pd

from finance_analysis.market_review.trading_calendar import get_trading_days_between, MARKET_TIMEZONE
from finance_analysis.quant.datasets.validator import validate_daily_bars
from .registry import Engine, REGISTRY
from .evaluation import combine, evaluate, search
from .simulation import simulate, targets

DEFAULT = ("absorption", "downside", "session_edge", "oversold", "momentum", "contraction")


def prepare(raw, market):
    raw = raw[raw.market == market].rename(columns={"instrument": "code", "datetime": "date"}).copy()
    if raw.empty:
        raise ValueError("empty market")
    raw.date = pd.to_datetime(raw.date)
    raw = raw.sort_values(["code", "date"])
    audit = validate_daily_bars(raw.rename(columns={"code": "instrument", "date": "datetime"}), set(), set())
    if not np.isfinite(raw[["open", "high", "low", "close", "volume"]]).all().all():
        raise ValueError("nonfinite OHLCV")
    if not audit["valid"]:
        raise ValueError(audit["errors"])
    sessions = pd.DatetimeIndex(get_trading_days_between(market.lower(), raw.date.min().date(), raw.date.max().date()))
    if not sessions.size or not raw.date.isin(sessions).all():
        raise ValueError("unexpected exchange sessions")
    stamps = raw.generated_at.dropna().astype(str)
    # A date-only suffix such as "-08" is not a UTC offset.
    zoned_time = r"[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)$"
    if not stamps.str.contains(zoned_time).all():
        raise ValueError("membership needs an explicit timezone")
    stamp = pd.to_datetime(raw.generated_at, utc=True, format="mixed").dt.tz_convert(MARKET_TIMEZONE[market.lower()])
    if (stamp.notna() & (stamp.dt.date != raw.date.dt.date)).any():
        raise ValueError("backfilled membership")
    raw["eligible"] = stamp.notna() & (raw.volume > 0)
    labels = raw[raw.eligible].groupby("date").market_regime
    if (labels.nunique() > 1).any():
        raise ValueError("multiple regimes for one session")

    def panel(k):
        return raw.pivot(index="date", columns="code", values=k).reindex(sessions)

    mask = panel("eligible").eq(True)
    columns = ["open", "high", "low", "close", "volume"] + [k for k in ("sector", "benchmark") if k in raw]
    frames = {k: panel(k) for k in columns}
    frames["eligible"] = mask
    audit.update(
        sources=raw.data_source.value_counts().to_dict(), first=str(sessions[0].date()), last=str(sessions[-1].date())
    )
    return frames, labels.first(), audit


def run(raw, market, *, start, split, keys=DEFAULT, cost=10, horizons=(1, 3, 5), params=None):
    frames, regimes, audit = prepare(raw, market)
    engine = Engine(market, frames)
    if len(set(keys)) != len(keys) or not keys or (params or {}).keys() - set(keys):
        raise ValueError("invalid selection")
    mask = frames["eligible"].loc[start:]
    # Zero-volume sessions cannot fill any orders. Keep the original signal
    # panel so tomorrow's liquidity never changes today's picks or weights.
    opens = frames["open"].where(frames["volume"] > 0).loc[start:]
    dates = opens.index
    parts = {"train": dates[dates < pd.Timestamp(split)], "test": dates[dates >= pd.Timestamp(split)]}
    if any(len(idx) < max(horizons) + 2 for idx in parts.values()):
        raise ValueError("too few sessions")
    if not all(mask.loc[idx].any().any() for idx in parts.values()):
        raise ValueError("missing observed membership in one split")
    values = {}
    for k in keys:
        options = (params or {}).get(k, {})
        engine.check(k, [frames["open"].index.get_loc(parts["test"][0]), len(frames["open"]) - 1], **options)
        values[k] = engine.get(k, **options).loc[start:].where(mask)
    train = parts["train"]
    matrix = search(
        {k: v.loc[train] for k, v in values.items() if REGISTRY[k].mode == "cross"},
        opens.loc[train],
        horizon=horizons[0],
    )
    items = []

    def analyze(name, x, members, mode="cross"):
        item = dict(key=name, members=members)
        for part, idx in parts.items():
            item[part] = evaluate(x.loc[idx], opens.loc[idx], horizons=horizons, mode=mode, regimes=regimes, cost=cost)
        a, b = item["train"][0]["rank_ic"], item["test"][0]["rank_ic"]
        if a is None or b is None:
            reason = "有效观测不足"
        elif a * b <= 0:
            reason = "训练与验证方向不一致"
        elif b < 0:
            reason = "两段均为负向，未按正向假设通过"
        else:
            reason = "两段均为正向，仍需独立样本验证"
        item["conclusion"] = reason
        items.append(item)

    for k, x in values.items():
        analyze(k, x, [k], REGISTRY[k].mode)

    def backtest(x, idx, top=20, bps=cost):
        return simulate(targets(x.loc[idx], top), opens.loc[idx], frames["close"].loc[idx], market, cost=bps)

    baseline = mask.astype(float).where(mask)
    benchmark = {part: backtest(baseline, idx, len(mask.columns)) for part, idx in parts.items()}
    for trial in matrix["trials"]:
        if not trial["selected"]:
            continue
        pair = trial["keys"]
        x = combine(values, dict.fromkeys(pair, 1))
        analyze("+".join(pair), x, pair)
        test = parts["test"]
        items[-1]["simulation"] = dict(
            train=backtest(x, train),
            test=backtest(x, test),
            stress=backtest(x, test, bps=cost * 2)["total"],
            neighbors=[backtest(x, test, n)["total"] for n in (15, 25)],
        )
    audit.update(
        observed=int(mask.any(axis=1).sum()),
        sessions=len(mask),
        missing=[str(d.date()) for d in dates[~mask.any(axis=1)]],
    )
    return dict(
        audit=audit,
        items=items,
        correlation=matrix,
        benchmark=benchmark,
        warning="探索性时间切分，非独立盲测。前复权历史可能修订，成分缺日次日目标为零，未核实退市回报及历史风险警示。仅用于研究。",
    )


def fingerprint():
    digest = sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.read_bytes())
    return dict(code=digest.hexdigest(), python=platform.python_version(), pandas=pd.__version__, numpy=np.__version__)
