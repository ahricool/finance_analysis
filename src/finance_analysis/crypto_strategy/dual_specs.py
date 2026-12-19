"""Immutable parameters shared by the strategy catalogue and the dual-sleeve engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SleeveSpec:
    key: str
    eval_hours: int
    top_k: int
    cluster_cap: int
    entry_th: float
    hold_th: float
    incumbent_bonus: float
    max_ext_atr: float
    max_funding_drag: float
    asymmetric_short_mult: float
    use_semi_vol: bool
    max_gross_lev: float
    max_slot_lev: float
    target_port_vol: float
    cov_shrinkage: float
    sl_r: float
    t1_trig_r: float
    t1_lock_r: float
    t2_trig_r: float
    trail_r: float
    climax_ext: float
    cooldown_hours: int
    dd_start: float
    dd_full: float
    dd_min_scale: float
    w_tsmom: float
    w_ewmac: float
    w_ofi: float
    w_carry_net: float
    w_supertrend: float


ALPHA_SPEC = SleeveSpec(
    key="alpha",
    eval_hours=8,
    top_k=4,
    cluster_cap=2,
    entry_th=0.26,
    hold_th=-0.10,
    incumbent_bonus=0.24,
    max_ext_atr=2.60,
    max_funding_drag=0.60,
    asymmetric_short_mult=1.00,
    use_semi_vol=True,
    max_gross_lev=1.00,
    max_slot_lev=0.48,
    target_port_vol=0.50,
    cov_shrinkage=0.65,
    sl_r=3.00,
    t1_trig_r=3.20,
    t1_lock_r=0.35,
    t2_trig_r=4.80,
    trail_r=2.40,
    climax_ext=3.20,
    cooldown_hours=6,
    dd_start=0.0,
    dd_full=0.0,
    dd_min_scale=0.25,
    w_tsmom=0.40,
    w_ewmac=0.25,
    w_ofi=0.25,
    w_carry_net=0.25,
    w_supertrend=0.0,
)

BETA_SPEC = SleeveSpec(
    key="beta",
    eval_hours=12,
    top_k=3,
    cluster_cap=2,
    entry_th=0.30,
    hold_th=-0.12,
    incumbent_bonus=0.26,
    max_ext_atr=2.60,
    max_funding_drag=0.0,
    asymmetric_short_mult=0.90,
    use_semi_vol=False,
    max_gross_lev=1.00,
    max_slot_lev=0.52,
    target_port_vol=0.46,
    cov_shrinkage=0.65,
    sl_r=3.00,
    t1_trig_r=3.20,
    t1_lock_r=0.35,
    t2_trig_r=4.80,
    trail_r=2.40,
    climax_ext=3.20,
    cooldown_hours=6,
    dd_start=0.05,
    dd_full=0.20,
    dd_min_scale=0.25,
    w_tsmom=0.15,
    w_ewmac=0.32,
    w_ofi=0.25,
    w_carry_net=0.0,
    w_supertrend=0.38,
)

SLEEVE_SPECS = (ALPHA_SPEC, BETA_SPEC)
