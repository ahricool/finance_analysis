"""Frozen discovery identities; changing an economic rule requires a new version."""

from dataclasses import asdict, dataclass, replace
from datetime import date

INITIAL_CAPITAL = 1_000_000.0
VERSION = "1"


@dataclass(frozen=True)
class StrategyDefinition:
    key: str
    name: str
    markets: tuple[str, ...]
    family: str
    slots: int = 1
    atr: float = 0.0
    account_dd: float = 0.0
    cooldown: int = 0
    risk_engine: str = "20261021"
    breadth: bool = False
    breakout: bool = False
    raw_db: bool = False
    version: str = VERSION
    observation_start: date | None = None

    def source_id(self, market):
        if self.risk_engine == "20261226":
            from .orthogonal import IDS

            return IDS[self.family]
        if self.risk_engine == "20261222":
            return ROUND_IDS[self.family]
        return SOURCE_IDS[(self.key, market)] + ("_trend_periods_v2" if self.version == "2" else "")

    def describe(self, market):
        if self.raw_db:
            if self.risk_engine == "20261226":
                from .orthogonal import describe
            elif self.risk_engine == "20261222":
                from .round_rules import describe
            else:
                from .cn_raw import describe

            return dict(asdict(self), source_id=self.source_id(market), **describe(self, INITIAL_CAPITAL))
        regression = self.family == "regression" or (self.family == "breadth" and market == "US")
        hybrid = self.family == "hybrid" or (self.family == "breadth" and market == "CN")
        eff = parameters(self, market)
        source_id = self.source_id(market)
        market_label = "A股（CN）" if market == "CN" else "美股（US）"
        currency = "CNY" if market == "CN" else "USD"

        if self.family in {"trend_quality", "ma_market"}:
            research_round = "2026-10-23-fa-only"
            research_url = f"https://data.ahri.cool/research/2026-10-23-fa-only/{market.lower()}/"
        elif self.risk_engine == "20261020":
            research_round = "2026-10-20-annual / 2026-10-22-strategy-ranking"
            research_url = "https://data.ahri.cool/research/2026-10-22-strategy-ranking/"
        else:
            research_round = "2026-10-21-long-short / 2026-10-22-strategy-ranking"
            research_url = "https://data.ahri.cool/research/2026-10-21-long-short/"
        if self.version == "2":
            research_round += "（2026-11-04 升级 Trend 周期 v2）"

        category_map = {
            "ma": "均线趋势",
            "ma_market": "均线趋势 + 市场开关",
            "momentum": "月度动量轮动",
            "regression": "对数回归趋势",
            "hybrid": "股票 + ETF 双分支混合",
            "trend_quality": "趋势质量精选",
            "breadth": "股票/ETF 混合 + 市场广度" if market == "CN" else "回归趋势 + 市场广度",
        }
        category_key = "breadth" if self.breadth else self.family
        category = category_map.get(category_key, self.family)

        if self.family == "trend_quality":
            entry_text = (
                "仅股票池：Trend40 ≥ 55、RS40 ≥ 45、Path40 ≥ 65，且收盘 > MA20、MA20 > MA40、"
                "20日收益 > 0、40日加权回归斜率 > 0 四项趋势条件全部成立；"
                "市场门控要求 10 日市场分数 ≥ 60 才允许新增买入。按 Trend40 降序选取（同分按代码），无 ETF 补位。"
            )
            exit_text = (
                "每日盘后检查：1) 个股收盘跌破 MA20 触发次开盘退出；"
                "2) 10 日市场分数 < 35 触发全账户清仓（35 ≤ 分数 < 60 期间只持有不新增）。无固定持有期限。"
            )
            take_profit_text = (
                "不设固定目标价止盈；盈利仓位沿 MA20 趋势延续持有，直至收盘跌破 MA20 或 10 日市场分数 < 35 退出。"
            )
            summary = f"{market_label}单仓趋势质量策略：严格筛选高路径质量强势股，并用 Trend10 市场分数（≥60 开仓、<35 清仓）控制大盘风险。"
        elif regression:
            entry_text = (
                "仅股票池：126 日对数收盘 OLS 回归年化动量 × R² > 0、收盘 > MA100、"
                "126 日窗口内单日绝对涨跌幅 < 20%；按回归分降序选取，有空位每日可补仓。"
                "市场门控要求 ETF 市场状态非 RISK_OFF 才允许新增。"
            )
            exit_text = (
                "1) 每日盘后收盘 < MA100 触发次开盘退出；"
                "2) 每月最后一个交易日跌出合格排名前 5 触发月末排名退出（排名在市场门控前计算）；"
                "3) ETF 与 40 日 Trend 市场状态连续两日均为 RISK_OFF 时全账户清仓。"
            )
            take_profit_text = "不设固定目标价止盈；通过月末前 5 强动量轮动与跌破 MA100 趋势离场实现动态止盈。"
            summary = f"{market_label} 5 仓对数回归动量策略：按 126 日斜率 × R² 筛选平滑上升趋势股，结合月末排名轮动与双 RISK_OFF 清仓风控。"
        elif hybrid:
            entry_text = (
                "双分支共用 5 仓，股票优先、ETF 补位剩余槽位："
                "1) 股票分支：Trend40 ≥ 60、RS40 ≥ 50，且 ETF 市场与 10 日 Trend 市场均为 RISK_ON 时入场，按 Trend40 降序；"
                "2) ETF 分支：ForceIndex2 < 0 且当日下跌（短线回踩），EMA50 上行且收盘在 EMA50 与 MA200 上方、126 日收益 > 0、"
                "Trend20 ≥ 60、RS20 ≥ 50（冻结股票+ETF 横截面计算），且基准在 MA200 上方、126 日收益 > 0；按 126 日收益 / max(20日年化波动, 0.10) 降序。"
            )
            exit_text = (
                "1) 股票分支：收盘跌破此前 20 日最低价，或 10 日市场分数 < 60，或 ETF 非 RISK_ON 时次开盘退出；"
                "2) ETF 分支：ForceIndex2 转正、收盘 < EMA50 或基准长期趋势过滤失效时次开盘退出。"
            )
            take_profit_text = (
                "股票分支不设固定目标价止盈，由 20 日低点、ATR3 移动跟踪线与市场开关动态锁定趋势盈利；"
                "ETF 分支采用短线回踩反弹逻辑，ForceIndex2 转正即在次开盘获利离场。"
            )
            summary = f"{market_label}股票 + ETF 双分支混合策略：强市优先配置高分趋势股，弱/震荡空余槽位由多头回踩 ETF 补位，双分支统一配 ATR3 跟踪。"
        elif self.family == "momentum":
            entry_text = (
                "股票与 ETF 共同排名（排除 CTVA.US）：60 日收益 > 0、收盘 > MA200 且 126 日收益 > 0，按 60 日收益降序。"
                "仅每月最后一个交易日盘后允许生成新增买入计划，其余交易日不补仓。"
            )
            exit_text = (
                "1) 每日盘后检查：收盘跌破 MA50 或跌破 ATR 跟踪线触发次开盘退出；"
                "2) 月末排名退出：每月最后一个交易日跌出合格排名前 2 也触发退出，月内空仓不提前补入。"
            )
            take_profit_text = "不设固定目标价止盈；通过月末前 2 动量轮动、跌破 MA50 与 ATR3 跟踪线上移动态止盈。"
            summary = f"{market_label}单仓月度动量轮动策略：月末择最强 60 日动量标的入场，每日盘后沿 MA50 与 ATR3 跟踪保护利润。"
        else:
            entry_text = "股票与 ETF 共同排名（排除 CTVA.US）：收盘 > MA20 > MA50、收盘 > MA200 且 126 日收益 > 0，按 MA20/MA50 − 1 降序。"
            exit_text = "每日盘后收盘跌破 MA20 触发次开盘退出，无固定持有期限。"
            if eff.atr:
                take_profit_text = f"不设固定目标价止盈；沿 MA20 多头排列持续持有，直至收盘跌破 MA20 或 ATR{eff.atr:g} 移动跟踪线退出。"
            elif self.family == "ma_market":
                take_profit_text = (
                    "不设固定目标价止盈；沿 MA20 多头排列持续持有，直至收盘跌破 MA20 或 10 日市场分数 < 40 清仓退出。"
                )
            else:
                take_profit_text = "不设固定目标价止盈；沿 MA20 多头排列持续持有，直至收盘跌破 MA20 退出。"
            summary = (
                f"{market_label}单仓均线多头排列策略：在长期上升趋势中选取 MA20/MA50 扩张最强的标的持有至跌破 MA20。"
            )

        if self.family == "ma_market":
            entry_text += " 市场开关要求 10 日市场分数 ≥ 65 才允许新增买入（40 ≤ 分数 < 65 仅持有不新增）。"
            exit_text += " 10 日市场分数 < 40 时触发全账户清仓。"
            summary = f"{market_label}单仓均线趋势 + 市场开关策略：在均线多头排列基础上引入 Trend10 市场分数（≥65 开仓、<40 清仓）与账户回撤保护。"
        if self.breakout:
            entry_text += " 突破确认：股票先取原始前 40 候选，再筛选收盘 > 昨日最高价，列表外不递补；ETF 分支不变。"
            summary = f"{market_label}股票/ETF 混合突破策略：在混合双分支基础上，对股票候选额外要求收盘突破昨日最高价确认动能。"
        if self.breadth:
            entry_text += " 广度门控：合格股票站上各自 MA50 的比例 ≥ 40% 才允许新增买入（美股分母限标普 500 成分，A 股使用已同步 cn_trend 池）。"
            exit_text += " 广度清仓：MA50 广度连续两日 < 25% 时触发全账户清仓。"
            summary += " 叠加全市场 MA50 广度开关（≥40% 新增、连续两日 <25% 清仓）过滤系统性杀跌。"

        stop_parts: list[str] = []
        if eff.atr:
            stop_parts.append(
                f"个股 ATR 移动止损：ATR14 采用 Wilder 平滑，倍数 {eff.atr:g}。初始止损线 = 买入开盘价 − {eff.atr:g} × 信号日 ATR；"
                "此后仅单向上调（以买入价与持仓最高收盘为峰值）。收盘跌破此前止损线则次开盘退出，不做盘中止损。"
            )
        else:
            stop_parts.append("个股 ATR 止损：不设独立 ATR 硬止损（ATR0），个股风险由均线/通道退出及市场开关控制。")
        if eff.account_dd:
            trigger = "达到" if eff.risk_engine == "20261020" else "严格超过"
            reset = "首笔成功重新入场时" if eff.risk_engine == "20261020" else "暂停结束且空仓时"
            extra_20261023 = (
                "若卖出受阻拖过暂停期，完成清仓当日仍不买入，需待下一开盘已空仓后再恢复。"
                if eff.risk_engine == "20261023"
                else ""
            )
            stop_parts.append(
                f"账户回撤熔断：相对本轮峰值回撤{trigger}{eff.account_dd:.0%}时下一开盘全账户清仓；"
                f"从清仓计划首个开盘起暂停 {eff.cooldown} 个交易日开盘（未完成卖出持续等待），{reset}重置本轮峰值。{extra_20261023}"
                "账户风控峰值与全历史最大回撤峰值分别维护，阈值不保证最大回撤不超限。"
            )
        else:
            stop_parts.append("账户回撤熔断：无账户级 DD 强制冷静期。")

        sizing_text = (
            f"独立 {INITIAL_CAPITAL:,.0f} {currency} 模拟账户，最多 {self.slots} 仓，不融资不加杠杆、允许碎股；"
            f"单笔买入预算 = min(可用现金, 开盘账户净值 / {self.slots})，已有持仓不每日再平衡，同标的每日最多成交一笔。"
        )
        liq_scope = (
            "股票与 ETF 均适用 20 日平均成交额门槛（美股 500 万美元 / A 股 5,000 万元，缺成交额时以价格×成交量代理）。"
            if self.family in {"ma", "ma_market", "momentum"}
            else "股票 20 日平均成交额门槛：美股 500 万美元 / A 股 5,000 万元（缺成交额时以价格×成交量代理）。"
        )
        execution_text = (
            "只读已同步前复权日线。美股股票池为 us_trend（标普500/中盘400/纳指100并集），"
            "A股为 cn_trend（沪深300/中证500/1000/2000并集）；ETF 为当地指数 ETF 池，启动时冻结成分以便连续比较。"
            f"{liq_scope}"
            "T 日收盘冻结信号计划，T+1 盘后按原计划模拟 T+1 开盘价成交（先卖后买、绝不倒选），零手续费与滑点；"
            "A 股股票以开盘涨跌幅限制作为不可成交代理，ETF 不猜测涨跌幅类别；前复权尺度变化按持仓估值桥接换算。"
        )
        adaptation_parts = [
            f"研究代号：{source_id}（来源轮次：{research_round}，风控引擎：{self.risk_engine}，版本：v{self.version}）。",
        ]
        if self.observation_start:
            adaptation_parts.append(
                f"观察起点：不早于 {self.observation_start.isoformat()} 首个交易日空仓启动，历史日线仅作最多 270 交易日指标预热。"
            )
        else:
            adaptation_parts.append(
                "从模块统一启动日期空仓启动，历史日线仅作最多 270 交易日指标预热，不导入历史研究收益。"
            )
        if self.family in {"ma", "momentum"}:
            adaptation_parts.append(
                "仅依赖本地前复权日线指标，不读取 Trend/ETF 市场状态，不请求外部 API；沿用统一流动性过滤与原研究 CTVA.US 排除规则。"
            )
        elif self.family in {"trend_quality", "ma_market"}:
            adaptation_parts.append(
                "只读当日正式 Trend10 市场分数（A 股 trend_quality35 另读正式 Trend40 的 Trend/RS/Path/趋势条件），不依赖 ETF 市场开关，不请求外部 API；缺依赖则等待。"
            )
        elif regression:
            adaptation_parts.append(
                "复用同日正式 ETF 市场状态与 Trend40 市场状态（不计算 ETF 个股强度），缺依赖则等待；当前成分与历史冻结池可能有差异，不直接沿用历史 CAGR。"
            )
        else:
            adaptation_parts.append(
                "复用同日正式 ETF 市场状态、Trend10 市场状态与 Trend40 股票评分，ETF 20 日横截面强度在本轮共享计算；缺依赖则等待，不直接沿用历史 CAGR。"
            )
        if self.version == "2":
            if self.family == "ma_market":
                v2_detail = "原 Trend20 市场开关改用 Trend10"
            elif self.family == "trend_quality":
                v2_detail = "原 Trend20 市场开关改用 Trend10、原 Trend60 股票评分/条件改用 Trend40"
            elif regression:
                v2_detail = "原 Trend60 市场状态改用 Trend40"
            else:
                v2_detail = "原 Trend20 市场开关改用 Trend10、原 Trend60 股票评分改用 Trend40、原 ETF Trend40/RS40 改为独立 20 日横截面评分"
            adaptation_parts.append(f"Trend 周期 v2 调整：{v2_detail}；以独立版本空仓观察，不拼接旧版本净值。")

        rules = [
            {"key": "entry", "label": "进场条件", "text": entry_text},
            {"key": "exit", "label": "退出条件", "text": exit_text},
            {"key": "stop_loss", "label": "止损条件", "text": " ".join(stop_parts)},
            {"key": "take_profit", "label": "止盈条件", "text": take_profit_text},
            {"key": "sizing", "label": "仓位与风控", "text": sizing_text},
            {"key": "execution", "label": "数据范围与成交口径", "text": execution_text},
            {"key": "research", "label": "调研来源与上线适配", "text": " ".join(adaptation_parts)},
        ]

        cadence = (
            "月末最后一个交易日生成买入 · 每日盘后检查退出与次开盘成交"
            if self.family == "momentum"
            else "每日盘后收盘决策 · 次交易日开盘模拟成交"
        )
        universe = (
            f"{'cn_trend 冻结股票池' if market == 'CN' else 'us_trend 冻结股票池'}"
            f"{'（纯股票）' if self.family in {'trend_quality', 'regression'} or (self.family == 'breadth' and market == 'US') else ' + 指数 ETF 池'}"
            f" · 最多 {self.slots} 仓"
        )
        exposure = (
            f"初始 {INITIAL_CAPITAL:,.0f} {currency} · 最多 {self.slots} 仓（不融资）· "
            f"{f'ATR{eff.atr:g}' if eff.atr else '无 ATR'}"
            f"{f' · 账户 DD{eff.account_dd:.0%}/暂停{eff.cooldown}开盘' if eff.account_dd else ''}"
        )
        metadata = {
            "strategy_key": self.key,
            "name": self.name,
            "research_id": source_id,
            "research_round": research_round,
            "research_url": research_url,
            "category": category,
            "direction": "纯做多（Long Only）",
            "cadence": cadence,
            "universe": universe,
            "exposure": exposure,
            "summary": summary,
        }
        return dict(asdict(self), source_id=source_id, metadata=metadata, rules=rules)


