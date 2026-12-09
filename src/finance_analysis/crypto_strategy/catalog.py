"""Code-owned crypto strategy presets, shared by Simulation, Demo and Live execution."""

INTERVAL_SECONDS = 5
SYMBOL = "ETHUSDT"

CATALOG = {
    "fa_core_elite_1x": {
        "name": "FA 核心精选",
        "description": "全池分层 Top-3 · 4h 多尺度 Q̃(S,Ẽ,M,D) + 回踩/压缩突破 + 主动买盘/门控费率 + 24h-ATR 棘轮",
        "backtest": 429.97,
        "research": {
            "cagr_pct": 48.35,
            "max_dd_pct": 10.57,
            "sharpe": 2.07,
            "calmar": 4.57,
            "eval_minutes": 240,
            "scope": "全池 19 合约分层 Top-3（1.0× 无杠杆）",
        },
    },
    "fa_core_growth_155x": {
        "name": "FA 核心进取",
        "description": "共同可交易原生合约 Top-3 · 4h 多尺度 Q̃ + 回踩/压缩突破 + 主动买盘/门控费率 + 24h-ATR 棘轮",
        "backtest": None,
        "research": None,
    },
    "fa_strict_trigger_1h": {
        "name": "FA 顺势突破 1h",
        "description": "全池分层 Top-4 · 1h 评估 · 宏观 Q̃ 同向下强制要求受控回踩恢复或波动压缩/测试边界突破触发",
        "backtest": 302.50,
        "research": {
            "cagr_pct": 33.73,
            "max_dd_pct": 9.48,
            "sharpe": 1.67,
            "calmar": 3.56,
            "eval_minutes": 60,
            "scope": "全池 19 合约分层 Top-4（1.0× 超低回撤）",
        },
    },
}

CORR_SWING = "fa_corr_swing_12h_1x"
TURTLE = "turtle_border_pyramid_1x"
DUAL_ALPHA_BETA = "fa_dual_alpha_beta_1x"

CATALOG.update({
    DUAL_ALPHA_BETA: {
        "name": "FA 正交双引擎 1×",
        "description": "14 原生 1× 合约 · 50% Alpha(8h Carry-TSMOM-OFI+Sortino半波) + 50% Beta(12h DualST-EWMAC-OFI+YZ波)",
        "backtest": 956.00,
        "research": {
            "cagr_pct": 104.30,
            "max_dd_pct": 13.40,
            "sharpe": 2.13,
            "calmar": 7.78,
            "eval_minutes": 480,
            "scope": "FA14 原生 1× 正交双引擎（50% 8h Alpha + 50% 12h Beta）",
        },
    },
    CORR_SWING: {
        "name": "FA 相关性波段 12h",
        "description": "每 12 小时按相关性和风险预算选择最多四个合约",
        "backtest": None,
        "research": {
            "cagr_pct": 133.10, "max_dd_pct": 11.39, "sharpe": 3.16, "calmar": 11.69,
            "eval_minutes": 720, "scope": "FA19 相关性波段 Top-4",
        },
    },
    TURTLE: {
        "name": "海龟边界金字塔",
        "description": "按原生合约 20 日通道边界试仓，最多三个单元",
        "backtest": None,
        "research": {
            "cagr_pct": 56.20, "max_dd_pct": 21.29, "sharpe": 1.34, "calmar": 2.64,
            "eval_minutes": 1, "scope": "原生合约 20 日边界试仓",
        },
    },
})

SIMULATION_CATALOG = CATALOG

