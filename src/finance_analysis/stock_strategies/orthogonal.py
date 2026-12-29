"""R3_11. Rank the liquid CN universe before filtering for capitulation."""

import numpy as np
import pandas as pd

from finance_analysis.factors import orthogonal as factors
from .cn_raw import LIMIT_BUFFER, STOCK_LIMIT, research_limit
from .evolution import COST
from .features import DataNotReady, finite

ROUND = factors.ROUND
MR = "capitulation_mr"
RESEARCH_ID = "R3_11"
WEIGHTS = (1.0,)
ADV = 100_000_000
DROP3, DROP5 = 0.020, 0.020
SL, TP, MAX_HOLD = 0.08, 0.12, 5
CORE = dict(neg_ret3=0.25, neg_intra_20=0.20, neg_ols_resid_10=0.20, log_amihud_20=0.20, omi_20=0.15)


def mainboard(code):
    return not code.startswith(("300", "301", "688", "689")) and not code.endswith(".BJ")


def panels(raw):
    """Use the same signal-close ADV20 for ranks and the pre-open liquidity check."""
    c, a = raw["close"], raw["amount"]
    r = c / c.shift() - 1
    liquid = c.notna() & (a.rolling(20).mean() >= ADV)
    mb = liquid.loc[:, [mainboard(code) for code in c]]
    n = mb.sum(axis=1)
    breadth = ((c[mb.columns] > c[mb.columns].rolling(50).mean()) & mb).sum(axis=1) / n.clip(lower=1)
    eq = (1 + r[mb.columns].where(mb).mean(axis=1).fillna(0)).cumprod()
    context = pd.DataFrame(dict(b=breadth, n=n, eq=eq, m10=eq.rolling(10).mean(), m15=eq.rolling(15).mean()))
    neg3 = factors.calculate("neg_ret3", raw)
    values = dict(neg_ret3=neg3, log_amihud_20=np.log((r.abs() / a.clip(lower=1)).rolling(20).mean() + 1e-15))
    score = 0
    for key, weight in CORE.items():
        value = values[key] if key in values else factors.calculate(key, raw)
        score += weight * (value.where(liquid).rank(axis=1, pct=True) * 100)
    return score.where((neg3 > DROP3) & (1 - c / c.shift(5) > DROP5)), context


def snapshot(batch, row=-1):
    scores, market = batch
    return dict(scores=scores.iloc[row].dropna().to_dict(), **market.iloc[row].to_dict())


def current(data):
    stocks = {
        s: data.features[s]["panel"]
        for s in sorted(data.stocks)
        if data.instruments[s]["type"] == "STOCK" and "panel" in data.features.get(s, {})
    }
    benchmark = data.features.get(data.benchmark, {})
    if not stocks or not benchmark.get("valid") or "panel" not in benchmark:
        raise DataNotReady("等待股票与沪深300ETF日线面板")
    raw = {k: pd.DataFrame({s: a[i] for s, a in stocks.items()}) for i, k in ((0, "close"), (1, "open"), (5, "amount"))}
    b = benchmark["panel"][0]
    raw["benchmark"] = pd.DataFrame(np.broadcast_to(b[:, None], raw["close"].shape), columns=raw["close"].columns)
    return snapshot(panels(raw))


def exit_reasons(p, f, off):
    if p.get("pending_exit"):
        return list(p["pending_exit"])
    valid = f.get("valid")
    if valid and f["close"] < p["entry_price"] * (1 - SL):
        return ["超跌止损"]
    if off:
        return ["市场门控退出"]
    if valid and f["close"] >= p["entry_price"] * (1 + TP):
        return ["超跌止盈"]
    if valid and f["close"] > f["ma5"]:
        return ["反弹收复MA5"]
    return ["达到持有期限"] if p["held_sessions"] >= MAX_HOLD else []