STRATEGIES = (
    StrategyDefinition("ma_dd30", "均线20/50／1仓／DD30暂停7日／ATR0", ("US",), "ma", account_dd=0.30, cooldown=7),
    StrategyDefinition(
        "regression_dd20",
        "回归月度排名＋市场开关＋账户DD20／暂停20日",
        ("US",),
        "regression",
        slots=5,
        account_dd=0.20,
        cooldown=20,
        risk_engine="20261020",
    ),
    StrategyDefinition("ma_atr3", "均线排列20／1仓／ATR3", ("US",), "ma", atr=3),
    StrategyDefinition("momentum60", "动量60／1仓／ATR3", ("US",), "momentum", atr=3),
    StrategyDefinition("ma_dd25", "单仓MA20/50＋账户DD25／冷静5日", ("US",), "ma", account_dd=0.25, cooldown=5),
    StrategyDefinition(
        "hybrid_score60", "股票＋ETF／市场分数60退出", ("CN",), "hybrid", slots=5, atr=3, risk_engine="20261020"
    ),
    StrategyDefinition(
        "hybrid_breakout",
        "股票ETF共用资金／股票收盘突破昨高",
        ("CN",),
        "hybrid",
        slots=5,
        atr=3,
        risk_engine="20261020",
        breakout=True,
    ),
    StrategyDefinition(
        "breadth", "股票ETF/回归系统＋广度过滤", ("CN", "US"), "breadth", slots=5, risk_engine="20261020", breadth=True
    ),
    StrategyDefinition(
        "trend_quality35",
        "趋势质量筛选／市场分数低于35退出",
        ("CN",),
        "trend_quality",
        observation_start=date(2026, 10, 23),
    ),
    StrategyDefinition(
        "ma_market_dd30",
        "均线趋势＋市场开关／DD30暂停3日",
        ("US",),
        "ma_market",
        account_dd=0.30,
        cooldown=3,
        risk_engine="20261023",
        observation_start=date(2026, 10, 23),
    ),
    StrategyDefinition(
        "cn_dual20_r2_etf",
        "双创平滑突破＋双层ETF攻防",
        ("CN",),
        "dual20",
        slots=2,
        atr=3,
        risk_engine="20261214",
        raw_db=True,
        observation_start=date(2026, 12, 15),
    ),
    StrategyDefinition(
        "cn_allmarket_p60_n5",
        "全市场5仓长周期趋势轮动",
        ("CN",),
        "allmarket",
        slots=5,
        atr=3,
        risk_engine="20261213",
        raw_db=True,
        observation_start=date(2026, 12, 15),
    ),
)
# Economic input changes start independent states/curves; keep legacy rows untouched.
STRATEGIES = tuple(
    replace(spec, version="2", observation_start=date(2026, 11, 4))
    if spec.family in {"trend_quality", "ma_market", "hybrid", "regression", "breadth"}
    else spec
    for spec in STRATEGIES
)
HISTORICAL_STRATEGIES = STRATEGIES
ROUND_IDS = {
    "r9x4_fuse": "AA1_03_dual_6040_a20_mh8",
    "idio_beta_mh": "M2",
    "amihud_idio_60": "T1",
    "rvol_accel_idio_126": "Y3_7",
    "amihud_upvol_60": "AD1_6",
    "dual20_tilt": "H1_p5_b35_f1_B",
    "all20_bonus": "H2_s2_w65_b35_A",
    "largecap_s2": "H4_all_s2_B",
    "resid_reg": "Resid_reg_5",
    "ndx_p60_s4": "P60_ndx_4",
    "high52_reg": "High52_5",
    "allmarket": "CN1_v2_br40",
    "dual_s3": "CN2_dual20_s3_atr25",
    "core": "CN3_csi800_4f_soft97",
    "wheel": "CN4_etf_wheel_s2",
    "ndx": "US2_m3b_ndx100_p60_e2",
    "residual": "US3B_sp500_resid_j15",
    "quality": "US4_lowdbeta_pure",
}