_PRESET_OVERRIDES = {
    DUAL_ALPHA_BETA: {
        "portfolio": True,
        "scope_symbol": "原生合约 · 正交双引擎 50/50",
        "eval_minutes": 480,
        "universe_policy": "primary14_1x",
        "top_k": 4,
        "cluster_cap": 2,
        "max_gross_weight": 1.0,
        "max_slot_weight": 0.52,
        "target_port_vol": 0.48,
        "sl_r": "3.00",
        "t1_trig_r": "3.20",
        "t1_lock_r": "0.35",
        "t2_trig_r": "4.80",
        "trail_r": "2.40",
        "max_ext_atr": 2.60,
        "max_funding_drag": 0.60,
        "open_close_only": True,
        "cooldown_minutes": 360,
        "max_loss": "1000",
    },
    CORR_SWING: {
        "portfolio": True, "scope_symbol": "多合约 Top-4",
        "eval_minutes": 720, "universe_policy": "all19_tiered",
        "top_k": 4, "cluster_cap": 2, "w_macro": 0.45, "w_meso": 0.35,
        "w_cont": 0.24, "w_brk": 0.16, "w_flow": 0.10, "w_carry": 0.16,
        "entry_th": 0.28, "hold_th": -0.12, "incumbent_bonus": 0.27,
        "max_gross_weight": 1.0, "max_slot_weight": 0.42, "target_port_vol": 0.40,
        "sl_r": "3.20", "t1_trig_r": "3.50", "t1_lock_r": "0.30",
        "t2_trig_r": "5.00", "trail_r": "2.80", "max_ext_atr": 2.50,
        "max_spread_bps": 10.0, "open_close_only": True,
        "cooldown_minutes": 360, "max_loss": "1000",
    },
    TURTLE: {
        "portfolio": True, "scope_symbol": "原生合约 · 最多 3 单元",
        "eval_minutes": 1, "max_loss": "1000",
    },
    "fa_core_elite_1x": {
        "portfolio": True,
        "scope_symbol": "多合约 Top-3",
        "eval_minutes": 240,
        "universe_policy": "all19_tiered",
        "top_k": 3,
        "cluster_cap": 2,
        "w_macro": 0.45,
        "w_meso": 0.35,
        "w_cont": 0.24,
        "w_brk": 0.16,
        "w_flow": 0.10,
        "w_carry": 0.16,
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.16,
        "max_gross_weight": 1.00,
        "max_slot_weight": 0.42,
        "target_port_vol": 0.28,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "max_spread_bps": 10.0,
        "open_close_only": True,
        "cooldown_minutes": 180,
        "require_trigger": False,
        "stop_pct": "8",
        "max_loss": "250",
    },
    "fa_core_growth_155x": {
        "portfolio": True,
        "scope_symbol": "原生合约 Top-3",
        "eval_minutes": 240,
        "universe_policy": "primary14_1x",
        "top_k": 3,
        "cluster_cap": 2,
        "w_macro": 0.45,
        "w_meso": 0.35,
        "w_cont": 0.24,
        "w_brk": 0.16,
        "w_flow": 0.10,
        "w_carry": 0.16,
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.16,
        "max_gross_weight": 1.0,
        "max_slot_weight": 0.55,
        "target_port_vol": 0.38,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "max_spread_bps": 10.0,
        "open_close_only": True,
        "cooldown_minutes": 180,
        "require_trigger": False,
        "stop_pct": "8",
        "max_loss": "300",
    },
    "fa_strict_trigger_1h": {
        "portfolio": True,
        "scope_symbol": "多合约 Top-4 (1h突破)",
        "eval_minutes": 60,
        "universe_policy": "all19_tiered",
        "top_k": 4,
        "cluster_cap": 2,
        "w_macro": 0.50,
        "w_meso": 0.35,
        "w_cont": 0.25,
        "w_brk": 0.25,
        "w_flow": 0.0,
        "w_carry": 0.0,
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.16,
        "max_gross_weight": 1.00,
        "max_slot_weight": 0.45,
        "target_port_vol": 0.30,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "max_spread_bps": 10.0,
        "open_close_only": True,
        "cooldown_minutes": 180,
        "require_trigger": True,
        "stop_pct": "8",
        "max_loss": "250",
    },
}


def config(key):
    return {
        "strategy_type": key,
        "name": SIMULATION_CATALOG[key]["name"],
        "direction": "BOTH",
        **_PRESET_OVERRIDES[key],
    }


