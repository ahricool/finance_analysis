"""Versioned FA research assumptions, independent of trading rules and preferences."""

from dataclasses import dataclass

from .catalog import PRESETS


@dataclass(frozen=True)
class RelativeRotation:
    version: str = "fa_rrg_v1"
    mean: int = 60
    momentum: int = 10
    tolerance: float = 1e-9
    tails: tuple = (5, 10, 20)


@dataclass(frozen=True)
class RiskAppetite:
    version: str = "fa_risk_v1"
    volatility: int = 60
    floor: float = 0.001
    trends: tuple = ((20, 0.6), (60, 0.4))
    scale: float = 2
    minimum_pct: int = 70
    minimum_count: int = 4
    boundaries: tuple = (20, 40, 60, 80)
    changes: tuple = (1, 5, 20)


RRG = RelativeRotation()
RISK = RiskAppetite()
BENCHMARK = {"CN": "510300.SH", "US": "SPY.US"}
CATEGORIES = {
    **dict.fromkeys(
        "588300.SH 515080.SH 159915.SZ 588000.SH 512100.SH 510300.SH 510500.SH 510050.SH 562310.SH 560330.SH "
        "QQQ.US SCHD.US IWF.US IWD.US IWM.US SPY.US RSP.US SMH.US XLY.US XLP.US SPHB.US SPLV.US MTUM.US".split(),
        "equity",
    ),
    "GLD.US": "gold",
    "TLT.US": "long_treasury",
    "HYG.US": "credit",
    "IEF.US": "mid_treasury",
}
# (public pair key, direction, integer percentage points)
WEIGHTS = {
    "CN": (
        ("cn_star_chinext_div", 1, 10),
        ("cn_chinext_div", 1, 10),
        ("cn_star_div", 1, 5),
        ("cn_growth_value", 1, 20),
        ("cn_chinext_sse50", 1, 10),
        ("cn_small_large", 1, 20),
        ("cn_mid_large", 1, 10),
        ("cn_div_large", -1, 15),
    ),
    "US": (
        ("us_qqq_schd", 1, 20),
        ("us_iwf_iwd", 1, 15),
        ("us_iwm_spy", 1, 15),
        ("us_rsp_spy", 1, 15),
        ("us_smh_qqq", 1, 15),
        ("us_xly_xlp", 1, 10),
        ("us_hyg_ief", 1, 10),
    ),
}


def validate(market, weights):
    seen = set()
    for key, direction, pct in weights:
        if (
            key in seen
            or PRESETS.get(key, {}).get("market") != market
            or direction not in (-1, 1)
            or not isinstance(pct, int)
            or pct <= 0
        ):
            raise ValueError(f"Invalid risk component {key}")
        seen.add(key)
    if sum(pct for _, _, pct in weights) != 100:
        raise ValueError(f"Invalid weight total for {market}")


for _market in BENCHMARK:
    validate(_market, WEIGHTS[_market])