def _raw(key, name, family, slots, **kwargs):
    return StrategyDefinition(
        key,
        name,
        (key[:2].upper(),),
        family,
        slots,
        risk_engine="20261222",
        raw_db=True,
        observation_start=date(2026, 12, 22),
        **kwargs,
    )


_ALLMARKET_V2 = _raw("cn_allmarket_p60_n5", "全市场长周期趋势轮动", "allmarket", 5, version="2", atr=3)
HISTORICAL_STRATEGIES += (
    _raw("cn_dual20_s3_atr25", "双创平滑突破与 ETF 防御", "dual_s3", 3, atr=2.5),
    _raw("cn_csi800_lowvol_core", "中证800低波核心", "core", 8),
    _raw("cn_etf_wheel_100m", "高流动 ETF 攻防轮动", "wheel", 2, atr=2.5),
    _raw("us_m3b_ndx100_p60", "纳指100四因子趋势", "ndx", 5, account_dd=0.18, cooldown=15),
    _raw("us_sp500_resid_mom", "标普500残差动量", "residual", 8, account_dd=0.20, cooldown=20),
    _raw("us_lowdbeta_quality", "标普500低下行贝塔品质", "quality", 8, account_dd=0.18, cooldown=15),
)


def _orthogonal(*args, **kwargs):
    return replace(_raw(*args, **kwargs), risk_engine="20261226", observation_start=date(2026, 12, 26))


