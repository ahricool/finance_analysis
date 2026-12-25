"""Bounded DB-only indicator windows, aligned to exchange sessions (gaps stay gaps)."""

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from .cn_raw_panel import raw_tail, weighted_log_regression


class DataNotReady(ValueError):
    """Retryable missing or incomplete persisted input."""


def finite(value):
    return value is not None and np.isfinite(value)


def stop_breached(position, features):
    return features.get("valid") and position.get("stop") is not None and features["close"] < position["stop"]


def regression(values):
    if not np.isfinite(values).all() or np.any(values <= 0):
        return np.nan
    y = np.log(values)
    x = np.arange(len(y), dtype=float)
    x -= x.mean()
    slope = np.dot(x, y - y.mean()) / np.dot(x, x)
    total = np.square(y - y.mean()).sum()
    r2 = np.dot(x, y - y.mean()) ** 2 / np.dot(x, x) / total if total > 0 else 0
    return float(np.expm1(np.clip(slope * 252, -10, 10)) * r2)


def smooth(values, window, alpha):
    output = []
    count, total, last = 0, 0.0, float("nan")
    for value in values:
        if not finite(value):
            count, total, last = 0, 0.0, float("nan")
        else:
            count += 1
            if count <= window:
                total += value
                if count == window:
                    last = total / window
            else:
                last = alpha * value + (1 - alpha) * last
        output.append(last)
    return np.asarray(output)


def wilder(values, window=14):
    return smooth(values, window, 1 / window)[-1]


def indicators(rows, sessions, *, raw_db=False):
    fields = ["open", "high", "low", "close", "volume", "amount"]
    frame = pd.DataFrame(rows, columns=["date", *fields]).set_index("date").reindex(sessions)
    frame = frame.astype(float)
    c, h, lo, v = (frame[k] for k in ("close", "high", "low", "volume"))
    valid = (c > 0) & (h >= c) & (lo <= c) & (lo > 0) & (v > 0)
    c = c.where(valid)
    prev = c.shift()
    tr = pd.concat([h - lo, (h - prev).abs(), (lo - prev).abs()], axis=1).max(axis=1, skipna=False).where(valid)
    amounts = frame.amount.where(frame.amount > 0, c * v)
    result = {k: frame[k].iloc[-1] for k in fields}
    for n in (5, 20, 50, 100, 150, 200):
        result[f"ma{n}"] = c.rolling(n).mean().iloc[-1]
    result.update(
        valid=bool(valid.iloc[-1]),
        history_count=int(valid.sum()),
        previous_close=prev.iloc[-1],
        previous_high=h.shift().iloc[-1],
        mom60=c.pct_change(60, fill_method=None).iloc[-1],
        mom126=c.pct_change(126, fill_method=None).iloc[-1],
        atr=wilder(tr.to_numpy()),
        low20=lo.shift().rolling(20).min().iloc[-1],
        vol20=c.pct_change(fill_method=None).rolling(20).std(ddof=1).iloc[-1] * np.sqrt(252),
        liquidity=amounts.rolling(20).mean().iloc[-1],
        regression=regression(c.iloc[-126:].to_numpy()) if len(c) >= 126 else np.nan,
        max_return=c.pct_change(fill_method=None).abs().rolling(126).max().iloc[-1],
    )
    ema50 = pd.Series(smooth(c.to_numpy(), 50, 2 / 51), index=c.index)
    result.update(
        ema50=ema50.iloc[-1],
        ema50_previous=ema50.shift(5).iloc[-1],
        force=smooth((c.diff() * v).to_numpy(), 2, 2 / 3)[-1],
    )
    if raw_db:
        returns = c.pct_change(fill_method=None)
        result.update(
            panel=tuple(y.to_numpy()[-127:] for y in (c, frame.open, h, lo, v, frame.amount.where(frame.amount > 0))),
            return20=c.iloc[-1] / c.iloc[-21] - 1 if len(c) > 20 else np.nan,
            min_ret126=returns.rolling(126).min().iloc[-1],
            vq20=100
            * np.exp(
                -0.5
                * (max(tr.iloc[-5:].mean(skipna=False) / max(tr.iloc[-20:].mean(skipna=False), 1e-8) - 1.1, 0) / 0.8)
                ** 2
            ),
            raw_adv20=frame.amount.where(frame.amount > 0).rolling(20).mean().iloc[-1],
            reg126_r2=result["regression"],
            high52w_prox=c.iloc[-1] / h.where(valid).rolling(252).max().iloc[-1],
            max_ret60=returns.rolling(60).max().iloc[-1],
            overnight10=(frame.open / prev - c / frame.open).rolling(10).mean().iloc[-1],
            returns=returns.to_numpy()[-126:],
            vol60=returns.rolling(60).std().iloc[-1] * np.sqrt(252),
            log126=np.log(c.to_numpy()[-126:]),
            ranges=(h.where(valid).dropna().to_numpy()[-60:], lo.where(valid).dropna().to_numpy()[-60:]),
        )
        result.update(raw_tail(c.to_numpy(), h.to_numpy(), lo.to_numpy(), amounts.to_numpy()))

    visible = c.iloc[-21:].to_numpy()
    if len(visible) == 21 and np.isfinite(visible).all() and np.all(visible > 0):
        slope, r2 = weighted_log_regression(visible, 20)
        dd = np.min(visible[-20:] / np.maximum.accumulate(visible[-20:]) - 1)
        result.update(slope20=slope, r2_20=r2, dd20=dd)
        for n in (5, 10, 20):
            result[f"return{n}"] = visible[-1] / visible[-n - 1] - 1
    return result


