"""Causal, unranked inputs shared by the frozen audit and the close-time strategies."""

import numpy as np

from .perp_evolution import zscore

ROUND = "2026-12-26-orthogonal-high-cagr"
MR = "CN/cn_capitulation_mr_s2"
MB = "CN/cn_mainboard10_lowvol_s2"
GAP = "US/us_non_ndx_gap_drift_s3"
PB = "US/us_non_ndx_pullback_barbell_s5"
FLOW = "contract/perp_crypto5_ofi_carry_12h_1x"
RV = "contract/perp_lead15_xs_rv_24h_1x"


def trend(c):
    y = np.log(c)
    t = np.arange(len(c))[:, None]
    sy = y.rolling(60).sum()
    xy = (y * t).rolling(60).sum() - sy * (t - 29.5)
    yy = (y * y).rolling(60).sum() - sy * sy / 60
    xx = 60 * (60**2 - 1) / 12
    return xy / xx * (xy * xy / (xx * yy)).clip(0, 1).where(yy > 1e-12, 0)


def reversal(c, b):
    r, m = (v / v.shift() - 1 for v in (c, b))

    def mean(v):
        return v.rolling(10).mean()

    var = mean(m * m) - mean(m) ** 2
    beta = ((mean(r * m) - mean(r) * mean(m)) / var).where(var > 1e-10, 1.0)
    return beta * (b / b.shift(10) - 1) - (c / c.shift(10) - 1)


def actual_impact(c, a, v):
    amount = a.where(a > 0, c * v)
    return np.log(((c / c.shift() - 1).abs() / amount).rolling(20).mean() + 1e-15)


def gap_drift(c, o, h, low, v):
    gap = (o / c.shift() - 1).clip(lower=0)
    clv = ((c - low) / (h - low)).where(h > low, 0.5)
    surge = np.log1p((v / v.rolling(20).mean() - 1).clip(lower=0))
    depth = c / h.rolling(20).max() - 1
    return (gap * (clv - 0.35).clip(0, 1) * surge).rolling(20).sum() * np.exp(depth.clip(-0.5, 0) / 0.12)


def risk24(c, h, low):
    prev = c.shift(24)
    tr = np.maximum(h.rolling(24).max(), prev) - np.minimum(low.rolling(24).min(), prev)
    atr = tr.groupby(np.arange(len(c)) % 24).transform(lambda y: y.rolling(14).mean())
    return atr / c.where(c > 1e-12)


def ofi(q, buy, n=12):
    total = q.rolling(n).sum()
    return 2 * buy.rolling(n).sum() / total.where(total > 0) - 1


def residual(c):
    ret = c.pct_change(fill_method=None)
    market = ret.mean(axis=1)
    var = market.rolling(168).var()
    beta = ret.rolling(168).cov(market).div(var.where(var > 1e-14), axis=0).where(c.notna())
    clean = ret - beta.shift().mul(market, axis=0)
    return zscore(clean.rolling(72).sum().where(c.notna()))


def basis(c, funding):
    return zscore(funding.rolling(72).sum().where(c.notna()))


def momentum(c, h, low):
    return c.pct_change(336, fill_method=None) / risk24(c, h, low).clip(lower=0.001)


def intra(c, o):
    return -(c / o - 1).rolling(20).sum()


DEFINITIONS = {
    "neg_ret3": ("三日反转", "1 − C / C[−3]", "close", lambda c: 1 - c / c.shift(3), (MR,)),
    "neg_amt_20": (
        "负对数成交额",
        "−log(max(ADV20,1))",
        "amount",
        lambda a: -np.log(a.rolling(20).mean().clip(lower=1)),
        (MB,),
    ),
    "ret63": ("季度动量", "C / C[−63] − 1", "close", lambda c: c / c.shift(63) - 1, (GAP,)),
    "ret126": ("半年动量", "C / C[−126] − 1", "close", lambda c: c / c.shift(126) - 1, (PB,)),
    "omi_20": (
        "隔夜吸筹差",
        "Σ20(O/昨收−1) − Σ20(C/O−1)",
        "close open",
        lambda c, o: (o / c.shift() - 1).rolling(20).sum() + intra(c, o),
        (MR, MB),
    ),
    "neg_intra_20": ("日内反转", "−Σ20(C/O−1)", "close open", intra, (MR,)),
    "neg_ols_resid_10": ("短期残差反转", "β10 × 基准10日收益 − 个股10日收益", "close benchmark", reversal, (MR,)),
    "trq60": ("对数趋势质量", "OLS60(log C) 斜率 × R²", "close", trend, (MB,)),
    "neg_pk_vol_20": (
        "负振幅波动",
        "−√mean20(log(H/L)²)",
        "high low",
        lambda h, low: -np.sqrt((np.log(h / low) ** 2).rolling(20).mean()),
        (MB,),
    ),
    "dh60": ("高点贴近度", "C/max60(H) − 1", "close high", lambda c, h: c / h.rolling(60).max() - 1, (MB,)),
    "log_amihud_actual_20": (
        "实际成交额非流动性",
        "log(mean20(|r| / 成交额) + 1e−15)，缺额用收盘价×成交量",
        "close amount volume",
        actual_impact,
        (GAP, PB),
    ),
    "gap_up_drift_20": (
        "跳空催化漂移",
        "Σ20(正跳空 × max(CLV−0.35,0) × log(max(量比20,1))) × exp(截断回撤/0.12)",
        "close open high low volume",
        gap_drift,
        (GAP,),
    ),
    "pullback_dd20": ("高点回踩深度", "1 − C/max20(H)", "close high", lambda c, h: 1 - c / h.rolling(20).max(), (PB,)),
    "taker_ofi_12h": ("主动买流不平衡", "2 × Σ12主动买额 / Σ12成交额 − 1", "amount taker_buy_turnover", ofi, (FLOW,)),
    "xs_basis_demand_72h": ("正向基差需求", "截面Z(Σ72资金费事件率)", "close funding_event", basis, (RV,)),
    "xs_resid_mom_72h": ("截面残差动量", "截面Z(Σ72(r − 滞后β168 × 等权收益))", "close", residual, (RV,)),
    "mom_336h": ("风险缩放动量", "336小时收益 / max(ATR14×24h/C,0.001)", "close high low", momentum, (FLOW, RV)),
}


def calculate(key, panel):
    _, _, fields, fn, _ = DEFINITIONS[key]
    return fn(*(panel[field] for field in fields.split()))


def keys(market):
    prefix = "contract" if market == "PERP" else market
    return [key for key, row in DEFINITIONS.items() if row[-1][0].startswith(prefix + "/")]


def register_orthogonal(add):
    for market in ("CN", "US", "PERP"):
        for key in keys(market):
            name, formula, fields, _, links = DEFINITIONS[key]
            add(
                key,
                name,
                "量价",
                formula,
                "正交研究 · " + ("闭合小时线，资金费按事件累计" if market == "PERP" else "收盘后计算"),
                fields,
                lambda panel, k=key: calculate(k, panel),
                markets=(market,),
                strategies=links,
            )
