"""Multi-scale FA Q(S, E~, M, D), continuation/compression triggers and 2-tier 24h-ATR ratchet."""

from __future__ import annotations

from decimal import Decimal
import math

from finance_analysis.crypto_strategy.catalog import CORR_SWING
from finance_analysis.crypto_strategy import swing_risk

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
SPLIT_TOLERANCE = 0.08
REQUIRED_24H_MINUTES = 1440


def decimal(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("NONFINITE_FA_CORE_DATA")
    return result


def _unit(val: float) -> float:
    return 0.0 if val < 0.0 else (1.0 if val > 1.0 else val)


def _clip(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _is_split_ratio(ratio: float) -> bool:
    if not math.isfinite(ratio) or ratio <= 0.0:
        return False
    big = ratio if ratio >= 1.0 else (1.0 / ratio)
    return big >= 1.85 and any(abs(big - sr) / sr <= SPLIT_TOLERANCE for sr in SPLIT_RATIOS)


def parse_candle(row: dict) -> tuple[int, float, float, float, float, float, float] | None:
    if not isinstance(row, dict):
        return None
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
    *,
    next_open: float | None = None,
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Rescale raw OHLC across splits, optionally aligning history to the following bar's open."""
    if not bars:
        return []
    out: list[tuple[int, float, float, float, float, float, float]] = [bars[0]] * len(bars)
    cum = 1.0
    for idx in range(len(bars) - 1, -1, -1):
        ts, o, h, lo, c, v, q = bars[idx]
        if next_open is not None and next_open > 0.0 and _is_split_ratio(c / next_open):
            cum /= c / next_open
        eff_o, eff_h, eff_lo = o, h, lo
        if o > 0.0 and c > 0.0 and _is_split_ratio(o / c):
            intra = o / c
            eff_o = o / intra
            if intra > 1.0:
                eff_h = max(eff_o, c, h / intra)
                eff_lo = min(eff_o, c, lo)
            else:
                eff_h = max(eff_o, c, h)
                eff_lo = min(eff_o, c, lo / intra)
        out[idx] = (ts, eff_o * cum, eff_h * cum, eff_lo * cum, c * cum, v, q)
        next_open = eff_o
    return out


def validated_closed_minutes(
    closed_minutes: list[dict],
    end: int,
    *,
    now: int | None = None,
) -> list[tuple[int, float, float, float, float, float, float]] | None:
    """Verify exact 1440-bar closed 1m grid `[end - 24h, end)` and live tail freshness up to `now`."""
    if end % MINUTE != 0:
        return None
    effective_now = end if now is None else max(end, int(now))
    latest_minute = effective_now // MINUTE * MINUTE
    required_last = latest_minute - MINUTE
    if required_last < end - MINUTE:
        return None
    required_first = end - DAY

    indexed: dict[int, tuple[int, float, float, float, float, float, float]] = {}
    for row in closed_minutes:
        if not isinstance(row, dict) or row.get("closed") is not True:
            continue
        parsed = parse_candle(row)
        if parsed is None or parsed[0] % MINUTE != 0 or parsed[0] >= latest_minute:
            continue
        indexed[parsed[0]] = parsed

    if any(ts not in indexed for ts in range(required_first, required_last + MINUTE, MINUTE)):
        return None
    return [indexed[ts] for ts in range(required_first, end, MINUTE)]


def _aggregate_normalized_minutes(
    norm_1m: list[tuple[int, float, float, float, float, float, float]],
    end: int,
    bucket_ms: int,
    max_buckets: int,
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Aggregate already split-normalized 1m bars into complete rolling `[end - k*B, end - (k-1)*B)` buckets."""
    expected = bucket_ms // MINUTE
    start = end - max_buckets * bucket_ms
    buckets: dict[int, list[tuple[int, float, float, float, float, float, float]]] = {}
    for bar in norm_1m:
        ts = bar[0]
        if not (start <= ts < end):
            continue
        b_idx = (ts - start) // bucket_ms
        b_ts = start + b_idx * bucket_ms
        buckets.setdefault(b_ts, []).append(bar)
    out = []
    for b_ts in sorted(buckets):
        seq = sorted(buckets[b_ts], key=lambda item: item[0])
        if len(seq) != expected:
            continue
        if seq[0][0] != b_ts or seq[-1][0] != b_ts + bucket_ms - MINUTE:
            continue
        out.append((
            b_ts,
            seq[0][1],
            max(x[2] for x in seq),
            min(x[3] for x in seq),
            seq[-1][4],
            sum(x[5] for x in seq),
            sum(x[6] for x in seq),
        ))
    return out


def aggregate_buckets(
    closed_minutes: list[dict],
    end: int,
    bucket_ms: int,
    max_buckets: int,
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Normalize splits on closed 1m OHLC first, then emit only complete contiguous buckets."""
    start = end - max_buckets * bucket_ms
    indexed: dict[int, tuple[int, float, float, float, float, float, float]] = {}
    for row in closed_minutes:
        if not isinstance(row, dict) or row.get("closed") is not True:
            continue
        parsed = parse_candle(row)
        if parsed is None or parsed[0] % MINUTE != 0 or not (start <= parsed[0] < end):
            continue
        indexed[parsed[0]] = parsed
    if not indexed:
        return []
    norm_1m = normalize_splits([indexed[ts] for ts in sorted(indexed)])
    return _aggregate_normalized_minutes(norm_1m, end, bucket_ms, max_buckets)


def build_daily_series(
    daily_rows: list[dict],
    closed_minutes: list[dict],
    end: int,
    *,
    norm_1m: list[tuple[int, float, float, float, float, float, float]] | None = None,
) -> list[tuple[int, float, float, float, float, float, float]]:
    """Synthesize exact 1440-minute `[end - 24h, end)` bar and prepend non-overlapping UTC daily bars."""
    cutoff = end - DAY
    hist_map: dict[int, tuple[int, float, float, float, float, float, float]] = {}
    for row in daily_rows:
        parsed = parse_candle(row)
        if parsed is not None and parsed[0] + DAY <= cutoff:
            hist_map[parsed[0]] = parsed
    hist = [hist_map[ts] for ts in sorted(hist_map)]

    if norm_1m is not None:
        tail_24h = _aggregate_normalized_minutes(norm_1m, end, DAY, 1)
    else:
        tail_24h = aggregate_buckets(closed_minutes, end, DAY, 1)

    if tail_24h:
        rolling_day = tail_24h[-1]  # Its constituent minutes have already been split-adjusted.
        return [*normalize_splits(hist, next_open=rolling_day[1]), rolling_day]
    if closed_minutes or norm_1m is not None:
        return []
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


def _ema_and_atr(
    bars: list[tuple[int, float, float, float, float, float, float]],
    span: int = 20,
) -> tuple[float, float]:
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
    now: int | None = None,
    buy_share: float | None = None,
    funding_rate: float | None = None,
    spread_bps: float | None = None,
) -> dict | None:
    """Compute causal multi-scale FA features for one contract at boundary `end`."""
    raw_1m = validated_closed_minutes(closed_minutes, end, now=now)
    if raw_1m is None:
        return None
    raw_close = raw_1m[-1][4]
    norm_1m = normalize_splits(raw_1m)
    b15 = _aggregate_normalized_minutes(norm_1m, end, STEP_15M, 96)
    b60 = _aggregate_normalized_minutes(norm_1m, end, HOUR, 24)
    b1d = build_daily_series(daily_rows, closed_minutes, end, norm_1m=norm_1m)
    if len(b15) < 96 or len(b60) < 24 or not b1d:
        return None

    # Meso Q~ (12h & 24h on complete 1h buckets, matching research `0.50 * q12h + 0.50 * q24h`)
    meso_parts = []
    for w_len, wt in ((12, 0.50), (24, 0.50)):
        q_res = scaled_window_q(b60, w_len, ref_n=12.0)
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

    # Macro Q~ (2d, 5d, 10d on non-overlapping 24h/daily series, falling back to 24h only on newly listed symbols)
    mac_parts = []
    for w_d, wt in ((2, 0.25), (5, 0.40), (10, 0.35)):
        q_d = scaled_window_q(b1d, w_d, ref_n=2.0)
        if q_d is not None:
            mac_parts.append((q_d[0], wt))
    if not mac_parts:
        q_24 = scaled_window_q(b60, 24, ref_n=12.0)
        if q_24 is not None:
            mac_parts.append((q_24[0], 1.0))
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
    ret_24h = last_close / norm_1m[0][1] - 1.0
    ret_3d = (last_close / b1d[-3][1] - 1.0) if len(b1d) >= 3 else ret_24h
    micro = micro_fa_signals(norm_1m)

    return {
        "symbol": symbol,
        "close": last_close,
        "raw_close": raw_close,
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

    w_mac = float(settings.get("w_macro", 0.45))
    w_mes = float(settings.get("w_meso", 0.35))
    w_cnt = float(settings.get("w_cont", 0.24))
    w_brk = float(settings.get("w_brk", 0.16))
    w_flw = float(settings.get("w_flow", 0.10))
    w_cry = float(settings.get("w_carry", 0.16))
    max_ext = float(settings.get("max_ext_atr", 2.40))
    max_spread = float(settings.get("max_spread_bps", 10.0))
    policy = settings.get("universe_policy", "all19_tiered")
    req_trig = bool(settings.get("require_trigger", False))

    is_swing = settings.get("strategy_type") == CORR_SWING
    w_slow_den = max(w_mac + w_mes + w_flw + w_cry, 1e-6)
    n_feat = len(features_list)
    mac_mean = sum(f["macro_raw"] for f in features_list) / n_feat if n_feat >= 3 else 0.0
    mes_mean = sum(f["meso_score"] for f in features_list) / n_feat if n_feat >= 3 else 0.0
    if n_feat == 2:
        rs1 = [f["ret_24h"] / max(f["r_unit"], 0.01) for f in features_list]
        rs3 = [f["ret_3d"] / max(f["r_unit"], 0.01) for f in features_list]
        med1 = _median(rs1)
        med3 = _median(rs3)
    else:
        rs1 = rs3 = []
        med1 = med3 = 0.0

    scored: dict[str, dict] = {}
    for idx, f in enumerate(features_list):
        sym = f["symbol"]
        if n_feat >= 3:
            macro_score = _clip(0.55 * f["macro_raw"] + 0.45 * (f["macro_raw"] - mac_mean), -100.0, 100.0)
            meso_blended = _clip(0.60 * f["meso_score"] + 0.40 * (f["meso_score"] - mes_mean), -100.0, 100.0)
        elif n_feat == 2:
            rs_z = _clip(0.5 * (rs1[idx] - med1) + 0.5 * (rs3[idx] - med3), -2.5, 2.5)
            macro_score = _clip(0.85 * f["macro_raw"] + 6.0 * rs_z, -100.0, 100.0)
            meso_blended = f["meso_score"]
        else:
            macro_score = _clip(f["macro_raw"], -100.0, 100.0)
            meso_blended = f["meso_score"]
        mac = macro_score / 100.0
        mes = meso_blended / 100.0

        flw = 0.0
        if sym in flow_raw:
            fz = 0.5 * flow_raw[sym] + 0.5 * (flow_raw[sym] - flow_med)
            flw = _clip(fz / 2.2, -1.0, 1.0)

        cry = 0.0
        if sym in fr_raw:
            cz = 0.65 * fr_raw[sym] + 0.35 * (fr_raw[sym] - fr_med)
            cry = _clip(cz / 2.5, -1.0, 1.0)
            # Bidirectional trend-gated carry: block counter-trend retail funding traps in both crashes & squeezes
            slow_ref = 0.55 * mac + 0.45 * mes
            if abs(slow_ref) > 0.18 and slow_ref * cry < 0.0:
                cry = 0.0
            elif mac < -0.20 and (f.get("funding_rate") or 0.0) > 0.0:
                cry = 0.0

        hold_sc = (w_mac * mac + w_mes * mes + w_flw * flw + w_cry * cry) / w_slow_den
        h_sign = 1.0 if hold_sc > 0.04 else (-1.0 if hold_sc < -0.04 else 0.0)

        cont_trig = _clip(
            0.65 * (f["meso_pb_resume"] / 100.0) + 0.25 * f["opp_rec"] + 0.10 * f["opp_cont"],
            -1.0,
            1.0,
        )
        aligned_cont = cont_trig if cont_trig * h_sign > 0.0 else 0.0

        brk_trig = _clip(0.70 * (f["comp_brk"] / 100.0) + 0.30 * f["opp_alert95"], -1.0, 1.0)
        aligned_brk = brk_trig if brk_trig * h_sign > 0.0 else 0.0

        if is_swing:
            entry_sc = hold_sc + w_cnt * cont_trig + w_brk * (brk_trig if brk_trig * hold_sc > 0 else 0.0)
        else:
            entry_sc = hold_sc + w_cnt * aligned_cont + w_brk * aligned_brk

        is_wrap = sym in WRAPPER_MULT
        # Penalize 2x/3x leveraged ETF wrappers on entry under `all19_tiered` across ALL presets;
        # holding penalty (-0.10) is applied directionally in `select_portfolio` so losing wrappers exit faster, never slower.
        if policy == "all19_tiered" and is_wrap:
            entry_sc = math.copysign(max(0.0, abs(entry_sc) - 0.14), entry_sc)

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
            "meso_score": round(meso_blended, 2),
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
    *,
    max_picks: int | None = None,
    initial_clusters: dict[int, int] | None = None,
    initial_pair_groups: set[int] | None = None,
    blocked_symbols: set[str] | None = None,
    hourly_closes: dict | None = None,
    end: int = 0,
    drawdown: float = 0.0,
) -> dict[str, float]:
    """Select Top-K signed target weights (`[-max_slot, +max_slot]`) with hysteresis and risk parity."""
    if not scored:
        return {}
    entry_th = float(settings.get("entry_th", 0.30))
    hold_th = float(settings.get("hold_th", -0.08))
    inc_bonus = float(settings.get("incumbent_bonus", 0.06))
    top_k = int(settings.get("top_k", 3))
    pick_limit = top_k if max_picks is None else max(0, min(top_k, int(max_picks)))
    if pick_limit <= 0:
        return {}
    cluster_cap = int(settings.get("cluster_cap", 2))
    max_gross = float(settings.get("max_gross_weight", 1.00))
    max_slot = float(settings.get("max_slot_weight", 0.45))
    target_vol = float(settings.get("target_port_vol", 0.30))
    tiered = settings.get("universe_policy", "all19_tiered") == "all19_tiered"
    long_only = settings.get("direction", "BOTH") == "LONG"
    blocked = blocked_symbols or set()

    strong_cnt = sum(1 for item in scored.values() if abs(item["hold_score"]) >= entry_th * 0.85)
    candidates = []
    for sym, item in scored.items():
        if sym in blocked:
            continue
        cur_side = incumbents.get(sym, 0)
        h_sc = item["hold_score"]
        e_sc = item["entry_score"]
        wrap_pen = 0.10 if (tiered and float(item.get("wrapper_mult", 1.0)) > 1.0) else 0.0
        if cur_side != 0:
            eff_hold = cur_side * h_sc - wrap_pen
            if eff_hold >= hold_th:
                side = float(cur_side)
                rank = max(0.0, eff_hold) + inc_bonus
                strength = max(0.0, eff_hold)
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
            if abs(e_sc) < entry_th or (abs(h_sc) - wrap_pen) < max(0.14, hold_th + 0.08) or e_sc * h_sc <= 0.0:
                continue
            side = 1.0 if e_sc > 0.0 else -1.0
            rank = abs(e_sc)
            strength = abs(e_sc)
        candidates.append((rank, sym, side, strength, item))

    candidates.sort(key=lambda row: (-row[0], row[1]))
    chosen = []
    cl_used: dict[int, int] = dict(initial_clusters or {})
    pg_used: set[int] = set(initial_pair_groups or set())
    for _, sym, side, strength, item in candidates:
        if len(chosen) >= pick_limit:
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

    if settings.get("strategy_type") == CORR_SWING:
        gross = swing_risk.gross_target(
            chosen, norm_w, hourly_closes or {}, end, drawdown, strong_cnt, len(scored), settings,
        )
    else:
        var_s = 0.0
        for i, (_, _, _, item_i) in enumerate(chosen):
            vi = norm_w[i] * max(item_i["r_unit"], 0.012) * math.sqrt(365.0)
            var_s += vi * vi
            for k in range(i + 1, len(chosen)):
                vk = norm_w[k] * max(chosen[k][3]["r_unit"], 0.012) * math.sqrt(365.0)
                var_s += 2.0 * 0.45 * vi * vk
        est_vol = math.sqrt(max(var_s, 1e-8))
        eff_target_vol = target_vol
        if drawdown > 0.04:
            dd_mult = max(0.35, 1.0 - (drawdown - 0.04) / 0.18)
            eff_target_vol *= dd_mult
        slot_cap_g = max_gross * min(1.0, float(len(chosen)) / max(2.0, float(top_k) * 0.65))
        if len(scored) >= 4 and (float(strong_cnt) / float(len(scored)) < 0.15 or strong_cnt < 2):
            slot_cap_g *= 0.65
        gross = min(max_gross, slot_cap_g, eff_target_vol / est_vol) if eff_target_vol > 0.0 else min(max_gross, slot_cap_g)

    targets: dict[str, float] = {}
    for idx, (sym, side, _, item) in enumerate(chosen):
        slot_cap = max_slot / item["wrapper_mult"] if tiered else max_slot
        w_mag = min(norm_w[idx] * gross, slot_cap)
        if w_mag >= 0.02 or settings.get("strategy_type") == CORR_SWING:
            targets[sym] = side * w_mag
    return targets


def initial_peak_bar(entry_time: int) -> int:
    """Latest natural minute open whose close (`bar_ts + MINUTE`) is `<= entry_time`."""
    return (int(entry_time) // MINUTE) * MINUTE - MINUTE


def tighten_stop_price(prev_stop: Decimal | None, candidate: Decimal, side: int) -> Decimal:
    """Monotonically tighten protective stop price (never relax for either LONG or SHORT)."""
    if prev_stop is None or prev_stop <= 0:
        return candidate
    return max(prev_stop, candidate) if side > 0 else min(prev_stop, candidate)


def candidate_stop_price(
    profile: dict,
    stage: int,
    entry: Decimal,
    signed_quantity: Decimal | float,
    *,
    climax: bool = False,
) -> Decimal:
    side = 1 if signed_quantity > 0 else -1
    init_dist = decimal(profile["initial_stop"])
    init_px = entry * (1 - init_dist if side > 0 else 1 + init_dist)
    if stage == 0:
        return init_px
    lock_ref = decimal(profile["lock_entry"]) if profile.get("lock_entry") is not None else entry
    lock = decimal(profile["tier1_lock"])
    lock_px = lock_ref * (1 + lock if side > 0 else 1 - lock)
    base_px = max(init_px, lock_px) if side > 0 else min(init_px, lock_px)
    if stage == 1:
        return base_px
    peak = decimal(profile.get("peak_price", str(lock_ref)))
    trail = decimal(profile["trail_dist"]) * (Decimal("0.70") if climax else Decimal(1))
    trail_px = peak * (1 - trail if side > 0 else 1 + trail)
    return max(base_px, trail_px) if side > 0 else min(base_px, trail_px)


def _parsed_stop_price(profile: dict) -> Decimal | None:
    raw = profile.get("stop_price")
    if raw is None:
        return None
    try:
        val = decimal(raw)
        return val if val > 0 else None
    except (ValueError, ArithmeticError):
        return None


def exit_profile(
    r_unit: float,
    settings: dict,
    entry_price: Decimal | str | float,
    *,
    entry_time: int | None = None,
    signed_quantity: Decimal | float | None = None,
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
    prof = {
        "r_unit": str(ru),
        "initial_stop": str(init_stop),
        "tier1_trigger": str(ru * t1_trig),
        "tier1_lock": str(ru * t1_lock),
        "tier2_trigger": str(ru * t2_trig),
        "trail_dist": str(ru * trail_r),
        "peak_price": str(ep),
        "peak_bar": str(initial_peak_bar(entry_time)) if entry_time is not None else "-1",
        "entry_price": str(ep),
    }
    if entry_time is not None:
        prof["entry_time"] = str(int(entry_time))
        prof["anchored_entry_price"] = str(ep)
    if signed_quantity:
        prof["stop_price"] = str(candidate_stop_price(prof, 0, ep, signed_quantity))
    return prof


def _same_decimal(left, right: Decimal) -> bool:
    if left is None:
        return False
    try:
        return decimal(left) == right
    except (ValueError, ArithmeticError):
        return False


def anchor_fill_profile(
    profile: dict,
    entry_price: Decimal | str | float,
    entry_time: int,
    signed_quantity: Decimal | float,
    *,
    stage: int = 0,
) -> dict:
    """Bind exit profile to actual fill price and fill timestamp while preserving valid legacy post-fill peaks."""
    ep = decimal(entry_price)
    et = int(entry_time)
    min_bar = initial_peak_bar(et)
    side = 1 if signed_quantity > 0 else -1
    cur = dict(profile)
    prev_bar = int(cur.get("peak_bar", "-1") or -1)
    already_anchored = (
        _same_decimal(cur.get("anchored_entry_price"), ep)
        and int(cur.get("entry_time", -1) or -1) == et
        and prev_bar >= min_bar
    )
    if already_anchored:
        if _parsed_stop_price(cur) is None and signed_quantity:
            cand = candidate_stop_price(cur, stage if stage in (0, 1, 2) else 0, ep, signed_quantity)
            cur["stop_price"] = str(cand)
        return cur

    # Legacy compatibility: if a pre-existing row already advanced on a post-fill bar at the same entry, keep its peak
    same_legacy_entry = (
        cur.get("anchored_entry_price") is None
        and (cur.get("entry_price") is None or _same_decimal(cur.get("entry_price"), ep))
        and prev_bar > min_bar
    )
    if same_legacy_entry:
        cand = candidate_stop_price(cur, stage if stage in (0, 1, 2) else 0, ep, signed_quantity)
        cur.update({
            "entry_price": str(ep),
            "anchored_entry_price": str(ep),
            "entry_time": str(et),
            "stop_price": str(tighten_stop_price(_parsed_stop_price(cur), cand, side)),
        })
        return cur

    init_cand = candidate_stop_price(cur, 0, ep, signed_quantity)
    prev_stop = _parsed_stop_price(cur) if _same_decimal(cur.get("anchored_entry_price"), ep) else None
    cur.update({
        "entry_price": str(ep),
        "anchored_entry_price": str(ep),
        "entry_time": str(et),
        "peak_price": str(ep),
        "peak_bar": str(min_bar),
        "stop_price": str(tighten_stop_price(prev_stop, init_cand, side)),
    })
    return cur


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
    *,
    entry_time: int | None = None,
) -> tuple[dict, int]:
    """Update close-confirmed post-fill peak, monotonic stage (`0 -> 1 -> 2`) and monotonic stop price."""
    entry = decimal(entry_price)
    close = decimal(closed_close)
    if entry <= 0 or close <= 0 or not signed_quantity:
        return profile, stage
    cur = dict(profile)
    if entry_time is not None:
        cur = anchor_fill_profile(cur, entry, entry_time, signed_quantity, stage=stage)
    prev_bar = int(cur.get("peak_bar", "-1") or -1)
    if cur.get("entry_time") is not None:
        min_bar = initial_peak_bar(int(cur["entry_time"]))
        if bar_ts <= min_bar:
            return cur, stage
        prev_bar = max(prev_bar, min_bar)
    if bar_ts <= prev_bar:
        return cur, stage
    peak = decimal(cur.get("peak_price", str(entry)))
    side = 1 if signed_quantity > 0 else -1
    if (side > 0 and close > peak) or (side < 0 and close < peak):
        peak = close
    prev_bar = int(bar_ts)
    mfe = (peak / entry - 1) * side
    new_stage = stage
    if mfe >= decimal(cur["tier2_trigger"]):
        new_stage = max(new_stage, 2)
    elif mfe >= decimal(cur["tier1_trigger"]):
        new_stage = max(new_stage, 1)
    cur["peak_price"] = str(peak)
    cur["peak_bar"] = str(prev_bar)
    cand = candidate_stop_price(cur, new_stage, entry, signed_quantity, climax=False)
    cur["stop_price"] = str(tighten_stop_price(_parsed_stop_price(cur), cand, side))
    return cur, new_stage


def advance_peaks_from_bars(
    profile: dict,
    stage: int,
    entry_price: Decimal | str | float,
    closed_minutes: list[dict],
    signed_quantity: Decimal | float,
    *,
    entry_time: int,
    now: int,
) -> tuple[dict, int]:
    """Chronologically advance peaks over every unprocessed closed 1m bar that finalized after `entry_time`."""
    cur = anchor_fill_profile(profile, entry_price, entry_time, signed_quantity, stage=stage)
    if not closed_minutes or not signed_quantity:
        return cur, stage
    latest_minute = int(now) // MINUTE * MINUTE
    prev_bar = int(cur.get("peak_bar", str(initial_peak_bar(entry_time))))
    min_bar = initial_peak_bar(entry_time)
    eligible: dict[int, float] = {}
    for row in closed_minutes:
        if not isinstance(row, dict) or row.get("closed") is not True:
            continue
        parsed = parse_candle(row)
        if parsed is None or parsed[0] % MINUTE != 0:
            continue
        ts, _, _, _, c, _, _ = parsed
        if ts < latest_minute and ts > max(prev_bar, min_bar) and ts + MINUTE > int(entry_time):
            eligible[ts] = c
    for ts in sorted(eligible):
        cur, stage = advance_peak(
            cur, stage, entry_price, eligible[ts], ts, signed_quantity, entry_time=entry_time,
        )
    return cur, stage


def ratchet_check(
    profile: dict,
    stage: int,
    entry_price: Decimal | str | float,
    mark_price: Decimal | str | float,
    signed_quantity: Decimal | float,
    *,
    climax: bool = False,
) -> tuple[int, bool, str | None, dict]:
    """Evaluate 5s live mark against persisted monotonic protective stop (`stop_price` never loosens)."""
    entry = decimal(entry_price)
    mark = decimal(mark_price)
    if entry <= 0 or mark <= 0 or stage not in (0, 1, 2) or not signed_quantity:
        raise ValueError("INVALID_FA_CORE_POSITION")
    side = 1 if signed_quantity > 0 else -1
    cand = candidate_stop_price(profile, stage, entry, signed_quantity, climax=(climax and stage == 2))
    strict_stop = tighten_stop_price(_parsed_stop_price(profile), cand, side)
    updated = {**profile, "stop_price": str(strict_stop)}
    triggered = (mark <= strict_stop) if side > 0 else (mark >= strict_stop)
    if not triggered:
        return stage, False, None, updated
    reason = "INITIAL_STOP" if stage == 0 else ("RATCHET_LOCK" if stage == 1 else "RATCHET_TRAIL")
    return stage, True, reason, updated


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
    eff_now = now if require_window else None
    for item in peer_inputs:
        f = contract_features(
            item["symbol"],
            item.get("bars", []),
            item.get("daily", []),
            end,
            now=eff_now,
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

    sig_qty = (1 if direction == "LONG" else -1) if direction and not exit_signal else None
    profile = exit_profile(
        target["r_unit"],
        settings,
        target["production_close"],
        signed_quantity=sig_qty,
        apply_stop_cap=True,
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