_RESEARCH_LINEAGE = {
    "fa_core_elite_1x": {
        "research_id": "C4_FACore_Top3_Elite_Tiered_1x",
        "research_round": "2026-11-28-contract-1m-breakout-continuation",
        "research_url": "https://data.ahri.cool/research/2026-11-28-contract-1m-breakout-continuation/",
        "category": "多尺度跨资产趋势多因子",
        "summary": (
            "对应 2026-11-28 合约研究主冠军 C4（全 19 合约分层 1.0× 无杠杆）："
            "保留 FA 趋势质量算子并做 √N 路径效率修正，融合宏观/中观趋势、受控回踩与压缩突破、主动买盘和趋势门控资金费率，配 24h-ATR 两档棘轮止盈止损。"
        ),
        "research_note": (
            "离线研究 C4 全年净年化 +48.35%、最大回撤 10.57%、Sharpe 2.07、Calmar 4.57（单边 5bp + 历史资金费 + 1m 双向悲观棘轮）。"
            "线上模拟盘采用零手续费/零滑点盯市，Paper/Live 实盘受真实盘口点差、资金费与交易所最小名义约束。"
        ),
    },
    "fa_core_growth_155x": {
        "research_id": "D10_Top3_HighCalmar_Primary14_1.55x（线上收敛 1.0×）",
        "research_round": "2026-11-28-contract-1m-breakout-continuation",
        "research_url": "https://data.ahri.cool/research/2026-11-28-contract-1m-breakout-continuation/",
        "category": "原生合约多尺度趋势多因子",
        "summary": (
            "源自 2026-11-28 合约研究 D10（14 只原生 1× 合约执行版，排除 2×/3× 日度重置杠杆 ETF）；"
            "线上部署按无杠杆总敞口上限 1.00× 收敛，保留更高单槽上限与目标波动预算以聚焦强势原生趋势。"
        ),
        "research_note": (
            "原研究 D10（1.55×）全年净年化 +54.53%、最大回撤 15.09%、Calmar 3.61；因上线后已将总名义敞口上限收敛至 1.00× 无杠杆，"
            "旧 1.55× 研究回测净值不直接沿用，以实际前瞻模拟与 Paper/Live 表现为准。"
        ),
    },
    "fa_strict_trigger_1h": {
        "research_id": "B4_Macro_StrictTriggerOnly_1h",
        "research_round": "2026-11-28-contract-1m-breakout-continuation",
        "research_url": "https://data.ahri.cool/research/2026-11-28-contract-1m-breakout-continuation/",
        "category": "1h 严格形态触发顺势突破",
        "summary": (
            "对应 2026-11-28 合约研究超低回撤变体 B4：每 1 小时评估全池分层 Top-4，关闭资金流与费率因子，"
            "强制要求宏观同向下出现受控回踩恢复或波动压缩/边界突破触发才允许开仓，杜绝纯平滑漂移入场。"
        ),
        "research_note": (
            "离线研究 B4 全年净年化 +33.73%、最大回撤 9.48%、Sharpe 1.67、Calmar 3.56（10–11 月暴跌期回撤仅 4.8%）。"
            "适合追求更严入场纪律与更低回撤的观察场景。"
        ),
    },
    CORR_SWING: {
        "research_id": "M02_RealizedCorr_Only（基于 B1_AGY_Swing 12h 波段）",
        "research_round": "2026-11-30-futures-review-opt",
        "research_url": "https://data.ahri.cool/research/2026-11-30-futures-review-opt/",
        "category": "12h 实测相关性风险预算波段",
        "summary": (
            "对应 2026-11-30 二次复核锁定的单擎冠军 M02（在 AGY 12h 波段基线上引入 Man AHL 14 日实测有符号小时相关性定仓）："
            "低频 12h 选仓 + 仅开平仓减少磨损 + 宽幅 3.2R/5.0R 棘轮捕捉多日大波段，按组合真实相关性与策略回撤动态控制总敞口。"
        ),
        "research_note": (
            "离线研究 M02（1×、5% POV + 5bp 手续费 + 2bp 滑点）FA19 净年化 +133.10%、最大回撤 11.39%、Sharpe 3.16、Calmar 11.69，"
            "四币近五年 +13.94%、盲测新十合约 +14.79%、中位持仓 2.50 天；四面板全部跑赢原波段与 C4。"
        ),
    },
    DUAL_ALPHA_BETA: {
        "research_id": "S1_DualAlphaBeta_50_50（2026-12-09 旗舰无杠杆双引擎）",
        "research_round": "2026-12-09-fa19-high-cagr-1x",
        "research_url": "https://data.ahri.cool/research/2026-12-09-fa19-high-cagr-1x/",
        "category": "正交双引擎无杠杆 CTA（Sortino 半波 × Carry Alpha × DualST）",
        "summary": (
            "对应 2026-12-09 旗舰研究 S1_DualAlphaBeta_50_50：严格运行于 14 只原生 1× 合约（剔除 5 只 2×/3× 杠杆 ETF），"
            "由 50% Engine Alpha（8h Carry-Net + TSMOM + EWMAC + Taker OFI + Sortino 方向性不利半波动率定仓）"
            "与 50% Engine Beta（12h 三尺度 Dual-SuperTrend + EWMAC + TSMOM + OFI + 周末安全 Yang-Zhang 波动率）"
            "双独立子账户净额合成，配合 14 日实证带符号相关性矩阵、60% 逆风资金费硬门禁及 1m/5s 两段式利润棘轮。"
        ),
        "research_note": (
            "离线 1m 精确研究（按 FA Paper 实测 4bp/NVDA 2.5bp + 1.5bp 滑点 + 毫秒资金费，10 切点零泄露通过）："
            "FA19 全年净年化 +104.3%、最大回撤 13.4%（<15% FA 熔断线）、Sharpe 2.13、Calmar 7.78"
            "（封印 OOS 09–11 +189.3%，全新 12 月 9 天实赚 +6.62% vs FA Paper -5.05%）；"
            "加密 4 币 5 年净年化 +56.0%（封印 OOS 25–26 +60.4% 反超 DEV，2020–26 连续 7/7 年全正）。"
            "注意盲测 NEW10 低波震荡池仅 +1.4%、单分钟 5% POV 深度受限时需配合拆单且纯加密 5 年回撤达 33.5%。"
        ),
    },
    TURTLE: {
        "research_id": "B2_Channel_Pyramid（20/10 日边界试仓金字塔）",
        "research_round": "2026-11-30-agy-futures-lab / 2026-11-30-futures-review-opt",
        "research_url": "https://data.ahri.cool/research/2026-11-30-agy-futures-lab/",
        "category": "经典通道边界突破与顺势金字塔",
        "summary": (
            "对应 2026-11-30 研究的 B2 边界试仓·顺势加仓策略：仅做 14 只原生 1× 合约，以 20 日 Wilder ATR(N) 与 20/10 日 Donchian 通道为骨架，"
            "按分钟闭合价贴近 20 日边界试仓、每顺向推进 0.5N 金字塔加仓至多 3 单元，单向收紧 2N/10 日通道止损。"
        ),
        "research_note": (
            "离线研究 B2（1×、5% POV + 5bp + 2bp）FA19 净年化 +56.20%、最大回撤 21.29%；"
            "四币近五年净年化 +44.41%、最大回撤 40.09%（累计 +506.4%，中位持仓 10.5–11.5 天），"
            "长趋势爆发力强但回撤显著高于 M02/C4。"
        ),
    },
}


