"""Rule projection for the locked daily strategies."""

from . import cn_raw as cn
from . import us_raw as us

ROUND = "2026-12-21-three-markets-4x3"
RESEARCH_URL = f"https://data.ahri.cool/research/{ROUND}/"


def describe(spec, capital):
    family = spec.family
    market = spec.markets[0]
    source = spec.source_id(market)
    cadence = "每日收盘"
    stop = "无固定价格止损，按退出规则离场。"
    sizing = f"等权，单笔不超过开盘净值的 {1/spec.slots:.2%}，不调整留仓。"
    if family in cn.ENTRY_BREADTH:
        dual = family == "dual_s3"
        r = cn.CAPACITY if dual else cn.ALL_MARKET
        pool = ("双创 688/300/301" if dual else "cn_trend") + " + cn_index_etf"
        entry = (
            f"股票与回踩 ETF 均要求全市场合格股站上 MA50 比例 ≥ {cn.ENTRY_BREADTH[family]:.0%}，"
            f"广度分母须 MA200 有效、ADV20 ≥ {cn.ALL_MARKET.amount:,} 元。各分支 ADV20 ≥ {r.amount:,} 元。"
            f"ETF 为 RISK_ON 且 Market20 ≥ {r.entry} 时，股票 Trend{r.stock_period} ≥ {r.trend}、"
            f"RS ≥ {r.rs}，收盘不低于前20日最低价。"
        )
        exit_rule = f"股票跌破前20日低点或连续 {r.weak_days} 日 ETF 非 RISK_ON 或 Market20 < {r.exit}。"
        if dual:
            entry += (
                f"至少 {cn.MIN_CLOSES} 根日线，成交额20日中位数 ≥ {r.amount:,}，VQ20 ≥ {cn.QUALITY}，突破昨高，"
                f"按 Trend40 + {cn.R2_WEIGHT:g}×加权R² 排序。最高价距涨停超过 {cn.LIMIT_BUFFER:.1%}。"
                f"市场开关关闭且基准 ≤ MA200 时从 {len(cn.PARK_GROUPS)} 只防御 ETF 按轮动分、风险组去重停泊，"
                f"高于 MA50、绝对趋势合格、不过热且 MA20 乖离在 (0,{cn.PARK_MAX:.0%}]。"
            )
            exit_rule += (
                f"股票遇 RISK_OFF 或连续两日广度 < {cn.DUAL_EXIT_BREADTH:.0%} 退出。防御仓过热、"
                "跌破 MA20 或给股票让位时退出。"
            )
        else:
            entry += "股票需 MA200 有效，按 Trend60 降序。"
    elif family in cn.RANK_EXIT:
        days, keep = cn.RANK_EXIT[family]
        entry = f"ADV20 ≥ {cn.CAPACITY.amount:,} 元。"
        exit_rule = f"持有满 {days} 个交易日后跌出前 {keep} 名。"
        if family == "core":
            pool = "cn_csi300 ∪ cn_csi500"
            entry += (
                "无市场开关。收盘高于 MA200，至少10只合格股。按负60日最大单日收益、负ATR14占比的百分位之和，"
                "加隔夜与日内收益差10日均值和60日动量各半权百分位排序。"
            )
            exit_rule += f"或收盘低于 {cn.SOFT:g} × MA200，无最低持有期限制。"
        else:
            pool = "cn_index_etf"
            entry += (
                f"站上 MA20 与 MA50、20日涨幅为正、不过热且乖离 ≤ {cn.PARK_MAX:.0%}。"
                f"Market20 ≥ {cn.CAPACITY.entry} 且非 RISK_OFF 时按 50% Trend40 + 35% 轮动分 + {cn.R2_WEIGHT:g}×R²。"
                f"其余时段限 {len(cn.DEFENSIVE)} 只防御 ETF，绝对趋势合格，趋势与轮动等权，RISK_OFF 需 R² ≥ {cn.DEF_R2}。"
            )
            exit_rule += "或过热、跌破前20日低点、弱市退出非防御主仓。"
    else:
        p = us.POLICIES[family]
        weekly = family == "ndx"
        pool = ("us_nasdaq100" if weekly else "us_sp500") + " + 黄金、长期美债、投资级公司债 ETF"
        cadence = "周末补仓与复核，每日检查退出" if weekly else "每日补仓，月末复核"
        entry = (
            f"基准高于 MA200，ADV20 ≥ ${p.adv:,}，126日最大绝对涨跌幅 < {p.jump:.0%}，收盘高于 MA200，"
            + ("不低于" if weekly else "高于")
            + " MA100。"
        )
        entry += {
            "ndx": "剔除 CTVA.US - 科迪华。按全池趋势、相对强度、加权R²、路径质量60日百分秩等权求和。",
            "residual": "60日年化波动 > 5%，126日动量和残差分均为正。按126日累计对数收益扣除基准贝塔贡献后乘价格趋势R²，贝塔限制在0至2。",
            "quality": "126日涨幅 > 5%，60日涨幅为正。负下行贝塔、Sortino、趋势R² 的126日百分秩按35%、40%、25%加权。",
        }[family]
        entry += (
            f"基准未站上 MA200 且无股票时，选最多 {us.PARK_SLOTS} 只收盘 > {us.PARK_ENTRY}×MA50、"
            f"60日涨幅 > 1% 的避险 ETF，按动量波动比排序，等分 {us.PARK_DEPLOY:.0%} 现金。"
        )
        exit_rule = (
            f"基准连续两日低于 MA200，或股票连续 {p.confirm} 日低于 MA100，或复核跌出前 {p.keep}。"
            f"避险仓低于 {us.PARK_EXIT}×MA50 或恢复股票补仓时退出。"
        )
        stop = f"股票账户回撤 ≥ {spec.account_dd:.0%} 清股票并暂停买股 {spec.cooldown} 个交易日。"
        sizing = f"新仓按 ATR14 占比中位数除以各自占比，限 0.55–1.45 后连同空位归一化，单仓 ≤ {p.cap:.0%}。"
        if p.corr < 1:
            sizing += f"留仓及同批标的60日收益相关性 > {p.corr} 时跳过。"
        if p.target:
            sizing += f"按 {p.target:.0%} / 基准20日年化波动缩放至45%–100%。"
    if spec.atr:
        entry += (
            "基准与标的均高于MA200且126日涨幅为正时可补回踩ETF，Trend40≥60、RS≥50，"
            "站上上行EMA50，Force2为负且当日下跌，按126日动量除以20日年化波动率（下限10%）排序。"
        )
        exit_rule += "回踩仓在基准失效、Force2转正或跌破EMA50时退出。"
        stop = f"初始及最高收盘跟踪 {spec.atr:g} × ATR14，先检查旧线，只向上移动。"
        for threshold, m in cn.MFE.get(family, ()):
            stop += f"主仓峰值盈利 ≥ {threshold:.0%} 后收紧至 {m:g} 倍。"
    metadata = dict(
        strategy_key=spec.key,
        name=spec.name,
        research_id=source,
        research_round=ROUND,
        research_url=RESEARCH_URL,
        category=spec.name,
        direction="纯做多",
        cadence=cadence,
        universe=f"{pool} · {spec.slots} 仓",
        exposure=f"{capital:,.0f} {'CNY' if market == 'CN' else 'USD'} · 不融资 · 最多 {spec.slots} 仓",
        summary=entry,
    )
    sections = [
        ("entry", "进场条件", entry),
        ("exit", "退出条件", exit_rule),
        ("stop_loss", "止损条件", stop),
        (
            "take_profit",
            "止盈条件",
            "无固定止盈，按跟踪线或退出规则离场。" if spec.atr else "无固定止盈，按趋势与排名退出。",
        ),
        ("sizing", "仓位与风控", sizing),
        ("execution", "执行口径", cadence + "。收盘信号，次开盘先卖后买，允许碎股，零费用。"),
        (
            "research",
            "研究与适配",
            f"{source} · 自 {spec.observation_start} 独立空仓观察，冻结范围及成本可能与研究不同。",
        ),
    ]
    return dict(metadata=metadata, rules=[dict(key=k, label=l, text=t) for k, l, t in sections])
