"""Causal EMA72 trend recovery on the last completed contract hour."""
import math

import pandas as pd

from finance_analysis.contracts.metrics import HOUR
from finance_analysis.crypto_strategy.catalog import CATALOG, TRADFI
from finance_analysis.crypto_strategy.dual_alpha_beta import _parse_hourly_bars
from finance_analysis.crypto_strategy.flexible_leverage import CLUSTERS


def features(symbol, hourly, end):
    if symbol not in CATALOG[TRADFI]["declared_symbols"]:
        return None
    bars = _parse_hourly_bars(hourly, end)
    if len(bars) < 48 or bars[-1][0] != end - HOUR or bars[-1][6] <= 0:
        return None
    log = pd.Series([math.log(b[4]) if b[6] > 0 else math.nan for b in bars])
    sigma = log.diff().iloc[-72:].dropna()
    if len(sigma) < 36:
        return None
    vol = max(.0007, sigma.std())
    fast = log.ewm(span=24, adjust=False).mean()
    slow = log.ewm(span=120, adjust=False, min_periods=48).mean()
    hold = (fast - slow) / (vol * math.sqrt(48))
    if not math.isfinite(hold.iloc[-1]):
        return None
    direction = (fast > slow).astype(int) - (fast < slow).astype(int)
    side = int(direction.iloc[-1])
    quality = min(2., abs(hold.iloc[-1]))
    delta = (log - log.ewm(span=72, adjust=False).mean()) * direction
    recovered = (delta.iloc[-1] > 0 and delta.shift().rolling(6).min().iloc[-1] < 0
                 and side * (log.iloc[-1] - log.iloc[-4]) > 0 and quality > .20)
    return {"symbol": symbol, "hold_score": float(hold.iloc[-1]), "allow_entry": bool(recovered),
            "entry_score": side * (.40 + .30 * quality) if recovered else 0.,
            "r_unit": min(.13, max(.007, vol * math.sqrt(24))), "peer": side * quality,
            "cluster": CLUSTERS[symbol], "pair_group": 0, "wrapper_mult": 1.}
