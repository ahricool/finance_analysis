"""Faithful production implementation of S1_DualAlphaBeta_50_50 (1.00x unleveraged dual-sleeve CTA).

Matches the locked 2026-12-09-fa19-high-cagr-1x research architecture:
  - Universe: 1x native contracts only (excludes 2x/3x daily-reset leveraged ETF wrappers).
  - Sleeve A (50% initial capital): Engine Alpha — 8h Carry-Net + TSMOM + EWMAC + Taker OFI + Sortino Adverse Semi-Vol.
  - Sleeve B (50% initial capital): Engine Beta  — 12h Dual-SuperTrend + EWMAC + TSMOM + Taker OFI + Weekend-Safe YZ.
  - Risk & Execution: 14d realized signed correlation matrix, EMA48 extension gate, 60% adverse funding gate (Alpha),
    cluster cap <= 2, 1m/5s pessimistic hard stop & two-stage profit ratchet with parabolic climax tightening,
    6h post-stop cooldown, and exact net-position projection to Binance One-Way Mode (`SimulationTrade` + Paper/Live).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math

from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa
from finance_analysis.paper_trade.strategy import D

TR_EQUIV_MULT = 1.32
EMA_SPANS = (24.0, 48.0, 96.0, 192.0, 384.0, 768.0)
EMA_ALPHAS = tuple(2.0 / (span + 1.0) for span in EMA_SPANS)
ST_MULTS = (2.0, 2.8, 3.5)
MIN_HOURLY_BARS = 168
PORTFOLIO_WINDOW_MS = 180_000
MIN_TRADE_NOTIONAL = D(15)
DEADBAND_RATIO = "0.03"

# Research cluster mapping aligned with FA native 1x universe
CLUSTER_MAP = {
    "BTCUSDT": 0, "ETHUSDT": 0, "SOLUSDT": 0, "ZECUSDT": 0,
    "XAUUSDT": 1, "XAGUSDT": 1,
    "CLUSDT": 2,
    "NVDAUSDT": 3, "MUUSDT": 3, "SNDKUSDT": 3, "SKHYNIXUSDT": 3,
    "QQQUSDT": 4, "SPCXUSDT": 4, "ANTUSDT": 4,
}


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


def _clip(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _parse_hourly_bars(rows: list[dict], end: int) -> list[tuple[int, float, float, float, float, float, float, float]]:
    """Return strictly closed hourly bars (`timestamp + HOUR <= end`) on a dense 1h grid, split-adjusted causally."""
    by_ts: dict[int, tuple[int, float, float, float, float, float, float, float]] = {}
    for row in rows:
        parsed = fa.parse_candle(row)
        if parsed is None:
            continue
        ts, o, h, lo, c, v, q = parsed
        if ts % HOUR != 0 or ts + HOUR > end:
            continue
        try:
            tbq = float(row.get("taker_buy_turnover", 0.0) or 0.0)
        except (TypeError, ValueError):
            tbq = 0.0
        if not math.isfinite(tbq) or tbq < 0.0:
            tbq = 0.0
        if q > 0.0:
            tbq = min(tbq, q)
        by_ts[ts] = (ts, o, h, lo, c, v, q, tbq)

    if not by_ts:
        return []
    sorted_ts = sorted(by_ts)
    ordered = [by_ts[ts] for ts in sorted_ts]
    raw_7 = [(b[0], b[1], b[2], b[3], b[4], b[5], b[6]) for b in ordered]
    norm_7 = fa.normalize_splits(raw_7)
    norm_by_ts = {
        n[0]: (n[0], n[1], n[2], n[3], n[4], n[5], n[6], orig[7])
        for n, orig in zip(norm_7, ordered, strict=True)
    }

    # Build dense 1h calendar grid (interior missing/maintenance hours marked q=0 -> valid=False)
    first_ts = sorted_ts[0]
    last_ts = sorted_ts[-1]
    if (last_ts - first_ts) // HOUR > 1200:
        first_ts = last_ts - 1200 * HOUR
    dense: list[tuple[int, float, float, float, float, float, float, float]] = []
    prev_c = norm_by_ts[sorted_ts[0]][4]
    ts_cur = first_ts
    while ts_cur <= last_ts:
        bar = norm_by_ts.get(ts_cur)
        if bar is not None:
            dense.append(bar)
            if bar[6] > 0.0 and bar[4] > 0.0:
                prev_c = bar[4]
        else:
            dense.append((ts_cur, prev_c, prev_c, prev_c, prev_c, 0.0, 0.0, 0.0))
        ts_cur += HOUR
    return dense


def _causal_annualized_funding_series(
    bar_timestamps: list[int],
    funding_rows: list[dict],
    live_funding_rate: float | None,
) -> list[float]:
    """Build strictly causal annualized funding rate aligned to each hourly bar close (`ts + HOUR`)."""
    events: list[tuple[int, float]] = []
    for row in funding_rows or []:
        try:
            ts = int(row["timestamp"])
            rate = float(row["rate"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(rate):
            events.append((ts, rate))
    events.sort(key=lambda x: x[0])

    # Precompute causal annualized funding at each settlement using strictly prior interval dt_h
    ann_events: list[tuple[int, float]] = []
    prev_ts: int | None = None
    for ts, rate in events:
        if prev_ts is not None and ts > prev_ts:
            dt_h = _clip((ts - prev_ts) / float(HOUR), 1.0, 24.0)
        else:
            dt_h = 8.0
        ann_events.append((ts, rate * (8766.0 / dt_h)))
        prev_ts = ts

    fallback = 0.0
    if live_funding_rate is not None and math.isfinite(float(live_funding_rate)):
        fallback = float(live_funding_rate) * (8766.0 / 8.0)

    out: list[float] = []
    idx = 0
    cur_ann = fallback
    n_ev = len(ann_events)
    for bar_open in bar_timestamps:
        bar_close = bar_open + HOUR
        while idx < n_ev and ann_events[idx][0] <= bar_close:
            cur_ann = ann_events[idx][1]
            idx += 1
        out.append(cur_ann)
    return out


def compute_asset_snapshot(
    symbol: str,
    hourly_rows: list[dict],
    funding_rows: list[dict],
    end: int,
    *,
    live_funding_rate: float | None = None,
) -> dict | None:
    """Compute exact 1h causal indicators at bar close `<= end`, matching research `multi_engine.py`."""
    bars = _parse_hourly_bars(hourly_rows, end)
    if len(bars) < MIN_HOURLY_BARS:
        return None
    # Require fresh last hourly bar within 72h (handles TradFi weekend closures cleanly)
    if end - (bars[-1][0] + HOUR) > 72 * HOUR:
        return None

    t_count = len(bars)
    ts_list = [b[0] for b in bars]
    ann_fr_list = _causal_annualized_funding_series(ts_list, funding_rows, live_funding_rate)

    log_c = [0.0] * t_count
    u_a = [0.0] * t_count
    co_a = [0.0] * t_count
    rs_a = [0.0] * t_count
    r_a = [0.0] * t_count
    v_ok = [False] * t_count
    q_a = [0.0] * t_count
    z_map: dict[int, float] = {}

    ema = [0.0] * 6
    st_dir = [1.0, 1.0, 1.0]
    st_up = [0.0, 0.0, 0.0]
    st_dn = [0.0, 0.0, 0.0]

    ofi_ewm24 = 0.0
    ofi_ewm72 = 0.0
    fr_ewm48 = 0.0
    tr_ewm24 = 0.02
    ewm_var = 0.005 * 0.005
    prev_c = 0.0
    inited = False
    valid_bars = 0

    r_yz_cur = 0.02
    r_down_cur = 0.02
    r_up_cur = 0.02
    st_score_cur = 0.0
    ewmac_cur = 0.0
    tsmom_cur = 0.0
    ofi_cur = 0.0
    carry_net_cur = 0.0
    ext_atr_cur = 0.0
    ann_fr_cur = 0.0
    last_close = 0.0

    for t in range(t_count):
        ts, ot, ht, lt, ct, _vt, qt, bqt = bars[t]
        q_a[t] = qt
        is_valid = qt > 0.0 and ct > 0.0 and ot > 0.0
        v_ok[t] = is_valid
        if not is_valid:
            if t > 0:
                log_c[t] = log_c[t - 1]
            continue

        valid_bars += 1
        lc = math.log(ct)
        log_c[t] = lc
        last_close = ct

        if not inited:
            inited = True
            prev_c = ct
            ema = [ct] * 6
            tr_ewm24 = max((ht - lt) / ct, 0.008)
            hl2 = 0.5 * (ht + lt)
            for s_i, mult in enumerate(ST_MULTS):
                st_up[s_i] = hl2 + mult * ct * 0.025
                st_dn[s_i] = hl2 - mult * ct * 0.025
            continue

        r1 = _clip(math.log(ct / prev_c), -0.25, 0.25)
        u = _clip(math.log(ot / prev_c), -0.20, 0.20)
        co = math.log(ct / ot)
        hi_m = max(ht, ct, ot)
        lo_m = min(lt, ct, ot)
        rs = max(0.0, math.log(hi_m / ct) * math.log(hi_m / ot) + math.log(lo_m / ct) * math.log(lo_m / ot))

        r_a[t] = r1
        u_a[t] = u
        co_a[t] = co
        rs_a[t] = rs

        prior_sd = max(math.sqrt(ewm_var), 0.0008)
        zr = _clip(r1 / prior_sd, -3.5, 3.5)
        if ts + HOUR > end - 14 * DAY:
            z_map[ts] = zr
        ewm_var = 0.97 * ewm_var + 0.03 * r1 * r1

        tr_frac = max(ht - lt, abs(ht - prev_c), abs(lt - prev_c)) / prev_c
        tr_ewm24 = (2.0 / 49.0) * tr_frac + (1.0 - 2.0 / 49.0) * tr_ewm24
        r_tr_val = _clip(tr_ewm24 * math.sqrt(24.0), 0.008, 0.18)

        for m_i in range(6):
            ema[m_i] = EMA_ALPHAS[m_i] * ct + (1.0 - EMA_ALPHAS[m_i]) * ema[m_i]

        raw_ofi = (2.0 * (bqt / qt) - 1.0) if qt > 0.0 else 0.0
        ofi_ewm24 = (2.0 / 25.0) * raw_ofi + (1.0 - 2.0 / 25.0) * ofi_ewm24
        ofi_ewm72 = (2.0 / 73.0) * raw_ofi + (1.0 - 2.0 / 73.0) * ofi_ewm72
        ann_fr_cur = ann_fr_list[t]
        fr_ewm48 = (2.0 / 49.0) * ann_fr_cur + (1.0 - 2.0 / 49.0) * fr_ewm48

        prev_c_bar = prev_c
        prev_c = ct

        if valid_bars < 36:
            continue

        # Weekend-safe Yang-Zhang 24h Volatility (48h + 168h floor)
        yz_vals = [math.nan, math.nan]
        for wi, win in enumerate((48, 168)):
            s0 = max(1, t - win + 1)
            cnt = 0
            su = su2 = scv = sc2 = srs = 0.0
            for k in range(s0, t + 1):
                if v_ok[k]:
                    cnt += 1
                    uk = u_a[k]
                    ck = co_a[k]
                    su += uk
                    su2 += uk * uk
                    scv += ck
                    sc2 += ck * ck
                    srs += rs_a[k]
            if cnt >= 12:
                mu = su / cnt
                mc = scv / cnt
                vu = max(0.0, (su2 - cnt * mu * mu) / (cnt - 1))
                vc = max(0.0, (sc2 - cnt * mc * mc) / (cnt - 1))
                ky = 0.34 / (1.34 + float(cnt + 1) / float(cnt - 1))
                yz_vals[wi] = max(vu + ky * vc + (1.0 - ky) * (srs / cnt), 1e-8)

        if not math.isnan(yz_vals[0]):
            r2 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[0])
            r7 = TR_EQUIV_MULT * math.sqrt(24.0 * yz_vals[1]) if not math.isnan(yz_vals[1]) else r2
            reff = max(0.50 * r2 + 0.50 * r7, 0.78 * r7)
            r_yz_cur = _clip(reff, 0.008, 0.18)
        else:
            r_yz_cur = r_tr_val

        r24 = r_yz_cur
        ann_vol = max((r24 / TR_EQUIV_MULT) * math.sqrt(365.25), 0.15)
        atr_px = r24 * ct
        ext_atr_cur = (ct - ema[1]) / max(atr_px, 1e-9)

        # Multi-scale SuperTrend (2.0, 2.8, 3.5)
        hl2 = 0.5 * (ht + lt)
        for s_i, mult in enumerate(ST_MULTS):
            bu = hl2 + mult * atr_px
            bl = hl2 - mult * atr_px
            if bu < st_up[s_i] or prev_c_bar > st_up[s_i]:
                st_up[s_i] = bu
            if bl > st_dn[s_i] or prev_c_bar < st_dn[s_i]:
                st_dn[s_i] = bl
            if st_dir[s_i] > 0.0:
                if ct < st_dn[s_i]:
                    st_dir[s_i] = -1.0
            else:
                if ct > st_up[s_i]:
                    st_dir[s_i] = 1.0
        st_sum = 0.35 * st_dir[0] + 0.30 * st_dir[1] + 0.35 * st_dir[2]
        if st_dir[0] != st_dir[2]:
            st_sum *= 0.45
        st_score_cur = st_sum

        # Only need remaining indicators on the final bar (O(1) tail computation!)
        if t == t_count - 1:
            # Carver multi-speed EWMAC
            d_std = max(ct * (r24 / TR_EQUIV_MULT), ct * 0.005)
            e1 = _clip((ema[0] - ema[2]) / (d_std * 1.15), -2.0, 2.0)
            e2 = _clip((ema[1] - ema[3]) / (d_std * 1.60), -2.0, 2.0)
            e3 = _clip((ema[2] - ema[4]) / (d_std * 2.25), -2.0, 2.0)
            e4 = _clip((ema[3] - ema[5]) / (d_std * 3.10), -2.0, 2.0)
            ewmac_cur = math.tanh((0.25 * e1 + 0.30 * e2 + 0.25 * e3 + 0.20 * e4) * 0.85)

            # Multi-horizon TSMOM (72/168/336/720h)
            ts_n = ts_d = 0.0
            for dw, ww in ((72, 0.25), (168, 0.30), (336, 0.25), (720, 0.20)):
                if t >= dw and valid_bars >= dw // 2:
                    rd = lc - log_c[t - dw]
                    vd = max(ann_vol * math.sqrt((dw / 24.0) / 365.25), 0.015)
                    ts_n += ww * math.tanh(rd / (1.20 * vd))
                    ts_d += ww
            tsmom_cur = (ts_n / ts_d) if ts_d > 0.0 else 0.0

            # Volume-boosted Taker OFI
            if t >= 72:
                q7 = q1 = 0.0
                qc = q1c = 0
                for k in range(max(0, t - 167), t + 1):
                    if v_ok[k] and q_a[k] > 0.0:
                        q7 += q_a[k]
                        qc += 1
                for k in range(max(0, t - 23), t + 1):
                    if v_ok[k] and q_a[k] > 0.0:
                        q1 += q_a[k]
                        q1c += 1
                vr = ((q1 / max(q1c, 1)) / max(q7 / max(qc, 1), 1.0)) if qc >= 24 else 1.0
                vol_boost = _clip(0.70 + 0.35 * vr, 0.70, 1.35)
                ofi_cur = _clip(math.tanh((0.55 * ofi_ewm24 + 0.45 * ofi_ewm72) * 7.0) * vol_boost, -1.0, 1.0)

            # Net Funding Carry Sharpe
            carry_net_cur = _clip(-fr_ewm48 / ann_vol, -1.5, 1.5)

            # Directional Adverse Semi-Volatility (168h Sortino Risk Parity)
            if t >= 167:
                dn_sq = up_sq = 0.0
                c_sv = 0
                for k in range(t - 167, t + 1):
                    if v_ok[k]:
                        rk = r_a[k]
                        if rk < 0.0:
                            dn_sq += rk * rk
                        elif rk > 0.0:
                            up_sq += rk * rk
                        c_sv += 1
                if c_sv >= 48:
                    sd_dn = TR_EQUIV_MULT * math.sqrt(max(2.0 * (dn_sq / c_sv) * 24.0, 1e-8))
                    sd_up = TR_EQUIV_MULT * math.sqrt(max(2.0 * (up_sq / c_sv) * 24.0, 1e-8))
                    r_down_cur = _clip(0.65 * sd_dn + 0.35 * r24, 0.008, 0.18)
                    r_up_cur = _clip(0.65 * sd_up + 0.35 * r24, 0.008, 0.18)
                else:
                    r_down_cur = r_up_cur = r24
            else:
                r_down_cur = r_up_cur = r24

    if valid_bars < 48 or last_close <= 0.0:
        return None

    return {
        "symbol": symbol,
        "close": last_close,
        "r_yz": r_yz_cur,
        "r_down": r_down_cur,
        "r_up": r_up_cur,
        "st_score": st_score_cur,
        "ewmac": ewmac_cur,
        "tsmom": tsmom_cur,
        "ofi": ofi_cur,
        "carry_net": carry_net_cur,
        "ann_fr": ann_fr_cur,
        "ext_atr": ext_atr_cur,
        "z_ret": z_map,
    }


def sleeve_score(feat: dict, spec: SleeveSpec) -> tuple[float, float]:
    """Compute `(entry_score, hold_score)` for one asset under `spec`."""
    raw = (
        spec.w_tsmom * feat["tsmom"]
        + spec.w_ewmac * feat["ewmac"]
        + spec.w_ofi * feat["ofi"]
        + spec.w_carry_net * feat["carry_net"]
        + spec.w_supertrend * feat["st_score"]
    )
    if raw < 0.0:
        raw *= spec.asymmetric_short_mult
    hold_s = _clip(raw, -1.5, 1.5)
    entry_s = hold_s
    # Hard adverse funding drag gate blocks NEW entries only (never blocks exits)
    if spec.max_funding_drag > 0.0:
        if entry_s > 0.0 and feat["ann_fr"] > spec.max_funding_drag:
            entry_s = 0.0
        elif entry_s < 0.0 and -feat["ann_fr"] > spec.max_funding_drag:
            entry_s = 0.0
    return entry_s, hold_s


def _pairwise_corr_signed(z_a: dict[int, float], z_b: dict[int, float], da: int, db: int, cov_shrink: float) -> float:
    """Exact Baltas-Kosowski realized signed correlation matching research `multi_engine.py`."""
    rho_prior = 0.45 * da * db
    common = z_a.keys() & z_b.keys()
    if len(common) < 36:
        return rho_prior
    sa = sb = sa2 = sb2 = sab = 0.0
    n = 0
    for ts in common:
        xa = z_a[ts]
        xb = z_b[ts]
        if xa != 0.0 and xb != 0.0:
            sa += xa
            sb += xb
            sa2 += xa * xa
            sb2 += xb * xb
            sab += xa * xb
            n += 1
    if n < 36:
        return rho_prior
    ma = sa / n
    mb = sb / n
    va = max(sa2 - n * ma * ma, 1e-8)
    vb = max(sb2 - n * mb * mb, 1e-8)
    rho_r = _clip((sab - n * ma * mb) / math.sqrt(va * vb), -0.95, 0.95)
    rho_signed = rho_r * da * db
    return cov_shrink * rho_signed + (1.0 - cov_shrink) * rho_prior


def _realized_corr_mult(
    feats: dict[str, dict],
    selected: list[tuple[str, int, float]],
    raw_weights: list[float],
    cov_shrink: float,
) -> float:
    """Scale-invariant realized signed correlation multiplier matching `_compute_realized_corr_factor`."""
    n_sel = len(selected)
    if n_sel <= 1:
        return 1.0
    s_w2 = sum(w * w for w in raw_weights)
    if s_w2 <= 1e-12:
        return 1.0
    port_var = s_w2
    for a in range(n_sel):
        sa, da, _ = selected[a]
        wa = raw_weights[a]
        for b in range(a + 1, n_sel):
            sb, db, _ = selected[b]
            wb = raw_weights[b]
            rho_eff = _pairwise_corr_signed(feats[sa]["z_ret"], feats[sb]["z_ret"], da, db, cov_shrink)
            port_var += 2.0 * wa * wb * rho_eff
    port_var = max(port_var, 0.20 * s_w2)
    return math.sqrt(port_var / s_w2)


def select_sleeve_targets(
    feats: dict[str, dict],
    spec: SleeveSpec,
    incumbents: dict[str, int],
    *,
    blocked_new: set[str],
    drawdown: float,
    frozen_clusters: dict[int, int] | None = None,
    frozen_gross_weight: float = 0.0,
    max_picks: int | None = None,
) -> tuple[dict[str, float], dict[str, dict]]:
    """Select Top-K targets & strictly <= 1.00x unleveraged weights for one sleeve (exact research parity)."""
    scores: dict[str, tuple[float, float]] = {}
    for sym, f in feats.items():
        if sym in fa.WRAPPER_MULT:
            continue
        scores[sym] = sleeve_score(f, spec)

    ranked: list[tuple[float, str, int, float]] = []
    for sym, (entry_s, hold_s) in scores.items():
        f = feats[sym]
        ex = float(f["ext_atr"])
        inc_side = incumbents.get(sym, 0)
        if inc_side != 0:
            aligned_h = inc_side * hold_s
            if aligned_h >= spec.hold_th:
                ranked.append((aligned_h + spec.incumbent_bonus, sym, inc_side, max(0.15, aligned_h)))
                continue
            # Incumbent decayed past hold_th: allow immediate flip ONLY to opposite direction if entry passes gates
            if sym in blocked_new or abs(entry_s) < spec.entry_th:
                continue
            opp_side = 1 if entry_s > 0.0 else -1
            if opp_side == inc_side:
                continue
            if (opp_side > 0 and ex > spec.max_ext_atr) or (opp_side < 0 and ex < -spec.max_ext_atr):
                continue
            ranked.append((abs(entry_s), sym, opp_side, abs(entry_s)))
            continue

        if sym in blocked_new or abs(entry_s) < spec.entry_th:
            continue
        side = 1 if entry_s > 0.0 else -1
        if (side > 0 and ex > spec.max_ext_atr) or (side < 0 and ex < -spec.max_ext_atr):
            continue
        ranked.append((abs(entry_s), sym, side, abs(entry_s)))

    ranked.sort(key=lambda item: (-item[0], item[1]))

    limit_k = spec.top_k if max_picks is None else max(0, min(spec.top_k, max_picks))
    cl_used = dict(frozen_clusters or {})
    selected: list[tuple[str, int, float]] = []
    for _, sym, side, cand_abs in ranked:
        if len(selected) >= limit_k:
            break
        cid = CLUSTER_MAP.get(sym, 9)
        if cl_used.get(cid, 0) >= spec.cluster_cap:
            continue
        selected.append((sym, side, cand_abs))
        cl_used[cid] = cl_used.get(cid, 0) + 1

    audit = {
        sym: {
            "entry": round(scores[sym][0], 4),
            "hold": round(scores[sym][1], 4),
            "r_yz": round(feats[sym]["r_yz"], 4),
            "r_down": round(feats[sym]["r_down"], 4),
            "r_up": round(feats[sym]["r_up"], 4),
            "ann_fr": round(feats[sym]["ann_fr"], 4),
            "ext_atr": round(feats[sym]["ext_atr"], 3),
        }
        for sym in scores
    }

    if not selected:
        return {}, audit

    # Exact research inverse-vol conviction risk parity + scale-invariant realized correlation multiplier
    raw_weights: list[float] = []
    ann_vols: list[float] = []
    for sym, side, cand_abs in selected:
        f = feats[sym]
        r24 = (f["r_down"] if side > 0 else f["r_up"]) if spec.use_semi_vol else f["r_yz"]
        r24 = max(0.008, float(r24))
        ann_v = max((r24 / TR_EQUIV_MULT) * math.sqrt(365.25), 0.14)
        conv = _clip(cand_abs / max(spec.entry_th * 1.45, 0.25), 0.55, 1.35)
        ann_vols.append(ann_v)
        raw_weights.append(conv / ann_v)

    corr_mult = _realized_corr_mult(feats, selected, raw_weights, spec.cov_shrinkage)
    s_c2 = sum((w * av) ** 2 for w, av in zip(raw_weights, ann_vols, strict=True))
    raw_port_vol = math.sqrt(max(s_c2, 1e-8)) * corr_mult

    # Smooth portfolio DD deleveraging (Engine Beta only; Engine Alpha dd_start=0)
    eff_tv = spec.target_port_vol
    if spec.dd_start > 0.0 and spec.dd_full > spec.dd_start and drawdown > spec.dd_start:
        frac = min(1.0, (drawdown - spec.dd_start) / (spec.dd_full - spec.dd_start))
        eff_tv *= 1.0 - frac * (1.0 - spec.dd_min_scale)

    k_scale = eff_tv / max(raw_port_vol, 1e-6)
    capped_w = [min(spec.max_slot_lev, w * k_scale) for w in raw_weights]
    tot_w = sum(capped_w)
    avail_gross = max(0.0, spec.max_gross_lev - max(0.0, frozen_gross_weight))
    if tot_w > avail_gross and tot_w > 1e-9:
        g_fac = avail_gross / tot_w
        capped_w = [w * g_fac for w in capped_w]

    signed_w = {sym: side * w for (sym, side, _), w in zip(selected, capped_w, strict=True)}
    return signed_w, audit


def _init_sleeve_state(initial_cap: Decimal) -> dict:
    return {
        "initial_cap": str(initial_cap),
        "realized": "0",
        "peak_equity": str(initial_cap),
        "decision": 0,
        "positions": {},   # sym -> {qty, entry, opened, r_px, peak_px, peak_bar, stop_px, stage, ext_atr, mark_px}
        "cooldowns": {},   # sym -> unlock_ms
    }


def _sleeve_equity(s_state: dict, valid_quotes: dict[str, dict]) -> Decimal:
    eq = D(s_state["initial_cap"]) + D(s_state["realized"])
    for sym, pos in s_state["positions"].items():
        q = valid_quotes.get(sym)
        m_px = D(q["price"]) if q is not None else D(pos["mark_px"])
        eq += D(pos["qty"]) * (m_px - D(pos["entry"]))
    return eq


def _advance_sleeve_stops(
    s_state: dict,
    spec: SleeveSpec,
    snapshots: dict[str, dict],
    valid_quotes: dict[str, dict],
    now: int,
) -> list[tuple[str, str, Decimal]]:
    """Advance closed 1m peaks and run pessimistic 5s stop/ratchet check on one sleeve."""
    closed_events: list[tuple[str, str, Decimal]] = []
    positions = s_state["positions"]
    cooldowns = s_state["cooldowns"]
    # Prune expired cooldowns
    for sym in [k for k, unlock in cooldowns.items() if int(unlock) <= now]:
        cooldowns.pop(sym, None)

    for sym, pos in list(positions.items()):
        qty = D(pos["qty"])
        if qty == 0:
            positions.pop(sym, None)
            continue
        side = 1 if qty > 0 else -1
        entry = D(pos["entry"])
        r_px = D(pos["r_px"])
        peak_px = D(pos["peak_px"])
        stop_px = D(pos["stop_px"])
        stage = int(pos.get("stage", 0))
        opened = int(pos["opened"])
        peak_bar = int(pos.get("peak_bar", opened))
        ext_val = float(pos.get("ext_atr", 0.0) or 0.0)

        # 1) Advance closed 1m bars strictly after entry (pessimistic: check stop BEFORE updating peak!)
        hit_reason = None
        hit_px = None
        bars_1m = snapshots.get(sym, {}).get("bars") or []
        for raw_bar in bars_1m:
            if not isinstance(raw_bar, dict) or raw_bar.get("closed") is not True:
                continue
            parsed = fa.parse_candle(raw_bar)
            if parsed is None:
                continue
            bts, bo, bh, blo, _bc, _bv, bq = parsed
            if bts <= peak_bar or bts < opened or bq <= 0.0:
                continue
            if side > 0 and D(blo) <= stop_px:
                hit_reason = "RATCHET_TRAIL" if stage >= 2 else ("RATCHET_LOCK" if stage == 1 else "INITIAL_STOP")
                hit_px = min(D(bo), stop_px)
                break
            if side < 0 and D(bh) >= stop_px:
                hit_reason = "RATCHET_TRAIL" if stage >= 2 else ("RATCHET_LOCK" if stage == 1 else "INITIAL_STOP")
                hit_px = max(D(bo), stop_px)
                break
            if side > 0 and D(bh) > peak_px:
                peak_px = D(bh)
            elif side < 0 and D(blo) < peak_px:
                peak_px = D(blo)
            peak_bar = bts
            stop_px, stage = _update_stop_from_peak(side, entry, peak_px, r_px, ext_val, spec, stop_px, stage)

        # 2) Live 5s quote check (pessimistic: check stop BEFORE updating peak!)
        q = valid_quotes.get(sym)
        if hit_reason is None and q is not None:
            m_px = D(q["price"])
            pos["mark_px"] = str(m_px)
            if (side > 0 and m_px <= stop_px) or (side < 0 and m_px >= stop_px):
                hit_reason = "RATCHET_TRAIL" if stage >= 2 else ("RATCHET_LOCK" if stage == 1 else "INITIAL_STOP")
                hit_px = m_px
            else:
                if (side > 0 and m_px > peak_px) or (side < 0 and m_px < peak_px):
                    peak_px = m_px
                stop_px, stage = _update_stop_from_peak(side, entry, peak_px, r_px, ext_val, spec, stop_px, stage)

        if hit_reason is not None and hit_px is not None:
            pnl = qty * (hit_px - entry)
            s_state["realized"] = str(D(s_state["realized"]) + pnl)
            positions.pop(sym, None)
            cooldowns[sym] = now + spec.cooldown_hours * HOUR
            closed_events.append((sym, hit_reason, hit_px))
        else:
            pos["peak_px"] = str(peak_px)
            pos["peak_bar"] = peak_bar
            pos["stop_px"] = str(stop_px)
            pos["stage"] = stage

    return closed_events


def _update_stop_from_peak(
    side: int,
    entry: Decimal,
    peak_px: Decimal,
    r_px: Decimal,
    ext_val: float,
    spec: SleeveSpec,
    cur_stop: Decimal,
    cur_stage: int,
) -> tuple[Decimal, int]:
    if r_px <= 0:
        return cur_stop, cur_stage
    gain_r = float((peak_px - entry) / r_px) if side > 0 else float((entry - peak_px) / r_px)
    stop = cur_stop
    stage = cur_stage
    if gain_r >= spec.t1_trig_r:
        lock_stop = entry + D(side) * D(str(spec.t1_lock_r)) * r_px
        stop = max(stop, lock_stop) if side > 0 else min(stop, lock_stop)
        stage = max(stage, 1)
    if gain_r >= spec.t2_trig_r:
        climax = (ext_val >= spec.climax_ext) if side > 0 else (ext_val <= -spec.climax_ext)
        trail_mult = spec.trail_r * (0.70 if climax else 1.00)
        trail_stop = peak_px - D(side) * D(str(trail_mult)) * r_px
        stop = max(stop, trail_stop) if side > 0 else min(stop, trail_stop)
        stage = max(stage, 2)
    return stop, stage


def _net_protective_stop(sleeves: dict[str, dict], sym: str, net_side: int) -> str | None:
    """Compute conservative exchange protective stop for the netted one-way position.

    If both sleeves hold the same direction, use the wider stop on the exchange conditional order so a
    partial stop on the tighter sleeve is handled cleanly by the 5s loop without liquidating the other sleeve.
    """
    stops: list[Decimal] = []
    for key in ("alpha", "beta"):
        pos = sleeves[key]["positions"].get(sym)
        if not pos:
            continue
        q = D(pos["qty"])
        if (q > 0 and net_side > 0) or (q < 0 and net_side < 0):
            stops.append(D(pos["stop_px"]))
    if not stops:
        return None
    chosen = min(stops) if net_side > 0 else max(stops)
    return str(chosen)


def _net_stage(sleeves: dict[str, dict], sym: str, net_side: int) -> int:
    stages = []
    for key in ("alpha", "beta"):
        pos = sleeves[key]["positions"].get(sym)
        if not pos:
            continue
        q = D(pos["qty"])
        if (q > 0 and net_side > 0) or (q < 0 and net_side < 0):
            stages.append(int(pos.get("stage", 0)))
    return max(stages) if stages else 0


def _reconcile_net_trades(
    session,
    account,
    open_trades: list[SimulationTrade],
    sleeves: dict[str, dict],
    valid_quotes: dict[str, dict],
    now: int,
    reason_hints: dict[str, str],
    exit_px_hints: dict[str, Decimal] | None = None,
) -> None:
    """Project exact netted sleeve quantities (`alpha + beta`) onto one-way `SimulationTrade` rows."""
    by_sym: dict[str, SimulationTrade] = {t.symbol: t for t in open_trades if t.closed is None}
    desired_qty: dict[str, Decimal] = {}
    for s_key in ("alpha", "beta"):
        for sym, pos in sleeves[s_key]["positions"].items():
            desired_qty[sym] = desired_qty.get(sym, D(0)) + D(pos["qty"])
    desired_qty = {sym: q for sym, q in desired_qty.items() if abs(q) > D("1e-12")}

    all_syms = sorted(set(by_sym) | set(desired_qty))
    for sym in all_syms:
        cur_trade = by_sym.get(sym)
        cur_q = cur_trade.quantity if cur_trade is not None else D(0)
        tgt_q = desired_qty.get(sym, D(0))
        q = valid_quotes.get(sym)
        if q is not None:
            px = D(q["price"])
            q_ts = int(q["timestamp"])
        elif exit_px_hints and sym in exit_px_hints:
            px = exit_px_hints[sym]
            q_ts = now
        elif cur_trade is not None:
            prof = cur_trade.profile or {}
            px = D(prof.get("mark_price", str(cur_trade.entry)))
            q_ts = int(prof.get("mark_time", now))
        else:
            continue

        # Update stop/mark metadata on unchanged net positions
        if abs(tgt_q - cur_q) <= D("1e-12"):
            if cur_trade is not None and tgt_q != 0:
                net_side = 1 if tgt_q > 0 else -1
                prof = dict(cur_trade.profile or {})
                prof["mark_price"] = str(px)
                prof["mark_time"] = q_ts
                prof["deadband"] = DEADBAND_RATIO
                stop_str = _net_protective_stop(sleeves, sym, net_side)
                if stop_str is not None:
                    prof["stop_price"] = stop_str
                cur_trade.profile = prof
                cur_trade.stage = _net_stage(sleeves, sym, net_side)
            continue

        reason = reason_hints.get(sym, "REBALANCE_NET")

        # Full close or sign flip
        if cur_trade is not None and (tgt_q == 0 or (cur_q > 0) != (tgt_q > 0)):
            fl = cur_q * (px - cur_trade.entry)
            prof = {**dict(cur_trade.profile or {}), "mark_price": str(px), "mark_time": q_ts, "exit_quote_time": q_ts}
            cur_trade.profile = prof
            cur_trade.closed, cur_trade.exit, cur_trade.reason, cur_trade.profit = now, px, reason, fl
            account.realized += fl
            cur_trade = None
            cur_q = D(0)

        if tgt_q == 0:
            continue

        net_side = 1 if tgt_q > 0 else -1
        stop_str = _net_protective_stop(sleeves, sym, net_side)
        stage = _net_stage(sleeves, sym, net_side)

        if cur_trade is None:
            prof = {"mark_price": str(px), "mark_time": q_ts, "deadband": DEADBAND_RATIO}
            if stop_str is not None:
                prof["stop_price"] = stop_str
            session.add(SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=now,
                entry=px,
                quantity=tgt_q,
                profile=prof,
                stage=stage,
            ))
        elif abs(tgt_q) < abs(cur_q):
            # Partial reduction (e.g., one sleeve closed while the other sleeve remains open)
            closed_q = cur_q - tgt_q
            realized_slice = closed_q * (px - cur_trade.entry)
            account.realized += realized_slice
            slice_prof = {
                **dict(cur_trade.profile or {}),
                "mark_price": str(px),
                "mark_time": q_ts,
                "exit_quote_time": q_ts,
            }
            session.add(SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=cur_trade.opened,
                closed=now,
                quantity=closed_q,
                entry=cur_trade.entry,
                exit=px,
                profit=realized_slice,
                reason=reason,
                profile=slice_prof,
                stage=cur_trade.stage,
            ))
            cur_trade.quantity = tgt_q
            cur_trade.stage = stage
            prof = {**dict(cur_trade.profile or {}), "mark_price": str(px), "mark_time": q_ts, "deadband": DEADBAND_RATIO}
            if stop_str is not None:
                prof["stop_price"] = stop_str
            cur_trade.profile = prof
        else:
            # Same-direction scale-in (e.g., second sleeve joined the same symbol)
            add_q = tgt_q - cur_q
            new_entry = (abs(cur_q) * cur_trade.entry + abs(add_q) * px) / abs(tgt_q)
            cur_trade.entry = new_entry
            cur_trade.quantity = tgt_q
            cur_trade.stage = stage
            prof = {**dict(cur_trade.profile or {}), "mark_price": str(px), "mark_time": q_ts, "deadband": DEADBAND_RATIO}
            if stop_str is not None:
                prof["stop_price"] = stop_str
            cur_trade.profile = prof


def advance(
    session,
    account,
    snapshots: dict[str, dict],
    valid_quotes: dict[str, dict],
    open_trades: list[SimulationTrade],
    initial_equity: Decimal,
    now: int,
    tradable_fn,
) -> None:
    """Advance both independent 50/50 sleeves (8h Alpha + 12h Beta) and project net holdings."""
    state = dict(account.signal_state) if isinstance(account.signal_state, dict) else {}
    sleeves = state.get("sleeves")
    if not isinstance(sleeves, dict) or "alpha" not in sleeves or "beta" not in sleeves:
        half_cap = initial_equity / D(2)
        sleeves = {
            "alpha": _init_sleeve_state(half_cap),
            "beta": _init_sleeve_state(half_cap),
        }
    else:
        # Deep-copy mutable nested dicts so SQLAlchemy detects JSON mutation reliably
        sleeves = {
            k: {
                **v,
                "positions": {ps: dict(pv) for ps, pv in (v.get("positions") or {}).items()},
                "cooldowns": dict(v.get("cooldowns") or {}),
            }
            for k, v in sleeves.items()
        }

    reason_hints: dict[str, str] = {}
    exit_px_hints: dict[str, Decimal] = {}

    # 1. Advance 1m/5s pessimistic stops & two-stage ratchets independently on each sleeve
    for spec in SLEEVE_SPECS:
        s_state = sleeves[spec.key]
        eq_s = _sleeve_equity(s_state, valid_quotes)
        pk_s = D(s_state.get("peak_equity", s_state["initial_cap"]))
        if eq_s > pk_s:
            s_state["peak_equity"] = str(eq_s)
        events = _advance_sleeve_stops(s_state, spec, snapshots, valid_quotes, now)
        for sym, rsn, hit_px in events:
            reason_hints[sym] = rsn
            exit_px_hints[sym] = hit_px

    account.status = "RUNNING"

    # 2. Check which sleeves are due at their exact UTC evaluation window (8h for Alpha, 12h for Beta)
    has_explicit_eligible = "eligible_symbols" in session.info
    eligible = session.info.get("eligible_symbols", snapshots)
    due_sleeves: list[tuple[SleeveSpec, int]] = []
    if eligible != set():
        native_eligible = [s for s in eligible if s not in fa.WRAPPER_MULT and s in snapshots]
        for spec in SLEEVE_SPECS:
            period_ms = spec.eval_hours * HOUR
            end_s = (now // period_ms) * period_ms
            if 15_000 <= now - end_s <= PORTFOLIO_WINDOW_MS and int(sleeves[spec.key].get("decision", 0)) != end_s:
                # Wait until bounded hourly cache finishes refreshing all native symbols (or fallback after 90s)
                synced_vals = [snapshots[s].get("hourly_synced_at") for s in native_eligible]
                all_synced = all(v is None or int(v) >= end_s for v in synced_vals)
                if all_synced or (now - end_s >= 90_000):
                    due_sleeves.append((spec, end_s))

    if due_sleeves:
        # Close any sleeve holdings removed from eligible universe before feature computation
        if has_explicit_eligible and eligible:
            for spec, _ in due_sleeves:
                s_state = sleeves[spec.key]
                for sym, pos in list(s_state["positions"].items()):
                    if sym not in eligible and sym in valid_quotes:
                        px = D(valid_quotes[sym]["price"])
                        pnl = D(pos["qty"]) * (px - D(pos["entry"]))
                        s_state["realized"] = str(D(s_state["realized"]) + pnl)
                        s_state["positions"].pop(sym, None)
                        reason_hints[sym] = "UNIVERSE_EXIT"

        # Compute exact 1h causal features once per unique boundary timestamp
        feats_by_end: dict[int, dict[str, dict]] = {}
        for _, end_s in due_sleeves:
            if end_s in feats_by_end:
                continue
            f_map: dict[str, dict] = {}
            for sym, snap in snapshots.items():
                if sym in fa.WRAPPER_MULT:
                    continue
                if has_explicit_eligible and eligible and sym not in eligible and all(
                    sym not in sleeves[k]["positions"] for k in ("alpha", "beta")
                ):
                    continue
                hourly = snap.get("hourly") or []
                funding_hist = snap.get("funding_history") or []
                f = compute_asset_snapshot(
                    sym, hourly, funding_hist, end_s, live_funding_rate=snap.get("funding_rate"),
                )
                if f is not None:
                    f_map[sym] = f
            feats_by_end[end_s] = f_map

        last_audit = dict(state.get("last_decision") or {})
        any_computed = False
        for spec, end_s in due_sleeves:
            f_map = feats_by_end[end_s]
            if not f_map:
                continue
            any_computed = True
            s_state = sleeves[spec.key]
            # Refresh ext_atr on open positions for climax ratchet tightening
            for sym, pos in s_state["positions"].items():
                if sym in f_map:
                    pos["ext_atr"] = round(float(f_map[sym]["ext_atr"]), 4)

            eq_s = _sleeve_equity(s_state, valid_quotes)
            pk_s = max(D(s_state.get("peak_equity", s_state["initial_cap"])), eq_s)
            s_state["peak_equity"] = str(pk_s)
            dd_s = float(max(D(0), 1 - eq_s / pk_s)) if pk_s > 0 else 0.0

            # Separate frozen (unquoted/unscoreable) vs rebalanceable sleeve positions
            frozen_syms: set[str] = set()
            frozen_clusters: dict[int, int] = {}
            frozen_notional = D(0)
            incumbents: dict[str, int] = {}
            for sym, pos in s_state["positions"].items():
                if sym not in f_map or sym not in valid_quotes:
                    frozen_syms.add(sym)
                    cid = CLUSTER_MAP.get(sym, 9)
                    frozen_clusters[cid] = frozen_clusters.get(cid, 0) + 1
                    frozen_notional += abs(D(pos["qty"])) * D(pos["mark_px"])
                else:
                    incumbents[sym] = 1 if D(pos["qty"]) > 0 else -1

            frozen_gw = float(frozen_notional / eq_s) if eq_s > 0 else 0.0
            cooldown_syms = {sym for sym, unlock in s_state["cooldowns"].items() if int(unlock) > now}
            blocked_new = frozen_syms | cooldown_syms | {
                sym for sym in f_map
                if (has_explicit_eligible and eligible and sym not in eligible) or sym not in valid_quotes
            }

            targets, audit = select_sleeve_targets(
                f_map,
                spec,
                incumbents,
                blocked_new=blocked_new,
                drawdown=dd_s,
                frozen_clusters=frozen_clusters,
                frozen_gross_weight=frozen_gw,
                max_picks=max(0, spec.top_k - len(frozen_syms)),
            )

            # 2a. Exit rebalanceable sleeve positions that lost signal or flipped sign
            for sym in list(incumbents):
                tgt_w = targets.get(sym, 0.0)
                cur_side = incumbents[sym]
                if tgt_w == 0.0 or (cur_side > 0) != (tgt_w > 0):
                    pos = s_state["positions"].pop(sym)
                    px = D(valid_quotes[sym]["price"])
                    pnl = D(pos["qty"]) * (px - D(pos["entry"]))
                    s_state["realized"] = str(D(s_state["realized"]) + pnl)
                    reason_hints[sym] = "OPPOSITE_SIGNAL" if (tgt_w != 0.0 and sym not in cooldown_syms) else "TREND_EXIT"

            # 2b. Recompute sleeve equity & open ONLY new positions (`open_close_only=True`) within <= 1.00x sleeve cap
            eq_s = _sleeve_equity(s_state, valid_quotes)
            used_gross = sum(
                (
                    abs(D(pos["qty"])) * (D(valid_quotes[sym]["price"]) if sym in valid_quotes else D(pos["mark_px"]))
                    for sym, pos in s_state["positions"].items()
                ),
                D(0),
            )
            avail_gross = max(D(0), D(str(spec.max_gross_lev)) * eq_s - used_gross)
            new_desired: dict[str, Decimal] = {}
            if eq_s > D(25):
                for sym, w in targets.items():
                    if sym in s_state["positions"] or sym in blocked_new or sym not in valid_quotes:
                        continue
                    new_desired[sym] = min(D(str(f"{abs(w):.8f}")), D(str(spec.max_slot_lev))) * eq_s
            tot_new = sum(new_desired.values(), D(0))
            scale = min(D(1), avail_gross / tot_new) if tot_new > D(0) else D(0)

            for sym, raw_notional in new_desired.items():
                if len(s_state["positions"]) >= spec.top_k:
                    break
                notional = min(raw_notional * scale, max(D(0), D(str(spec.max_gross_lev)) * eq_s - used_gross))
                if notional < MIN_TRADE_NOTIONAL:
                    continue
                if not tradable_fn(session, sym):
                    continue
                px = D(valid_quotes[sym]["price"])
                w = targets[sym]
                side = 1 if w > 0 else -1
                qty = (notional / px) * D(side)
                f = f_map[sym]
                r_unit = f["r_down"] if (spec.use_semi_vol and side > 0) else (
                    f["r_up"] if (spec.use_semi_vol and side < 0) else f["r_yz"]
                )
                r_px = max(px * D(str(max(0.008, r_unit))), D("1e-9"))
                stop_px = px - D(side) * D(str(spec.sl_r)) * r_px
                s_state["positions"][sym] = {
                    "qty": str(qty),
                    "entry": str(px),
                    "opened": now,
                    "r_px": str(r_px),
                    "peak_px": str(px),
                    "peak_bar": (now // MINUTE) * MINUTE,
                    "stop_px": str(stop_px),
                    "stage": 0,
                    "ext_atr": round(float(f["ext_atr"]), 4),
                    "mark_px": str(px),
                }
                used_gross += notional

            s_state["decision"] = end_s
            last_audit[spec.key] = {
                "end": end_s,
                "equity": str(round(_sleeve_equity(s_state, valid_quotes), 4)),
                "targets": {sym: round(w, 5) for sym, w in targets.items()},
                "top": sorted(audit.items(), key=lambda kv: -abs(kv[1]["entry"]))[:5],
            }
            account.decision = max(int(account.decision or 0), end_s)

        if not any_computed and not open_trades and not any(sleeves[k]["positions"] for k in ("alpha", "beta")):
            account.status = "WAITING_BARS"
        state["last_decision"] = last_audit

    # 3. Project netted positions (`alpha + beta`) to `SimulationTrade` rows & update account state
    _reconcile_net_trades(session, account, open_trades, sleeves, valid_quotes, now, reason_hints, exit_px_hints)
    state["sleeves"] = sleeves
    account.signal_state = state
