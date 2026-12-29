"""Panel convention: exchange sessions × instruments, known by the signal close."""

from dataclasses import dataclass, field
from typing import Callable
import re

import numpy as np
import pandas as pd

from .orthogonal import register_orthogonal
from .high_cagr import register_round
from .evolution import LABELS, register_evolution

Panel = dict[str, pd.DataFrame]
MARKETS = ("CN", "US", "CRYPTO", "PERP")


@dataclass(frozen=True)
class Factor:
    key: str
    name: str
    category: str
    formula: str
    description: str
    inputs: tuple[str, ...]
    compute: Callable
    params: dict[str, int] = field(default_factory=dict)
    markets: tuple[str, ...] = MARKETS
    version: int = 1
    mode: str = "cross"
    # Number of prior sessions required for an exact incremental update.
    history: Callable | None = None
    strategies: tuple[str, ...] = ()

    def metadata(self):
        return {k: v for k, v in vars(self).items() if k not in ("compute", "history")}


REGISTRY: dict[str, Factor] = {}


def register(factor: Factor):
    if not re.fullmatch("[a-z][a-z0-9_]*", factor.key) or factor.key in REGISTRY:
        raise ValueError(f"invalid or duplicate factor {factor.key}")
    if not factor.inputs or factor.mode not in ("cross", "time") or factor.version < 1:
        raise ValueError("invalid factor definition")
    REGISTRY[factor.key] = factor
    return factor


class Engine:
    """Per-market, per-snapshot cache. Rebuild on historical corrections."""

    def __init__(self, market: str, frames: Panel):
        self.market = market
        self._cache = {}
        self._frames = self._validated(frames)

    @staticmethod
    def _validated(frames):
        if not frames:
            raise ValueError("no data")
        first = next(iter(frames.values()))
        if (
            first.empty
            or not first.index.is_monotonic_increasing
            or first.index.has_duplicates
            or first.columns.has_duplicates
        ):
            raise ValueError("nonempty ordered unique panel required")
        if any(not x.index.equals(first.index) or not x.columns.equals(first.columns) for x in frames.values()):
            raise ValueError("unaligned inputs")
        return {k: x.copy() for k, x in frames.items()}

    def append(self, rows: Panel):
        extra = self._validated(rows)
        if extra.keys() != self._frames.keys() or any(
            not x.columns.equals(extra[k].columns) or x.index[-1] >= extra[k].index[0] for k, x in self._frames.items()
        ):
            raise ValueError("append only, same schema")
        self._frames = {k: pd.concat([x, extra[k]]) for k, x in self._frames.items()}

    def get(self, key, **overrides):
        spec = REGISTRY[key]
        if self.market not in spec.markets or overrides.keys() - spec.params.keys():
            raise ValueError("unsupported market or parameter")
        params = {**spec.params, **overrides}
        if any(type(v) is not int or v < 1 for v in params.values()):
            raise ValueError("positive integer parameters required")
        token = key, spec.version, tuple(sorted(params.items()))
        old = self._cache.get(token)
        base = self._frames[spec.inputs[0]]
        if old is not None and len(old) == len(base):
            return old.copy()
        start = 0
        if old is not None and spec.history:
            start = max(0, len(old) - spec.history(**params))
        inputs = {k: self._frames[k].iloc[start:].copy() for k in spec.inputs}
        result = spec.compute(inputs, market=self.market) if key in LABELS else spec.compute(inputs, **params)
        if not result.index.equals(base.index[start:]) or not result.columns.equals(base.columns):
            raise ValueError("factor must preserve both axes")
        if start:
            result = pd.concat([old, result.iloc[len(old) - start :]])
        self._cache[token] = result.astype(float).replace([np.inf, -np.inf], np.nan)
        return self._cache[token].copy()

    def batch(self, keys):
        return {k: self.get(k) for k in keys}

    def check(self, key, cutoffs=None, **params):
        """Prefix invariance check for new submissions, including custom functions."""
        full = self.get(key, **params)
        for stop in range(1, len(full)) if cutoffs is None else cutoffs:
            prefix = Engine(self.market, {k: x.iloc[:stop] for k, x in self._frames.items()})
            pd.testing.assert_frame_equal(prefix.get(key, **params), full.iloc[:stop], check_freq=False)


def _add(key, name, category, formula, description, inputs, fn, n=None, **kwargs):
    if n:
        kwargs.setdefault("history", lambda n: n)
    register(
        Factor(key, name, category, formula, description, tuple(inputs.split()), fn, {"n": n} if n else {}, **kwargs)
    )


def _regression(x, n, quality=False):
    from finance_analysis.trend_following.features import weighted_log_regression

    if n < 2:
        raise ValueError("regression requires at least two periods")

    def fit(a):
        slope, r2 = weighted_log_regression(a, n)
        return slope * r2 if quality else slope

    return x["close"].rolling(n).apply(fit, raw=True)


