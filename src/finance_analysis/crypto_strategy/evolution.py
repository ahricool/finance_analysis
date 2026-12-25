"""Declared-pool scoring on the last fully closed UTC hour, before tradability screens."""

import numpy as np
import pandas as pd

from finance_analysis.contracts.metrics import HOUR
from finance_analysis.factors import perp_evolution as model
from . import orthogonal
from .flexible_leverage import CLUSTERS

AD402 = "perp_gk_exp_ccgk_early_8h_1x"
M01 = "perp_macro_squeeze_8h_1x"
Y107 = "perp_vchan_semivol_8h_1x"
SIGNALS = {AD402: model.early, M01: model.squeeze, Y107: model.union}
STRATEGIES = (*SIGNALS, *orthogonal.PARAMS)


def score(strategy, snapshots, end, symbols):
    from .dual_alpha_beta import _parse_hourly_bars

    bars = {sym: _parse_hourly_bars(snapshots.get(sym, {}).get("hourly") or [], end) for sym in symbols}
    starts = [rows[0][0] for rows in bars.values() if rows]
    if not starts or end - min(starts) < 337 * HOUR:
        return []
    index = pd.RangeIndex(min(starts), end, HOUR)
    panel = {
        k: pd.DataFrame(index=index, columns=symbols, dtype=float)
        for k in ("open", "high", "low", "close", "funding_rate", "amount", "taker_buy_turnover", "funding_event")
    }
    for sym, rows in bars.items():
        if not rows:
            continue
        hourly = pd.DataFrame(
            [(*b[:5], b[6], b[7]) for b in rows if b[6] > 0],
            columns=["time", "open", "high", "low", "close", "amount", "taker_buy_turnover"],
        ).set_index("time")
        if strategy == orthogonal.FLOW:
            reported = {item["timestamp"] for item in snapshots[sym]["hourly"]
                        if isinstance(item, dict) and item.get("taker_buy_turnover") is not None
                        and "timestamp" in item}
            hourly.loc[~hourly.index.isin(reported), "taker_buy_turnover"] = np.nan
        for field in hourly:
            panel[field][sym] = hourly[field]
        events = {}
        for item in snapshots[sym].get("funding_history") or ():
            try:
                ts, rate = int(item["timestamp"]), float(item["rate"])
            except (TypeError, ValueError, KeyError):
                continue
            if ts < end and np.isfinite(rate):
                events[ts] = rate
        if strategy in orthogonal.PARAMS:
            # Funding is a cash event. Never forward-fill it into subsequent hours.
            if not events or max(events) < end - 24 * HOUR:
                for field in hourly:
                    panel[field][sym] = np.nan
                continue
            funding = pd.Series(0., index=index)
            for ts, rate in events.items():
                if ts >= index[0]:
                    funding.loc[ts // HOUR * HOUR] += rate
            panel["funding_event"][sym] = funding
            continue
        funding = pd.Series(np.nan, index=index)
        prev = None
        for ts, rate in sorted(events.items()):
            duration = 8 if prev is None else np.clip(round((ts - prev) / HOUR), 1, 24)
            funding.loc[ts // HOUR * HOUR] = rate * 24 / duration * 365.25
            prev = ts
        panel["funding_rate"][sym] = funding.sort_index().ffill().fillna(0)
    if strategy in orthogonal.PARAMS:
        entry, hold, risk24 = orthogonal.signals(strategy, panel)
        ret = np.log(panel["close"]).diff()
        vol = ret.shift().ewm(span=168, adjust=False, min_periods=24).std().clip(lower=0.0001)
        zret = (ret / vol).clip(-6, 6).fillna(0)
    else:
        features = model.features(panel)
        entry, hold = SIGNALS[strategy](features)
        risk24, zret = features.risk24, features.zret
    result = []
    for sym in symbols:
        risk = risk24[sym].iloc[-1]
        if not np.isfinite(risk) or risk <= 0:
            continue
        result.append(
            dict(
                symbol=sym,
                entry_score=float(entry[sym].fillna(0).iloc[-1]),
                hold_score=float(hold[sym].fillna(0).iloc[-1]),
                allow_entry=True,
                r_unit=float(risk),
                cluster=CLUSTERS[sym],
                pair_group=0,
                wrapper_mult=1.0,
                peer=0.0,
                z_ret=dict(zip(index[-336:] + HOUR, zret[sym].iloc[-336:])),
            )
        )
    return result
