"""Code-owned crypto strategy presets, shared by Simulation, Demo and Live execution."""

import json
from pathlib import Path

from finance_analysis.crypto_strategy.dual_specs import ALPHA_SPEC, BETA_SPEC

INTERVAL_SECONDS = 5
SYMBOL = "ETHUSDT"

CORR_SWING = "fa_corr_swing_12h_1x"
TURTLE = "turtle_border_pyramid_1x"
DUAL_ALPHA_BETA = "fa_dual_alpha_beta_1x"

TRADFI = "tradfi_trend_recovery_4h_1x"
RESEARCH_ROUND = "2026-12-11-codex-fa-1to20x-refactor/v3"
_METRICS = json.loads(Path(__file__).with_name("research_v2.json").read_text())


def _preset(key, name, description, symbols, minutes):
    metrics = _METRICS[key]
    return {
        "name": name, "description": description, "declared_symbols": symbols,
        "backtest": 10 * metrics["fixed_1x_return_pct"],  # Fixed 1× profit on the legacy 1,000 USDT basis.
        "research": {
            **metrics, **{k: metrics[f"flexible_{k}"] for k in ("cagr_pct", "max_dd_pct", "sharpe", "calmar")},
            "scope": f"{name} · {len(symbols)} 个合约 · 15 分钟主回测",
            "eval_minutes": minutes, "asof_utc": "2026-12-09T07:00:00Z",
        },
    }


CATALOG = {
    DUAL_ALPHA_BETA: _preset(DUAL_ALPHA_BETA, "宏观双引擎", "各半资金的 Alpha 与 Beta 袖套按独立周期选仓。",
        ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XAUUSDT", "XAGUSDT", "CLUSDT",
         "QQQUSDT", "SPYUSDT", "EWYUSDT"), 480),
    CORR_SWING: _preset(CORR_SWING, "相关性波段 12h M02", "按多尺度趋势、相关性和风险预算选择最多四个合约。",
        ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "XAUUSDT", "XAGUSDT", "CLUSDT",
         "QQQUSDT", "SPYUSDT", "EWYUSDT", "NVDAUSDT", "MUUSDT", "SNDKUSDT", "SKHYNIXUSDT"), 720),
    TURTLE: _preset(TURTLE, "头部加密海龟金字塔", "20 日通道边缘试仓，顺势最多三个单元。",
        ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"), 1),
    TRADFI: _preset(TRADFI, "TradFi 跨周期趋势恢复", "每四小时检查顺趋势回踩恢复，按波动率分配最多两个席位。",
        ("XAUUSDT", "XAGUSDT", "CLUSDT", "QQQUSDT", "SPYUSDT", "EWYUSDT",
         "NVDAUSDT", "MUUSDT", "SNDKUSDT", "SKHYNIXUSDT"), 240),
}
# Full definitions also serve historical ledgers and already running Paper/Live periods.
ACTIVE_CATALOG = {key: CATALOG[key] for key in (DUAL_ALPHA_BETA, TRADFI)}


def require_selectable(strategy: str) -> None:
    if strategy not in ACTIVE_CATALOG:
        raise ValueError("该策略待验证或不可用，请先切换至可选策略")