@dataclass
class DailyInputs:
    market: str
    day: date
    next_day: date
    month_end: bool
    features: dict
    instruments: dict
    stocks: tuple[str, ...]
    etfs: tuple[str, ...]
    breadth_codes: tuple[str, ...]
    prices: dict = field(default_factory=dict)
    trends: dict = field(default_factory=dict)
    regimes: dict = field(default_factory=dict)
    etf_regime: str | None = None
    benchmark: str = ""
    provenance: dict = field(default_factory=dict)
    rotation: dict = field(default_factory=dict)
    csi800_codes: tuple[str, ...] = ()
    nasdaq100_codes: tuple[str, ...] = ()
    safe_etfs: tuple[str, ...] = ()
    custom_errors: dict[str, str] = field(default_factory=dict)

    def stock_eligible(self, code):
        f = self.features.get(code, {})
        return (
            f.get("valid", False)
            and finite(f.get("ma200"))
            and finite(f.get("liquidity"))
            and f["liquidity"] >= (50_000_000 if self.market == "CN" else 5_000_000)
        )

    def breadth50(self):
        eligible = [code for code in self.breadth_codes if self.stock_eligible(code)]
        if not eligible:
            raise DataNotReady("广度分母为空（需要MA200和有效流动性）")
        return sum(self.features[c]["close"] > self.features[c]["ma50"] for c in eligible) / len(eligible), len(
            eligible
        )

    def require_context(self, period):
        value = self.regimes.get(period)
        if self.etf_regime not in {"RISK_ON", "NEUTRAL", "RISK_OFF"} or not value:
            raise DataNotReady(f"等待{self.day}正式ETF与Trend{period}市场状态")
        return value


def etf_strength(features, benchmark):
    """Discovery Trend20/RS20 formula, one shared stock+ETF cross-section."""
    rows = {
        c: f
        for c, f in features.items()
        if c != benchmark and f.get("history_count", 0) >= 61 and finite(f.get("slope20"))
    }
    if not rows:
        return {}
    slopes = pd.Series({c: f["slope20"] for c, f in rows.items()})
    ranks = (slopes.rank(method="average") - 1) / (len(slopes) - 1) * 100 if len(slopes) > 1 else slopes * 0 + 100
    b = features.get(benchmark, {})
    if not all(finite(b.get(f"return{n}")) for n in (5, 10, 20)):
        return {}
    result = {}
    tq = lambda x, scale: 50 + 50 * np.tanh(x / scale)
    for code, f in rows.items():
        r2q = 100 * f["r2_20"] / (1 + np.exp(-np.clip(f["slope20"] / 0.002, -700, 700)))
        momentum = 0.6 * tq(f["return10"], 0.12) + 0.4 * tq(f["return20"], 0.18)
        trend = 0.30 * ranks[code] + 0.30 * r2q + 0.25 * momentum + 0.15 * 100 * np.exp(-abs(f["dd20"]) / 0.15)
        rs = sum(
            w * tq(f[f"return{n}"] - b[f"return{n}"], scale)
            for n, w, scale in ((5, 0.25, 0.08), (10, 0.45, 0.12), (20, 0.30, 0.18))
        )
        result[code] = dict(trend_score=float(trend), rs_score=float(rs))
    return result
