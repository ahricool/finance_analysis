"""Independent fractional-share research ledger. Never touches strategy accounts."""

from types import SimpleNamespace

import numpy as np
import pandas as pd

from finance_analysis.stock_strategies.engine import executable, initial_state
from .evaluation import number


def targets(score, top=20, *, entry=None, exit=None, exposure=1.0, environment=None):
    """At close: candidates must pass entry, incumbents can remain until exit or rank loss."""
    if not score.index.is_monotonic_increasing or score.index.has_duplicates or score.columns.has_duplicates:
        raise ValueError("invalid signal axes")
    if top < 1:
        raise ValueError("invalid top")
    budget = pd.Series(exposure, index=score.index, dtype=float)
    if not budget.between(0, 1).all():
        raise ValueError("invalid exposure")
    active = pd.Series(False, index=score.columns)
    out = pd.DataFrame(0.0, index=score.index, columns=score.columns)
    for date, row in score.iterrows():
        allowed = row.notna()
        if entry is not None:
            allowed &= active | entry.loc[date].fillna(False)
        if exit is not None:
            allowed &= ~exit.loc[date].fillna(True)
        if environment is not None and (pd.isna(environment.loc[date]) or not environment.loc[date]):
            allowed[:] = False
        active = row.where(allowed).rank(ascending=False, method="first") <= top
        if budget[date] == 0:
            active[:] = False
        out.loc[date, active] = budget[date] / max(1, active.sum())
    return out


def simulate(weights, opens, closes, market, *, cost=10):
    """Execute yesterday's instructions at the open. Sell first and pro-rate purchases."""
    for frame in [opens, closes]:
        if not frame.index.equals(weights.index) or not frame.columns.equals(weights.columns):
            raise ValueError("unaligned prices")
    if (
        market not in ("CN", "US", "CRYPTO", "PERP")
        or weights.columns.has_duplicates
        or weights.empty
        or not weights.index.is_monotonic_increasing
        or weights.index.has_duplicates
        or not weights.ge(0).all().all()
        or weights.sum(axis=1).max() > 1 + 1e-9
        or not 0 <= cost < 10000
    ):
        raise ValueError("invalid long-only simulation")
    initial = initial_state()["cash"]
    cash = initial
    fee = cost / 10000
    qty = np.zeros(len(weights.columns))
    blocked = stale = 0
    ledger = []
    prices = opens.to_numpy(float)
    prior = closes.shift().to_numpy(float)
    marks = opens.where(np.isfinite(opens) & (opens > 0)).ffill().to_numpy(float)
    target = weights.shift(fill_value=0.0).to_numpy(float)
    target[-1] = 0.0
    for i, day in enumerate(weights.index):
        px = prices[i]
        valid = np.isfinite(px) & (px > 0)
        stale += int(((qty > 0) & ~valid).sum())
        mark = np.nan_to_num(marks[i], nan=0.0)
        nav = cash + qty @ mark
        delta = target[i] * nav - qty * mark
        can = valid.copy()
        if market == "CN":
            data = SimpleNamespace(day=pd.Timestamp(day).date(), market=market, instruments={}, features={})
            for j in np.flatnonzero(valid & (np.abs(delta) > 1e-6)):
                code = weights.columns[j]
                data.features[code] = dict(open=px[j], previous_close=prior[i, j])
                can[j] = executable(data, code, "BUY" if delta[j] > 0 else "SELL")
        blocked += int(((np.abs(delta) > 1e-6) & ~can).sum())
        sell = np.where(can, np.maximum(-delta, 0), 0)
        cash += sell.sum() * (1 - fee)
        buy = np.where(can, np.maximum(delta, 0), 0)
        if buy.sum() > 0:
            buy *= min(1, max(cash, 0) / (buy.sum() * (1 + fee)))
        cash -= buy.sum() * (1 + fee)
        qty += np.divide(buy - sell, px, out=np.zeros_like(px), where=can)
        traded = (buy + sell).sum()
        ledger.append(
            dict(
                day=str(day)[:10],
                nav=number((cash + qty @ mark) / initial),
                turnover=number(traded / nav),
                cost=number(traded * fee / initial),
                positions=int((qty > 1e-8).sum()),
            )
        )
    curve = pd.Series([r["nav"] for r in ledger])
    return dict(
        total=number(curve.iloc[-1] - 1),
        drawdown=number((curve / curve.cummax() - 1).min()),
        blocked=blocked,
        stale=stale,
        remaining=ledger[-1]["positions"],
        ledger=ledger,
    )
