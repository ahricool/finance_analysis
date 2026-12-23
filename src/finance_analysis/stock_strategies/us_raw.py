"""Close-only US cross sections and frozen open sizing from the R3 suite."""

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from .cn_raw_panel import _trend, weighted_log_regression
from .features import DataNotReady, finite


@dataclass(frozen=True)
class Policy:
    adv: int
    jump: float
    keep: int
    cap: float
    confirm: int = 1
    corr: float = 0.65
    target: float = 0.0


HIGH_CAGR = {"resid_reg", "ndx_p60_s4", "high52_reg"}
EXCLUDED = {"CTVA.US", "VIX.US"}
WEEKLY_REVIEW = {"ndx", "ndx_p60_s4"}
POLICIES = {
    "resid_reg": Policy(5_000_000, 0.20, 5, 1.0, corr=1.0),
    "ndx_p60_s4": Policy(5_000_000, 0.20, 10, 1.0, 2, 1.0),
    "high52_reg": Policy(10_000_000, 0.20, 5, 1.0, corr=1.0),
    "ndx": Policy(5_000_000, 0.20, 12, 0.28, 2, 1.0),
    "residual": Policy(5_000_000, 0.15, 16, 0.25, target=0.18),
    "quality": Policy(20_000_000, 0.15, 16, 0.22),
}
PARK_SLOTS = 2
PARK_DEPLOY = 0.98
PARK_ENTRY = 1.01
PARK_EXIT = 0.985
QUEUE = 50


def _path(f):
    c = f["closes"]
    h, low = f["ranges"]
    n = min(60, len(h), len(low), len(c) - 1)
    if len(c) < 31 or n <= 0:
        return 0.0
    prev = c[-n - 1 : -1]
    tr = np.maximum(h[-n:], prev) - np.minimum(low[-n:], prev)
    daily = np.diff(c[-31:]) / c[-31:-1]
    pos = np.maximum(daily, 0.0)
    up = pos.sum()
    score = 0.0
    if up > 0:
        concentration = np.partition(pos, -6)[-6:].sum() / up
        u = np.clip((concentration - 0.45) / 0.35, 0.0, 1.0)
        score = 45 * (1 - u * u * (3 - 2 * u)) + 20 * np.exp(np.minimum(daily, 0.0).sum() / up)
    if tr.mean() > 0:
        score += 35 * np.exp(-0.5 * (max(0.0, tr[-15:].mean() / tr.mean() - 1.1) / 0.8) ** 2)
    return np.round(score, 4)


def _beta(a, b, bounds):
    n = max(10, len(a))
    cov = (a * b).sum() / n - a.sum() / n * (b.sum() / n)
    var = (b * b).sum() / n - (b.sum() / n) ** 2
    return np.clip(cov / var, *bounds) if var > 1e-10 else np.nan


def _ols(f, spy):
    y, r, spy = (np.asarray(v, dtype=float) for v in (f.get("log126"), f.get("returns"), spy))
    if not finite(f.get("mom126")) or not all(
        window.shape == (126,) and np.isfinite(window).all() for window in (y, r, spy)
    ):
        return dict(residual=np.nan, quality=(np.nan, np.nan, np.nan))
    x = np.arange(126) - 62.5
    var = y @ y - y.mean() ** 2 * 126
    r2 = np.clip((x @ y) ** 2 / ((x @ x) * var), 0.0, 1.0) if var > 1e-13 else 0.0
    a, b = np.log1p(np.clip([r, spy], -0.95, 10.0))
    residual = (a.sum() - _beta(a, b, (0.0, 2.0)) * b.sum()) * r2
    down = spy < 0
    downside = _beta(r[down], spy[down], (-0.5, 3.0))
    sortino = f["mom126"] / max(np.sqrt(np.mean(np.minimum(r, 0.0) ** 2) * 252), 0.08)
    return dict(residual=residual, quality=(-downside, sortino, r2))


