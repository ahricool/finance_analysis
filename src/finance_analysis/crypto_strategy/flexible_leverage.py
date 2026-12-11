"""Frozen v2 pre-order leverage policy. Zero means the protective distance precludes an increase."""
import math
from decimal import Decimal
from statistics import fmean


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


def drawdown_brake(drawdown):
    return 1 - .82 * min(1., max(0., (drawdown - .035) / .145))


def flexible_leverage(symbol, distance, *, score, threshold, aligned, correlation, normalized_returns,
                      drawdown, strength=.85, exchange_max_leverage=20):
    base = 3 if CLUSTERS[symbol] == 0 else 12 if symbol in {"XAUUSDT", "QQQUSDT", "SPYUSDT", "EWYUSDT"} else 5
    conviction = .65 + .85 * min(1., max(0., (score - threshold) / .55))
    consensus = 1.1 if aligned > .15 else .85 if aligned < -.15 else 1.
    recent = list(normalized_returns)[-24:]
    realized = fmean(map(abs, recent)) if recent else math.nan
    regime = min(1.15, max(.55, 1 / max(.85, realized))) if math.isfinite(realized) else .8
    raw = base * strength * conviction * consensus * regime * drawdown_brake(drawdown) / max(1., correlation)
    return min(safety_ceiling(distance), symbol_cap(symbol), exchange_max_leverage, max(1, int(raw + .5)))


def turtle_leverage(symbol, distance, *, unit, channel_strength, drawdown, basis_distance=None, exchange_max_leverage=20):
    stage = (.55, 1., 1.4)[unit - 1]
    quality = .7 + .6 * min(1., max(0., (channel_strength - .8) / 2.8))
    raw = 3 * .5 * stage * quality * drawdown_brake(drawdown)
    ceiling = safety_ceiling(distance)
    if basis_distance is not None and basis_distance > 0:
        ceiling = min(ceiling, safety_ceiling(basis_distance))
    return min(ceiling, symbol_cap(symbol), exchange_max_leverage, max(1, int(raw + .5)))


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
