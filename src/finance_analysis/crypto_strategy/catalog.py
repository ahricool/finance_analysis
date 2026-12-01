"""Code-owned crypto strategy presets, shared by Simulation, Demo and Live observation."""

INTERVAL_SECONDS = 5
SYMBOL = "ETHUSDT"

CATALOG = {
    "fa_core_elite_1x": {
        "name": "FA 核心精选 1x",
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
        "name": "FA 核心进取 1.55x",
        "description": "14 原生合约 Top-3 · 4h 多尺度 Q̃ + 回踩/压缩突破 + 主动买盘/门控费率 + 24h-ATR 棘轮（1.55× 目标波动）",
        "backtest": 480.80,
        "research": {
            "cagr_pct": 54.53,
            "max_dd_pct": 15.09,
            "sharpe": 1.85,
            "calmar": 3.61,
            "eval_minutes": 240,
            "scope": "14 原生 1x 合约 Top-3（1.55× 进取）",
        },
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

# Only the simulation runner exposes these portfolio models. Exchange selectors use CATALOG.
SIMULATION_CATALOG = {
    **CATALOG,
    CORR_SWING: {
        "name": "FA 相关性波段 12h · 1x",
        "research": {
            "cagr_pct": 133.10, "max_dd_pct": 11.39, "sharpe": 3.16, "calmar": 11.69,
            "eval_minutes": 720, "scope": "FA19 相关性波段 Top-4",
        },
    },
    TURTLE: {
        "name": "海龟边界金字塔 · 1x",
        "research": {
            "cagr_pct": 56.20, "max_dd_pct": 21.29, "sharpe": 1.34, "calmar": 2.64,
            "eval_minutes": 1, "scope": "原生合约 20 日边界试仓",
        },
    },
}

_PRESET_OVERRIDES = {
    CORR_SWING: {
        "portfolio": True, "scope_symbol": "多合约 Top-4 (1.0x)",
        "eval_minutes": 720, "universe_policy": "all19_tiered",
        "top_k": 4, "cluster_cap": 2, "w_macro": 0.45, "w_meso": 0.35,
        "w_cont": 0.24, "w_brk": 0.16, "w_flow": 0.10, "w_carry": 0.16,
        "entry_th": 0.28, "hold_th": -0.12, "incumbent_bonus": 0.27,
        "max_gross_leverage": 1.0, "max_slot_leverage": 0.42, "target_port_vol": 0.40,
        "sl_r": "3.20", "t1_trig_r": "3.50", "t1_lock_r": "0.30",
        "t2_trig_r": "5.00", "trail_r": "2.80", "max_ext_atr": 2.50,
        "cooldown_minutes": 360, "max_loss": "1000",
    },
    TURTLE: {
        "portfolio": True, "scope_symbol": "原生合约 · 最多 3 单元",
        "eval_minutes": 1, "max_loss": "1000",
    },
    "fa_core_elite_1x": {
        "portfolio": True,
        "scope_symbol": "多合约 Top-3 (1.0x)",
        "eval_minutes": 240,
        "universe_policy": "all19_tiered",
        "top_k": 3,
        "cluster_cap": 2,
        "w_macro": 0.46,
        "w_meso": 0.34,
        "w_cont": 0.24,
        "w_brk": 0.16,
        "w_flow": 0.10,
        "w_carry": 0.16,
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.06,
        "max_gross_leverage": 1.00,
        "max_slot_leverage": 0.45,
        "target_port_vol": 0.30,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "require_trigger": False,
        "leverage_limit": 2,
        "stop_pct": "8",
        "max_loss": "250",
    },
    "fa_core_growth_155x": {
        "portfolio": True,
        "scope_symbol": "14原生 Top-3 (1.55x)",
        "eval_minutes": 240,
        "universe_policy": "primary14_1x",
        "top_k": 3,
        "cluster_cap": 2,
        "w_macro": 0.46,
        "w_meso": 0.34,
        "w_cont": 0.24,
        "w_brk": 0.16,
        "w_flow": 0.10,
        "w_carry": 0.16,
        "entry_th": 0.30,
        "hold_th": -0.08,
        "incumbent_bonus": 0.06,
        "max_gross_leverage": 1.55,
        "max_slot_leverage": 0.55,
        "target_port_vol": 0.38,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "require_trigger": False,
        "leverage_limit": 2,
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
        "incumbent_bonus": 0.06,
        "max_gross_leverage": 1.00,
        "max_slot_leverage": 0.45,
        "target_port_vol": 0.30,
        "sl_r": "2.30",
        "t1_trig_r": "2.15",
        "t1_lock_r": "0.35",
        "t2_trig_r": "3.65",
        "trail_r": "1.55",
        "max_ext_atr": 2.40,
        "require_trigger": True,
        "leverage_limit": 2,
        "stop_pct": "8",
        "max_loss": "250",
    },
}


def config(key):
    return {
        "symbol": SYMBOL,
        "strategy_type": key,
        "name": SIMULATION_CATALOG[key]["name"],
        "direction": "BOTH",
        "notional": "100",
        "margin": "100",
        "max_position": "100",
        **_PRESET_OVERRIDES[key],
    }


def decision_period_ms(cfg_or_key) -> int:
    cfg = config(cfg_or_key) if isinstance(cfg_or_key, str) else cfg_or_key
    return int(cfg["eval_minutes"]) * 60_000