def _adx(x, n):
    h, l = x["high"], x["low"]
    up, down = h.diff(), -l.diff()
    pos = up.where((up > down) & (up > 0), 0).where(down.notna() & up.notna()).rolling(n).sum()
    neg = down.where((down > up) & (down > 0), 0).where(down.notna() & up.notna()).rolling(n).sum()
    return (100 * (pos - neg).abs() / (pos + neg)).rolling(n).mean()


def _atr(x, n):
    prev = x["close"].shift()
    return (np.maximum(x["high"], prev) - np.minimum(x["low"], prev)).rolling(n).mean()


def _rsi(x, n):
    from finance_analysis.trend_following.indicators import rsi_series

    c = x["close"]
    return c.apply(rsi_series, period=n).where(c.rolling(n + 1).count() == n + 1)


def _breadth(x, n):
    c = x["close"]
    ma = c.rolling(n).mean()
    value = (c > ma).astype(float).where(ma.notna() & x["eligible"]).mean(axis=1)
    return pd.DataFrame(np.broadcast_to(value.to_numpy()[:, None], c.shape), index=c.index, columns=c.columns)


def _ret(c, n):
    return c.pct_change(n, fill_method=None)


def _ratio(x, n):
    return x["volume"] / x["volume"].shift().rolling(n).mean()


_add(
    "alignment",
    "均线排列",
    "趋势",
    "MA(n) / MA(3n) − 1",
    "正值表示快线高于慢线",
    "close",
    lambda x, n: x["close"].rolling(n).mean() / x["close"].rolling(3 * n).mean() - 1,
    10,
    history=lambda n: 3 * n,
)
_add("slope", "回归斜率", "趋势", "WLS(log C ~ t)，权重 1…n", "近期价格权重更高", "close", _regression, 20)
_add(
    "adx",
    "ADX",
    "趋势",
    "MAₙ(100 × |ΣₙDM+ − ΣₙDM−| / (ΣₙDM+ + ΣₙDM−))",
    "简单移动平均版，衡量方向强度",
    "high low",
    _adx,
    14,
    history=lambda n: 2 * n,
)
_add("quality", "趋势质量", "趋势", "WLS 斜率 × R²", "惩罚路径噪声", "close", lambda x, n: _regression(x, n, True), 20)
_add(
    "momentum",
    "多周期动量",
    "动量",
    "(Rₙ + R₄ₙ + R₁₂ₙ) / 3",
    "短中长收益等权",
    "close",
    lambda x, n: sum(_ret(x["close"], i * n) for i in (1, 4, 12)) / 3,
    5,
    history=lambda n: 12 * n,
)
for key, name, ref in [("relative", "相对强度", "benchmark"), ("sector_relative", "行业相对强度", "sector")]:
    _add(
        key,
        name,
        "动量",
        f"Rₙ(C) − Rₙ({ref})",
        "超过同期参照指数的收益",
        f"close {ref}",
        lambda x, n, ref=ref: _ret(x["close"], n) - _ret(x[ref], n),
        20,
    )