def raw_inputs_us(data):
    b = data.features.get(data.benchmark, {})
    if not b.get("valid") or not finite(b.get("ma200")):
        raise DataNotReady("等待美股基准完整MA200日线")
    fits = {
        c: weighted_log_regression(f["closes"], 60)
        for c in sorted(set(data.stocks) - EXCLUDED)
        if (f := data.features.get(c, {})).get("valid") and len(f["closes"]) >= 61
    }
    pct = (pd.Series({c: t[0] for c, t in fits.items()}, dtype=float).rank() - 1) * 100 / max(1, len(fits) - 1)
    factors = {}
    for c, (slope, r2) in fits.items():
        f = data.features[c]
        t = _trend(f["closes"], b["closes"], 60, slope, r2, pct[c])
        factors[c] = (t["trend_score"], t["rs_score"], r2, _path(f))
    p60 = pd.DataFrame.from_dict(factors, orient="index").rank(pct=True).sum(axis=1) * 100
    scores = {
        c: _ols(f, b.get("returns", ()))
        for c in sorted(set(data.breadth_codes).union(data.stocks))
        if (f := data.features.get(c, {})).get("valid")
    }
    return replace(
        data,
        trends={60: p60.to_dict(), 126: scores, "path": {c: v[3] for c, v in factors.items()}},
        provenance=dict(data.provenance, source="raw_db", formula="US_R3"),
    )


def _research_scores(data, family):
    # Rank each factor independently on the frozen trend pool, before any entry screens.
    pool = {c: data.features[c] for c in set(data.stocks) - EXCLUDED if data.features.get(c, {}).get("valid")}

    def rank(values):
        series = pd.Series(values, dtype=float)
        return series.where(np.isfinite(series)).rank(pct=True)

    if family == "ndx_p60_s4":
        atr = rank({c: f["atr"] / f["close"] for c, f in pool.items() if finite(f.get("atr")) and f["close"] > 0})
        p60 = pd.Series(data.trends[60], dtype=float).reindex(atr.index) / 400.0
        return (0.75 * p60 + 0.25 * atr).reindex(data.nasdaq100_codes).dropna().to_dict()
    reg = {c: f.get("reg126_r2") for c, f in pool.items()}
    if family == "resid_reg":
        residual = {c: data.trends[126].get(c, {}).get("residual") for c in pool}
        scores = 0.75 * rank(residual) + 0.25 * rank(reg)
        return {
            c: score for c, score in scores.dropna().items()
            if residual[c] > 0 and finite(pool[c].get("mom126")) and pool[c]["mom126"] > 0
        }
    return {
        c: f["high52w_prox"] * reg[c] * data.trends["path"][c] / 100.0
        for c, f in pool.items()
        if finite(reg[c]) and reg[c] > 0 and finite(f.get("high52w_prox")) and finite(data.trends["path"].get(c))
    }


def _rank(data, family, policy):
    values = {}
    research = family in HIGH_CAGR
    scores = _research_scores(data, family) if research else {}
    pool = scores if research else data.nasdaq100_codes if family == "ndx" else data.breadth_codes
    for c in pool:
        f = data.features.get(c, {})
        if not (
            f.get("valid")
            and all(finite(f.get(k)) for k in ("atr", "ma200", "ma100", "max_return", "liquidity"))
            and f["liquidity"] >= policy.adv
            and (family == "high52_reg" or f["close"] > f["ma200"])
            and f["max_return"] < policy.jump
        ):
            continue
        if research:
            if f["close"] > f["ma100"] and finite(scores[c]):
                values[c] = scores[c]
        elif family == "ndx":
            if c != "CTVA.US" and f["close"] >= f["ma100"] and c in data.trends[60]:
                values[c] = data.trends[60][c]
        elif f["close"] > f["ma100"] and c in data.trends[126] and finite(f.get("mom126")):
            score = data.trends[126][c][family]
            if family == "quality":
                if finite(f.get("mom60")) and f["mom126"] > 0.05 and f["mom60"] > 0 and all(finite(v) for v in score):
                    values[c] = score
            elif finite(f.get("vol60")) and finite(score) and f["vol60"] > 0.05 and f["mom126"] > 0 and score > 0:
                values[c] = score
    if family == "quality" and values:
        values = (
            (pd.DataFrame.from_dict(values, orient="index").rank(pct=True) @ [0.35, 0.40, 0.25] * 100)
            .dropna()
            .to_dict()
        )
    return sorted(values.items(), key=lambda item: (-item[1], item[0]))[:30 if research else QUEUE]


def _correlated(a, b, cap):
    n = min(60, len(a), len(b))
    if n < 20:
        return False
    a, b = a[-n:], b[-n:]
    valid = np.isfinite(a) & np.isfinite(b)
    if valid.sum() < 20 or not np.std(a[valid]) or not np.std(b[valid]):
        return False
    return np.corrcoef(a[valid], b[valid])[0, 1] > cap


