"""Two independent CN strategies on the frozen raw-bar panel."""

from dataclasses import dataclass

from finance_analysis.market_review.price_limits import resolve_price_limit_rule

from .cn_raw_panel import PARK_GROUPS
from .features import DataNotReady, finite, stop_breached


@dataclass(frozen=True)
class Rules:
    stock_period: int
    etf_period: int
    entry: int
    exit: int
    weak_days: int
    amount: int
    trend: int = 60
    rs: int = 50
    vol_floor: float = 0.10


DUAL = Rules(40, 20, 60, 55, 2, 100_000_000)
ALL_MARKET = Rules(60, 40, 65, 60, 1, 50_000_000)
QUALITY = 40
R2_WEIGHT = 15.0
MIN_CLOSES = 60
LIMIT_BUFFER = 0.003
PARK_ATR = 2.5
PARK_MAX = 0.12
TILT = 0.65
STOCK_LIMIT = 40
FUND_LIMIT = 10


def _clean(data, code, f):
    prev = f.get("previous_close")
    if not finite(prev) or prev <= 0 or not finite(f.get("high")):
        return False
    instrument = data.instruments[code]
    ratio = resolve_price_limit_rule(
        code=code,
        name=instrument.get("name") or "",
        pre_close=prev,
        today=data.day,
        security_type=instrument["type"].lower(),
    ).limit_ratio
    return ratio is None or f["high"] / prev < 1 + (ratio - LIMIT_BUFFER)


def _strong(row, rules):
    return row.get("trend_score", 0) >= rules.trend and row.get("rs_score", 0) >= rules.rs


def _candidate(data, code, leg, score, label):
    f = data.features[code]
    return dict(
        code=code,
        name=data.instruments[code].get("name") or "名称暂缺",
        leg=leg,
        type="STOCK" if leg == "stock" else "ETF",
        score=score,
        score_label=label,
        atr=f["atr"],
    )


def _order(item):
    return -item["score"], item["code"]


def _stocks(data, rules, positions):
    candidates = []
    for code in data.stocks:
        f = data.features.get(code, {})
        row = data.trends[rules.stock_period].get(code, {})
        if (
            code in positions
            or not f.get("valid")
            or not finite(f.get("atr"))
            or not _strong(row, rules)
            or not finite(f.get("low20"))
            or f["close"] < f["low20"]
        ):
            continue
        score = row["trend_score"]
        label = f"Trend{rules.stock_period}"
        if rules is DUAL:
            quality = data.trends[20].get(code, {}).get("volatility_quality")
            if not (
                code.startswith(("688", "300", "301"))
                and f["history_count"] >= MIN_CLOSES
                and f["median_amount"] >= rules.amount
                and _clean(data, code, f)
                and finite(quality)
                and quality >= QUALITY
                and f["close"] > f["previous_high"]
            ):
                continue
            score += R2_WEIGHT * row["weighted_r2"]
            label += f" + {R2_WEIGHT:g} × R²"
        elif not (finite(f.get("ma200")) and f["liquidity"] >= rules.amount):
            continue
        candidates.append(_candidate(data, code, "stock", score, label))
    return sorted(candidates, key=_order)


def _funds(data, rules, positions, exits, force_on, park_on):
    candidates = []
    # A planned sale releases its group conditionally. The open checks actual survivors.
    groups = {
        PARK_GROUPS[c]
        for c, p in positions.items()
        if p["leg"] == "park"
        and not exits.get(c)
        and not p.get("pending_exit")
        and not stop_breached(p, data.features.get(c, {}))
    }
    for code in data.etfs:
        f = data.features.get(code, {})
        if code in positions or not f.get("valid") or not finite(f.get("atr")):
            continue
        if rules is DUAL and not _clean(data, code, f):
            continue
        if rules is ALL_MARKET and not f["liquidity"] >= rules.amount:
            continue
        if force_on:
            trend = data.trends[rules.etf_period].get(code, {})
            if (
                _strong(trend, rules)
                and f["close"] > f["ma200"]
                and f["mom126"] > 0
                and f["close"] > f["ema50"] > f["ema50_previous"]
                and f["force"] < 0
                and f["close"] < f["previous_close"]
                and finite(f["vol20"])
            ):
                score = f["mom126"] / max(f["vol20"], rules.vol_floor)
                candidates.append(_candidate(data, code, "force", score, "动量126 / 波动率"))
        elif park_on and code in PARK_GROUPS:
            row = data.rotation.get(code)
            if (
                row
                and not row["overheated"]
                and f["close"] > f["ma50"]
                and row["absolute_trend_eligible"]
                and 0 < row["ma20_ratio"] <= PARK_MAX
            ):
                candidates.append(_candidate(data, code, "park", row["composite_score"], "ETF 轮动综合分"))
    for item in sorted(candidates, key=_order):
        if item["leg"] == "park":
            group = PARK_GROUPS[item["code"]]
            if group in groups:
                continue
            groups.add(group)
        yield item


