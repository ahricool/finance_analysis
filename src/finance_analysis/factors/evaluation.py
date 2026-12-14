"""Statistical diagnostics only. A forward cohort is not an investable NAV series."""

from itertools import combinations

import numpy as np
import pandas as pd


def number(x):
    return round(float(x), 8) if pd.notna(x) and np.isfinite(x) else None


def standardize(x, groups=None, tail=0.025):
    """Cross-sectional winsorization, optional categorical neutralization, z-score."""
    if not 0 <= tail < 0.5:
        raise ValueError("invalid tail")
    x = x.clip(x.quantile(tail, axis=1), x.quantile(1 - tail, axis=1), axis=0)
    if groups is not None:
        if not groups.index.equals(x.index) or not groups.columns.equals(x.columns):
            raise ValueError("unaligned industries")
        x = x.apply(lambda row: row - row.groupby(groups.loc[row.name]).transform("mean"), axis=1)
    return x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0)


def combine(values, weights, *, groups=None, condition=None, tail=0.025):
    if not weights:
        raise ValueError("missing weights")
    first = values[next(iter(weights))]
    for k in weights:
        if not first.index.equals(values[k].index) or not first.columns.equals(values[k].columns):
            raise ValueError("unaligned scores")
    scale = sum(abs(w) for w in weights.values())
    if not scale or not np.isfinite(scale):
        raise ValueError("invalid weights")
    scores = [standardize(values[k], groups, tail) * w for k, w in weights.items() if w]
    result = sum(scores) / scale
    return result if condition is None else result.where(condition)


def _corr(x, y, rank=False):
    x, y = x.where(y.notna()), y.where(x.notna())
    if rank:
        x, y = x.rank(axis=1), y.rank(axis=1)
    a, b = x.sub(x.mean(axis=1), axis=0), y.sub(y.mean(axis=1), axis=0)
    denom = np.sqrt(a.pow(2).sum(axis=1) * b.pow(2).sum(axis=1))
    return ((a * b).sum(axis=1) / denom.where(denom > 0)).where(x.count(axis=1) >= 3)


def _ratio(ic):
    std = ic.std()
    return number(ic.mean() / std) if std > 1e-12 else None


def _groups(x, count):
    # Ties stay together; constants cannot manufacture a spread.
    pct = (x.rank(axis=1) - 0.5).div(x.count(axis=1), axis=0)
    return np.floor(pct * count).where(x.nunique(axis=1) > 1, axis=0)


def _cohorts(buckets, y, count, h, cost, time_mode):
    paths = [y.where(buckets == i).mean(axis=1) for i in range(count)]
    means = [number(g.mean()) for g in paths]
    if time_mode:
        # Conditional returns are observed on different dates. Compute a timing
        # portfolio separately: long in the top state, short in the bottom state.
        spread = number(means[-1] - means[0]) if None not in (means[-1], means[0]) else None
        side = (buckets == count - 1).astype(float) - (buckets == 0).astype(float)
        weights = side.div(buckets.count(axis=1).replace(0, np.nan), axis=0).fillna(0)
        gross = (weights * y).sum(axis=1, min_count=1).where(buckets.notna().any(axis=1))
        legs = [weights]
    else:
        gross = paths[-1] - paths[0]
        spread = number(gross.mean())
        legs = []
        for i in [count - 1, 0]:
            selected = (buckets == i).astype(float)
            w = selected.div(selected.sum(axis=1).replace(0, np.nan), axis=0).fillna(0)
            legs.append(w.where((buckets == 0).any(axis=1) & (buckets == count - 1).any(axis=1), 0, axis=0))
    # h staggered target-weight sleeves. Include withdrawals on empty dates
    # and final liquidation of all sleeves, normalized per measured cohort.
    traded = sum((w - w.shift(h, fill_value=0)).abs().to_numpy().sum() + w.tail(h).abs().to_numpy().sum() for w in legs)
    turnover = traded / gross.count() if gross.count() else np.nan
    return (
        dict(
            groups=means, spread=spread, net=number(gross.mean() - turnover * cost / 10000), turnover=number(turnover)
        ),
        paths,
    )