def decide_us(spec, state, data):
    policy = POLICIES[spec.family]
    b = data.features[data.benchmark]
    on = b["close"] > b["ma200"]
    bad = state["macro_bad"] + 1 if b["close"] < b["ma200"] else 0
    week_end = data.day.isocalendar()[:2] != data.next_day.isocalendar()[:2]
    review = week_end if spec.family in WEEKLY_REVIEW else data.month_end
    if spec.family in HIGH_CAGR:
        parking = b["close"] < b["ma200"] or state["pause_remaining"] > 0
    else:
        parking = not on
    due = on and not parking and (spec.family != "ndx" or review)
    ranked = _rank(data, spec.family, policy) if due or review else []
    keep = {c for c, _ in ranked[: policy.keep]}
    positions = state["positions"]
    exits = {}
    for c, pos in positions.items():
        f = data.features.get(c, {})
        reasons = exits[c] = []
        if pos["leg"] == "park":
            below = f.get("valid") and finite(f.get("ma50")) and f["close"] < PARK_EXIT * f["ma50"]
            if below or (due and not state["pause_remaining"]):
                reasons.append("避险趋势失效或股票恢复补仓")
            continue
        if f.get("valid") and finite(f.get("ma100")):
            pos["ma100_below"] = pos.get("ma100_below", 0) + 1 if f["close"] < f["ma100"] else 0
            if pos["ma100_below"] >= policy.confirm:
                reasons.append(f"连续{policy.confirm}日低于MA100")
        elif spec.family == "ndx_p60_s4":
            pos["ma100_below"] = 0
        if bad >= 2 and f.get("valid"):
            reasons.append("基准连续两日低于MA200")
        if review and c not in keep:
            reasons.append(f"跌出前{policy.keep}名")
    scale = 1.0
    if policy.target and finite(b.get("vol20")) and b["vol20"] > 0:
        scale = np.clip(policy.target / b["vol20"], 0.45, 1.0)
    park = []
    if parking:
        for c in data.safe_etfs:
            f = data.features.get(c, {})
            if (
                f.get("valid")
                and all(finite(f.get(k)) for k in ("ma50", "mom60", "vol60"))
                and f["close"] > PARK_ENTRY * f["ma50"]
                and f["mom60"] > 0.01
            ):
                park.append((c, f["mom60"] / max(0.05, f["vol60"])))
        park.sort(key=lambda item: (-item[1], item[0]))
    candidates = []
    peers = {c for c, p in positions.items() if p["leg"] == "stock"}
    for c, score in ranked if due else park:
        if c in positions:
            continue
        f = data.features[c]
        # Freeze conflicts at signal time. At the open only actual survivors and executable buys count.
        conflicts = (
            sorted(
                k
                for k in peers
                if "returns" in data.features.get(k, {})
                and _correlated(f["returns"], data.features[k]["returns"], policy.corr)
            )
            if due and policy.corr < 1
            else []
        )
        candidates.append(
            dict(
                code=c,
                name=data.instruments[c].get("name") or "名称暂缺",
                type="STOCK" if due else "ETF",
                leg="stock" if due else "park",
                score=score,
                score_label=spec.name if due else "避险动量波动比",
                atr=f["atr"] if finite(f.get("atr")) else 0.0,
                conflicts=conflicts,
                vt_scale=scale,
            )
        )
        peers.add(c)
    return dict(
        candidates=candidates,
        exits=exits,
        macro_bad=bad,
        breadth_bad=0,
        breadth=None,
        breadth_denominator=None,
        market=dict(
            score=100 * (b["close"] / b["ma200"] - 1),
            regime="RISK_ON" if on else "RISK_OFF" if bad >= 2 else "NEUTRAL",
            weak_days=bad,
            stock_on=due,
            force_on=False,
            park_on=parking,
            cash_only=not candidates,
        ),
    )


def budgets(spec, selected, free, cash, opening):
    if not selected:
        return []
    if selected[0]["leg"] == "park":
        return [cash * PARK_DEPLOY / len(selected)] * len(selected)
    vol = np.array([item["atr"] / item["signal_close"] for item in selected])
    median = np.median(vol)
    weights = np.ones(free)
    if median > 0:
        weights[: len(vol)] = np.clip(median / np.where(vol > 1e-6, vol, median), 0.55, 1.45)
    return np.minimum(
        POLICIES[spec.family].cap * opening, cash * weights[: len(vol)] / weights.sum() * selected[0]["vt_scale"]
    )
