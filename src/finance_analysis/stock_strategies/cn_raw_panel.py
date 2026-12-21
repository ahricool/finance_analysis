"""Frozen CN formulas from e574705d. No live panel imports, snapshots or provider calls."""

import math
from dataclasses import replace
from statistics import fmean

import numpy as np
import pandas as pd

PARK_GROUPS = {
    "159941.SZ": "US_GROWTH",
    "513650.SH": "US_LARGE_CAP",
    "517520.SH": "RESOURCE",
    "512800.SH": "FINANCE",
    "515220.SH": "RESOURCE",
    "159611.SZ": "UTILITY",
}


def weighted_log_regression(closes, window):
    """Linear weights 1..N, including the last close. Also used by legacy ETF Trend20."""
    y = np.log(np.asarray(closes)[-window:])
    x = np.arange(window, dtype=float)
    w = x + 1
    x -= np.average(x, weights=w)
    mean = np.average(y, weights=w)
    slope = np.sum(w * x * (y - mean)) / np.sum(w * x**2)
    total = np.sum(w * (y - mean) ** 2)
    residual = np.sum(w * (y - (mean + slope * x)) ** 2)
    return float(slope), 1.0 if total <= 1e-15 else float(np.clip(1 - residual / total, 0, 1))


def raw_tail(close, high, low, amounts):
    """Observed bars for raw scores only. Reconnect TR across suspensions using the last traded close."""
    indices = np.flatnonzero(np.isfinite(close) & np.isfinite(high) & np.isfinite(low))[-61:]
    closes = close[indices]
    expansion = None
    if len(closes) >= 21:
        hi, lo, prev = high[indices[-20:]], low[indices[-20:]], closes[-21:-1]
        tr = np.maximum(hi, prev) - np.minimum(lo, prev)
        atr20 = np.mean(tr)
        if atr20 > 0:
            expansion = np.mean(tr[-5:]) / atr20
    return dict(
        closes=closes,
        median_amount=float(np.median(amounts[indices[-20:]])) if len(indices) >= 20 else np.nan,
        volatility_quality=(
            100 * math.exp(-0.5 * (max(0, expansion - 1.10) / 0.80) ** 2) if expansion is not None else 0.0
        ),
    )


def _rank(values):
    if len(values) == 1:
        return {next(iter(values)): 100.0}
    return ((pd.Series(values, dtype=float).rank(method="average") - 1) / (len(values) - 1) * 100).to_dict()


def _quality(value, scale):
    return 50 + 50 * math.tanh(value / scale)


def _drawdown(c):
    return float(np.min(c / np.maximum.accumulate(c) - 1))


def _trend(c, benchmark, n, slope, r2, percentile):
    recent, short = n // 4, n // 2
    momentum = 0.6 * _quality(c[-1] / c[-short - 1] - 1, 0.12) + 0.4 * _quality(c[-1] / c[-n - 1] - 1, 0.18)
    z = slope / 0.002
    direction = 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))
    trend = (
        0.30 * percentile
        + 0.30 * r2 * 100 * direction
        + 0.25 * momentum
        + 0.15 * 100 * math.exp(-abs(_drawdown(c[-n:])) / 0.15)
    )
    rs = sum(
        weight * _quality((c[-1] / c[-k - 1] - 1) - (benchmark[-1] / benchmark[-k - 1] - 1), scale)
        for k, weight, scale in ((recent, 0.25, 0.08), (short, 0.45, 0.12), (n, 0.30, 0.18))
    )
    return dict(trend_score=round(trend, 4), rs_score=round(rs, 4), weighted_r2=r2, raw_trend=trend)


def _clip(value):
    return max(0.0, min(100.0, value))


def _market20(b, rows):
    c = np.stack(rows)
    last = c[:, -1]
    prior = c[:, -11:-1]
    net_highs = (np.sum(last > prior.max(axis=1)) - np.sum(last < prior.min(axis=1))) / len(rows)
    breadth = np.mean(
        [
            100 * np.mean(last > c[:, -2]),
            100 * np.mean(last > c[:, -10:].mean(axis=1)),
            100 * np.mean(last > c[:, -20:].mean(axis=1)),
            _clip(50 + 200 * net_highs),
        ]
    )
    trend = np.mean(
        [
            100 * (b[-1] > b[-10:].mean()),
            100 * (b[-1] > b[-20:].mean()),
            _clip(50 + 400 * (b[-1] / b[-6] - 1)),
            _clip(50 + 300 * (b[-1] / b[-21] - 1)),
        ]
    )
    vol = np.std(b[-20:] / b[-21:-1] - 1, ddof=1) * math.sqrt(252)
    risk = (_clip(100 - 180 * vol) + _clip(100 + 300 * _drawdown(b[-20:]))) / 2
    score = round(float(0.35 * trend + 0.40 * breadth + 0.25 * risk), 4)
    return dict(score=score, ready=len(rows), trend=float(trend), breadth=float(breadth), risk=float(risk))


def _rotation_regression(values):
    # Rotation uses 1..2 weights, unlike Trend's 1..N. Keep Python summation for rank ties.
    n = len(values)
    w = [1 + i / (n - 1) for i in range(n)]
    y = [math.log(v) for v in values]
    mx = sum(weight * i for i, weight in enumerate(w)) / sum(w)
    my = sum(weight * v for weight, v in zip(w, y)) / sum(w)
    slope = sum(w[i] * (i - mx) * (y[i] - my) for i in range(n)) / sum(w[i] * (i - mx) ** 2 for i in range(n))
    intercept = my - slope * mx
    residual = sum(w[i] * (y[i] - (intercept + slope * i)) ** 2 for i in range(n))
    total = sum(weight * (v - my) ** 2 for weight, v in zip(w, y))
    r2 = 1.0 if total <= 1e-24 else max(0, min(1, 1 - residual / total))
    return slope, math.expm1(max(-20, min(20, slope * 252))), r2