def decide_raw(spec, state, data):
    rules = DUAL if spec.family == "dual20" else ALL_MARKET
    score = data.require_context(20).get("score")
    b = data.features.get(data.benchmark, {})
    if not finite(score) or not b.get("valid") or not finite(b.get("ma200")) or not finite(b.get("mom126")):
        raise DataNotReady("等待日线自算市场分数和基准长期趋势")
    bear = b["close"] <= b["ma200"]
    force_on = not bear and b["mom126"] > 0
    stock_on = data.etf_regime == "RISK_ON" and score >= rules.entry
    park_on = rules is DUAL and not stock_on and bear
    weak = data.etf_regime != "RISK_ON" or score < rules.exit
    bad = state["macro_bad"] + 1 if weak else 0
    positions = state["positions"]
    exits = {}
    for code, pos in positions.items():
        f = data.features.get(code, {})
        reasons = exits[code] = []
        valid = f.get("valid")
        if pos["leg"] == "stock":
            if rules.weak_days > 1 and data.etf_regime == "RISK_OFF":
                reasons.append("ETF市场RISK_OFF，立即退出股票")
            elif bad >= rules.weak_days:
                duration = f"连续{rules.weak_days}日" if rules.weak_days > 1 else ""
                reasons.append(f"{duration}ETF非RISK_ON或市场分20低于{rules.exit}")
            if valid and finite(f.get("low20")) and f["close"] < f["low20"]:
                reasons.append("收盘跌破此前20日低点")
        elif pos["leg"] == "force":
            if not force_on:
                reasons.append("基准长期趋势过滤关闭")
            if valid and (f["force"] > 0 or f["close"] < f["ema50"]):
                reasons.append("ETF Force转正或跌破EMA50")
        else:
            row = data.rotation.get(code)
            if row and (row["ma20_ratio"] < 0 or row["overheated"]):
                reasons.append("防御ETF跌破MA20或过热")

    stocks = _stocks(data, rules, positions) if stock_on else []
    funds = list(_funds(data, rules, positions, exits, force_on, park_on)) if force_on or park_on else []
    return dict(
        candidates=stocks[:STOCK_LIMIT] + funds[:FUND_LIMIT],
        exits=exits,
        macro_bad=bad,
        breadth_bad=0,
        breadth=None,
        breadth_denominator=None,
        market=dict(
            score=score,
            regime=data.etf_regime,
            weak_days=bad,
            stock_on=stock_on,
            force_on=force_on,
            park_on=park_on,
            cash_only=not (stock_on or force_on or park_on),
            stock_candidates_total=len(stocks),
            fund_candidates_total=len(funds),
        ),
    )


def preempt(positions, exits, candidates, slots):
    """After ATR and pending sells: count stock demand only against otherwise live positions."""
    live = [code for code in positions if not exits[code]]
    demand = sum(item["leg"] == "stock" for item in candidates)
    needed = max(0, demand - (slots - len(live)))
    parks = sorted((positions[c]["opened_date"], c) for c in live if positions[c]["leg"] == "park")
    for _, code in parks[:needed]:
        exits[code].append("防御ETF让位给强势股票")


