"""Orthogonal stock sleeves. Rank on the signal-day universe, then apply entry filters."""

import numpy as np
import pandas as pd

from finance_analysis.factors import orthogonal as factors
from . import evolution as evo
from .cn_raw import research_limit
from .features import DataNotReady, finite

MR, MB = "capitulation_mr", "mainboard10_lowvol"
GAP, PB = "non_ndx_gap_drift", "non_ndx_pullback_barbell"
IDS = {MR: "C2_P3_03", MB: "C1_11", GAP: "P3S_04", PB: "P2R_08"}
WEIGHTS = {MR: (0.75, 0.25), MB: (0.65, 0.35)}
MAX_HOLD = {MR: 5, MB: 10, PB: 10}
US = {GAP: evo.Policy(IDS[GAP], 0.75, tilt=True), PB: evo.Policy(IDS[PB], 0.45)}
FLOORS = {GAP: 0.32, PB: 0.27}
TILT = (1.45, 1.0, 0.55)
TRIM, KEEP = 0.22, 8
SL, TP = 0.08, 0.12
PULLBACK_TP = 0.15
MFE = ((0.12, 0.75), (0.22, 0.55))
ADV = {MR: 100_000_000, MB: 100_000_000, GAP: 5_000_000, PB: 10_000_000}
BLENDS = {
    MR: dict(neg_ret3=0.25, neg_intra_20=0.20, neg_ols_resid_10=0.20, log_amihud_20=0.20, omi_20=0.15),
    MB: dict(trq60=0.20, neg_pk_vol_20=0.20, omi_20=0.25, neg_amt_20=0.20, dh60=0.15),
    GAP: dict(log_amihud_actual_20=0.35, gap_up_drift_20=0.35, ret63=0.30),
    PB: dict(pullback_dd20=0.35, log_amihud_actual_20=0.35, ret126=0.30),
}


def mainboard(code):
    return not code.startswith(("300", "301", "688", "689")) and not code.endswith(".BJ")


def panels(raw, market, *, members=()):
    """Batch and online evaluation use the same pre-screen ranks and market history."""
    c, h, a = (raw[k] for k in ("close", "high", "amount"))
    r = c / c.shift() - 1
    if market == "US":
        a = a.where(a > 0, c * raw["volume"])
    adv = a.rolling(20).mean()
    values = {}
    scores = {}
    context = {}
    if market == "CN":
        impact = (r.abs() / a.clip(lower=1)).rolling(20).mean()
        values.update(log_amihud_20=np.log(impact + 1e-15), neg_ret3=factors.calculate("neg_ret3", raw))
        liquid = c.notna() & (adv >= ADV[MR])
        mb = liquid.loc[:, [mainboard(code) for code in c]]
        eligible = mb.sum(axis=1)
        above = c > c.rolling(50).mean()
        breadth = (above[mb.columns] & mb).sum(axis=1) / eligible.clip(lower=1)
        index = (1 + r[mb.columns].where(mb).mean(axis=1).fillna(0)).cumprod()
        context = dict(b=breadth, n=eligible, eq=index, **{f"m{n}": index.rolling(n).mean() for n in (10, 15, 20)})
        masks = {MR: liquid, MB: mb}
        filters = {
            MR: (values["neg_ret3"] > 0.025) & (1 - c / c.shift(5) > 0.02),
            MB: (c > c.rolling(20).mean()) & (c > c.rolling(60).mean()) & (c > h.shift()) & (c > c.shift(20)),
        }
    else:
        values.update(
            log_amihud_actual_20=factors.actual_impact(c, a, raw["volume"]),
            ret126=factors.calculate("ret126", raw),
        )
        valid = c.rolling(50).mean()
        n = valid.count(axis=1)
        context = dict(b=(c > valid).sum(axis=1) / n.clip(lower=1), n=n)
        pool = c.loc[:, c.columns.isin(members)]
        masks = {GAP: pool.notna(), PB: pool.notna()}
        eligible = c > c.rolling(100).mean()
        depth = factors.calculate("pullback_dd20", raw)
        values["pullback_dd20"] = depth
        filters = {
            GAP: eligible & (c > valid) & (c > c.shift(60)) & (adv >= ADV[GAP]),
            PB: eligible & (adv >= ADV[PB]) & (depth >= 0.10) & (depth <= 0.28) & (values["ret126"] > 0.20),
        }
    for family, mask in masks.items():
        total = 0
        for key, weight in BLENDS[family].items():
            v = values[key] if key in values else factors.calculate(key, raw)
            ranked = v[mask.columns].where(mask).rank(axis=1, pct=True)
            total += weight * (ranked * 100 if market == "CN" else ranked)
        scores[family] = total.where(filters[family])
    return scores, pd.DataFrame(context)


