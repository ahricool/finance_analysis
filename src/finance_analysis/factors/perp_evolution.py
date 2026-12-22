"""Completed hourly OHLC panels and annualized hourly funding, rounds 3–12."""

from types import SimpleNamespace as NS
import numpy as np


def ratio(x, y):
    return x / y.where(y > 1e-12)


def zscore(x):
    sd = x.std(axis=1, ddof=0)
    return x.sub(x.mean(axis=1), axis=0).div(sd.where(sd > 1e-12, 1), axis=0)


def features(x):
    C, H, L = (x[k] for k in ("close", "high", "low"))
    O = x["open"]
    emas = {w: C.ewm(span=w, adjust=False, min_periods=w).mean() for w in (12, 24, 48, 72, 96, 120, 168, 288)}

    def ema(w):
        return emas[w]

    def tr(w):
        hi = H.rolling(w).max()
        lo = L.rolling(w).min()
        prev = C.shift(w)
        return np.maximum(hi, prev) - np.minimum(lo, prev)

    def atr(w):  # 14 consecutive disjoint w-hour candles ending now
        return tr(w).groupby(np.arange(len(C)) % w).transform(lambda y: y.rolling(14).mean())

    daily = atr(24)
    ret = np.log(C).diff()
    width = 4 * ratio(C.rolling(80).std(), C.rolling(80).mean())
    F = dict(
        c=C,
        risk24=ratio(daily, C),
        fr=x["funding_rate"].rolling(168).mean().where(C.notna()),
        persistence=ratio(ema(96) - ema(288), 3 * daily).clip(-1.5, 1.5)
        + 0.35 * ratio(ema(24) - ema(96), 2 * daily).clip(-1, 1),
        align=ratio(ema(48) - ema(168), daily),
        z=ratio(C - ema(24), C.rolling(24).std()),
        er=ratio(abs(C.diff(72)), abs(C.diff()).rolling(72).sum()),
        bb=width.rolling(240).rank(pct=True),
        zret=(ret / ret.shift().ewm(span=168, adjust=False, min_periods=24).std().clip(lower=0.0001))
        .clip(-6, 6)
        .fillna(0),
    )
    for w in (72, 120, 168):
        F["chan" + str(w)] = ratio(C - ema(w), daily)
    for w in (48, 72):
        F["high" + str(w)] = H.shift().rolling(w).max()
        F["low" + str(w)] = L.shift().rolling(w).min()

    f = NS(**F)
    f.trend = np.sign(ema(48) - C.ewm(span=144, adjust=False, min_periods=144).mean())
    c = f.c
    f.trend168 = np.sign(ema(48) - ema(168))
    f.chan96 = ratio(c - ema(96), c * f.risk24)
    r = np.log(c / c.shift())
    for w in (72, 120):
        up = np.sqrt(r.clip(lower=0).pow(2).rolling(w).mean())
        dn = np.sqrt(r.clip(upper=0).pow(2).rolling(w).mean())
        setattr(f, "sv" + str(w), (up - dn) / (up + dn + 1e-12))
    for w in (12, 24, 48, 96, 168):
        setattr(f, f"ema{w}", ema(w))
    daily = c * f.risk24
    f.trend4h = ratio(f.ema24 - f.ema96, daily)
    f.dir4h = np.sign(f.ema24 - f.ema96)
    f.z12 = ratio(c - f.ema12, c.rolling(12).std())
    prior = f.z12.shift(1).rolling(8)
    f.pb_depth = (-prior.min()).where(f.dir4h > 0, prior.max()).clip(0, 3.0)
    f.pb_resume = f.dir4h * f.z12.diff(2)
    f.pb_4h_factor = f.trend4h.clip(-2.5, 2.5) * (
        0.60 + 0.40 * np.tanh(f.pb_depth) * np.where(f.pb_resume > 0, 1.0, 0.25)
    )
    log_cc = np.log(C / C.shift(1))
    log_hl = np.log(H / L.where(L > 0))
    log_co = np.log(C / O.where(O > 0))
    cc_var_72 = log_cc.pow(2).rolling(72).mean()
    gk_bar = (0.5 * log_hl.pow(2) - (2.0 * np.log(2.0) - 1.0) * log_co.pow(2)).clip(lower=1e-12)
    gk_var_72 = gk_bar.rolling(72).mean()
    f.cc_gk_72 = (
        (0.5 * np.log((cc_var_72 + 1e-12) / (gk_var_72 + 1e-12)))
        .clip(-2.0, 2.0)
        .where(C.notna() & cc_var_72.notna() & gk_var_72.notna())
    )
    gk_vol_24 = np.sqrt(gk_bar.rolling(24).mean())
    gk_vol_168 = np.sqrt(gk_bar.rolling(168).mean())
    f.gk_exp = ratio(gk_vol_24, gk_vol_168).clip(0.2, 4.0).where(C.notna() & gk_vol_24.notna() & gk_vol_168.notna())
    f.cc_gk_pct = f.cc_gk_72.rank(axis=1, pct=True)
    f.gk_exp_trend_168 = (np.sign(f.chan168) * f.gk_exp * (1.0 + 0.5 * f.cc_gk_72.clip(-1.0, 1.0))).where(
        f.chan168.notna() & f.gk_exp.notna() & f.cc_gk_72.notna()
    )
    f.gk_exp_pct = f.gk_exp_trend_168.rank(axis=1, pct=True)
    f.gk_exp_dir = 2.0 * f.gk_exp_pct - 1.0
    f.gk_exp_z = zscore(f.gk_exp_trend_168).clip(-3.0, 3.0)
    f.dual_dense = (np.sign(f.gk_exp_trend_168) * (0.55 * abs(f.gk_exp_dir) + 0.45 * f.cc_gk_pct)).where(
        f.gk_exp_trend_168.notna() & f.gk_exp_dir.notna() & f.cc_gk_pct.notna()
    )
    f.gk_comp_24 = f.gk_exp.shift(1).rolling(24).min()
    f.early_exp_score = (
        np.sign(f.chan168)
        * (1.2 - f.gk_comp_24).clip(0.0, 0.8)
        * (f.gk_exp - f.gk_exp.shift(4)).clip(-0.5, 1.0)
        * (1.0 + 0.5 * f.cc_gk_72.clip(-1.0, 1.0))
    ).where(
        f.chan168.notna() & f.gk_comp_24.notna() & f.gk_exp.notna() & f.gk_exp.shift(4).notna() & f.cc_gk_72.notna()
    )
    return f


