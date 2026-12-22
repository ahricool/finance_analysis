"""Panel formulas. Recursive filters restart from the full prefix on append."""

import numpy as np

from finance_analysis.stock_strategies.cn_raw_panel import weighted_log_regression
from finance_analysis.stock_strategies.features import regression, smooth


def recursive(**params):
    # An EMA or a trailing band cannot be reconstructed from a fixed suffix.
    return np.iinfo(np.int64).max


def atr(x, n):
    prev = x["close"].shift()
    return (np.maximum(x["high"], prev) - np.minimum(x["low"], prev)).rolling(n).mean()


def volatility_quality(x, n):
    return 100 * np.exp(-0.5 * ((atr(x, n // 4) / atr(x, n) - 1.1).clip(lower=0) / 0.8) ** 2)


def weighted_r2(x, n):
    return x["close"].rolling(n).apply(lambda a: weighted_log_regression(a, n)[1], raw=True)


def quality(r, scale):
    return 50 + 50 * np.tanh(r / scale)


def trend_composite(x, n):
    c = x["close"]
    slope = c.rolling(n).apply(lambda a: weighted_log_regression(a, n)[0], raw=True)
    pct = (slope.rank(axis=1) - 1).div((slope.count(axis=1) - 1).replace(0, np.nan), axis=0).fillna(1)
    direction = 1 / (1 + np.exp(-slope.clip(-1, 1) / 0.002))
    mom = 0.6 * quality(c / c.shift(n // 2) - 1, 0.12) + 0.4 * quality(c / c.shift(n) - 1, 0.18)
    dd = c.rolling(n).apply(lambda a: (a / np.maximum.accumulate(a) - 1).min(), raw=True)
    return (30 * pct + 30 * weighted_r2(x, n) * direction + 0.25 * mom + 15 * np.exp(dd / 0.15)).round(4)


def rs_multi(x, n):
    c, b = x["close"], x["benchmark"]
    return sum(
        w * quality(c / c.shift(k) - b / b.shift(k), scale)
        for k, w, scale in ((n // 4, 0.25, 0.08), (n // 2, 0.45, 0.12), (n, 0.30, 0.18))
    ).round(4)


def force_pullback(x):
    c, v = x["close"], x["volume"]
    ema = c.apply(lambda a: smooth(a.to_numpy(), 50, 2 / 51))
    force = (c.diff() * v).apply(lambda a: smooth(a.to_numpy(), 2, 2 / 3))
    return (-force / (v.rolling(20).mean() * c) * ((c > ema) & (c.diff() < 0))).where(ema.notna())


def jump_filter(x, n):
    maximum = x["close"].pct_change(fill_method=None).abs().rolling(n).max()
    return (maximum < 0.2).where(maximum.notna())


def path_quality(x, n):
    daily = x["close"].pct_change(fill_method=None)
    up = daily.clip(lower=0).rolling(n // 2)
    total = up.sum()
    concentration = up.apply(lambda a: np.sort(a)[-6:].sum(), raw=True) / total
    u = ((concentration - 0.45) / 0.35).clip(0, 1)
    score = 45 * (1 - u**2 * (3 - 2 * u)) + 20 * np.exp(daily.clip(upper=0).rolling(n // 2).sum() / total)
    return (score.where(total > 0, 0) + 0.35 * volatility_quality(x, n)).round(4)


def p60_four_factor(x, n):
    return sum(f(x, n).rank(axis=1, pct=True) for f in (trend_composite, rs_multi, weighted_r2, path_quality))


def resid_mom_126(x, n):
    a, b = [np.log1p(x[k].pct_change(fill_method=None).clip(-0.95, 10)) for k in ("close", "benchmark")]
    beta = (a.rolling(n).cov(b) / b.rolling(n).var()).clip(0, 2)
    r2 = (
        np.log(x["close"])
        .rolling(n)
        .apply(lambda y: np.corrcoef(y, np.arange(n))[0, 1] ** 2 if y.std() else 0, raw=True)
    )
    return (a.rolling(n).sum() - beta * b.rolling(n).sum()) * r2


def spy_ma200_regime(x, n):
    ma = x["benchmark"].rolling(n).mean()
    return (x["benchmark"] > ma).where(ma.notna())


def tsmom_multi(x, n):
    c = np.log(x["close"])
    vol = c.diff().rolling(n).std()
    return sum(
        w * np.tanh(c.diff(k) / (1.2 * (vol * np.sqrt(k)).clip(lower=0.015)))
        for k, w in ((max(1, n // 4), 0.25), (n // 2, 0.30), (n, 0.25), (2 * n, 0.20))
    )


def ewmac_multi(x, n):
    c = x["close"]
    scale = c * np.log(c).diff().rolling(n).std().clip(lower=0.005)
    value = 0
    for span, w, divisor in ((n // 4, 0.25, 1.15), (n // 2, 0.30, 1.6), (n, 0.25, 2.25), (2 * n, 0.20, 3.1)):
        diff = c.ewm(span=span, adjust=False).mean() - c.ewm(span=span * 4, adjust=False).mean()
        value += w * (diff / (scale * divisor)).clip(-2, 2)
    return np.tanh(0.85 * value)


def dual_supertrend(x, n):
    c = x["close"]
    mid = (x["high"] + x["low"]) / 2

    def band(period, multiple):
        width = atr(x, period)
        result = c * np.nan
        for col in c:
            upper, lower, side, prev = np.inf, -np.inf, 1, np.nan
            scores = []
            for price, center, unit in zip(c[col], mid[col], width[col]):
                if not np.isfinite(unit) or unit <= 0:
                    scores.append(np.nan)
                    continue
                high, low = center + multiple * unit, center - multiple * unit
                upper = high if prev > upper else min(high, upper)
                lower = low if prev < lower else max(low, lower)
                if side > 0 and price < lower:
                    side = -1
                elif side < 0 and price > upper:
                    side = 1
                prev = price
                scores.append(np.tanh((price - (lower if side > 0 else upper)) / unit))
            result[col] = scores
        return result

    return (band(n // 2, 2) + band(n, 3.5)) / 2


def taker_ofi(x, n):
    r = x["taker_buy_ratio"].rolling(n)
    return (r.mean() - 0.5) / r.std().replace(0, np.nan)


def net_carry_sharpe(x, n):
    return -x["funding_rate"].rolling(n).mean() / np.log(x["close"]).diff().rolling(n).std()


def ema72_recovery(x, n):
    log = np.log(x["close"])
    trend = log.ewm(span=24, adjust=False).mean() - log.ewm(span=120, adjust=False, min_periods=48).mean()
    side = np.sign(trend)
    delta = (log - log.ewm(span=72, adjust=False).mean()) * side
    vol = log.diff().rolling(72, min_periods=36).std().clip(lower=0.0007)
    strength = (trend.abs() / (vol * np.sqrt(48))).clip(upper=2)
    signal = (delta > 0) & (delta.shift().rolling(6).min() < 0) & (log.diff(3) * side > 0) & (strength > 0.2)
    return (side * (0.40 + 0.30 * strength) * signal).where(log.rolling(n).mean().notna())


def donchian_20_edge(x, n):
    high, low = x["high"].shift().rolling(n).max(), x["low"].shift().rolling(n).min()
    return 2 * (x["close"] - low) / (high - low) - 1


def yang_zhang_vol(x, n):
    o, h, low, c = (np.log(x[k]) for k in ("open", "high", "low", "close"))
    rs = (h - c) * (h - o) + (low - c) * (low - o)
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    return np.sqrt(
        ((o - c.shift()).rolling(n).var() + k * (c - o).rolling(n).var() + (1 - k) * rs.rolling(n).mean()).clip(lower=0)
    )


def register_round(add, breadth):
    cn = ("CN/cn_dual20_s2_tilt65", "CN/cn_allmarket_20cm_bonus", "CN/cn_largecap_s2_150m")
    all_cn = (*cn, "CN/cn_allmarket_p60_n5")
    reg, resid, ndx, high = ("US/regression_dd20", "US/us_resid_reg_5", "US/us_ndx100_p60_s4", "US/us_high52w_reg_5")
    dual, swing = "contract/fa_dual_alpha_beta_1x", "contract/fa_corr_swing_12h_1x"
    turtle, tradfi = "contract/turtle_border_pyramid_1x", "contract/tradfi_trend_recovery_4h_1x"
    add(
        "volatility_quality",
        "波动质量",
        "波动率",
        "100 * exp(-0.5 * (max(0, ATR5/ATR20 - 1.10) / 0.80)^2)",
        "波动质量，仅使用截至信号时点的已知数据",
        "high low close",
        volatility_quality,
        20,
        markets=("CN",),
        strategies=cn,
    )
    add(
        "weighted_r2",
        "加权回归R²",
        "趋势",
        "WLS(log C ~ t, w=1..n) 的 R²",
        "加权回归R²，仅使用截至信号时点的已知数据",
        "close",
        weighted_r2,
        40,
        markets=("CN",),
        strategies=cn,
    )
    add(
        "trend_composite",
        "趋势综合分",
        "趋势",
        "0.30*slope_pct + 0.30*R²*dir + 0.25*mom + 0.15*dd_quality",
        "趋势综合分，仅使用截至信号时点的已知数据",
        "close",
        trend_composite,
        40,
        markets=("CN",),
        strategies=all_cn,
    )
    add(
        "rs_multi",
        "多周期相对强度",
        "动量",
        "0.25*RS(n/4) + 0.45*RS(n/2) + 0.30*RS(n)",
        "多周期相对强度，仅使用截至信号时点的已知数据",
        "close benchmark",
        rs_multi,
        40,
        markets=("CN",),
        strategies=all_cn,
    )
    add(
        "force_pullback",
        "强趋势回踩",
        "反转",
        "-ForceIndex2 / (MA20(V)*C) * I(C>EMA50 & R1<0)",
        "仅在收盘位于EMA50上方且当日下跌时激活",
        "close volume",
        force_pullback,
        None,
        markets=("CN",),
        strategies=all_cn,
        history=recursive,
    )
    add(
        "breadth50",
        "MA50市场广度",
        "市场环境",
        "mean(C > MA50 | 合格股)",
        "MA50市场广度，仅使用截至信号时点的已知数据",
        "close eligible",
        breadth,
        50,
        markets=("CN",),
        strategies=all_cn,
        mode="time",
    )
    add(
        "breakout_clean",
        "干净突破",
        "量价",
        "I(C > H_{-1}) * (C/H_{-1} - 1)",
        "干净突破，仅使用截至信号时点的已知数据",
        "close high",
        lambda x: (x["close"] / x["high"].shift() - 1).clip(lower=0),
        None,
        markets=("CN",),
        strategies=cn,
        history=lambda: 1,
    )
    add(
        "max_ret60",
        "60日最大单日涨幅",
        "波动率",
        "-max_60(R1)（反博彩效应）",
        "60日最大单日涨幅，仅使用截至信号时点的已知数据",
        "close",
        lambda x, n: -x["close"].pct_change(fill_method=None).rolling(n).max(),
        60,
        markets=("CN",),
        strategies=(),
    )
    add(
        "overnight_edge",
        "隔夜相对日内",
        "动量",
        "MA10(O/C_{-1} - C/O)",
        "隔夜相对日内，仅使用截至信号时点的已知数据",
        "open close",
        lambda x, n: (x["open"] / x["close"].shift() - x["close"] / x["open"]).rolling(n).mean(),
        10,
        markets=("CN",),
        strategies=(),
    )
    add(
        "reg126_r2",
        "126日对数回归趋势",
        "趋势",
        "OLS_ann_slope(log C, 126) * R²",
        "126日对数回归趋势，仅使用截至信号时点的已知数据",
        "close",
        lambda x, n: x["close"].rolling(n).apply(regression, raw=True),
        126,
        markets=("US",),
        strategies=(reg, resid, high),
    )
    add(
        "jump_filter",
        "126日跳空过滤",
        "波动率",
        "I(max_126(|R1|) < 0.20)",
        "126日跳空过滤，仅使用截至信号时点的已知数据",
        "close",
        jump_filter,
        126,
        markets=("US",),
        strategies=(reg, resid, ndx, high),
    )
    add(
        "path_quality",
        "趋势路径质量",
        "趋势",
        "涨幅集中度平滑分 + 下行惩罚 + TR扩张惩罚",
        "趋势路径质量，仅使用截至信号时点的已知数据",
        "close high low",
        path_quality,
        60,
        markets=("US",),
        strategies=(ndx, high),
    )
    add(
        "p60_four_factor",
        "60日四因子合成",
        "趋势",
        "pct(Trend60)+pct(RS60)+pct(R²60)+pct(Path60)",
        "60日四因子合成，仅使用截至信号时点的已知数据",
        "close high low benchmark",
        p60_four_factor,
        60,
        markets=("US",),
        strategies=(ndx,),
    )
    add(
        "resid_mom_126",
        "126日残差动量",
        "动量",
        "(sum_126(log r) - clip(beta,0,2)*sum_126(log r_SPY)) * R²",
        "126日残差动量，仅使用截至信号时点的已知数据",
        "close benchmark",
        resid_mom_126,
        126,
        markets=("US",),
        strategies=(resid,),
    )
    add(
        "atr_pct",
        "ATR百分比波动率",
        "波动率",
        "ATR14 / C",
        "14日ATR占收盘价比例，美股实证与高动量领涨正相关",
        "high low close",
        lambda x, n: atr(x, n) / x["close"],
        14,
        markets=("US",),
        strategies=(ndx, resid, high),
    )
    add(
        "high52w_prox",
        "52周新高接近度",
        "动量",
        "C / max_252(H)",
        "52周新高接近度，仅使用截至信号时点的已知数据",
        "close high",
        lambda x, n: x["close"] / x["high"].rolling(n).max(),
        252,
        markets=("US",),
        strategies=(high,),
    )
    add(
        "spy_ma200_regime",
        "标普MA200开关",
        "市场环境",
        "I(SPY > MA200(SPY))",
        "标普MA200开关，仅使用截至信号时点的已知数据",
        "benchmark",
        spy_ma200_regime,
        200,
        markets=("US",),
        strategies=(reg, resid, ndx, high),
        mode="time",
    )
    add(
        "tsmom_multi",
        "多周期时序动量",
        "合约",
        "多窗口波动率标准化收益合成",
        "四档收益按同期波动折算后加权",
        "close",
        tsmom_multi,
        20,
        markets=("PERP",),
        strategies=(dual, swing),
        history=lambda n: 2 * n,
    )
    add(
        "ewmac_multi",
        "多尺度EWMAC趋势",
        "合约",
        "快慢EMA差除以波动率的多尺度合成",
        "多尺度EWMAC趋势，仅使用截至信号时点的已知数据",
        "close",
        ewmac_multi,
        20,
        markets=("PERP",),
        strategies=(dual, swing),
        history=recursive,
    )
    add(
        "dual_supertrend",
        "双超级趋势",
        "合约",
        "快慢ATR超级趋势方向与距离综合分",
        "双超级趋势，仅使用截至信号时点的已知数据",
        "high low close",
        dual_supertrend,
        14,
        markets=("PERP",),
        strategies=(dual,),
        history=recursive,
    )
    add(
        "taker_ofi",
        "主动买卖失衡",
        "合约",
        "主动买入占比偏离0.5的标准化滚均",
        "以窗口内买入占比标准差归一化",
        "taker_buy_ratio",
        taker_ofi,
        10,
        markets=("PERP",),
        strategies=(dual, swing),
    )
    add(
        "net_carry_sharpe",
        "净Carry夏普",
        "合约",
        "方向调整资金费率Carry除以波动率",
        "正值表示多头获得资金费",
        "close funding_rate",
        net_carry_sharpe,
        7,
        markets=("PERP",),
        strategies=(dual, swing),
    )
    add(
        "funding_crowd_7d",
        "7日年化资金费拥挤度",
        "合约",
        "7日年化资金费均值（拥挤度过滤）",
        "输入为已知每日资金费总率",
        "funding_rate",
        lambda x, n: x["funding_rate"].rolling(n).mean() * 365.25,
        7,
        markets=("PERP",),
        strategies=(turtle, dual),
    )
    add(
        "ema72_recovery",
        "EMA72顺势回踩恢复",
        "合约",
        "EMA24/120主趋势下回踩EMA72并收复的强度信号",
        "按闭合小时计算，回看6小时，确认3小时收益方向",
        "close",
        ema72_recovery,
        15,
        markets=("PERP",),
        strategies=(tradfi,),
        history=recursive,
    )
    add(
        "donchian_20_edge",
        "20日唐奇安通道位置",
        "合约",
        "2*(C - L20)/(H20 - L20) - 1",
        "通道不含当前交易日",
        "close high low",
        donchian_20_edge,
        20,
        markets=("PERP",),
        strategies=(turtle,),
    )
    add(
        "sortino_semivol",
        "方向性半波动率",
        "合约",
        "下行收益半方差平方根（Alpha风险尺度）",
        "方向性半波动率，仅使用截至信号时点的已知数据",
        "close",
        lambda x, n: np.sqrt(x["close"].pct_change(fill_method=None).clip(upper=0).pow(2).rolling(n).mean()),
        20,
        markets=("PERP",),
        strategies=(dual,),
    )
    add(
        "yang_zhang_vol",
        "Yang-Zhang波动率",
        "合约",
        "隔夜+开收+Rogers-Satchell综合波动率（Beta风险尺度）",
        "Yang-Zhang波动率，仅使用截至信号时点的已知数据",
        "open high low close",
        yang_zhang_vol,
        20,
        markets=("PERP",),
        strategies=(dual,),
    )