ACTIVE_STRATEGIES = (
    _raw("cn_dual20_s2_tilt65", "双创20cm两仓偏权突破", "dual20_tilt", 2, atr=2.5),
    _ALLMARKET_V2,
    _raw("us_sp500_idio_beta_s4", "标普500特质波动与上行贝塔", "idio_beta_mh", 4, account_dd=0.18, cooldown=15),
    _raw("us_ndx_amihud_idio_s4", "纳指100非流动性与特质波动", "amihud_idio_60", 4, account_dd=0.18, cooldown=15),
    _orthogonal("cn_capitulation_mr_s2", "全市场短线超跌与隔夜吸筹回归", "capitulation_mr", 2),
    _orthogonal("cn_mainboard10_lowvol_s2", "纯主板10cm低波隔夜吸筹突破", "mainboard10_lowvol", 2, atr=1.8),
    _orthogonal("us_non_ndx_gap_drift_s3", "非纳指标普500跳空催化漂移", "non_ndx_gap_drift", 3,
                atr=4., account_dd=.24, cooldown=10),
    _orthogonal("us_non_ndx_pullback_barbell_s5", "非纳指标普500短线弹性回踩与宏观杠铃", "non_ndx_pullback_barbell", 5,
                atr=3., account_dd=.16, cooldown=10),
)
RETIRED = (
    _raw("cn_allmarket_20cm_bonus", "全市场双创加权两仓动量", "all20_bonus", 2, atr=3.0),
    _raw("cn_dual20_amihud_idio_s2", "双创非流动性与特质波动", "r9x4_fuse", 2, atr=2.0),
    _raw(
        "us_ndx_rvol_accel_idio_s4", "纳指100量能加速与特质动量", "rvol_accel_idio_126", 4, account_dd=0.18, cooldown=15
    ),
    _raw(
        "us_ndx_amihud_upvol_barbell_s4",
        "纳指100上行量与宏观ETF杠铃",
        "amihud_upvol_60",
        4,
        account_dd=0.18,
        cooldown=15,
    ),
    _raw("cn_largecap_s2_150m", "高流动大中盘两仓突破", "largecap_s2", 2, atr=2.5),
    next(s for s in STRATEGIES if s.key == "regression_dd20" and s.version == "2"),
    _raw("us_resid_reg_5", "美股残差回归趋势与避险停泊", "resid_reg", 5, account_dd=0.20, cooldown=15),
    _raw("us_ndx100_p60_s4", "纳指100四因子日频精选", "ndx_p60_s4", 4, account_dd=0.20, cooldown=15),
    _raw("us_high52w_reg_5", "美股52周新高回归趋势", "high52_reg", 5, account_dd=0.20, cooldown=15),
)
STRATEGIES = tuple(s for s in HISTORICAL_STRATEGIES if s.key != _ALLMARKET_V2.key) + tuple(
    s for s in (*ACTIVE_STRATEGIES, *RETIRED) if s.raw_db
)
SOURCE_IDS = {
    ("cn_dual20_r2_etf", "CN"): "M4_A_4_2",
    ("cn_allmarket_p60_n5", "CN"): "HIST_1020_CN2",
    ("trend_quality35", "CN"): "local60_t55_r45_p65_e60_x35_ma20_n1_a0",
    ("ma_market_dd30", "US"): "US_MA_p0_market_on_confirm0_dd0.3_c3_n1",
    ("ma_dd30", "US"): "US_local_f20_s50_long_n1_a0_dd0.3_c7",
    ("regression_dd20", "US"): "US_overlay_p60_ETFnotOFF_both_OFF_c2_a0.0_accountDD0.2_cool20",
    ("ma_atr3", "US"): "US_MARibbon_20_long_native_none_n1_a3",
    ("momentum60", "US"): "US_rot_Momentum_60_long_n1_b2_monthly_a3",
    ("ma_dd25", "US"): "US_risk_p0_dd0.25_cool5",
    ("hybrid_score60", "CN"): "CN_hyst_score60_ETFnotON_c1_DonchianLow20_a3.0_n5_ETF1",
    ("hybrid_breakout", "CN"): "cn_main_entry_stock_breakout",
    ("breadth", "CN"): "CN_hyst_score60_ETFnotON_c1_DonchianLow20_a3.0_n5_ETF1_BR_breadth50_e0.4_x0.25_c2_dd0.0",
    ("breadth", "US"): "US_overlay_p60_ETFnotOFF_both_OFF_c2_a0.0_BR_breadth50_e0.4_x0.25_c2_dd0.2",
}


def definition(key, market, definitions=STRATEGIES):
    return next((s for s in definitions if s.key == key and market in s.markets), None)


def parameters(spec, market):
    """The breadth family inherits different native parents in each market."""
    from dataclasses import replace

    if spec.family == "breadth":
        return replace(
            spec,
            family="hybrid" if market == "CN" else "regression",
            atr=3 if market == "CN" else 0,
            account_dd=0 if market == "CN" else 0.20,
            cooldown=0 if market == "CN" else 20,
        )
    return spec