def snapshot(batch, row=-1):
    scores, market = batch
    return {k: v.iloc[row].dropna().to_dict() for k, v in scores.items()} | market.iloc[row].to_dict()


def current(data):
    codes = sorted(set(data.stocks) - (evo.BAN if data.market == "US" else set()))
    members = set(data.breadth_codes) - set(data.nasdaq100_codes)
    if data.market == "US" and (not data.nasdaq100_codes or not members):
        raise DataNotReady("等待标普500与纳指100成分")
    panels_by_code = {k: data.features[k]["panel"] for k in codes if "panel" in data.features.get(k, {})}
    raw = {
        k: pd.DataFrame({s: a[i] for s, a in panels_by_code.items()})
        for i, k in enumerate(("close", "open", "high", "low", "volume", "amount"))
    }
    if raw["close"].empty:
        raise DataNotReady("缺少股票日线面板")
    if data.market == "CN":
        if not data.features.get(data.benchmark, {}).get("valid"):
            raise DataNotReady("等待沪深300ETF日线")
        b = data.features[data.benchmark]["panel"][0]
        raw["benchmark"] = pd.DataFrame(np.broadcast_to(b[:, None], raw["close"].shape), columns=raw["close"].columns)
    else:
        for k in ("volume", "high", "low"):
            raw[k] = raw[k].where(raw["close"].notna())
    return snapshot(panels(raw, data.market, members=members))