_add("rsi", "RSI", "反转", "100 − 100 / (1 + 平均涨幅 / 平均跌幅)", "滚动窗口，低值代表弱势", "close", _rsi, 14)
_add(
    "bias",
    "均线偏离",
    "反转",
    "C / MAₙ(C) − 1",
    "价格偏离均线的幅度",
    "close",
    lambda x, n: x["close"] / x["close"].rolling(n).mean() - 1,
    20,
)
_add("oversold", "短期超跌", "反转", "−Rₙ", "近期跌幅越大得分越高", "close", lambda x, n: -_ret(x["close"], n), 5)
_add("atr", "ATR", "波动率", "MAₙ(max(H,昨收) − min(L,昨收))", "以价格单位表示真实波幅", "high low close", _atr, 14)
_add(
    "volatility",
    "历史波动率",
    "波动率",
    "stdₙ(R₁)",
    "日收益样本标准差，未年化",
    "close",
    lambda x, n: _ret(x["close"], 1).rolling(n).std(),
    20,
)
_add(
    "contraction",
    "波动率收缩",
    "波动率",
    "1 − stdₙ(R₁) / std₄ₙ(R₁)",
    "短期波动相对长期降低",
    "close",
    lambda x, n: 1 - _ret(x["close"], 1).rolling(n).std() / _ret(x["close"], 1).rolling(4 * n).std(),
    5,
    history=lambda n: 4 * n,
)
_add(
    "divergence",
    "量价背离",
    "量价",
    "−corrₙ(R₁, ΔV/V前)",
    "收益与成交量变化反向的程度",
    "close volume",
    lambda x, n: -_ret(x["close"], 1).rolling(n).corr(_ret(x["volume"], 1)),
    20,
)
_add(
    "breakout",
    "放量突破",
    "量价",
    "max(C / 前 n 日高点 − 1, 0) × max(量比 − 1, 0)",
    "量比相对前 n 日均量",
    "close high volume",
    lambda x, n: (x["close"] / x["high"].shift().rolling(n).max() - 1).clip(lower=0) * (_ratio(x, n) - 1).clip(lower=0),
    20,
)
_add(
    "pullback",
    "缩量回踩",
    "量价",
    "max(−R₁,0) × max(1 − 量比,0) × I(C ≥ MAₙ)",
    "回落仍在均线上方，量比相对前 n 日均量",
    "close volume",
    lambda x, n: (-_ret(x["close"], 1)).clip(lower=0)
    * (1 - _ratio(x, n)).clip(lower=0)
    * (x["close"] >= x["close"].rolling(n).mean()).where(x["close"].rolling(n).mean().notna()),
    20,
)
_add(
    "breadth",
    "市场广度",
    "市场环境",
    "mean(C > MAₙ | 当日可选)",
    "有效样本中站上均线的比例",
    "close eligible",
    _breadth,
    20,
    mode="time",
)
_add(
    "sector_strength",
    "行业强度",
    "市场环境",
    "Rₙ(行业指数)",
    "按当期行业映射",
    "sector",
    lambda x, n: _ret(x["sector"], n),
    20,
)
_add(
    "index_trend",
    "指数趋势",
    "市场环境",
    "Rₙ(基准)",
    "用于择时和环境过滤",
    "benchmark",
    lambda x, n: _ret(x["benchmark"], n),
    20,
    mode="time",
)
_add(
    "oi_change",
    "持仓量变化",
    "合约",
    "OI / OI₋ₙ − 1",
    "未平仓量相对变化",
    "oi",
    lambda x, n: _ret(x["oi"], n),
    1,
    markets=("PERP",),
)
for key, name, field_name in [
    ("long_short", "多空比", "long_short_ratio"),
    ("taker", "主动买入比", "taker_buy_ratio"),
    ("funding", "资金费率", "funding_rate"),
]:
    _add(
        key,
        name,
        "合约",
        f"MAₙ({field_name})",
        "仅使用决策时已发布的观测",
        field_name,
        lambda x, n, k=field_name: x[k].rolling(n).mean(),
        1,
        markets=("PERP",),
        strategies={
            "taker": ("contract/fa_dual_alpha_beta_1x", "contract/fa_corr_swing_12h_1x"),
            "funding": ("contract/fa_dual_alpha_beta_1x", "contract/fa_corr_swing_12h_1x",
                        "contract/turtle_border_pyramid_1x"),
        }.get(key, ()),
    )
_add(
    "absorption",
    "收盘承接",
    "量价",
    "MAₙ((2C−H−L)/(H−L) × min(量比,3))",
    "放量且收于日内高位，量比使用前 n 日均量",
    "high low close volume",
    lambda x, n: ((2 * x["close"] - x["high"] - x["low"]) / (x["high"] - x["low"]) * _ratio(x, n).clip(upper=3))
    .rolling(n)
    .mean(),
    5,
    history=lambda n: 2 * n,
)
_add(
    "downside",
    "下行韧性",
    "波动率",
    "−√meanₙ(min(R₁,0)²)",
    "只惩罚负收益冲击",
    "close",
    lambda x, n: -np.sqrt(_ret(x["close"], 1).clip(upper=0).pow(2).rolling(n).mean()),
    10,
)
_add(
    "session_edge",
    "日内相对隔夜",
    "动量",
    "MAₙ(C/O − O/昨收)",
    "衡量开盘后相对隔夜的持续买压",
    "open close",
    lambda x, n: (x["close"] / x["open"] - x["open"] / x["close"].shift()).rolling(n).mean(),
    10,
    markets=("CN", "US"),
)

def _sqbox_breakout(x, n):
    hi = x["high"].shift().rolling(n).max()
    lo = x["low"].shift().rolling(n).min()
    span = (hi - lo).where((hi - lo) > 0)
    mid = (hi + lo) / 2
    comp = (span / x["close"].shift()) / (_ret(x["close"], 1).shift().rolling(4 * n).std() * np.sqrt(n)).clip(lower=1e-6)
    return ((x["close"] - mid) / span) * _ratio(x, n).clip(upper=5) / comp.clip(lower=0.25)


_add(
    "sqbox_3h_breakout",
    "压缩箱体早期突破",
    "量价",
    "((C − 箱体中轨) / 箱体高度) × min(量比, 5) / max(压缩比, 0.25)",
    "衡量波动压缩后放量突破冻结箱体的方向强度",
    "high low close volume",
    _sqbox_breakout,
    20,
    history=lambda n: 4 * n + 2,
    markets=("PERP",),
    strategies=("contract/soxl_sqbox_3h_s2_1x",),
)

register_round(_add, _breadth)

register_evolution(_add)

register_orthogonal(_add)