def describe(spec, capital):
    dual = spec.family == "dual20"
    r = DUAL if dual else ALL_MARKET
    if dual:
        research = "2026-12-14-cn-panel-dynamic-pool"
        reference = (
            "R2 DEV+VAL 锁定核心。STRICT 0bp 139.76% / −18.97%，STRICT 10bp 120.65% / −20.25%，"
            "ULTRA 10bp 92.54% / −20.25%。"
        )
        summary = "科创板和创业板突破昨高，优先选择平滑趋势。强市用回踩 ETF 补位，弱市可持防御 ETF。"
        pool = "双创（688、300、301）"
        stock = (
            f"至少 {MIN_CLOSES} 个有效收盘，20 日成交额中位数 ≥ {r.amount:,} 元。收盘突破昨高，"
            f"波动质量 ≥ {QUALITY}，按 Trend{r.stock_period} + {R2_WEIGHT:g} × 原始加权 R² 降序。"
            f"信号日最高涨幅须低于适用涨停比例减 {LIMIT_BUFFER:.1%}，ETF 无明确限制时不猜测。"
        )
        park = (
            f"股票开关关闭且基准 ≤ MA200 时，从 {len(PARK_GROUPS)} 只防御 ETF 中按轮动综合分降序选择，"
            f"预计留仓与排队风险组去重，开盘再按实际持仓复核。要求不过热、收盘 > MA50、绝对趋势合格、0 < MA20 乖离 ≤ {PARK_MAX:.0%}。"
        )
        extra_exit = "ETF 市场 RISK_OFF 当天即发出股票退出信号。防御 ETF 跌破 MA20、过热或需给股票让位时退出，先让最早建仓者。回踩 ETF 不让位。"
        sizing = (
            f"两空位同开盘实际买入两只股票，按排名分配现金 {TILT:.0%} / {1 - TILT:.0%}。其余按卖出后现金除以空位数。"
        )
    else:
        research = "2026-12-13-cn-highbeta-50cagr-30dd"
        reference = "R3 对照（2026-12-12 冻结数据）。STRICT 10bp 76.69% / −13.38%，Calmar 5.73。"
        summary = "全市场长周期趋势排名，股票优先，回踩 ETF 补位。基准长期趋势只限制 ETF，弱市不设防御仓。"
        pool = "全市场"
        stock = f"股票 MA200 有效，股票与 ETF 的 20 日平均成交额 ≥ {r.amount:,} 元。按 Trend{r.stock_period} 降序，无突破要求。"
        park = "基准 ≤ MA200 时仍按股票开关选股，无防御 ETF。"
        extra_exit = "基准跌破 MA200 不单独触发股票退出。股票开关未达到入场门槛时，已有股票仍按退出规则处理。"
        sizing = f"单笔取可用现金与开盘净值的 {1 / spec.slots:.0%} 中较小者。"
    metadata = dict(
        strategy_key=spec.key,
        name=spec.name,
        research_id=spec.source_id("CN"),
        research_round=research,
        research_url=f"https://data.ahri.cool/research/{research}/",
        category="平滑突破与ETF攻防" if dual else "长周期趋势轮动",
        direction="纯做多",
        cadence="收盘决策 · 次交易日开盘模拟成交",
        universe=f"冻结 cn_trend {pool} + cn_index_etf · 最多 {spec.slots} 仓",
        exposure=f"独立 {capital:,.0f} CNY · 不融资 · ATR{spec.atr:g}" + (f" / 防御 ATR{PARK_ATR:g}" if dual else ""),
        summary=summary,
    )
    sections = [
        (
            "entry",
            "进场条件",
            f"ETF 市场 RISK_ON 且市场分20 ≥ {r.entry} 时，股票须 Trend{r.stock_period} ≥ {r.trend}、"
            f"RS{r.stock_period} ≥ {r.rs}，收盘不低于此前20日低点。{stock}"
            "回踩 ETF 仅在基准与自身均高于 MA200 且126日收益为正时补位。收盘 > EMA50 > 五日前 EMA50，"
            f"ForceIndex2 < 0 且当日下跌，Trend{r.etf_period} ≥ {r.trend}、RS{r.etf_period} ≥ {r.rs}，"
            f"按126日收益 / max(20日年化波动率, {r.vol_floor:.2f}) 降序。{park}",
        ),
        (
            "exit",
            "退出条件",
            f"股票跌破此前20日低点，或连续 {r.weak_days} 日满足（ETF 非 RISK_ON 或市场分20 < {r.exit}）。"
            f"回踩 ETF 在 ForceIndex2 转正、跌破 EMA50 或基准长期过滤失效时退出。{extra_exit}",
        ),
        (
            "stop_loss",
            "止损条件",
            f"Wilder ATR14 × {spec.atr:g}"
            + (f"（防御 ETF × {PARK_ATR:g}）" if dual else "")
            + "。开盘价减信号日风险距离为初始线，收盘先检查旧线，再按最高收盘或买入价上移，跌破次开盘卖出。",
        ),
        ("take_profit", "止盈条件", "无固定止盈价，沿 ATR 跟踪线锁盈或按各分支退出条件离场。"),
        (
            "sizing",
            "仓位与风控",
            f"最多 {spec.slots} 仓，股票优先，同分按代码。{sizing}不再平衡存量，不设账户回撤熔断。",
        ),
        (
            "execution",
            "数据范围与成交口径",
            "仅用冻结池前复权日线自算，基准为 510300.SH - 沪深300ETF。次开盘先卖后买，"
            "涨跌停以开盘价代理，卖出受阻保留指令。允许碎股，费用、滑点为零。"
            f"每次冻结排名前 {STOCK_LIMIT} 只股票及前 {FUND_LIMIT} 只 ETF，仅在该范围内依次递补。",
        ),
        (
            "research",
            "调研来源与上线适配",
            f"{metadata['research_id']}，4.17 年研究参考（CAGR / 最大回撤）。{reference}"
            f"自 {spec.observation_start} 起独立空仓观察，270 日窗口预热。成分与成本口径可能不同，研究收益不计入模拟净值。",
        ),
    ]
    return dict(metadata=metadata, rules=[dict(key=k, label=label, text=t) for k, label, t in sections])