def squeeze(f, recent_hours=24, window=72):
    ch = f.chan72
    recent = f.bb.rolling(recent_hours).min()
    hi = getattr(f, "high" + str(window))
    lo = getattr(f, "low" + str(window))
    s = np.sign(f.align)
    release = ((s > 0) & (f.c > hi)) | ((s < 0) & (f.c < lo)) | (s * ch > 1.2)
    ok = (recent <= 0.35) & release & ((f.er >= 0.18) | (f.er > f.er.shift(12)))
    score = s * (0.4 + 0.22 * abs(ch) + 0.30 * f.er)
    hold = (ch / 1.5).clip(-2, 2) + 0.3 * s
    valid = recent.notna() & hi.notna() & lo.notna() & f.er.shift(12).notna() & f.er.notna() & ch.notna() & s.notna()
    return score.clip(-1.15, 1.15).where(ok & (np.sign(score) * f.fr <= 0.25), 0).where(
        valid & f.fr.notna() & f.risk24.notna()
    ), hold


def union(f):
    s = f.trend
    vc = s * f.chan168
    a = s * f.chan72
    trend = (vc >= 1.7) & (f.er >= 0.18)
    release = ((s > 0) & (f.c > f.high72)) | ((s < 0) & (f.c < f.low72)) | (a > 1.2)
    bb = f.bb.rolling(24).min()
    squeeze = (bb <= 0.35) & release & (s * f.align >= 0.50) & (f.er >= 0.22) & (s * f.persistence > 0.20)
    strength = np.maximum(
        (0.4 + 0.22 * vc.clip(0, 3.5)).where(trend, 0), (0.4 + 0.22 * abs(a) + 0.30 * f.er).where(squeeze, 0)
    ).clip(upper=1.0) + 0.15 * (trend & squeeze)
    entry = s * strength
    hold = 0.60 * f.chan168 / 1.4 + 0.40 * f.chan72 / 1.5
    valid = f.fr.notna() & (f.risk24 > 0) & f.c.notna() & vc.notna() & f.er.notna() & a.notna()

    entry = entry.where(np.sign(entry) * f.fr <= 0.25, 0.0).where(valid)
    confirm = s * f.sv72
    valid = entry.notna() & f.sv72.notna()
    strength = (entry.abs() + 0.15 * confirm.clip(0, 0.5)).clip(upper=1.15)
    fire = (entry != 0) & (confirm >= 0)
    return (s * strength).where(fire, 0.0).where(valid), hold


