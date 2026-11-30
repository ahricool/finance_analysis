"""Multi-scale FA Q(S, E~, M, D), continuation/compression triggers and 2-tier 24h-ATR ratchet."""

from __future__ import annotations

from decimal import Decimal
import math

ELITE_1X = "fa_core_elite_1x"
GROWTH_155X = "fa_core_growth_155x"
STRICT_BRK_1H = "fa_strict_trigger_1h"
FA_CORE_TYPES = frozenset({ELITE_1X, GROWTH_155X, STRICT_BRK_1H})

MINUTE = 60_000
STEP_15M = 15 * MINUTE
HOUR = 60 * MINUTE
DAY = 24 * HOUR

WRAPPER_MULT = {
    "SOXLUSDT": 3.0,
    "SOXSUSDT": 3.0,
    "KORUUSDT": 3.0,
    "SNXXUSDT": 2.0,
    "SKHYUSDT": 2.0,
}
CLUSTER_MAP = {
    "BTCUSDT": 1, "ETHUSDT": 1, "SOLUSDT": 1, "ZECUSDT": 1,
    "NVDAUSDT": 2, "MUUSDT": 2, "SNDKUSDT": 2, "QQQUSDT": 2,
    "SOXLUSDT": 2, "SOXSUSDT": 2, "SNXXUSDT": 2, "SKHYUSDT": 2, "SKHYNIXUSDT": 2,
    "KORUUSDT": 3, "SPCXUSDT": 3, "ANTUSDT": 3,
    "XAUUSDT": 4, "XAGUSDT": 4,
    "CLUSDT": 5,
}
PAIR_GROUP_MAP = {
    "SOXLUSDT": 1, "SOXSUSDT": 1,
    "SNDKUSDT": 2, "SNXXUSDT": 2,
    "SKHYNIXUSDT": 3, "SKHYUSDT": 3,
}
SPLIT_RATIOS = (2.0, 3.0, 4.0, 5.0, 8.0, 10.0, 15.0, 20.0, 25.0, 50.0)