def _rotation_row(c):
    returns = {k: c[-1] / c[-k - 1] - 1 for k in (3, 5, 10, 20)}
    _, annual5, _ = _rotation_regression(c[-5:])
    slope, _, _ = _rotation_regression(c[-10:])
    _, annual15, r2 = _rotation_regression(c[-15:])
    path = sum(abs(c[i] - c[i - 1]) for i in range(-10, 0))
    ma10 = c[-1] / fmean(c[-10:]) - 1
    ma20 = c[-1] / fmean(c[-20:]) - 1
    return {
        **returns,
        "acc3": returns[3] - (c[-4] / c[-7] - 1),
        "acc5": returns[5] - (c[-6] / c[-11] - 1),
        "acc_trend": annual5 - annual15,
        "quality": annual15 * r2,
        "efficiency": (c[-1] - c[-11]) / path if path else 0.0,
        "slope": slope,
        "ma10_ratio": ma10,
        "ma20_ratio": ma20,
        "overheated": c[-1] / c[-2] - 1 > 0.06 or ma20 >= 0.15,
        "absolute_trend_eligible": sum((returns[5] > 0, slope > 0, ma10 > 0)) >= 2,
    }


def rotation(closes, benchmark):
    rows = {code: _rotation_row(c.tolist()) for code, c in closes.items()}
    b = _rotation_row(benchmark.tolist())
    ranks = {
        k: _rank({code: r[k] for code, r in rows.items()})
        for k in (3, 5, 10, 20, "acc3", "acc5", "acc_trend", "quality", "efficiency")
    }
    for code, r in rows.items():
        momentum = sum(w * ranks[k][code] for k, w in ((3, 0.30), (5, 0.35), (10, 0.25), (20, 0.10)))
        rs = sum(
            w * _clip(50 + 50 * (r[k] - b[k]) / scale)
            for k, w, scale in ((5, 0.40, 0.05), (10, 0.40, 0.08), (20, 0.20, 0.12))
        )
        acceleration = 0.40 * ranks["acc3"][code] + 0.35 * ranks["acc5"][code] + 0.25 * ranks["acc_trend"][code]
        r["composite_score"] = _clip(
            0.30 * momentum
            + 0.15 * ranks["quality"][code]
            + 0.25 * rs
            + 0.25 * acceleration
            + 0.05 * ranks["efficiency"][code]
        )
    positive = sum(r[5] > 0 for r in rows.values()) / len(rows)
    above = sum(r["ma10_ratio"] > 0 for r in rows.values()) / len(rows)
    regime = "NEUTRAL"
    if min(positive, above) >= 0.55 and b[5] > 0 and b["slope"] > 0:
        regime = "RISK_ON"
    elif max(positive, above) <= 0.30 and b[5] < 0 and b["slope"] < 0:
        regime = "RISK_OFF"
    return rows, regime, dict(positive_5d=positive, above_ma10=above, ready=len(rows))


def raw_inputs(data):
    from .features import DataNotReady

    stocks, etfs = set(data.stocks), set(data.etfs)
    members = stocks | etfs
    b = data.features.get(data.benchmark, {})
    if data.market != "CN" or not b.get("valid") or not math.isfinite(b["ma200"]):
        raise DataNotReady("等待A股基准完整MA200日线")
    benchmark = b["closes"]
    trends = {}
    for n in (20, 40, 60):
        ready = {
            code: f["closes"]
            for code, f in data.features.items()
            if code in members and f["valid"] and len(f["closes"]) > n
        }
        if n == 20:
            stock_rows = [c[-21:] for code, c in ready.items() if code in stocks]
            funds = {code: c for code, c in ready.items() if code in etfs}
            if not stock_rows or not funds or len(funds) < 0.95 * len(etfs):
                raise DataNotReady("等待股票及ETF至少21根有效日线")
            market = _market20(benchmark, stock_rows)
            rotation_rows, regime, breadth = rotation(funds, benchmark)
        # Legacy slope20 is calendar-aligned and can be absent after a suspension.
        fits = {code: weighted_log_regression(c, n) for code, c in ready.items() if n != 60 or code in stocks}
        # Stock ranks are stock-only. ETF ranks use the combined frozen cross-section.
        stock_rank = _rank({code: fit[0] for code, fit in fits.items() if code in stocks}) if n != 20 else {}
        combined = _rank({code: fit[0] for code, fit in fits.items()}) if n != 60 else {}
        isolated = _rank({code: fit[0] for code, fit in fits.items() if code in etfs}) if n == 40 else {}
        trends[n] = {}
        for code, (slope, r2) in fits.items():
            if n == 20 and code in stocks:
                trends[n][code] = dict(volatility_quality=data.features[code]["volatility_quality"])
                continue
            rank = stock_rank[code] if code in stocks else combined[code]
            trends[n][code] = _trend(ready[code], benchmark, n, slope, r2, rank)
            if code in isolated:
                trends[n][code]["wheel_trend"] = _trend(ready[code], benchmark, n, slope, r2, isolated[code])["raw_trend"]
    return replace(
        data,
        trends=trends,
        regimes={20: market},
        etf_regime=regime,
        rotation=rotation_rows,
        provenance=dict(
            data.provenance,
            source="raw_db",
            formula="e574705d",
            trend_regimes={20: market},
            etf_regime=regime,
            etf_breadth=breadth,
        ),
    )