def _cadence_label(eval_minutes: int) -> str:
    if eval_minutes == 1:
        return "每 1 分钟闭合 K 线检测 · 每 5 秒止损盯市"
    if eval_minutes % 60 == 0:
        return f"每 {eval_minutes // 60} 小时整点评估选仓 · 每 5 秒止损/棘轮盯市"
    return f"每 {eval_minutes} 分钟评估选仓 · 每 5 秒止损/棘轮盯市"


def _universe_label(key: str, cfg: dict) -> str:
    if key == DUAL_ALPHA_BETA:
        return "14 只共同可交易原生 1× 合约（排除 2×/3× 杠杆 ETF）· 50% Alpha Top-4 + 50% Beta Top-3（单簇≤2）"
    if key == TURTLE:
        return "14 只共同可交易原生 1× 合约（排除杠杆 ETF）· 单标的最多 3 单元"
    policy = cfg.get("universe_policy", "all19_tiered")
    top_k = cfg.get("top_k", 3)
    cluster_cap = cfg.get("cluster_cap", 2)
    if policy == "primary14_1x":
        return f"14 只共同可交易原生 1× 合约（排除 2×/3× 杠杆 ETF）· Top-{top_k}（单簇≤{cluster_cap}）"
    return f"全 19 共同可交易合约分层（5 只 2×/3× 杠杆 ETF 降权）· Top-{top_k}（单簇≤{cluster_cap}）"


def strategy_metadata(key: str) -> dict:
    """Return complete user-facing identity, research lineage, and trading metadata for a crypto strategy."""
    preset = SIMULATION_CATALOG[key]
    cfg = config(key)
    lineage = _RESEARCH_LINEAGE[key]
    if key == DUAL_ALPHA_BETA:
        exposure = "总敞口上限 1.00×（双子账户各 50% 独立无杠杆）· Alpha 单槽≤48%/目标波 50% · Beta 单槽≤52%/目标波 46%"
    elif key == TURTLE:
        exposure = "总名义敞口上限 1.00×（无杠杆）· 单合约上限 35% · 每单元风险 0.75% 权益 / 2N"
    else:
        gross = float(cfg.get("max_gross_weight", 1.0))
        slot = float(cfg.get("max_slot_weight", 0.45)) * 100
        vol = float(cfg.get("target_port_vol", 0.30)) * 100
        exposure = f"总敞口上限 {gross:.2f}×（无杠杆）· 单槽上限 {slot:.0f}% · 目标年化波动 {vol:.0f}%"
    cadence = (
        "Alpha 每 8 小时（00/08/16 UTC）· Beta 每 12 小时（00/12 UTC）评估 · 每 5 秒止损/棘轮盯市"
        if key == DUAL_ALPHA_BETA
        else _cadence_label(int(cfg["eval_minutes"]))
    )
    return {
        "strategy_key": key,
        "name": preset["name"],
        "research_id": lineage["research_id"],
        "research_round": lineage["research_round"],
        "research_url": lineage["research_url"],
        "category": lineage["category"],
        "direction": "多空双向（双袖套净额单向执行）" if key == DUAL_ALPHA_BETA else "多空双向（单向净仓）",
        "cadence": cadence,
        "universe": _universe_label(key, cfg),
        "exposure": exposure,
        "summary": lineage["summary"],
    }