def decide(spec, state, data):
    family = spec.family
    x = data.trends["orthogonal"]
    benchmark = data.features[data.benchmark]
    if not x["n"]:
        raise DataNotReady("广度分母为空")
    values = x[family]
    pos = state["positions"]
    parking = False
    target = 1.0
    if family in US:
        q = data.features.get("QQQ.US", {})
        if not all(finite(f.get(k)) for f in (q, benchmark) for k in ("close", "ma100", "ma150", "ma200")):
            raise DataNotReady("等待美股双基准完整均线")
        gate = q["close"] > q["ma150"] and benchmark["close"] > benchmark["ma200"] and x["b"] >= 0.35
        weak = (q["close"] < q["ma150"] or benchmark["close"] < benchmark["ma200"]) and x["b"] < 0.40
        bad = state["macro_bad"] + 1 if weak else 0
        off = bad >= 2
        bull = benchmark["close"] > benchmark["ma150"] and q["close"] > q["ma100"] and x["b"] >= 0.45
        target = evo.exposure(state, US[family], bull, floor=FLOORS[family])
    else:
        bad = 0
        gate = x["eq"] > x["m10"]
        off = x["eq"] < x["m15"]
        if family == MB:
            gate = x["b"] >= 0.45 and x["eq"] > x["m20"] and benchmark["close"] > benchmark["ma20"]
            off = x["b"] < 0.30 or (x["eq"] < x["m20"] and benchmark["close"] < benchmark["ma20"])
    ranked = []
    for code in values:
        f = data.features[code]
        if not finite(f.get("atr")) or (family in US and f["atr"] <= 0):
            continue
        if family in WEIGHTS:
            prev = f.get("previous_close")
            if not finite(prev) or not f["high"] / prev < 1 + research_limit(code, data.instruments[code]):
                continue
        ranked.append(code)
    ranked.sort(key=lambda k: (-values[k], k))
    ready = gate and (family in WEIGHTS or not off) and bool(ranked)
    trim = None
    if family == GAP and pos and not state["stopped"] and 1 - state["cash"] / state["nav"] > target + TRIM:
        trim = min(pos, key=lambda k: (pos[k]["mark"] / pos[k]["entry_price"], k))
    exits = {}
    for code, p in pos.items():
        f = data.features.get(code, {})
        age = p["held_sessions"]
        reasons = exits[code] = []
        if p.get("pending_exit"):
            exits[code] = list(p["pending_exit"])
            continue
        valid = f.get("valid")
        close = f.get("close")
        if p["leg"] == "park":
            if age > evo.PARK_HOLD and valid and (close <= f["ma100"] or f["return20"] <= 0):
                reasons.append("停泊趋势失效")
            if ready and not state["stopped"]:
                reasons.append("股票机会恢复")
            continue
        if family in WEIGHTS:
            # CN journals freeze a single reason. The previous ATR stop precedes the gate.
            if family == MR and valid and close < p["entry_price"] * (1 - SL):
                reasons.append("超跌止损")
            elif off:
                reasons.append("市场门控退出")
            elif family == MR and valid and close >= p["entry_price"] * (1 + TP):
                reasons.append("超跌止盈")
            elif family == MR and valid and age >= 1 and close > f["ma5"]:
                reasons.append("反弹收复MA5")
            elif family == MB and valid and close < f["low20"]:
                reasons.append("跌破前20日低点")
            elif age >= MAX_HOLD[family]:
                reasons.append("达到持有期限")
            continue
        if off:
            reasons.append("市场门控退出")
        if valid and close < max(p["peak"], close) - spec.atr * f["atr"]:
            reasons.append(f"跌破峰值减{spec.atr:g}倍ATR")
        if family == GAP:
            if data.month_end and code not in ranked[:KEEP]:
                reasons.append(f"月末跌出前{KEEP}")
            if code == trim:
                reasons.append("超出目标敞口，退出最弱持仓")
        else:
            if valid and age >= 4 and close > f["ma20"]:
                reasons.append("回踩收复MA20")
            if valid and close >= p["entry_price"] * (1 + PULLBACK_TP):
                reasons.append("回踩止盈")
            if age >= MAX_HOLD[family]:
                reasons.append("达到持有期限")
    if family == PB and not ready:
        parking = True
        values = {k: f["mom60"] for k in evo.MACRO if evo._park(f := data.features.get(k, {})) and f["mom60"] > 0}
        ranked = sorted(values, key=lambda k: -values[k])
    queue = [k for k in ranked if k not in pos] if ready or parking else []
    if family in WEIGHTS:
        queue = queue[:40]
    buys = [
        dict(
            code=k,
            name=data.instruments.get(k, {}).get("name") or "名称暂缺",
            type="ETF" if parking else "STOCK",
            leg="park" if parking else "stock",
            score=values[k],
            score_label="宏观ETF动量" if parking else spec.name,
            atr=0 if parking else data.features[k]["atr"],
            target=min(evo.PARK_CAP, target) if parking else target,
        )
        for k in queue
    ]
    return dict(
        candidates=buys,
        exits=exits,
        macro_bad=bad,
        breadth_bad=0,
        breadth=x["b"],
        breadth_denominator=int(x["n"]),
        market=dict(
            score=x["b"] * 100,
            regime="RISK_OFF" if off else "RISK_ON" if gate else "NEUTRAL",
            weak_days=bad,
            stock_on=ready,
            force_on=False,
            park_on=parking,
            cash_only=not buys,
            target=target,
        ),
    )


