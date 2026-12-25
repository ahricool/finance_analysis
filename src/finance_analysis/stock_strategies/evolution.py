"""Daily evolution models. The close freezes target exposure and queues for the next open."""

from dataclasses import dataclass
import numpy as np
import pandas as pd

from finance_analysis.factors.evolution import equities
from .features import DataNotReady, finite

AA = "r9x4_fuse"
BARBELL = "amihud_upvol_60"
MACRO = "GLD.US TLT.US LQD.US XLE.US XLU.US XLP.US XLV.US".split()
SAFE = {"GLD.US", "TLT.US", "LQD.US"}
BAN = {"CTVA.US", "VIX.US"}
TILT = (1.3, 1.1, 0.9, 0.7)
PARK_CAP = 0.80
PARK_HOLD = 5
TRIM = 0.18
FLOOR = 0.28
KEEP = 10
HOLD = 8
CN_TILT = 0.60
COST = 0.001


@dataclass(frozen=True)
class Policy:
    id: str
    target: float
    tilt: bool = False
    lead: bool = False
    sp500: bool = False


US = {
    "idio_beta_mh": Policy("M2", 0.40, sp500=True),
    "amihud_idio_60": Policy("T1", 0.48, lead=True),
    "rvol_accel_idio_126": Policy("Y3_7", 0.48, True),
    BARBELL: Policy("AD1_6", 0.45, True),
}


def scores(data):
    pool = sorted(set(data.stocks) - (BAN if data.market == "US" else set()))
    benchmark = data.features.get(data.benchmark, {}).get("panel")
    if benchmark is None:
        raise DataNotReady("等待完整日线面板")
    cols = {k: data.features[k]["panel"] for k in pool if "panel" in data.features.get(k, {})}
    if not cols:
        raise DataNotReady("等待股票日线面板")
    raw = {
        field: pd.DataFrame({code: bars[i] for code, bars in cols.items()})
        for i, field in enumerate(("close", "open", "high", "low", "volume", "amount"))
    }
    raw["benchmark"] = pd.DataFrame(
        np.broadcast_to(benchmark[0][:, None], raw["close"].shape), columns=raw["close"].columns
    )
    frames = equities(raw, data.market, active_only=True)
    return {key: frames[key].iloc[-1].dropna().to_dict() for key in ([AA] if data.market == "CN" else US)}


def market_gate(data, policy):
    spy = data.features[data.benchmark]
    q = data.features.get("QQQ.US", {})
    if not all(finite(f.get(k)) for f in [q, spy] for k in ("close", "ma100", "ma150", "ma200")):
        raise DataNotReady("等待标普500和纳指100基准均线")

    def breadth(pool):
        return sum(
            1
            for c in pool
            if (f := data.features.get(c, {})).get("valid") and finite(f.get("ma50")) and f["close"] > f["ma50"]
        ) / max(len(pool), 1)

    b = breadth(set(data.stocks) - BAN)
    bull = spy["close"] > spy["ma200"]
    bad = spy["close"] < spy["ma200"] and b < 0.40
    if policy.lead:
        etfs = set(data.etfs) - SAFE - BAN
        eb = breadth(etfs)
        top = sorted([f["return20"] for c in etfs if finite((f := data.features.get(c, {})).get("return20"))])[-3:]
        gate = eb >= 0.42 and len(top) == 3 and sum(top) / 3 > 0.02 and spy["close"] > spy["ma150"]
        bad |= eb < 0.35 and q["close"] < q["ma100"]
    else:
        gate = q["close"] > q["ma150"] and bull and b >= 0.35
        bad |= q["close"] < q["ma150"] and b < 0.40
    return gate, bad, b, b >= 0.60 and bull


def exposure(state, policy, strong, *, floor=FLOOR):
    nav = state["nav"]
    dd = 1 - nav / max(nav, state["nav_peak"])
    returns = state.get("returns20", [])
    vt = 1.0
    if len(returns) == 20:
        vt = np.clip(policy.target / max(0.10, np.std(returns, ddof=1) * np.sqrt(252)), 0.30, 1.0)
    if strong and (policy.sp500 or dd <= 0.08):
        vt = 1.0
    cppi = np.clip((floor - dd) / (floor - 0.08), 0.25, 1.0) if dd > 0.08 else 1.0
    return min(vt, cppi)


def _park(f):
    return (
        f.get("valid")
        and all(finite(f.get(k)) for k in ("ma100", "return20"))
        and (f["close"] > f["ma100"] and f["return20"] > 0)
    )


