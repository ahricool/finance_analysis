"""Orthogonal hourly signals. Timestamps identify UTC bar opens. Funding is event-based."""

import numpy as np

from finance_analysis.factors import orthogonal as factors

FLOW = factors.FLOW.split("/")[1]
RV = factors.RV.split("/")[1]
CRYPTO5 = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
HOUR = 3600000
EDGE, CARRY, OFI = 0.42, 0.001, 0.008
DISPERSION = 1.8
PARAMS = {
    FLOW: dict(
        id="P6A06",
        name="纯加密主动买流与中性资金费 12h",
        pool="CRYPTO5",
        minutes=720,
        room=0.74,
        budget=0.44,
        gross=4.4,
        full=0.12,
        slots=2,
        slot=0.56,
        sl=2.6,
        cap=0.072,
        tp=2.8,
        t2=4.0,
        trail=1.9,
        cooldown=360,
        stall=4320,
        stall_r=0.20,
        bt_bph=8,
        tv=0.44,
        hold=0.04,
        bonus=0.22,
        align=True,
        entry=f"前48小时通道位置偏离中点≥{EDGE}，顺向12小时主动买流>{OFI:.1%}，"
        f"顺向72小时累计资金费<{CARRY:.1%}，14日动量同向。按4小时买流、收益和资金费异常定强度。",
    ),
    RV: dict(
        id="S4B05",
        name="跨资产横截面多空相对价值 24h",
        pool="LEAD15",
        minutes=1440,
        room=0.74,
        budget=0.46,
        gross=4.6,
        full=0.13,
        slots=4,
        slot=0.48,
        sl=2.4,
        cap=0.065,
        tp=2.5,
        t2=3.6,
        trail=1.75,
        cooldown=0,
        stall=0,
        stall_r=0.20,
        bt_bph=6,
        tv=0.40,
        hold=0.15,
        bonus=0.16,
        align=False,
        entry="截面标准分按72小时残差动量45%、72小时资金费需求35%、14日风险缩放动量20%合成。"
        f"首尾两组均分差≥{DISPERSION}，最高两只做多、最低两只做空，留仓与同簇限制可能减少实际开仓。",
    ),
}


def signals(strategy, panel):
    c = panel["close"]
    risk = factors.risk24(c, panel["high"], panel["low"])
    unit = risk.clip(lower=0.001)
    mom = c.pct_change(336, fill_method=None) / unit
    funding = panel["funding_event"]
    if strategy == FLOW:
        low = panel["low"].shift().rolling(48).min()
        width = panel["high"].shift().rolling(48).max() - low
        edge = (c - low) / width.where(width > 0) - 0.5
        side = np.sign(edge)
        carry = funding.rolling(72).sum().where(c.notna())
        day = funding.rolling(24).sum().where(c.notna())
        prior = day.shift().rolling(168)
        z = (day - prior.mean()) / prior.std().clip(lower=1e-6)
        flow = factors.calculate("taker_ofi_12h", panel)
        short = factors.ofi(panel["amount"], panel["taker_buy_turnover"], 4)
        fire = (edge.abs() >= EDGE) & (side * carry < CARRY) & (side * flow > OFI) & (side * mom > 0)
        strength = 0.45 + 1.6 * side * short + 0.25 * side * c.pct_change(4, fill_method=None) / unit - 0.04 * side * z
        entry = (side * strength.clip(0.4, 1.15)).where(fire & (risk > 0))
        hold = 2 * edge
    elif strategy == RV:
        score = 0.45 * factors.residual(c) + 0.35 * factors.basis(c, funding) + 0.20 * factors.zscore(mom)
        score = score.where((risk > 0) & c.notna())
        center = score.loc[score.notna().any(axis=1)].median(axis=1).reindex(score.index)
        hold = score.sub(center, axis=0)
        n = score.count(axis=1)
        rank = score.rank(axis=1, method="first")
        long, short = rank.gt(n - 2, axis=0), rank <= 2
        gap = score.where(long).mean(axis=1) - score.where(short).mean(axis=1)
        clock = (c.index // HOUR + 1) % 24 == 0
        fire = clock & (n >= 4) & (gap >= DISPERSION)
        size = (0.55 + 0.35 * (gap - DISPERSION)).clip(0.55, 1.05).where(fire, 0.0)
        entry = (long.astype(float) - short.astype(float)).mul(size, axis=0)
    else:
        raise KeyError(strategy)
    return tuple(v.where(c.notna()).fillna(0) for v in (entry, hold.clip(-2, 2), risk))


def throttle(previous, minute, equity, initial, bph):
    """Sample prior minute closes. Frozen bt_bph counts minute bars even on the 1m panel."""
    if not previous:
        return dict(minute=minute, start=minute, mark=equity, history=[], mult=1.0, calm=0)
    if previous["minute"] == minute:
        return dict(previous, mark=equity)
    history = [*previous["history"], [previous["minute"], previous["mark"]]]
    history = [(t, v) for t, v in history if t >= minute - 72 * bph]
    start = previous["start"]
    base = max(start, minute - 72 * bph)

    def drawdown(hours):
        first = max(start, minute - hours * bph)
        peak = initial if first == start else equity
        for t, v in history:
            if t >= first and (t in (first, minute - 1) or (t - base) % bph == 0):
                peak = max(peak, v)
        return max(0.0, 1 - equity / peak) if peak > 0 else 0.0

    short, long = drawdown(24), drawdown(72)
    raw = 1 - 0.5 * min(1.0, max(0.0, (short - 0.04) / 0.04, (long - 0.07) / 0.05))
    mult = previous["mult"]
    calm = previous["calm"] + 1 if short < 0.02 and raw >= mult and previous["minute"] == minute - 1 else 0
    if raw < mult or calm >= 12 * bph:
        mult = raw
    return dict(minute=minute, start=start, mark=equity, history=history, mult=mult, calm=calm)