def describe(spec, capital):
    family = spec.family
    market = spec.markets[0]
    source = IDS[family]
    mix = " + ".join(f"{weight:.0%} {key}" for key, weight in BLENDS[family].items())
    cadence = "每日收盘评估" + ("，月末复核排名" if family == GAP else "")
    pool = f"{market.lower()}_daily_sync · "
    profit = "无固定止盈，跟随收盘峰值保护或按退出规则离场。"
    if family in WEIGHTS:
        pool += "全市场股票" if family == MR else "主板10cm，剔除300/301/688/689及北交所"
        entry = "按流动性池排名，信号日最高涨幅低于适用涨幅限制减0.3个百分点，ATR14有效。"
        sizing = f"两席同时开仓按现金{WEIGHTS[family][0]:.0%}/{WEIGHTS[family][1]:.0%}，否则上限为开盘权益一半。仅股票和现金。"
        leave = f"最多持有{MAX_HOLD[family]}个交易日。"
        if family == MR:
            entry += "主板等权指数高于MA10，3日跌幅>2.5%，5日跌幅>2%。"
            leave += "主板等权指数低于MA15时退出，入场门控独立判断。"
            stop = f"收盘较入场下跌超过{SL:.0%}。"
            profit = f"含建仓日在内持有至少一天，收盘高于MA5或上涨达到{TP:.0%}。"
        else:
            entry += "主板MA50广度≥45%，主板等权及沪深300ETF均高于MA20。站上MA20、MA60和昨高，20日收益为正。"
            leave += "跌破此前20日低点、主板广度<30%或两项基准同时低于MA20。"
            stop = f"先比较前一止损线，再按最高收盘减{spec.atr:g}倍ATR14上移。"
            for level, ratio in MFE:
                stop += f"峰值盈利≥{level:.0%}后收紧至{spec.atr*ratio:g}倍。"
    else:
        pool += "标普500剔除纳指100"
        entry = "纳指100高于MA150、标普500高于MA200、有效MA50广度≥35%。池内先排名，股票高于MA100，ATR14为正。"
        leave = "广度<40%且任一基准低于上述均线连续两日退出。"
        stop = (
            f"收盘低于含当日峰值减{spec.atr:g}倍当日ATR14。周期回撤达{spec.account_dd:.0%}清仓，"
            f"清空起暂停{spec.cooldown}个交易日。"
        )
        sizing = (
            f"按ATR占比倒数加权，含空位归一。前20期年化波动目标{US[family].target:.0%}。"
            f"历史回撤超过8%按CPPI降仓，底线回撤{FLOORS[family]:.0%}，最低25%。"
            "标普高于MA150、纳指高于MA100、广度≥45%且回撤≤8%时取消波动限制。"
        )
        if family == GAP:
            entry += "高于MA50且60日收益为正，每日可补仓。"
            leave += f"月末跌出前{KEEP}名退出。超出目标{TRIM:.0%}时卖出最弱仓。"
            sizing += f"多空位乘排名权重{TILT}，余款留现金。"
        else:
            pool += " + macro_core"
            entry += f"距20日最高价回落10%–28%，126日收益>20%。无股票机会且空仓时选MA100以上、20及60日均上涨的宏观ETF动量第一名，上限{evo.PARK_CAP:.0%}。"
            leave += (
                f"股票最多持有{MAX_HOLD[family]}日。股票恢复即退出停泊，否则满{evo.PARK_HOLD}日后检查MA100及20日动量。"
            )
            profit = f"股票入场后第3个交易日起收盘高于MA20，或涨幅达到{PULLBACK_TP:.0%}。"
    entry = f"ADV20≥{ADV[family]:,}。{mix}。{entry}"
    metadata = dict(
        strategy_key=spec.key,
        name=spec.name,
        research_id=source,
        research_round=factors.ROUND,
        research_url=f"https://data.ahri.cool/research/{factors.ROUND}/",
        category=spec.name,
        direction="纯做多",
        cadence=cadence,
        universe=f"{pool} · {spec.slots} 仓",
        exposure=f"{capital:,.0f} 本币 · 不融资",
        summary=entry,
    )
    sections = [
        ("entry", "进场条件", entry),
        ("exit", "退出条件", leave),
        ("stop_loss", "止损条件", stop),
        ("take_profit", "止盈条件", profit),
        ("sizing", "仓位与风控", sizing),
        ("execution", "执行口径", f"{cadence}，次开盘先卖后买，单边{evo.COST*10000:g}bp，卖出受阻顺延。"),
        (
            "research",
            "研究与适配",
            f"{source} 自{spec.observation_start}独立空仓观察。模拟成分动态更新，研究采用静态成分，存在幸存者偏差，已见样本不构成盲测。",
        ),
    ]
    return dict(metadata=metadata, rules=[dict(key=k, label=l, text=t) for k, l, t in sections])