def decimal(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("NONFINITE_FA_CORE_DATA")
    return result


def _unit(val: float) -> float:
    return 0.0 if val < 0.0 else (1.0 if val > 1.0 else val)


def _clip(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def parse_candle(row: dict) -> tuple[int, float, float, float, float, float, float] | None:
    try:
        ts = int(row["timestamp"])
        o = float(row["open"])
        h = float(row["high"])
        lo = float(row["low"])
        c = float(row["close"])
        v = float(row.get("volume", 0.0))
        q = float(row.get("turnover", 0.0))
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(lo) and math.isfinite(c)):
        return None
    if not (0.0 < lo <= min(o, c) <= max(o, c) <= h) or v < 0.0 or q < 0.0:
        return None
    return ts, o, h, lo, c, v, q


def normalize_splits(
    bars: list[tuple[int, float, float, float, float, float, float]],
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Causally rescale prior history across unadjusted stock-perpetual splits (e.g. 20:1, 8:1)."""
    if len(bars) < 2:
        return list(bars)
    factors = [1.0] * len(bars)
    cum = 1.0
    for idx in range(len(bars) - 1, 0, -1):
        prev_c = bars[idx - 1][4]
        cur_o = bars[idx][1]
        if prev_c > 0.0 and cur_o > 0.0:
            ratio = prev_c / cur_o
            big = ratio if ratio >= 1.0 else (1.0 / ratio)
            if big >= 1.85 and any(abs(big - sr) / sr <= 0.06 for sr in SPLIT_RATIOS):
                cum /= ratio
        factors[idx - 1] = cum
    return [
        (ts, o * f, h * f, lo * f, c * f, v, q)
        for (ts, o, h, lo, c, v, q), f in zip(bars, factors)
    ]


def aggregate_buckets(
    closed_minutes: list[dict],
    end: int,
    bucket_ms: int,
    max_buckets: int,
) -> list[tuple[int, float, float, float, float, float, float]]:
    start = end - max_buckets * bucket_ms
    buckets: dict[int, list[tuple[int, float, float, float, float, float, float]]] = {}
    for row in closed_minutes:
        if row.get("closed") is not True:
            continue
        parsed = parse_candle(row)
        if parsed is None or not (start <= parsed[0] < end):
            continue
        b_ts = parsed[0] // bucket_ms * bucket_ms
        buckets.setdefault(b_ts, []).append(parsed)
    out = []
    for b_ts in sorted(buckets):
        seq = sorted(buckets[b_ts], key=lambda item: item[0])
        out.append((
            b_ts,
            seq[0][1],
            max(x[2] for x in seq),
            min(x[3] for x in seq),
            seq[-1][4],
            sum(x[5] for x in seq),
            sum(x[6] for x in seq),
        ))
    return normalize_splits(out)


def build_daily_series(
    daily_rows: list[dict],
    closed_minutes: list[dict],
    end: int,
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Combine confirmed UTC daily bars strictly prior to the trailing 24h window with the trailing 24h bar."""
    cutoff = end - DAY
    hist = []
    for row in daily_rows:
        parsed = parse_candle(row)
        if parsed is not None and parsed[0] + DAY <= end:
            hist.append(parsed)
    hist.sort(key=lambda item: item[0])
    tail_24h = aggregate_buckets(closed_minutes, end, DAY, 1)
    if tail_24h:
        kept = [b for b in hist if b[0] + DAY <= cutoff + 12 * HOUR]
        kept.append((end - DAY, *tail_24h[-1][1:]))
        return normalize_splits(kept)
    return normalize_splits(hist)


def scaled_window_q(
    bars: list[tuple[int, float, float, float, float, float, float]],
    window_len: int,
    ref_n: float = 12.0,
) -> tuple[float, float, float] | None:
    """FA `scoring.py::window_score` with sqrt(N) diffusive efficiency scaling and continuous sign."""
    if len(bars) < window_len or window_len < 2:
        return None
    sub = bars[-window_len:]
    y = [math.log(sub[0][1]), *[math.log(b[4]) for b in sub]]
    n_pts = len(y)
    x_mean = 0.5 * (n_pts - 1)
    y_mean = sum(y) / n_pts
    cov = sum((i - x_mean) * (yi - y_mean) for i, yi in enumerate(y))
    var_x = sum((i - x_mean) ** 2 for i in range(n_pts))
    var_y = sum((yi - y_mean) ** 2 for yi in y)
    slope = cov / var_x if var_x > 1e-18 else 0.0
    if var_y > 1e-18:
        sse = sum((yi - (y_mean + slope * (i - x_mean))) ** 2 for i, yi in enumerate(y))
        stability = _unit(1.0 - sse / var_y)
    else:
        stability = 0.0

    net = y[-1] - y[0]
    moves = [abs(y[i + 1] - y[i]) for i in range(window_len)]
    travel = sum(moves)
    max_step = max(moves) if moves else 0.0
    eff_raw = _unit(abs(net) / travel) if travel > 1e-12 else 0.0
    eff_scaled = _unit(eff_raw * math.sqrt(max(1.0, window_len / ref_n)))

    trs = []
    prev_p = sub[0][1]
    for b in sub:
        trs.append(max(math.log(b[2] / b[3]), abs(math.log(b[2] / prev_p)), abs(math.log(b[3] / prev_p))))
        prev_p = b[4]
    atr_log = sum(trs) / window_len
    scale = atr_log * math.sqrt(float(window_len))
    strength = abs(net) / scale if scale > 1e-12 else 0.0
    sign = 1.0 if net > 1e-12 else (-1.0 if net < -1e-12 else 0.0)
    if sign == 0.0 or scale <= 1e-12:
        return 0.0, eff_scaled, atr_log

    peak = 0.0
    max_dd = 0.0
    run = 0
    longest = 0
    for k in range(1, n_pts):
        oriented = (y[k] - y[0]) * sign
        if oriented > peak:
            peak = oriented
        dd = peak - oriented
        if dd > max_dd:
            max_dd = dd
        if dd > 1e-10:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 0

    adv = max_dd / scale
    dur = longest / float(window_len)
    disturbance = 0.7 * (1.0 - _unit(adv)) + 0.3 * (1.0 - _unit(dur))
    raw_q = 100.0 * (
        0.30 * stability + 0.30 * eff_scaled + 0.25 * _unit(strength / 1.75) + 0.15 * disturbance
    )
    gate = _unit(strength / 0.85) * _unit(eff_scaled / 0.14)
    quality = raw_q * gate

    conc = max_step / travel if travel > 1e-12 else 0.0
    rec_n = min(4, max(1, window_len // 4))
    rec_move = (y[-1] - y[window_len - rec_n]) * sign
    if conc >= 0.65 and rec_move < 0.15 * abs(net):
        quality = min(quality, 35.0) * 0.5
    if slope * sign <= 0.0:
        quality *= 0.25
    return sign * quality, eff_scaled, atr_log


def _ema_and_atr(bars: list[tuple[int, float, float, float, float, float, float]], span: int = 20) -> tuple[float, float]:
    sub = bars[-span:]
    ema = math.log(sub[0][4])
    alpha = 2.0 / (span + 1.0)
    trs = []
    prev_c = sub[0][1]
    for b in sub:
        lc = math.log(b[4])
        ema += alpha * (lc - ema)
        trs.append(max(math.log(b[2] / b[3]), abs(math.log(b[2] / prev_c)), abs(math.log(b[3] / prev_c))))
        prev_c = b[4]
    return ema, (sum(trs) / len(trs) if trs else 0.0)


def _tested_edge_1m(
    background: list[tuple[int, float, float, float, float, float, float]],
    side: int,
    edge: float,
    scale: float,
) -> bool:
    first_idx = None
    retreated = False
    for idx, b in enumerate(background):
        extreme = side * (b[2] if side > 0 else b[3])
        if edge - extreme <= 0.5 * scale:
            if first_idx is None:
                first_idx = idx
            elif retreated and idx - first_idx >= 5:
                return True
        elif first_idx is not None and edge - side * b[4] >= scale:
            retreated = True
    return False


def micro_fa_signals(
    bars_1m: list[tuple[int, float, float, float, float, float, float]],
) -> dict[str, float]:
    """Evaluate native 1m FA continuation/recovery/tested-edge triggers on trailing 120 closed bars."""
    res = {"micro_ext": 0.0, "opp_rec": 0.0, "opp_cont": 0.0, "opp_alert95": 0.0}
    if len(bars_1m) < 25:
        return res
    tail = bars_1m[-120:]
    ema20, atr20_log = _ema_and_atr(tail, 20)
    last = tail[-1]
    if atr20_log > 1e-12:
        res["micro_ext"] = abs(math.log(last[4]) - ema20) / atr20_log

    if len(tail) < 65:
        return res
    price_atr = sum(
        max(b[2] - b[3], abs(b[2] - p[4]), abs(b[3] - p[4]))
        for p, b in zip(tail[-21:-1], tail[-20:])
    ) / 20.0
    if price_atr <= 1e-12:
        return res

    q60 = scaled_window_q(tail, 60, ref_n=60.0)
    dir60 = 1 if (q60 and q60[0] >= 35.0) else (-1 if (q60 and q60[0] <= -35.0) else 0)
    ema_px = math.exp(ema20)
    prev = tail[-2]
    # 1. FA `trend_recovery`: pullback touching EMA20 followed by 2-bar non-climax bounce
    if dir60 != 0 and res["micro_ext"] < 2.2:
        touched = any(
            (b[3] <= ema_px + 0.5 * price_atr if dir60 > 0 else b[2] >= ema_px - 0.5 * price_atr)
            for b in tail[-8:-2]
        )
        rng_ok = (last[2] - last[3]) <= 2.2 * price_atr
        if touched and rng_ok:
            if dir60 > 0 and prev[4] >= ema_px and last[4] > prev[4] and last[4] > last[1]:
                res["opp_rec"] = 1.0
            elif dir60 < 0 and prev[4] <= ema_px and last[4] < prev[4] and last[4] < last[1]:
                res["opp_rec"] = -1.0

    # 2. FA `trend_continuation`: 24m impulse + 3-bar tight pause + clean close breakout
    q24 = scaled_window_q(tail[:-4], 24, ref_n=24.0)
    if q24 is not None and abs(q24[0]) >= 45.0:
        side = 1 if q24[0] > 0 else -1
        pause = tail[-4:-1]
        p_hi = max(b[2] for b in pause)
        p_lo = min(b[3] for b in pause)
        if (p_hi - p_lo) <= 1.4 * price_atr and (last[2] - last[3]) <= 1.8 * price_atr:
            if side > 0 and last[4] > p_hi + 0.10 * price_atr:
                res["opp_cont"] = 1.0
            elif side < 0 and last[4] < p_lo - 0.10 * price_atr:
                res["opp_cont"] = -1.0

    # 3. PR #561 `tested_edge` 60m breakout with top-20% bar close confirmation
    bg = tail[-62:-2]
    leg = tail[-2:]
    for side in (1, -1):
        edge = max(side * (b[2] if side > 0 else b[3]) for b in bg)
        if not _tested_edge_1m(bg, side, edge, price_atr):
            continue
        hi2 = max(leg[0][2], leg[1][2])
        lo2 = min(leg[0][3], leg[1][3])
        if hi2 <= lo2:
            continue
        c_last = side * leg[1][4]
        c_prev = side * leg[0][4]
        dist = (c_last - edge) / price_atr
        pos = (c_last - (lo2 if side > 0 else -hi2)) / (hi2 - lo2)
        if c_prev > edge and c_last > c_prev and dist >= 0.50 and pos >= 0.80:
            res["opp_alert95"] = float(side)
            break
    return res


def trailing_meso_extension(closed_minutes: list[dict], now_end: int) -> float | None:
    """Compute current 15m EMA20 extension in ATR units from confirmed closed 1m bars."""
    b15 = aggregate_buckets(closed_minutes, now_end, STEP_15M, 24)
    if len(b15) < 10:
        return None
    ema15, atr15 = _ema_and_atr(b15, min(20, len(b15)))
    if atr15 <= 1e-12:
        return None
    return abs(math.log(b15[-1][4]) - ema15) / atr15


def contract_features(
    symbol: str,
    closed_minutes: list[dict],
    daily_rows: list[dict],
    end: int,
    *,
    buy_share: float | None = None,
    funding_rate: float | None = None,
    spread_bps: float | None = None,
) -> dict | None:
    """Compute causal multi-scale FA features for one contract at boundary `end`."""
    parsed_1m = sorted(
        (p for r in closed_minutes if r.get("closed") is True and (p := parse_candle(r)) and p[0] < end),
        key=lambda item: item[0],
    )
    if len(parsed_1m) < 180 or parsed_1m[-1][0] < end - 5 * MINUTE:
        return None
    norm_1m = normalize_splits(parsed_1m[-1440:])
    b15 = aggregate_buckets(closed_minutes, end, STEP_15M, 96)
    b60 = aggregate_buckets(closed_minutes, end, HOUR, 24)
    b1d = build_daily_series(daily_rows, closed_minutes, end)
    if len(b15) < 16 or len(b60) < 12:
        return None

    # Meso Q~ (4h, 8h, 16h on 15m buckets)
    meso_parts = []
    for w_len, wt in ((16, 0.25), (32, 0.40), (64, 0.35)):
        q_res = scaled_window_q(b15, w_len, ref_n=12.0)
        if q_res is not None:
            meso_parts.append((q_res[0], wt))
    if not meso_parts:
        return None
    meso_wsum = sum(wt for _, wt in meso_parts)
    meso_score = sum(q * wt for q, wt in meso_parts) / meso_wsum

    ema15, atr15 = _ema_and_atr(b15, min(20, len(b15)))
    meso_ext = abs(math.log(b15[-1][4]) - ema15) / atr15 if atr15 > 1e-12 else 0.0

    # Controlled 15m pullback-resume
    meso_pb = 0.0
    if len(b15) >= 12 and abs(meso_score) >= 18.0 and atr15 > 1e-12:
        m_sign = 1.0 if meso_score > 0.0 else -1.0
        ema_px = math.exp(ema15)
        recent_retrace = any(
            (math.log(b[3] / ema_px) / atr15 <= 0.65 if m_sign > 0 else math.log(ema_px / b[2]) / atr15 <= 0.65)
            for b in b15[-6:-1]
        )
        bar_tr = math.log(b15[-1][2] / b15[-1][3])
        resumed = (b15[-1][4] > b15[-2][4]) if m_sign > 0 else (b15[-1][4] < b15[-2][4])
        if recent_retrace and resumed and meso_ext < 2.2 and bar_tr <= 2.2 * atr15:
            meso_pb = m_sign * min(100.0, abs(meso_score) * 1.15)

    # Macro Q~ (12h & 24h on 1h buckets + 2d, 5d, 10d on 24h/daily series)
    mac_parts = []
    for w_h, wt in ((12, 0.14), (24, 0.22)):
        q_h = scaled_window_q(b60, w_h, ref_n=12.0)
        if q_h is not None:
            mac_parts.append((q_h[0], wt))
    for w_d, wt in ((2, 0.24), (5, 0.22), (10, 0.18)):
        q_d = scaled_window_q(b1d, w_d, ref_n=1.5)
        if q_d is not None:
            mac_parts.append((q_d[0], wt))
    if not mac_parts:
        return None
    mac_wsum = sum(wt for _, wt in mac_parts)
    macro_raw = sum(q * wt for q, wt in mac_parts) / mac_wsum

    # Multi-hour volatility compression held breakout (16 x 1h box)
    comp_brk = 0.0
    if len(b60) >= 18:
        box = b60[-18:-2]
        q_box = scaled_window_q(box, 16, ref_n=12.0)
        atr_bg = sum(math.log(b[2] / b[3]) for b in b60[-min(24, len(b60)):]) / min(24, len(b60))
        if q_box is not None and atr_bg > 1e-12:
            _, eff_box, atr_box = q_box
            if eff_box <= 0.48 and atr_box <= 0.96 * atr_bg:
                b_hi = max(b[2] for b in box)
                b_lo = min(b[3] for b in box)
                buf = 0.20 * atr_bg * b60[-1][4]
                if b60[-2][4] > b_hi + buf and b60[-1][4] > b60[-2][4]:
                    comp_brk = 80.0
                elif b60[-2][4] < b_lo - buf and b60[-1][4] < b60[-2][4]:
                    comp_brk = -80.0

    # 24h volatility unit `r_unit` (blending trailing 24h range and 14d daily ATR)
    atr_1h = sum(
        max(b[2] - b[3], abs(b[2] - p[4]), abs(b[3] - p[4])) / b[4]
        for p, b in zip(b60[:-1], b60[1:])
    ) / max(1, len(b60) - 1)
    r_24h = atr_1h * math.sqrt(24.0)
    if len(b1d) >= 5:
        d_sub = b1d[-min(15, len(b1d)):]
        d_trs = [
            max(b[2] - b[3], abs(b[2] - p[4]), abs(b[3] - p[4])) / b[4]
            for p, b in zip(d_sub[:-1], d_sub[1:])
        ]
        r_daily = sum(d_trs) / len(d_trs)
        r_unit = _clip(0.5 * r_24h + 0.5 * r_daily, 0.012, 0.12)
    else:
        r_unit = _clip(r_24h, 0.012, 0.12)

    last_close = norm_1m[-1][4]
    ret_24h = last_close / b60[0][1] - 1.0
    ret_3d = (last_close / b1d[-3][1] - 1.0) if len(b1d) >= 3 else ret_24h
    micro = micro_fa_signals(norm_1m)

    return {
        "symbol": symbol,
        "close": last_close,
        "raw_close": parsed_1m[-1][4],
        "macro_raw": macro_raw,
        "meso_score": meso_score,
        "meso_ext": meso_ext,
        "meso_pb_resume": meso_pb,
        "comp_brk": comp_brk,
        "r_unit": r_unit,
        "ret_24h": ret_24h,
        "ret_3d": ret_3d,
        "buy_share": buy_share,
        "funding_rate": funding_rate,
        "spread_bps": spread_bps,
        **micro,
    }


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def score_universe(features_list: list[dict], settings: dict) -> dict[str, dict]:
    """Compute cross-sectional FA hold_score, entry_score and eligibility across available contracts."""
    if not features_list:
        return {}
    rs1 = [f["ret_24h"] / max(f["r_unit"], 0.01) for f in features_list]
    rs3 = [f["ret_3d"] / max(f["r_unit"], 0.01) for f in features_list]
    med1 = _median(rs1) if len(features_list) >= 2 else 0.0
    med3 = _median(rs3) if len(features_list) >= 2 else 0.0

    flow_raw: dict[str, float] = {}
    for f in features_list:
        bs = f.get("buy_share")
        if bs is not None and math.isfinite(bs) and 0.0 < bs < 1.0:
            flow_raw[f["symbol"]] = _clip((bs - 0.50) / 0.04, -3.0, 3.0)
    flow_med = _median(list(flow_raw.values())) if len(flow_raw) >= 2 else 0.0

    fr_raw: dict[str, float] = {}
    for f in features_list:
        fr = f.get("funding_rate")
        if fr is not None and math.isfinite(fr):
            fr_raw[f["symbol"]] = _clip(fr / 0.0003, -3.0, 3.0)
    fr_med = _median(list(fr_raw.values())) if len(fr_raw) >= 2 else 0.0

    w_mac = float(settings.get("w_macro", 0.46))
    w_mes = float(settings.get("w_meso", 0.34))
    w_cnt = float(settings.get("w_cont", 0.24))
    w_brk = float(settings.get("w_brk", 0.16))
    w_flw = float(settings.get("w_flow", 0.10))
    w_cry = float(settings.get("w_carry", 0.16))
    max_ext = float(settings.get("max_ext_atr", 2.40))
    max_spread = float(settings.get("max_spread_bps", 15.0))
    policy = settings.get("universe_policy", "all19_tiered")
    req_trig = bool(settings.get("require_trigger", False))

    w_slow_den = max(w_mac + w_mes + 0.5 * w_flw + w_cry, 1e-6)
    scored: dict[str, dict] = {}
    for f, r1, r3 in zip(features_list, rs1, rs3):
        sym = f["symbol"]
        if len(features_list) >= 2:
            rs_z = _clip(0.5 * (r1 - med1) + 0.5 * (r3 - med3), -2.5, 2.5)
        else:
            rs_z = _clip(0.35 * (0.5 * r1 + 0.5 * r3), -2.5, 2.5)
        macro_score = _clip(0.75 * f["macro_raw"] + 10.0 * rs_z, -100.0, 100.0)
        mac = macro_score / 100.0
        mes = f["meso_score"] / 100.0

        flw = 0.0
        if sym in flow_raw:
            fz = 0.5 * flow_raw[sym] + 0.5 * (flow_raw[sym] - flow_med)
            flw = _clip(fz / 2.2, -1.0, 1.0)

        cry = 0.0
        if sym in fr_raw:
            cz = 0.65 * fr_raw[sym] + 0.35 * (fr_raw[sym] - fr_med)
            cry = _clip(cz / 2.5, -1.0, 1.0)
            # Trend-gated carry: block positive-funding retail long trap during strong macro downtrend
            if mac < -0.20 and (f.get("funding_rate") or 0.0) > 0.0:
                cry = 0.0

        hold_sc = (w_mac * mac + w_mes * mes + 0.5 * w_flw * flw + w_cry * cry) / w_slow_den
        h_sign = 1.0 if hold_sc > 0.04 else (-1.0 if hold_sc < -0.04 else 0.0)

        cont_trig = _clip(
            0.65 * (f["meso_pb_resume"] / 100.0) + 0.25 * f["opp_rec"] + 0.10 * f["opp_cont"],
            -1.0,
            1.0,
        )
        aligned_cont = cont_trig if cont_trig * h_sign > 0.0 else 0.0

        brk_trig = _clip(0.70 * (f["comp_brk"] / 100.0) + 0.30 * f["opp_alert95"], -1.0, 1.0)
        aligned_brk = brk_trig if brk_trig * h_sign > 0.0 else 0.0

        entry_sc = hold_sc + w_cnt * aligned_cont + w_brk * aligned_brk + 0.5 * w_flw * flw

        is_wrap = sym in WRAPPER_MULT
        allow = True
        if policy == "primary14_1x" and is_wrap:
            allow = False
        if f["meso_ext"] >= max_ext or f["micro_ext"] >= max_ext + 0.4:
            allow = False
        if f.get("spread_bps") is not None and f["spread_bps"] > max_spread:
            allow = False
        if req_trig and not (aligned_cont * h_sign > 0.03 or aligned_brk * h_sign > 0.03):
            allow = False

        scored[sym] = {
            "symbol": sym,
            "production_close": f["raw_close"],
            "hold_score": round(hold_sc, 6),
            "entry_score": round(entry_sc, 6),
            "macro_score": round(macro_score, 2),
            "meso_score": round(f["meso_score"], 2),
            "meso_ext": round(f["meso_ext"], 3),
            "r_unit": f["r_unit"],
            "allow_entry": allow,
            "wrapper_mult": WRAPPER_MULT.get(sym, 1.0),
            "cluster": CLUSTER_MAP.get(sym, 6),
            "pair_group": PAIR_GROUP_MAP.get(sym, 0),
        }
    return scored


def select_portfolio(
    scored: dict[str, dict],
    incumbents: dict[str, int],
    settings: dict,
) -> dict[str, float]:
    """Select Top-K signed target weights (`[-max_slot, +max_slot]`) with hysteresis and risk parity."""
    if not scored:
        return {}
    entry_th = float(settings.get("entry_th", 0.30))
    hold_th = float(settings.get("hold_th", -0.08))
    inc_bonus = float(settings.get("incumbent_bonus", 0.06))
    top_k = int(settings.get("top_k", 3))
    cluster_cap = int(settings.get("cluster_cap", 2))
    max_gross = float(settings.get("max_gross_leverage", 1.00))
    max_slot = float(settings.get("max_slot_leverage", 0.45))
    target_vol = float(settings.get("target_port_vol", 0.30))
    tiered = settings.get("universe_policy", "all19_tiered") == "all19_tiered"
    long_only = settings.get("direction", "BOTH") == "LONG"

    strong_cnt = sum(1 for item in scored.values() if abs(item["hold_score"]) >= entry_th * 0.85)
    candidates = []
    for sym, item in scored.items():
        cur_side = incumbents.get(sym, 0)
        h_sc = item["hold_score"]
        e_sc = item["entry_score"]
        if cur_side != 0:
            if cur_side * h_sc >= hold_th:
                side = float(cur_side)
                rank = abs(h_sc) + inc_bonus
                strength = abs(h_sc)
            elif (-cur_side) * e_sc >= entry_th + 0.08 and item["allow_entry"] and (not long_only or -cur_side > 0):
                side = float(-cur_side)
                rank = abs(e_sc)
                strength = abs(e_sc)
            else:
                continue
        else:
            if not item["allow_entry"]:
                continue
            if long_only and e_sc <= 0.0:
                continue
            if abs(e_sc) < entry_th or abs(h_sc) < max(0.14, hold_th + 0.08) or e_sc * h_sc <= 0.0:
                continue
            side = 1.0 if e_sc > 0.0 else -1.0
            rank = abs(e_sc)
            strength = abs(e_sc)
        candidates.append((rank, sym, side, strength, item))

    candidates.sort(key=lambda row: (-row[0], row[1]))
    chosen = []
    cl_used: dict[int, int] = {}
    pg_used: set[int] = set()
    for _, sym, side, strength, item in candidates:
        if len(chosen) >= top_k:
            break
        cid = item["cluster"]
        if cl_used.get(cid, 0) >= cluster_cap:
            continue
        pg = item["pair_group"]
        if pg > 0 and pg in pg_used:
            continue
        chosen.append((sym, side, strength, item))
        cl_used[cid] = cl_used.get(cid, 0) + 1
        if pg > 0:
            pg_used.add(pg)

    if not chosen:
        return {}
    raw_w = []
    for _, _, strength, item in chosen:
        ru = max(item["r_unit"], 0.012)
        wm = item["wrapper_mult"] if tiered else 1.0
        raw_w.append((1.0 / ru / wm) * (0.75 + 0.25 * min(strength, 1.0)))
    w_sum = sum(raw_w)
    norm_w = [w / w_sum for w in raw_w]

    var_s = 0.0
    for i, (_, _, _, item_i) in enumerate(chosen):
        vi = norm_w[i] * max(item_i["r_unit"], 0.012) * math.sqrt(365.0)
        var_s += vi * vi
        for k in range(i + 1, len(chosen)):
            vk = norm_w[k] * max(chosen[k][3]["r_unit"], 0.012) * math.sqrt(365.0)
            var_s += 2.0 * 0.45 * vi * vk
    est_vol = math.sqrt(max(var_s, 1e-8))
    gross = min(max_gross, target_vol / est_vol) if target_vol > 0.0 else max_gross
    if len(scored) >= 4 and strong_cnt < 2:
        gross *= 0.55

    targets: dict[str, float] = {}
    for idx, (sym, side, _, item) in enumerate(chosen):
        slot_cap = max_slot / item["wrapper_mult"] if tiered else max_slot
        w_mag = min(norm_w[idx] * gross, slot_cap)
        if w_mag >= 0.02:
            targets[sym] = side * w_mag
    return targets


def exit_profile(
    r_unit: float,
    settings: dict,
    entry_price: Decimal | str | float,
    *,
    apply_stop_cap: bool = False,
) -> dict[str, str]:
    ru = decimal(f"{_clip(float(r_unit), 0.012, 0.12):.8f}")
    sl_r = decimal(settings.get("sl_r", "2.30"))
    t1_trig = decimal(settings.get("t1_trig_r", "2.15"))
    t1_lock = decimal(settings.get("t1_lock_r", "0.35"))
    t2_trig = decimal(settings.get("t2_trig_r", "3.65"))
    trail_r = decimal(settings.get("trail_r", "1.55"))
    init_stop = ru * sl_r
    if apply_stop_cap and settings.get("stop_pct") is not None:
        init_stop = min(init_stop, decimal(settings["stop_pct"]) / Decimal(100))
    ep = decimal(entry_price)
    return {
        "r_unit": str(ru),
        "initial_stop": str(init_stop),
        "tier1_trigger": str(ru * t1_trig),
        "tier1_lock": str(ru * t1_lock),
        "tier2_trigger": str(ru * t2_trig),
        "trail_dist": str(ru * trail_r),
        "peak_price": str(ep),
        "peak_bar": "0",
    }


def valid_profile(profile: dict | None, stop_pct: str | Decimal | None = None) -> bool:
    if not isinstance(profile, dict):
        return False
    required = ("r_unit", "initial_stop", "tier1_trigger", "tier1_lock", "tier2_trigger", "trail_dist")
    try:
        vals = {k: decimal(profile[k]) for k in required}
        if not (Decimal("0.01") <= vals["r_unit"] <= Decimal("0.15")):
            return False
        if any(v <= 0 for v in vals.values()):
            return False
        if stop_pct is not None and vals["initial_stop"] > decimal(stop_pct) / Decimal(100):
            return False
        return True
    except (KeyError, ValueError, ArithmeticError):
        return False


def advance_peak(
    profile: dict,
    stage: int,
    entry_price: Decimal | str | float,
    closed_close: Decimal | str | float,
    bar_ts: int,
    signed_quantity: Decimal | float,
) -> tuple[dict, int]:
    """Update close-confirmed favorable peak and monotonic ratchet tier (`0 -> 1 -> 2`)."""
    entry = decimal(entry_price)
    close = decimal(closed_close)
    if entry <= 0 or close <= 0 or not signed_quantity:
        return profile, stage
    prev_bar = int(profile.get("peak_bar", "0") or 0)
    peak = decimal(profile.get("peak_price", str(entry)))
    side = 1 if signed_quantity > 0 else -1
    if bar_ts > prev_bar:
        if (side > 0 and close > peak) or (side < 0 and close < peak):
            peak = close
        prev_bar = bar_ts
    mfe = (peak / entry - 1) * side
    new_stage = stage
    if mfe >= decimal(profile["tier2_trigger"]):
        new_stage = max(new_stage, 2)
    elif mfe >= decimal(profile["tier1_trigger"]):
        new_stage = max(new_stage, 1)
    updated = {**profile, "peak_price": str(peak), "peak_bar": str(prev_bar)}
    return updated, new_stage


def ratchet_check(
    profile: dict,
    stage: int,
    entry_price: Decimal | str | float,
    mark_price: Decimal | str | float,
    signed_quantity: Decimal | float,
    *,
    climax: bool = False,
) -> tuple[int, bool, str | None]:
    """Evaluate 5s live mark/quote price against active stop / 2-tier ratchet protection."""
    entry = decimal(entry_price)
    mark = decimal(mark_price)
    if entry <= 0 or mark <= 0 or stage not in (0, 1, 2) or not signed_quantity:
        raise ValueError("INVALID_FA_CORE_POSITION")
    side = Decimal(1 if signed_quantity > 0 else -1)
    move = (mark / entry - 1) * side
    if stage == 0:
        if move <= -decimal(profile["initial_stop"]):
            return 0, True, "INITIAL_STOP"
        return 0, False, None
    if stage == 1:
        if move <= decimal(profile["tier1_lock"]):
            return 1, True, "RATCHET_LOCK"
        return 1, False, None
    peak = decimal(profile.get("peak_price", str(entry)))
    trail = decimal(profile["trail_dist"]) * (Decimal("0.70") if climax else Decimal(1))
    if side > 0:
        floor_px = max(entry * (1 + decimal(profile["tier1_lock"])), peak * (1 - trail))
        triggered = mark <= floor_px
    else:
        ceil_px = min(entry * (1 - decimal(profile["tier1_lock"])), peak * (1 + trail))
        triggered = mark >= ceil_px
    return 2, triggered, ("RATCHET_TRAIL" if triggered else None)


def evaluate_single_contract(
    symbol: str,
    peer_inputs: list[dict],
    now: int,
    settings: dict,
    *,
    current_side: int = 0,
    require_window: bool = True,
) -> tuple[int, str | None, dict] | None:
    """Adapter for single-contract Demo execution & Live observation at `eval_minutes` boundary."""
    eval_ms = int(settings.get("eval_minutes", 240)) * MINUTE
    end = now // eval_ms * eval_ms
    if require_window and not (15_000 <= now - end <= 180_000):
        return None
    feats = []
    for item in peer_inputs:
        f = contract_features(
            item["symbol"],
            item.get("bars", []),
            item.get("daily", []),
            end,
            buy_share=item.get("buy_share"),
            funding_rate=item.get("funding_rate"),
            spread_bps=item.get("spread_bps"),
        )
        if f is not None:
            feats.append(f)
    scored = score_universe(feats, settings)
    target = scored.get(symbol)
    if target is None:
        return None

    hold_th = float(settings.get("hold_th", -0.08))
    entry_th = float(settings.get("entry_th", 0.30))
    long_only = settings.get("direction", "BOTH") == "LONG"
    h_sc = target["hold_score"]
    e_sc = target["entry_score"]

    direction = None
    exit_signal = False
    if current_side != 0:
        if current_side * h_sc < hold_th:
            exit_signal = True
            direction = "SHORT" if current_side > 0 else "LONG"
    elif target["allow_entry"] and abs(e_sc) >= entry_th and abs(h_sc) >= max(0.14, hold_th + 0.08) and e_sc * h_sc > 0:
        if not (long_only and e_sc < 0):
            direction = "LONG" if e_sc > 0 else "SHORT"

    profile = exit_profile(
        target["r_unit"], settings, target["production_close"], apply_stop_cap=True,
    )
    evidence = {
        "strategy_type": settings["strategy_type"],
        "production_close": str(decimal(f"{target['production_close']:.8f}")),
        "hold_score": f"{h_sc:.4f}",
        "entry_score": f"{e_sc:.4f}",
        "macro_score": f"{target['macro_score']:.2f}",
        "meso_score": f"{target['meso_score']:.2f}",
        "r_unit": f"{target['r_unit']:.6f}",
        "trend_exit": exit_signal,
        "exit_profile": profile,
    }
    return end, direction, evidence
