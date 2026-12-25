"""Rule projection for the locked daily strategies."""

from finance_analysis.factors.evolution import formula
from . import evolution as evo
from . import cn_raw as cn
from . import us_raw as us

ROUND = "2026-12-22-high-cagr-factors"
RESEARCH_URL = f"https://data.ahri.cool/research/{ROUND}/"


def describe(spec, capital):
    family = spec.family
    market = spec.markets[0]
    source = spec.source_id(market)
    cadence = "每日收盘"
    stop = "无固定价格止损，按退出规则离场。"
    sizing = f"等权，单笔不超过开盘净值的 {1 / spec.slots:.2%}，不调整留仓。"
    if family in evo.US:
        policy = evo.US[family]
        pool = "us_daily_sync 内的 " + ("us_sp500" if policy.sp500 else "us_nasdaq100")
        cadence = "每日收盘补仓，月末复核"
        gate = (
            "指数ETF广度≥42%、前3只20日平均涨幅>2%、标普500站上MA150"
            if policy.lead
            else "纳指100站上MA150、标普500站上MA200、趋势池广度≥35%"
        )
        entry = (
            f"{gate}。在 us_daily_sync 股票中按 {formula(family)} 排名。池内收盘高于MA50和MA100，"
            "MA200有效，ADV20≥500万美元，126日最差单日收益>−25%，60日收益为正，候选前30。"
        )
        stop = "跌破MA100" if policy.lead else "跌破含当日最高收盘减4倍当日ATR14"
        stop += f"。账户周期回撤达{spec.account_dd:.0%}清仓，清空起暂停{spec.cooldown}个交易日。"
        weak = "ETF广度<35%且纳指100低于MA100" if policy.lead else "趋势池广度<40%且纳指100低于MA150"
        exit_rule = (
            f"连续两日满足以下任一条件时退出，{weak}，或标普500低于MA200且趋势池广度<40%。"
            f"月末跌出前{evo.KEEP}或敞口超过目标{evo.TRIM:.0%}时分别退出落榜股或最弱股。"
        )
        tilt = f"乘排名权重{evo.TILT}" if policy.tilt else "无排名倾斜"
        boost = "强市" if policy.sp500 else "强市且历史回撤≤8%"
        sizing = (
            f"ATR占比中位数除以个股ATR占比，截断0.55–1.45，{tilt}，含空位归一。"
            f"前20期账户年化波动目标{policy.target:.0%}，{boost}取消波动限制。强市为广度≥60%且标普500高于MA200。"
            f"历史回撤超过8%按CPPI降仓，底线回撤{evo.FLOOR:.0%}，最低25%。"
        )
        if family == evo.BARBELL:
            pool += " + macro_core"
            entry += f"无股票机会且空仓时从宏观ETF中选择MA100、MA200上方且20日上涨的60日动量第一名，最多{evo.PARK_CAP:.0%}，受目标限制。"
            exit_rule += f"股票恢复即退出停泊，否则满{evo.PARK_HOLD}日后检查MA100及20日动量。"
        else:
            sizing += "闲置资金保留现金。"
    elif family == evo.AA:
        pool = "cn_daily_sync 双创 688/300/301 + cn_index_etf"
        entry = (
            f"市场20≥60，ETF为RISK_ON，广度≥35%。各腿ADV20≥1亿元，排除159565.SZ - 名称暂缺。"
            f"股票站上MA20、突破昨高、20日涨幅为正、不低于前20日低点、波动质量≥40。流动性池排名 {formula(family)}。"
            "关闸且基准不高于MA200时按轮动分同组去重停泊。"
        )
        sizing = f"两只股票同时开仓按{evo.CN_TILT:.0%}/{1 - evo.CN_TILT:.0%}分现金，其他单笔为开盘净值一半。"
        exit_rule = (
            f"股票满{evo.HOLD}日、破前20日低点、广度<25%、ETF风险关闭或连续两日非强市或市场20低于55时退出。"
            "停泊满5日检查过热及MA20，股票需求优先。"
        )
    elif family in cn.ENTRY_BREADTH:
        dual = family == "dual_s3" or family in cn.BREAKOUT
        r = cn.BREAKOUT.get(family, cn.CAPACITY if dual else cn.ALL_MARKET)
        pool = "cn_daily_sync" if family in ("dual20_tilt", "all20_bonus", "allmarket") else "cn_trend"
        if family in ("dual_s3", "dual20_tilt"):
            pool += " 双创 688/300/301"
        pool += " + cn_index_etf"
        entry = (
            f"股票与回踩 ETF 均要求全市场合格股站上 MA50 比例 ≥ {cn.ENTRY_BREADTH[family]:.0%}，"
            f"广度分母须 MA200 有效、ADV20 ≥ {cn.ALL_MARKET.amount:,} 元。各分支 ADV20 ≥ {r.amount:,} 元。"
            f"ETF 为 RISK_ON 且 Market20 ≥ {r.entry} 时，股票 Trend{r.stock_period} ≥ {r.trend}、"
            f"RS{r.stock_period} ≥ {r.rs}，收盘不低于前20日最低价。"
        )
        exit_rule = f"股票跌破前20日低点或连续 {r.weak_days} 日 ETF 非 RISK_ON 或 Market20 < {r.exit}。"
        if family in cn.TILTED:
            sizing = f"同时买入两只股票按 {cn.TILT:.0%}/{1 - cn.TILT:.0%} 分配现金，其余按空位平分。"
        if family == "all20_bonus":
            entry += f"双创 688/300/301 排序加 {cn.BONUS:g} 分。"
        if dual:
            median = f"成交额20日中位数 ≥ {r.min_med:,} 元，" if r.min_med else ""
            entry += (
                f"股票至少 {cn.MIN_CLOSES} 根日线，{median}VQ20 ≥ {cn.QUALITY}，收盘突破昨高，"
                f"按 Trend{r.stock_period} + {r.r2_weight:g}×加权R² 排序。最高价距涨停超过 {cn.LIMIT_BUFFER:.1%}。"
                f"市场开关关闭且基准 ≤ MA200 时从 {len(cn.PARK_GROUPS)} 只防御 ETF 按轮动分、风险组去重停泊，"
                f"高于 MA50、绝对趋势合格、不过热且 MA20 乖离在 (0,{cn.PARK_MAX:.0%}]。"
            )
            exit_rule += "股票遇 RISK_OFF 立即退出。"
            if family == "dual_s3":
                exit_rule += f"连续两日广度 < {cn.DUAL_EXIT_BREADTH:.0%} 退出股票。"
            else:
                entry += "各分支 ADV20 只用已报成交额，开盘买卖均按研究涨跌幅边界预留 0.3 个百分点。"
                exit_rule += f"广度仅限制入场。防御仓持有满 {cn.PARK_MIN_HOLD[family]} 个交易日后，"
            exit_rule += "防御 ETF 过热或跌破 MA20 退出。止损和为股票让位不受持有期限制。"
        else:
            entry += "股票需 MA200 有效，按 Trend60 降序。连续两日广度低于25%退出股票。"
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
        research = family in us.HIGH_CAGR
        universe = "us_nasdaq100" if family in us.WEEKLY_REVIEW else "us_trend" if research else "us_sp500"
        pool = universe + " + 黄金、长期美债、投资级公司债 ETF"
        cadence = "每日补仓，月末复核"
        if family in us.WEEKLY_REVIEW:
            cadence = "周末补仓与复核，每日检查退出" if family == "ndx" else "每日补仓，每周最后一个交易日复核"
        ma200 = "个股 MA200 有效即可" if family == "high52_reg" else "个股收盘高于 MA200"
        ma100 = "不低于" if family == "ndx" else "高于"
        entry = f"基准高于 MA200，ADV20 ≥ ${p.adv:,}，126日最大绝对涨跌幅 < {p.jump:.0%}，{ma200}，收盘{ma100} MA100。"
        if research:
            entry += "趋势池排除 CTVA.US - 科迪华 和 VIX.US - 波动率指数。"
        entry += {
            "ndx_p60_s4": (
                "在 us_trend 内先取趋势、相对强度、加权R²、路径质量的60日百分秩之和 × 100 得 P60，"
                "再选纳指100成分。按 75% × (P60 / 400) + 25% × 趋势池正向 ATR14 占比百分秩排序。"
            ),
            "resid_reg": (
                "126日动量和残差动量均为正。按 75% × 残差动量百分秩 + 25% × 126日回归趋势百分秩排序，"
                "两项均在入场筛选前按 us_trend 独立排名。"
            ),
            "high52_reg": "126日回归趋势为正。按 (收盘价 / 252日最高价) × 126日回归趋势 × 路径质量 / 100 排序。",
            "ndx": "剔除 CTVA.US - 科迪华。按全池趋势、相对强度、加权R²、路径质量60日百分秩等权求和。",
            "residual": "60日年化波动 > 5%，126日动量和残差分均为正。按126日累计对数收益扣除基准贝塔贡献后乘价格趋势R²，贝塔限制在0至2。",
            "quality": "126日涨幅 > 5%，60日涨幅为正。负下行贝塔、Sortino、趋势R² 的126日百分秩按35%、40%、25%加权。",
        }[family]
        park_gate = "基准低于 MA200 或暂停买股时" if research else "基准未站上 MA200 时"
        entry += (
            f"{park_gate}，无股票且现金超过净值 15%，选最多 {us.PARK_SLOTS} 只收盘 > {us.PARK_ENTRY}×MA50、"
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
        elif research:
            sizing += "不设相关性限制。"
        if p.target:
            sizing += f"按 {p.target:.0%} / 基准20日年化波动缩放至45%–100%。"
    if spec.atr:
        entry += (
            "基准与标的均高于MA200且126日涨幅为正时可补回踩ETF，Trend40≥60、RS≥50，"
            "站上上行EMA50，Force2为负且当日下跌，按126日动量除以20日年化波动率（下限10%）排序。"
        )
        exit_rule += "回踩仓在基准失效、Force2转正或跌破EMA50时退出。"
        stop = f"初始及最高收盘跟踪 {spec.atr:g} × ATR14，先检查旧线，只向上移动。"
        if family in cn.BREAKOUT:
            stop += f"防御 ETF 使用 {cn.PARK_ATR:g} × ATR14。"
        if family == evo.AA:
            stop += f"回踩 ETF 同样使用 {cn.PARK_ATR:g} × ATR14。"
        for threshold, m in cn.MFE.get(family, ()):
            stop += f"主仓峰值盈利 ≥ {threshold:.0%} 后收紧至 {m:g} 倍。"
    historical = family in ("dual_s3", "core", "wheel", "ndx", "residual", "quality")
    source_round = "2026-12-21-three-markets-4x3" if historical else ROUND
    if family in (*evo.US, evo.AA):
        source_round = "2026-12-22-evolution-3markets"
    audited = family in (*evo.US, evo.AA, "dual20_tilt", "all20_bonus") or (
        family == "allmarket" and spec.version == "2"
    )
    execution = "按研究手数，单边10bp。" if audited else "允许碎股，零费用。"
    metadata = dict(
        strategy_key=spec.key,
        name=spec.name,
        research_id=source,
        research_round=source_round,
        research_url=RESEARCH_URL.replace(ROUND, source_round),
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
        ("execution", "执行口径", cadence + "。收盘信号，次开盘先卖后买。" + execution),
        (
            "research",
            "研究与适配",
            f"{source} · 自 {spec.observation_start} 独立空仓观察。"
            + (
                "模拟按日线同步池更新成分，收盘计划在次日执行前保持不变。研究静态成分存在幸存者偏差，已见样本不构成盲测。"
                if audited
                else "策略规则与审计原型一致。静态成分存在幸存者偏差，2026 年为回顾性研究。研究单边成本 10bp，模拟零费用。"
                if family in us.HIGH_CAGR or family in cn.BREAKOUT
                else "冻结范围及成本可能与研究不同。"
            ),
        ),
    ]
    return dict(metadata=metadata, rules=[dict(key=k, label=l, text=t) for k, l, t in sections])
