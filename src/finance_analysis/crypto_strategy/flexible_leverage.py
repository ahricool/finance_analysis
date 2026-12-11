"""Frozen v3 pre-order leverage policy. Zero means the protective distance precludes an increase."""
import math
from decimal import Decimal


CLUSTERS = {
    "BTCUSDT": 0, "ETHUSDT": 0, "SOLUSDT": 0, "BNBUSDT": 0, "XRPUSDT": 0,
    "XAUUSDT": 1, "XAGUSDT": 1, "CLUSDT": 2,
    "QQQUSDT": 3, "SPYUSDT": 3, "EWYUSDT": 3,
    "NVDAUSDT": 4, "MUUSDT": 4, "SNDKUSDT": 4, "SKHYNIXUSDT": 4,
}


def symbol_cap(symbol):
    return 10 if CLUSTERS[symbol] == 4 else 20


def safety_ceiling(distance):
    d = float(distance)
    if not math.isfinite(d) or d <= 0:
        return 0
    return min(20, math.floor(.95 / (2 * d)), math.floor(1 / (.01 * (1 + 2 * d) + 2 * d + .001)))


def drawdown_brake(drawdown, start=.05, full=.22, floor=.25):
    return 1. - (1. - floor) * min(1., max(0., (drawdown - start) / (full - start)))


def flexible_leverage(symbol, distance, *, score, threshold, aligned=0., correlation=1., extension=0.,
                      max_ext=0., drawdown=0., risk_budget_sl=.34, brake_start=.05, brake_full=.22,
                      brake_floor=.25, exchange_max_leverage=20):
    if not math.isfinite(distance) or distance <= 0:
        return 0
    d = max(.008, float(distance))
    ceiling = min(safety_ceiling(d), symbol_cap(symbol), exchange_max_leverage)
    if ceiling < 1:
        return 0
    confidence = .65 + .95 * min(1., max(0., (score - threshold) / .55))
    confidence *= 1.30 if aligned >= .15 else .70 if aligned <= -.15 else 1.
    if max_ext > .5:
        excess = max(0., abs(extension) / max_ext - .55)
        confidence *= 1. - min(.30, excess / .45 * .30)
    if correlation > .1:
        confidence *= min(1.45, max(.60, 1. + .50 * (1. / correlation - 1.)))
    raw = risk_budget_sl / d * confidence * drawdown_brake(drawdown, brake_start, brake_full, brake_floor)
    return min(ceiling, max(1, int(raw + .5)))


def turtle_leverage(symbol, distance, *, unit, channel_strength, drawdown, basis_distance=None, risk_budget_sl=.24,
                    brake_start=.05, brake_full=.22, brake_floor=.25, exchange_max_leverage=20):
    stage = (.65, 1.15, 1.50)[unit - 1]
    quality = .65 + .95 * min(1., max(0., (channel_strength - .8) / 2.8))
    raw = risk_budget_sl * 7.2 * stage * quality * drawdown_brake(drawdown, brake_start, brake_full, brake_floor)
    ceiling = safety_ceiling(distance)
    if basis_distance is not None and basis_distance > 0:
        ceiling = min(ceiling, safety_ceiling(basis_distance))
    return min(ceiling, symbol_cap(symbol), exchange_max_leverage, max(1, int(raw + .5)))


def rebalance_quantity(current, desired, mark):
    """Signed contract units after applying Mode B's band to marked gross notional."""
    held = abs(current * mark)
    if current * desired > 0 and abs((desired - current) * mark) < Decimal(".15") * max(held, Decimal(1)):
        return current
    return desired


def resized_basis(current, target, basis, fill):
    """Average entry price after a same-direction increase. A trim retains its cost basis."""
    if abs(target) > abs(current):
        return (current * basis + (target - current) * fill) / target
    return basis


def holding_ceiling(side, mark, basis, stop, slip=Decimal(0)):
    """Stress the current mark, existing cost basis and adverse execution price."""
    if min(mark, basis, stop) <= 0 or side * (mark - stop) <= 0:
        return 0
    fill = mark * (1 + side * slip)
    return safety_ceiling(max(side * (price - stop) / price for price in (mark, basis, fill)))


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
    rho_r = max(-.95, min(.95, (sab - n * ma * mb) / math.sqrt(va * vb)))
    rho_signed = rho_r * da * db
    return cov_shrink * rho_signed + (1.0 - cov_shrink) * rho_prior


def realized_corr_mult(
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


def flexible_weight_scale(targets, cap):
    margin = sum(abs(Decimal(t["weight"])) for t in targets.values())
    gross = sum(abs(Decimal(t["weight"])) * int(t.get("leverage", 1)) for t in targets.values())
    return min(Decimal(1), 1 / margin if margin else Decimal(1), Decimal(cap) / gross if gross else Decimal(1))