def early(f):
    valid = f.fr.notna() & (f.risk24 > 0) & f.c.notna()
    s = np.sign(f.chan168)
    fire = (
        (s != 0)
        & (abs(f.chan168) >= 1.8)
        & (s * f.align > 0)
        & (s * f.gk_exp_dir >= 0.15)
        & (s * f.sv72 >= 0)
        & (f.cc_gk_72 >= -0.30)
        & (s * f.fr <= 0.25)
    )
    entry = s * (
        0.38
        + 0.14 * abs(f.chan168).clip(0, 3.5)
        + 0.20 * (s * f.gk_exp_z).clip(0, 2.5) / 2.5
        + 0.35 * f.cc_gk_pct
        + 0.12 * (s * f.early_exp_score.fillna(0.0)).clip(0, 1.0)
        + 0.10 * (s * f.sv72).clip(0, 0.5)
    ).clip(0.42, 1.15)
    hold = (f.chan168 / 1.4).clip(-2, 2)
    valid &= (
        f.chan168.notna()
        & f.align.notna()
        & f.gk_exp_dir.notna()
        & f.gk_exp_z.notna()
        & f.sv72.notna()
        & f.cc_gk_72.notna()
        & f.cc_gk_pct.notna()
    )
    return entry.where(fire, 0.0).where(valid), hold


def mtf(f):
    s = f.dir4h
    macro_ok = (s != 0) & (s * f.trend168 > 0) & (abs(f.trend4h) >= 0.45) & (f.er >= 0.18)
    bo = (((s > 0) & (f.c > f.high48)) | ((s < 0) & (f.c < f.low48))) & (s * f.chan96 >= 1.2)
    pb = (
        (abs(f.trend4h) >= 0.65)
        & (f.pb_depth >= 0.50)
        & (f.pb_resume > 0.15)
        & (s * f.z12 >= -0.30)
        & (s * f.sv72 >= -0.05)
    )
    fire = macro_ok & (bo | pb) & (s * f.fr <= 0.25)
    entry = s * (
        0.42 + 0.20 * abs(f.trend4h).clip(0, 2.5) + 0.18 * f.pb_depth.clip(0, 2.0) * (f.pb_resume > 0) + 0.20 * f.er
    ).clip(0.42, 1.15)
    hold = 0.55 * f.trend4h.clip(-2, 2) + 0.45 * (f.chan96 / 1.4).clip(-2, 2)
    valid = (
        f.fr.notna()
        & (f.risk24 > 0)
        & f.c.notna()
        & f.er.notna()
        & f.trend168.notna()
        & f.trend4h.notna()
        & f.pb_depth.notna()
    )
    return entry.where(fire, 0.0).where(valid), hold


def panels(x):
    f = features(x)
    return dict(
        squeeze_macro_12h=squeeze(f, 12, 48)[0],
        pullback_in_4h_trend_1h=f.pb_4h_factor,
        crypto_vchan_168h=f.chan168,
        semi_vol_asym_72h=f.sv72,
        mtf_bo_pb_4h_score=mtf(f)[0],
        cc_gk_ratio_72h=f.cc_gk_72,
        gk_vol_exp_trend_168h=f.gk_exp_trend_168,
        dual_dense_gk_cc_168h=f.dual_dense,
        ac3_early_exp_score=f.early_exp_score,
    )
