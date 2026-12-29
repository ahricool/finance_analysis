"""Stable ETF identities shared by maintenance, private copies and publication."""

from datetime import date

from finance_analysis.database.core_index_etf import CORE_INDEX_ETFS

VERSION = "etf-v1"
HISTORY_START = date(2016, 12, 27)
RULES = ("reverse", "momentum", "trend")
EXTRA = {
    "CN": {
        "562310.SH": "沪深300成长ETF银华",
        "560330.SH": "沪深300价值ETF申万菱信",
        "588300.SH": "中证科创创业50ETF招商",
        "515080.SH": "中证红利ETF招商",
    },
    "US": {
        f"{ticker}.US": name
        for ticker, name in [
            ("SCHD", "Schwab美国股息股票ETF"),
            ("IWF", "iShares罗素1000成长ETF"),
            ("IWD", "iShares罗素1000价值ETF"),
            ("RSP", "Invesco标普500等权ETF"),
            ("IEF", "iShares 7-10年美国国债ETF"),
            ("SPHB", "Invesco标普500高贝塔ETF"),
            ("SPLV", "Invesco标普500低波动ETF"),
            ("MTUM", "iShares美国动量因子ETF"),
        ]
    },
}
NAMES = {
    **CORE_INDEX_ETFS["CN"],
    **CORE_INDEX_ETFS["US"],
    **EXTRA["CN"],
    **EXTRA["US"],
    "GLD.US": "SPDR黄金ETF",
    "SMH.US": "VanEck半导体ETF",
    "TLT.US": "iShares长期美国国债ETF",
    "XLY.US": "SPDR可选消费ETF",
    "XLP.US": "SPDR必需消费ETF",
    "HYG.US": "iShares高收益公司债ETF",
}
CN = [
    ("star_chinext_div", "588300.SH", "515080.SH", "双创50 / 中证红利", "成长与红利", "reverse"),
    ("chinext_div", "159915.SZ", "515080.SH", "创业板指 / 中证红利", "成长与红利", "reverse"),
    ("star_div", "588000.SH", "515080.SH", "科创50 / 中证红利", "成长与红利", "momentum"),
    ("small_large", "512100.SH", "510300.SH", "中证1000 / 沪深300", "规模", "trend"),
    ("mid_large", "510500.SH", "510300.SH", "中证500 / 沪深300", "规模", "reverse"),
    ("chinext_sse50", "159915.SZ", "510050.SH", "创业板指 / 上证50", "成长与蓝筹", "momentum"),
    ("growth_value", "562310.SH", "560330.SH", "沪深300成长 / 沪深300价值", "成长与价值", "trend"),
    ("div_large", "515080.SH", "510300.SH", "中证红利 / 沪深300", "红利与大盘", "trend"),
]
US = [
    ("QQQ", "SCHD", "纳斯达克100与股息股", "风格", "trend"),
    ("IWF", "IWD", "罗素1000成长与价值", "风格", "trend"),
    ("IWM", "SPY", "小盘与大盘", "规模", "trend"),
    ("RSP", "SPY", "等权与市值加权 · 上涨广度", "广度", "trend"),
    ("SMH", "QQQ", "半导体相对纳指", "行业", "reverse"),
    ("XLY", "XLP", "可选消费与必需消费", "行业", "reverse"),
    ("QQQ", "SPY", "纳指与标普500", "风格", "momentum"),
    ("SPY", "GLD", "股票与黄金", "跨资产", "trend"),
    ("SPY", "TLT", "股票与长期美债", "跨资产", "trend"),
    ("HYG", "IEF", "高收益信用债与中期美债 · 受久期影响", "跨资产", "momentum"),
    ("SPHB", "SPLV", "高贝塔与低波动", "风格", "trend"),
    ("MTUM", "SPY", "动量因子与大盘", "风格", "trend"),
]


def definition(market, a, b, name, category, rule, lower=None, upper=None, confirm=5, stop=None):
    signals = [a, b] if a and b else []
    proxies = signals
    staged = signals == ["159915.SZ", "515080.SH"] and stop is not None
    return dict(
        market=market,
        signals=signals,
        proxies=proxies if all(proxies) else [],
        name=name,
        category=category,
        rule=rule,
        lower=lower,
        upper=upper,
        confirm=confirm,
        stop=stop,
        rules=(["staged"] if staged else []) + (["fixed"] if lower else []) + list(RULES),
        description=f"观察{name}的相对强弱，上升表示分子跑赢分母。",
    )


PRESETS = {f"cn_{key}": definition("CN", *args) for key, *args in CN}
PRESETS.update({f"us_{a}_{b}".lower(): definition("US", a + ".US", b + ".US", *args) for a, b, *args in US})
LONG_HISTORY = frozenset(c for p in PRESETS.values() for c in p["proxies"])

# Compact exposure labels for rule text. Never infer the legs from a user-editable pair name.
STYLE_NAMES = {
    "588300.SH": "双创50",
    "515080.SH": "中证红利",
    "159915.SZ": "创业板指",
    "588000.SH": "科创50",
    "512100.SH": "中证1000",
    "510300.SH": "沪深300",
    "510500.SH": "中证500",
    "510050.SH": "上证50",
    "562310.SH": "沪深300成长",
    "560330.SH": "沪深300价值",
    "QQQ.US": "纳指100",
    "SCHD.US": "美国股息股",
    "IWF.US": "罗素1000成长",
    "IWD.US": "罗素1000价值",
    "IWM.US": "罗素2000",
    "SPY.US": "标普500",
    "RSP.US": "标普500等权",
    "SMH.US": "半导体",
    "XLY.US": "可选消费",
    "XLP.US": "必需消费",
    "GLD.US": "黄金",
    "TLT.US": "长期美债",
    "HYG.US": "高收益债",
    "IEF.US": "中期美债",
    "SPHB.US": "高贝塔",
    "SPLV.US": "低波动",
    "MTUM.US": "美股动量",
}