_PRESET_OVERRIDES = {
    TRADFI: {
        "portfolio": True, "scope_symbol": "TradFi · Top-2", "eval_minutes": 240, "max_loss": "1000",
        "top_k": 2, "cluster_cap": 2, "max_gross_weight": 1.0, "max_slot_weight": .50,
        "target_port_vol": .40, "entry_th": .35, "hold_th": -.10, "incumbent_bonus": .20,
        "sl_r": "2", "t1_trig_r": "2.5", "t1_lock_r": ".35", "t2_trig_r": "3.8", "trail_r": "1.8",
        "require_hold_align": False, "risk_bounds": (.007, .13), "open_close_only": True, "cooldown_minutes": 240,
    },
    DUAL_ALPHA_BETA: {
        "portfolio": True,
        "scope_symbol": "原生合约 · 正交双引擎 50/50",
        "eval_minutes": 480,
        "universe_policy": "declared",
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
        "eval_minutes": 720, "universe_policy": "declared",
        "top_k": 4, "cluster_cap": 2, "w_macro": 0.45, "w_meso": 0.35,
        "w_cont": 0.24, "w_brk": 0.16, "w_flow": 0.10, "w_carry": 0.16,
        "entry_th": 0.40, "hold_th": -0.12, "incumbent_bonus": 0.27,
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
}


FLEX_GROSS_CAP = {DUAL_ALPHA_BETA: 3, CORR_SWING: 6, TURTLE: 2, TRADFI: 3}
RISK_BUDGET_SL = {DUAL_ALPHA_BETA: .34, CORR_SWING: .30, TURTLE: .24, TRADFI: .34}


def leverage_parameters(key):
    return {"risk_budget_sl": RISK_BUDGET_SL[key], "brake_start": .10 if key == TRADFI else .05,
            "brake_full": .25 if key == TRADFI else .22, "brake_floor": .25}


def config(key):
    return {
        "strategy_type": key,
        "declared_symbols": CATALOG[key]["declared_symbols"],
        "name": CATALOG[key]["name"],
        "direction": "BOTH",
        "adjust_mode": "B" if key in (DUAL_ALPHA_BETA, CORR_SWING) else "A",
        "leverage_parameters": leverage_parameters(key),
        **_PRESET_OVERRIDES[key],
    }


_IDENTITY = {
    DUAL_ALPHA_BETA: ("S1_DualAlphaBeta_50_50", "双袖套趋势"),
    CORR_SWING: ("M02_RealizedCorr_Only", "相关性风险预算波段"),
    TURTLE: ("B2_Channel_Pyramid", "通道突破"),
    TRADFI: ("TradFi_EMA72_Recovery_4h", "跨周期趋势恢复"),
}


def strategy_metadata(key):
    preset = CATALOG[key]
    cfg = config(key)
    symbols = preset["declared_symbols"]
    seats = ("Alpha 4 席 / Beta 3 席" if key == DUAL_ALPHA_BETA else
             "每合约最多 3 单元" if key == TURTLE else f"最多 {cfg['top_k']} 席")
    return {
        "strategy_key": key, "name": preset["name"], "research_id": _IDENTITY[key][0],
        "research_round": RESEARCH_ROUND, "research_url": None, "category": _IDENTITY[key][1],
        "direction": "多空双向", "cadence": "Alpha 8h / Beta 12h" if key == DUAL_ALPHA_BETA
        else f"每 {cfg['eval_minutes']} 分钟评估",
        "declared_symbols": symbols, "universe": f"{len(symbols)} 个声明合约，{seats}",
        "exposure": f"固定 1–10×；灵活 1–20×，组合灵活毛敞口上限 {FLEX_GROSS_CAP[key]}×。",
        "summary": preset["description"],
    }


def strategy_rules(key):
    cfg = config(key)
    if key == TURTLE:
        entry = "5 日与 15 日动量同向，分钟收盘接近 20 日通道边缘 0.5N 时试仓，每顺势 0.5N 可加一单元。"
        exit_rule = "触及通道保护价清仓。"
        stop = "Wilder 20 日 ATR 为 N，2N 保护与反向 10 日边界单向收紧。"
        profit = "随 10 日通道追踪盈利。"
        sizing = "每单位承担权益 0.75% 的 2N 风险，单合约基础保证金最多 35%，三个单元的杠杆乘数为 0.65、1.15、1.50。"
    else:
        stop = f"初始保护距离 {float(cfg['sl_r']):g}R。"
        profit = (f"浮盈 {float(cfg['t1_trig_r']):g}R 锁定 {float(cfg['t1_lock_r']):g}R，"
                  f"{float(cfg['t2_trig_r']):g}R 后按 {float(cfg['trail_r']):g}R 追踪。")
        if key == DUAL_ALPHA_BETA:
            alpha, beta = ALPHA_SPEC, BETA_SPEC
            entry = (f"Alpha 每 {alpha.eval_hours}h 综合 Carry、TSMOM、EWMAC、OFI，选前 {alpha.top_k}；"
                     f"Beta 每 {beta.eval_hours}h 综合 DualST、EWMAC、TSMOM、OFI，选前 {beta.top_k}。"
                     f"阈值 {alpha.entry_th:.2f} / {beta.entry_th:.2f}，同簇最多 {alpha.cluster_cap} 席。")
            exit_rule = f"持仓分低于各自阈值 {alpha.hold_th:.2f} / {beta.hold_th:.2f}、方向反转或排名淘汰时退出。"
            stop += "Alpha 用方向性半波动，Beta 用 Yang–Zhang 风险。"
            sizing = (f"两个等额袖套分别复利，单席上限 {alpha.max_slot_lev:.0%} / {beta.max_slot_lev:.0%}。"
                      "两袖套共享合约倍数，按各自的保护价、持仓成本与当前标记价取共同安全上限。")
        else:
            entry = ("12h 多尺度趋势结合回调恢复、压缩突破、订单流及资金费。" if key == CORR_SWING else
                     "对数 EMA24/120 确定方向，72h 波动归一化强度超过 0.20。前六小时曾在 EMA72 逆侧，现已收复且近三小时收益同向。")
            entry += f"入场阈值 {cfg['entry_th']:.2f}。"
            exit_rule = f"持仓方向得分低于 {cfg['hold_th']:.2f}、方向反转或排名淘汰时退出。"
            sizing = (f"最多 {cfg['top_k']} 席，同簇最多 {cfg['cluster_cap']} 席，单席最多 {cfg['max_slot_weight']:.0%}，"
                      f"目标波动率 {cfg['target_port_vol']:.0%}。")
            if key == TRADFI:
                stop += "风险单位为小时波动率乘 √24，限制在 0.7%–13%。"
        sizing += " A3_Core_Auto 以风险预算除以保护距离，再按确信度、方向共识、伸展程度与组合相关性调整。"
    policy = cfg["leverage_parameters"]
    sizing += f" 风险预算 {policy['risk_budget_sl']:.2f}。"
    sizing += ("模式 B 在决策时重新定档，目标名义仓位偏离现仓达到 15% 时调仓，带内仅核对杠杆。"
               if cfg["adjust_mode"] == "B" else "模式 A 在入场时定档。" if key == TRADFI else "模式 A 在入场及金字塔加仓时定档，风险预算乘以 7.2。")
    meta = strategy_metadata(key)
    rows = [
        ("entry", "进场条件", entry), ("exit", "退出条件", exit_rule),
        ("stop_loss", "止损条件", stop), ("take_profit", "止盈条件", profit),
        ("sizing", "仓位与风险控制", sizing + meta["exposure"]
         + f" 回撤从 {policy['brake_start']:.0%} 至 {policy['brake_full']:.0%} 时，倍数乘数线性降至 {policy['brake_floor']:.2f}。双倍止损距离和维持保证金共同限制倍数，个股最高 10×。"),
        ("execution", "执行口径", "模拟按基础保证金权重建仓。Demo / Live 可在持仓中直接调整杠杆，确认后加减仓；调低倍数前保证金不足时先减仓，平仓优先。保证金最多占权益 100%。"),
        ("research", "研究来源", f"{RESEARCH_ROUND} · {_IDENTITY[key][0]}。15 分钟主盘从 2026-01-01 至 2026-12-09 07:00 UTC，"
         "8 月起的 H2 承接原仓位；线上按实时成交、费用及账户档位执行。"),
    ]
    return [dict(key=k, label=label, text=text) for k, label, text in rows]


def decision_period_ms(cfg_or_key) -> int:
    cfg = config(cfg_or_key) if isinstance(cfg_or_key, str) else cfg_or_key
    return int(cfg["eval_minutes"]) * 60_000