def decide(spec, state, data):
    x = data.trends.get("orthogonal") or current(data)
    if not x["n"] or not all(finite(x[k]) for k in ("eq", "m10", "m15")):
        raise DataNotReady("等待主板流动性等权指数与均线")
    gate, off = x["eq"] > x["m10"], x["eq"] < x["m15"]
    pos, values = state["positions"], x["scores"]
    exits = {s: exit_reasons(p, data.features.get(s, {}), off) for s, p in pos.items()}
    buys = []
    if gate:
        for code in sorted(values, key=lambda k: (-values[k], k)):
            if code in pos or data.instruments[code].get("type") != "STOCK":
                continue
            f = data.features[code]
            prev = f.get("previous_close")
            if not finite(f.get("atr")) or not finite(prev) or prev <= 0:
                continue
            if not f["high"] / prev < 1 + research_limit(code, data.instruments[code]):
                continue
            buys.append(
                dict(
                    code=code,
                    name=data.instruments[code].get("name") or "名称暂缺",
                    type="STOCK",
                    leg="stock",
                    score=values[code],
                    score_label=spec.name,
                    atr=f["atr"],
                )
            )
            if len(buys) == STOCK_LIMIT:
                break
    return dict(
        candidates=buys,
        exits=exits,
        macro_bad=0,
        breadth_bad=0,
        breadth=x["b"],
        breadth_denominator=int(x["n"]),
        market=dict(
            score=x["b"] * 100,
            regime="RISK_OFF" if off else "RISK_ON" if gate else "NEUTRAL",
            weak_days=0,
            stock_on=bool(buys),
            force_on=False,
            park_on=False,
            cash_only=not buys,
            target=WEIGHTS[0],
        ),
    )


def describe(spec, capital):
    mix = " + ".join(f"{weight:.0%} {key}" for key, weight in CORE.items())
    entry = (
        f"主板流动性等权指数高于MA10。信号日（次开盘前一交易日）ADV20≥{ADV:,}元，"
        f"3日跌幅>{DROP3:.1%}、5日跌幅>{DROP5:.1%}，最高涨幅低于涨幅限制减{LIMIT_BUFFER*100:g}个百分点，ATR14有效。"
        f"先在流动性池内取百分位（0–100），再筛选。评分为 {mix}。"
    )
    cadence = "每日收盘评估，次开盘先卖后买"
    metadata = dict(
        strategy_key=spec.key,
        name=spec.name,
        research_id=RESEARCH_ID,
        research_round=ROUND,
        research_url=f"https://data.ahri.cool/research/{ROUND}/",
        category="短线超跌回归",
        direction="纯做多",
        cadence=cadence,
        universe=f"cn_daily_sync · 全市场股票 · {spec.slots} 仓",
        exposure=f"{capital:,.0f} 元 · 单仓上限{WEIGHTS[0]:.0%} · 不融资",
        summary=entry,
    )
    sections = [
        ("entry", "进场条件", entry),
        (
            "exit",
            "退出条件",
            f"主板等权指数低于MA15或持有满{MAX_HOLD}个交易日（含建仓日）。依次检查止损、门控、止盈、反弹、期限。",
        ),
        ("stop_loss", "止损条件", f"收盘较入场下跌超过{SL:.0%}。"),
        ("take_profit", "止盈条件", f"收盘较入场上涨达到{TP:.0%}，或收盘高于MA5。"),
        (
            "sizing",
            "仓位与风控",
            f"取可成交第一名，预算{WEIGHTS[0]:.0%}含费用。科创板至少200股，北交所至少100股，其余整百股。只持股票和现金。",
        ),
        (
            "execution",
            "执行口径",
            f"{cadence}，单边{COST*10000:g}bp。候选最多{STOCK_LIMIT}只，卖出受阻顺延，卖出当日不回购。",
        ),
        (
            "research",
            "研究与适配",
            f"{RESEARCH_ID} 自{spec.observation_start}独立空仓观察。模拟使用动态成分。研究冻结3800只股票，有幸存者偏差，已见样本不构成盲测。",
        ),
    ]
    return dict(metadata=metadata, rules=[dict(key=k, label=l, text=t) for k, l, t in sections])