def strategy_rules(key: str) -> list[dict]:
    """Return structured strategy rules (entry, exit, stop-loss, take-profit, sizing, execution, research)."""
    cfg = config(key)
    lineage = _RESEARCH_LINEAGE[key]
    if key == DUAL_ALPHA_BETA:
        return [
            {
                "key": "entry",
                "label": "进场条件",
                "text": (
                    "仅交易 14 只原生 1× 合约（强制剔除 SOXL/SOXS/KORU/SKHY/SNXX 5 只杠杆 ETF，1h 序列先做因果拆合股连续化）。"
                    "双独立子账户各占 50% 初始资金："
                    "1) 子账户 Alpha（每 8h：00/08/16 UTC）：score = 0.40×TSMOM(3/7/14/30d) + 0.25×EWMAC(24~768h) + 0.25×Taker_OFI + 0.25×Net_Carry_Sharpe，"
                    "新开仓需 |score| ≥ 0.26、|价格−EMA48|/ATR24 ≤ 2.60、且顺向年化资金费逆风支出 ≤ 60%（硬门禁），按 |score|+(老仓+0.24) 选 Top-4；"
                    "2) 子账户 Beta（每 12h：00/12 UTC）：score = 0.38×DualST(2.0/2.8/3.5 ATR) + 0.32×EWMAC + 0.15×TSMOM + 0.25×Taker_OFI（空头×0.90），"
                    "新开仓需 |score| ≥ 0.30 且 |价格−EMA48|/ATR24 ≤ 2.60，按 |score|+(老仓+0.26) 选 Top-3。"
                ),
            },
            {
                "key": "exit",
                "label": "退出条件",
                "text": (
                    "1) 信号衰减滞后退出（TREND_EXIT）：Alpha 在 8h 窗内 side×hold_score < −0.10、Beta 在 12h 窗内 side×hold_score < −0.12 时平仓；"
                    "2) 反向信号平仓（OPPOSITE_SIGNAL）与跨资产排名换槽淘汰；"
                    "3) 仅开平仓模式（open_close_only=True）+ 逐标的 qty_revision 追踪：单袖套退出等真实模型仓位变动（哪怕仅 2% 净值）一律如实跟随执行，而未变动的同向持仓不受价格/资金费漂移误下单；"
                    "4) 合约移出共同可交易池（UNIVERSE_EXIT）且存在真实成交分钟时自动平仓；"
                    "5) 模拟盘累计亏损达 1,000 USDT（MAX_LOSS）全平停机；Paper/Live 另受 15% 回撤熔断强平约束。"
                ),
            },
            {
                "key": "stop_loss",
                "label": "止损条件",
                "text": (
                    "每个子账户独立维护开仓价、风险单位 R（Alpha 用 7d Sortino 不利半波 r_down/r_up，Beta 用周末安全 Yang-Zhang r_yz）与 3.00×R 初始硬止损（INITIAL_STOP）。"
                    "1m 闭合回放严格先用分钟起点止损判触再推进高低点与下一分钟止损，5 秒实时监视仅前向生效绝不回看；止损后该子账户单标的进入 6 小时冷却期。"
                    "休市/零成交分钟不触发模拟开平或止损。Paper/Live 同步挂载交易所 reduce-only STOP_MARKET 保护单（双子账户同向叠加时挂更宽保护价防止单袖套止损误清另一袖套）。"
                ),
            },
            {
                "key": "take_profit",
                "label": "止盈与锁盈条件",
                "text": (
                    "不设固定目标止盈，各子账户独立执行两段式 24h-ATR 利润棘轮（仅单向收紧）："
                    "1) 阶段一保本锁利（RATCHET_LOCK）：浮盈峰值 ≥ +3.20 R 时，止损上移锁住 +0.35 R；"
                    "2) 阶段二移动追踪（RATCHET_TRAIL）：浮盈峰值 ≥ +4.80 R 时，激活 2.40 R 峰值追踪止盈；"
                    "3) 抛物线高潮收紧：按最新已闭合 1h K 线计算 |价格−EMA48|/ATR24 > 3.20 时，追踪距离自动收窄 30%（至 1.68 R）。"
                ),
            },
            {
                "key": "sizing",
                "label": "仓位与风险控制",
                "text": (
                    "严格限定 14 只研究白名单原生 1× 合约与 6 资产簇（加密 / 贵金属 / 原油 / NVDA·MU·SNDK·QQQ / SKHYNIX / SPCX·ANT），单资产簇最多 2 席；两子账户各自限制总名义 ≤ 1.00×（合并入场 ≤ 1.00× 无杠杆）。"
                    "Alpha 采用 Sortino 方向性不利半波动率（做多按 r_down、做空按 r_up，单槽 ≤48%、目标年化波 50%、不设 5% 过早降仓）；"
                    "Beta 采用周末安全 Yang-Zhang 波动率（单槽 ≤52%、目标年化波 46%、回撤 >5% 起线性降仓至最低 25%）；"
                    "两侧均叠加 14 日实证带符号小时相关性矩阵（0.65 实证 + 0.35×0.45 先验）并同步计入研究口径 4bp（NVDA 2.5bp）手续费 + 1.5bp 滑点与按时间幂等资金费结算，保证子账户与统一账本严格守恒。"
                ),
            },
            {
                "key": "execution",
                "label": "调仓节奏与执行口径",
                "text": (
                    "后台异步任务独立维护 1,000 根 1h K 线（含 Taker 主动买量，核验最新闭合小时 bar 真实返回，不接受空/陈旧 HTTP 200）与分页 14 日历史资金费（含标记价与延迟补取），不阻塞 5 秒主循环。"
                    "严格按因果顺序执行：边界前分钟与应付资金费（按分钟向下取整，先于同分钟开仓）→ 00/08/16 UTC（Alpha）与 00/12 UTC（Beta）边界成交开盘价换仓（当前分钟 forming 已有成交可即时执行，否则待首分钟闭合确认；按研究等比门槛与原研究标的顺序开仓）→ 开仓当分钟及后续分钟/活跃 5 秒实时监控；等待新信号时照常正向保护已持仓（若边界后已触发保护平仓则跳过本轮调仓，绝不冻结风控或倒流重入）。"
                    "Paper/Live 遵循统一单向净仓、逐标的 qty_revision 防漂移（仅完全成交推进版本，未成交保留有效期内重试）、2% 报价偏离保护、100% 保证金上限与 reduce-only 保护单同步。"
                ),
            },
            {
                "key": "research",
                "label": "调研来源与线上适配",
                "text": (
                    f"研究代号：{lineage['research_id']}（轮次：{lineage['research_round']}）。"
                    f"{lineage['research_note']}"
                ),
            },
        ]
    if key == TURTLE:
        return [
            {
                "key": "entry",
                "label": "进场条件",
                "text": (
                    "1) 仅限 14 只原生 1× 合约（排除 2×/3× 杠杆 ETF），需具备至少 20 个连续有效 UTC 闭合日线；"
                    "2) 方向过滤：昨日收盘同时高于其 5 日前和 15 日前收盘（近 5 日、15 日收益同向）才允许做多，同时低于两者才允许做空；"
                    "3) 边界试仓：1 分钟闭合价首次进入 20 日 Donchian 通道前缘（做多 ≥ 20日高点 − 0.5N，做空 ≤ 20日低点 + 0.5N，N 为 20 日 Wilder ATR）时开第 1 单元；"
                    "4) 顺势加仓：持仓后每当 1m 收盘价较上次成交价顺向推进 ≥ 0.5N，可加仓 1 单元，单标的最多 3 单元。"
                ),
            },
            {
                "key": "exit",
                "label": "退出条件",
                "text": (
                    "无定时轮换或时间止损；完全由动态通道保护止损线驱动退出（CHANNEL_STOP）。"
                    "实时报价触及或穿透保护线立即全仓平仓，并在当前分钟内禁止同标的重复进场。"
                    "模拟账户已实现或含浮亏的累计亏损达到亏损上限（1000 USDT）时全部平仓停机；"
                    "Paper/Live 实盘另受账户级回撤超 15% 强制熔断全仓平仓约束。"
                ),
            },
            {
                "key": "stop_loss",
                "label": "止损条件",
                "text": (
                    "建仓及每次加仓均设置保护止损价 = 成交价逆向 2N 与 10 日 Donchian 反向通道（做多取 10 日低点、做空取 10 日高点）中更紧者；"
                    "每个 UTC 新交易日与每次加仓后，保护止损线仅向有利方向单向收紧，绝不放宽。"
                    "每 5 秒按实时报价检查触价，Paper/Live 同步维护交易所 reduce-only 条件保护单。"
                ),
            },
            {
                "key": "take_profit",
                "label": "止盈条件",
                "text": (
                    "不设固定目标价止盈，通过 10 日 Donchian 反向通道逐日向盈利方向上移/下移实现趋势追踪止盈，"
                    "让单边大行情充分奔跑并保留金字塔盈利。"
                ),
            },
            {
                "key": "sizing",
                "label": "仓位与风险控制",
                "text": (
                    "每单元目标名义 = min(账户权益 × 0.75% × 现价 / (2N), 账户权益 × 35% − 当前已持有名义, 账户权益 − 组合总名义)；"
                    "单笔名义低于 15 USDT 不开仓。总名义敞口上限 1.00×（无杠杆），单合约累计名义上限 35%。"
                    "交易所杠杆滑块（1–10×）仅影响保证金占用，不放大策略目标仓位比例。"
                ),
            },
            {
                "key": "execution",
                "label": "调仓节奏与执行口径",
                "text": (
                    "每日 UTC 00:00 基于闭合日线刷新通道与 ATR(N)，每分钟闭合 K 线评估进场/加仓信号，每 5 秒按实时行情监控通道止损。"
                    "模拟盘按 1,000 USDT 初始权益、零手续费/零滑点/零资金费记账；Paper/Live 按实际账户权益折算数量并以市价单与 reduce-only 保护单执行。"
                ),
            },
            {
                "key": "research",
                "label": "调研来源与线上适配",
                "text": (
                    f"研究代号：{lineage['research_id']}（轮次：{lineage['research_round']}）。"
                    f"{lineage['research_note']}"
                ),
            },
        ]

    eval_h = int(cfg["eval_minutes"]) // 60 if int(cfg["eval_minutes"]) % 60 == 0 else None
    eval_text = f"每 {eval_h} 小时" if eval_h else f"每 {cfg['eval_minutes']} 分钟"
    w_mac = cfg.get("w_macro", 0.45)
    w_mes = cfg.get("w_meso", 0.35)
    w_cnt = cfg.get("w_cont", 0.24)
    w_brk = cfg.get("w_brk", 0.16)
    w_flw = cfg.get("w_flow", 0.10)
    w_cry = cfg.get("w_carry", 0.16)
    entry_th = float(cfg.get("entry_th", 0.30))
    hold_th = float(cfg.get("hold_th", -0.08))
    inc_bonus = float(cfg.get("incumbent_bonus", 0.06))
    max_ext = float(cfg.get("max_ext_atr", 2.40))
    max_spread = float(cfg.get("max_spread_bps", 10.0))
    cooldown = int(cfg.get("cooldown_minutes", 0))
    req_trig = bool(cfg.get("require_trigger", False))
    top_k = int(cfg.get("top_k", 3))
    cluster_cap = int(cfg.get("cluster_cap", 2))
    max_gross = float(cfg.get("max_gross_weight", 1.0))
    max_slot = float(cfg.get("max_slot_weight", 0.45)) * 100
    target_vol = float(cfg.get("target_port_vol", 0.30)) * 100
    sl_r = cfg.get("sl_r", "2.30")
    t1_trig = cfg.get("t1_trig_r", "2.15")
    t1_lock = cfg.get("t1_lock_r", "0.35")
    t2_trig = cfg.get("t2_trig_r", "3.65")
    trail_r = cfg.get("trail_r", "1.55")
    stop_pct = cfg.get("stop_pct")
    max_loss = cfg.get("max_loss", "250")
    policy = cfg.get("universe_policy", "all19_tiered")
    is_swing = key == CORR_SWING

    flow_desc = (
        "关闭资金流与资金费率项（w_flow=0, w_carry=0），专注价格趋势与形态触发"
        if (w_flw == 0 and w_cry == 0)
        else f"含主动买盘权重 {w_flw:.2f} 与双向趋势门控资金费率权重 {w_cry:.2f}（强趋势下过滤逆势费率陷阱）"
    )
    if req_trig:
        trigger_desc = (
            "强制要求受控回踩恢复或压缩/边界突破同向触发（aligned_cont > 0.03 或 aligned_brk > 0.03），纯平滑漂移禁止入场；"
        )
    elif is_swing:
        trigger_desc = f"回踩恢复（权重 {w_cnt:.2f}，带符号直接计入入场分）与同向压缩突破（权重 {w_brk:.2f}）作为触发项；"
    else:
        trigger_desc = f"回踩恢复（权重 {w_cnt:.2f}）与压缩突破（权重 {w_brk:.2f}）作为同向加分项；"
    cooldown_desc = f"单标的止损平仓后冷却 {cooldown} 分钟内不重开；" if cooldown > 0 else "同一评估窗口内触发保护止损的标的本窗不再重进；"
    wrapper_desc = (
        "仅限 14 只原生 1× 合约，禁用 5 只 2×/3× 杠杆 ETF；"
        if policy == "primary14_1x"
        else "全 19 合约分层：5 只 2×/3× 杠杆 ETF 入场扣分 −0.14、持仓方向性扣分 −0.10（加速劣势退出）、仓位与单槽上限按倍数降权且配对标的互斥；"
    )
    stop_cap_desc = f"，并以单笔最大止损比例 {stop_pct}% 作为止损价硬上限（模拟盘与交易所保护单统一收紧至两者更紧者）" if stop_pct else ""
    open_close_desc = (
        "采用仅开平仓模式（持有期内不因权重小幅波动频繁加减仓，大幅降低换手磨损）；"
        if is_swing or cfg.get("open_close_only")
        else "评估窗内若目标仓位偏离超过阈值则自动调仓加减仓（REBALANCE_TRIM / ADD）；"
    )
    corr_sizing_desc = (
        "使用 Man AHL 14 日实测有符号小时收益率相关性矩阵动态估算组合波动（φ ∈ [0.35, 0.98] 并与先验融合），"
        "当策略回撤 > 4% 时线性缩减目标波动（最低至 35%），市场强信号占比 < 15% 时额外压降总敞口至 65%。"
        if is_swing
        else (
            "采用反波动率风险平价（按 24h 风险单位与 0.55×独立+0.45×同向相关性先验）分配权重，"
            "当策略回撤 > 4% 时线性缩减目标波动（最低至 35%），市场强信号占比 < 15% 或强信号合约不足 2 个（全池 ≥ 4 标的）时总敞口压降至 65%。"
        )
    )

    return [
        {
            "key": "entry",
            "label": "进场条件",
            "text": (
                f"{eval_text}闭合窗口计算多尺度 √N 修正趋势质量分（纯日线宏观权重 {w_mac:.2f}、1h 中观权重 {w_mes:.2f}，含横截面相对强弱混合，{flow_desc}）。"
                f"{trigger_desc}"
                f"新开仓需满足 |entry_score| ≥ {entry_th:.2f}、|hold_score| ≥ {max(0.14, hold_th + 0.08):.2f} 且两者同向；"
                f"严禁追高（中观延伸 < {max_ext:.2f} ATR 且微观延伸 < {max_ext + 0.40:.2f} ATR），盘口点差 ≤ {max_spread:.0f} bps；"
                f"{wrapper_desc}{cooldown_desc}"
                f"反手开仓需反向 |entry_score| ≥ {entry_th + 0.08:.2f}。老仓享有 +{inc_bonus:.2f} 滞后留仓加分。"
            ),
        },
        {
            "key": "exit",
            "label": "退出条件",
            "text": (
                f"1) 趋势转弱退出（TREND_EXIT）：{eval_text}评估窗口内持仓方向评分跌破负滞后带（side × hold_score < {hold_th:.2f}）平仓；"
                f"2) 反向信号平仓（OPPOSITE_SIGNAL）：反向 entry_score ≥ {entry_th + 0.08:.2f} 时先平原仓再反手；"
                f"3) 排名挤出：若候选更强且超过 Top-{top_k} / 单簇≤{cluster_cap} 席位限制，则平出弱势老仓；"
                f"4) {open_close_desc}"
                f"5) 合约池移出（UNIVERSE_EXIT）：标的移出共同可交易目录时自动平仓，不留僵尸仓；"
                f"6) 亏损上限（MAX_LOSS）：模拟账户已实现或含浮亏达到 {max_loss} USDT 时全部平仓停机；"
                "Paper/Live 实盘另受账户级最高点回撤超 15% 强制熔断全仓平仓并关闭总开关约束。"
            ),
        },
        {
            "key": "stop_loss",
            "label": "止损条件",
            "text": (
                f"以开仓时 24h 混合波动单位 R（1h-ATR×√24 与 14 日日线真实波幅 50/50 混合并截断至 [1.2%, 12%]）为基准，"
                f"设置初始硬止损为 {sl_r} × R（INITIAL_STOP）{stop_cap_desc}。"
                "每 5 秒按实时报价盯市检查，触价立即平仓；Paper/Live 同步在交易所挂单维护独立 reduce-only STOP_MARKET 保护单，并在止损收紧 ≥ 0.2% 且距标记价安全缓冲 ≥ 0.15% 时自动撤旧挂新。"
            ),
        },
        {
            "key": "take_profit",
            "label": "止盈与锁盈条件",
            "text": (
                f"不设固定目标价止盈，采用两档 24h-ATR 棘轮动态锁盈与移动止盈（仅向有利方向单向收紧，每 5 秒检查）："
                f"1) 1 档锁盈（RATCHET_LOCK）：浮盈达到 +{t1_trig} R 时，保护止损上移锁住 +{t1_lock} R；"
                f"2) 2 档峰值追踪（RATCHET_TRAIL）：浮盈达到 +{t2_trig} R 时，切换为相对持仓最高/最低峰值回撤 {trail_r} R 移动止盈；"
                "3) 高潮收紧：当合约中观延伸 ≥ 3.2 ATR 出现加速高潮时，2 档追踪距自动收窄至 0.70 × trail_r 以防利润回吐。"
            ),
        },
        {
            "key": "sizing",
            "label": "仓位与风险控制",
            "text": (
                f"最多同时持有 Top-{top_k} 合约，同一相关性资产簇最多 {cluster_cap} 席，关联配对标的互斥；"
                f"总名义敞口上限 {max_gross:.2f}×（无杠杆）、单槽上限 {max_slot:.0f}%、目标年化波动 {target_vol:.0f}%。"
                f"{corr_sizing_desc}"
                "交易所杠杆滑块（1–10×）仅控制保证金占用，不改变策略目标仓位占比；Paper/Live 开启自动交易强制要求空仓且无未成交挂单。"
            ),
        },
        {
            "key": "execution",
            "label": "调仓节奏与执行口径",
            "text": (
                f"{eval_text}整点后等待 15 秒确保 1m K 线闭合，并在 15–180 秒窗口内完成组合评估，将目标权重原子写入 PostgreSQL；每 5 秒轮询报价驱动止损与棘轮。"
                "模拟盘初始权益 1,000 USDT、零手续费/滑点/资金费；Paper/Live 按本账户实时权益比例下单，受最小名义、2% 报价偏离保护及交易所规则约束。"
            ),
        },
        {
            "key": "research",
            "label": "调研来源与线上适配",
            "text": (
                f"研究代号：{lineage['research_id']}（轮次：{lineage['research_round']}）。"
                f"{lineage['research_note']}"
            ),
        },
    ]


def decision_period_ms(cfg_or_key) -> int:
    cfg = config(cfg_or_key) if isinstance(cfg_or_key, str) else cfg_or_key
    return int(cfg["eval_minutes"]) * 60_000