def decide(spec, state, data):
    policy = US[spec.family]
    gate, weak, b, strong = market_gate(data, policy)
    bad = state["macro_bad"] + 1 if weak else 0
    pool = data.breadth_codes if policy.sp500 else data.nasdaq100_codes
    values = data.trends["evolution"][spec.family]
    ranked = []
    for code in pool:
        f = data.features.get(code, {})
        if (
            code in values
            and f.get("valid")
            and all(finite(f.get(k)) for k in ("atr", "ma200", "ma50", "ma100", "liquidity", "min_ret126", "mom60"))
            and f["liquidity"] >= 5e6
            and f["close"] > max(f["ma50"], f["ma100"])
            and f["min_ret126"] > -0.25
            and f["mom60"] > 0
        ):
            ranked.append(code)
    ranked.sort(key=lambda c: (-values[c], c))
    keep = set(ranked[:KEEP])
    ready = gate and bad < 2 and bool(ranked)
    target = exposure(state, policy, strong)
    positions = state["positions"]
    stocks = sorted(c for c, p in positions.items() if p["leg"] == "stock")
    exp = sum(positions[c]["mark"] * positions[c]["quantity"] for c in stocks) / state["nav"]
    trim = None
    if exp > target + TRIM and not state["stopped"]:
        trim = min(stocks, key=lambda c: positions[c]["mark"] / positions[c]["entry_price"])
    exits = {}
    for c, p in positions.items():
        f = data.features.get(c, {})
        reasons = exits[c] = []
        if p["leg"] == "park":
            if ready or (not _park(f) and p["held_sessions"] > PARK_HOLD):
                reasons.append("恢复选股或停泊趋势失效")
            continue
        if bad >= 2:
            reasons.append("连续两日市场转弱")
        if f.get("valid"):
            line = f["ma100"] if policy.lead else max(p["peak"], p["mark"]) - 4 * f["atr"]
            if f["close"] < line:
                reasons.append("跌破MA100" if policy.lead else "跌破峰值减4倍ATR")
        if data.month_end and c not in keep:
            reasons.append(f"月末跌出前{KEEP}")
        if c == trim:
            reasons.append("超出目标敞口，退出最弱持仓")
    parking = not ready and spec.family == BARBELL
    queue = ranked[:30] if ready else []
    if parking:
        values = {
            c: f["mom60"]
            for c in MACRO
            if _park(f := data.features.get(c, {}))
            and finite(f.get("ma200"))
            and f["close"] > f["ma200"]
            and finite(f.get("mom60"))
        }
        queue = sorted(values, key=lambda c: (-values[c], c))
    buys = [
        dict(
            code=c,
            name=data.instruments.get(c, {}).get("name") or "名称暂缺",
            type="ETF" if parking else "STOCK",
            leg="park" if parking else "stock",
            score=values[c],
            score_label="宏观ETF动量" if parking else spec.name,
            atr=0 if parking else data.features[c]["atr"],
            target=min(PARK_CAP, target) if parking else target,
        )
        for c in queue
        if c not in positions
    ]
    return dict(
        candidates=buys,
        exits=exits,
        macro_bad=bad,
        breadth_bad=0,
        breadth=b,
        breadth_denominator=len(set(data.stocks) - BAN),
        market=dict(
            score=b * 100,
            regime="RISK_ON" if gate else "RISK_OFF" if bad >= 2 else "NEUTRAL",
            weak_days=bad,
            stock_on=ready,
            force_on=False,
            park_on=parking,
            cash_only=not buys,
            target=target,
        ),
    )


def budgets(spec, selected, free, cash, opening, *, held=None):
    from . import orthogonal as ortho

    if not selected:
        return []
    used = held if spec.family in ortho.US and held is not None else opening - cash
    amount = min(cash, max(0.0, selected[0]["target"] * opening - used) * (1 + COST))
    if selected[0]["leg"] == "park":
        return [amount]
    vol = np.array([v["atr"] / v["signal_close"] for v in selected])
    weights = np.ones(free)
    weights[: len(vol)] = np.clip(np.median(vol) / vol, 0.55, 1.45)
    if spec.family in ortho.US:
        if ortho.US[spec.family].tilt and free > 1:
            weights *= ortho.TILT[:free]
    elif US[spec.family].tilt and free > 1:
        weights *= TILT[:free]
    return amount * weights / weights.sum()