def evaluate(score, opens, *, horizons=(1, 3, 5), mode="cross", regimes=None, cost=10, groups=5, window=20):
    """Call separately for each split so even the exit open belongs to that split."""
    if not opens.index.equals(score.index) or not opens.columns.equals(score.columns):
        raise ValueError("unaligned prices")
    if not np.isfinite(cost) or mode not in ("cross", "time") or groups < 2 or cost < 0 or window < 3 or not horizons:
        raise ValueError("invalid evaluation parameters")
    if score.columns.has_duplicates or not score.index.is_monotonic_increasing or score.index.has_duplicates:
        raise ValueError("expected ordered sessions")
    score = score.replace([np.inf, -np.inf], np.nan)
    opens = opens.where(np.isfinite(opens) & (opens > 0))
    results = []
    time_mode = mode == "time"
    for h in horizons:
        if not isinstance(h, int) or h < 1:
            raise ValueError("positive sessions required")
        y = opens.shift(-h - 1) / opens.shift(-1) - 1
        x = score.iloc[: max(len(score) - h - 1, 0)]
        y = y.loc[x.index]
        if time_mode:
            # Historical percentiles on each instrument; no full-sample thresholds.
            q = score.rolling(window).rank(pct=True)
            buckets = np.ceil(q * groups).sub(1).where(score.rolling(window).std() > 0).loc[x.index]

            # Non-overlapping time blocks for IC stability, rolling paths for display.
            def temporal(indices, rank=False):
                return _corr(x.loc[indices].T, y.loc[indices].T, rank).mean()

            blocks = [x.index[i : i + window] for i in range(0, len(x), window)]
            ic = pd.Series([temporal(b) for b in blocks], dtype=float)
            ric = pd.Series([temporal(b, True) for b in blocks], dtype=float)
            track = pd.Series(
                [temporal(x.index[max(0, i - window + 1) : i + 1]) for i in range(len(x))], index=x.index, dtype=float
            )
            mean_ic, mean_rank = temporal(x.index), temporal(x.index, True)
        else:
            buckets = _groups(x, groups)
            ic, ric = _corr(x, y), _corr(x, y, True)
            track = ic
            mean_ic, mean_rank = ic.mean(), ric.mean()
        stats, paths = _cohorts(buckets, y, groups, h, cost, time_mode)
        by_regime = {}
        if regimes is not None:
            for label, days in regimes.reindex(x.index).groupby(regimes.reindex(x.index)):
                ranks = _corr(x.loc[days.index].T, y.loc[days.index].T, True) if time_mode else ric.loc[days.index]
                by_regime[label] = number(ranks.mean())
        results.append(
            dict(
                horizon=h,
                ic=number(mean_ic),
                rank_ic=number(mean_rank),
                icir=_ratio(ic),
                positive=number((ic.dropna() > 0).mean()),
                periods=int(ic.count()),
                eligible=int(x.count().sum()),
                paired=int(x.where(y.notna()).count().sum()),
                regimes=by_regime,
                **stats,
                curve=[
                    dict(day=str(day)[:10], ic=number(track.loc[day]), groups=[number(p.loc[day]) for p in paths])
                    for day in x.index
                ],
            )
        )
    return results


def search(train, opens, *, threshold=0.5, limit=2, horizon=1):
    """Compare equally weighted pairs solely on the same in-sample dates and assets."""
    if horizon < 1 or not 0 <= threshold <= 1 or limit < 0:
        raise ValueError("invalid search parameters")
    forward = opens.shift(-1 - horizon) / opens.shift(-1) - 1

    def metric(x):
        return _corr(x, forward, True).mean()

    keys = list(train)
    matrix = np.full((len(keys), len(keys)), np.nan)
    trials = []
    for i in range(len(keys)):
        matrix[i, i] = _corr(train[keys[i]], train[keys[i]], True).mean()
    for i, j in combinations(range(len(keys)), 2):
        a, b = keys[i], keys[j]
        r = _corr(train[a], train[b], True)
        matrix[i, j] = matrix[j, i] = r.mean()
        rho = number(r.abs().mean())
        pair = combine(train, {a: 1, b: 1})
        score = metric(pair)
        base = [metric(train[k].where(pair.notna())) for k in (a, b)]
        gain = number(score - max(base)) if np.isfinite(base).all() else None
        if rho is None or gain is None:
            reason = "有效样本不足"
        elif rho >= threshold:
            reason = "相关性过高"
        else:
            reason = "未优于较强单因子" if gain <= 0 else "超出验证预算"
        trials.append(
            dict(keys=[a, b], correlation=rho, gain=gain, rank_ic=number(score), reason=reason, selected=False)
        )
    candidates = [
        t for t in trials if t["gain"] is not None and t["correlation"] is not None and t["correlation"] < threshold
    ]
    for t in sorted(candidates, key=lambda t: -t["gain"])[:limit]:
        t.update(selected=True, reason="训练增量为正" if t["gain"] > 0 else "负例对照，训练无增量")
    return dict(keys=keys, matrix=[list(map(number, row)) for row in matrix], trials=trials)
