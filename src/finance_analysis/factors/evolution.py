"""Frozen evolution panels. Ranking precedes membership and entry screens."""

import numpy as np
import pandas as pd

from .orthogonal import MR

US = {
    "idio_beta_mh": "US/us_sp500_idio_beta_s4",
    "amihud_idio_60": "US/us_ndx_amihud_idio_s4",
    "rvol_accel_idio_126": "US/us_ndx_rvol_accel_idio_s4",
    "amihud_upvol_60": "US/us_ndx_amihud_upvol_barbell_s4",
}
AD = "contract/perp_gk_exp_ccgk_early_8h_1x"
M = "contract/perp_macro_squeeze_8h_1x"
Y = "contract/perp_vchan_semivol_8h_1x"
MIX = {
    "rev_coil_score": (0.35, 0.25, 0.25, 0.15, "neg_resid_ret_40 rev_intraday_20 vcp_contraction neg_adv_ratio"),
    "ab2_pb_pk_gkcc": (
        0.15,
        0.10,
        0.25,
        0.20,
        0.15,
        0.15,
        "neg_clv_5 neg_ret5_clean log_amihud_20 pk_vol_60 gk_cc_ratio_60 vq20",
    ),
    "r9x4_fuse": (0.25, 0.25, 0.20, 0.15, 0.15, "log_amihud_20 idio_vol_20 beta_up_60 up_vol_ratio_20 ret60"),
    "idio_beta_mh": (0.35, 0.30, 0.20, 0.15, "idio_vol_60 beta_up_60 ret60 ret126"),
    "amihud_idio_60": (0.35, 0.35, 0.30, "log_amihud_20 idio_vol_60 ret60"),
    "amihud_upvol_60": (0.30, 0.25, 0.25, 0.20, "log_amihud_20 up_vol_ratio_20 idio_vol_60 ret60"),
    "rvol_accel_idio_126": (
        0.20,
        0.15,
        0.30,
        0.20,
        0.15,
        "rvol_10_60 mom_accel_21_63 idio_vol_60 log_amihud_20 ret126",
    ),
    "gk_rvol_accel": (0.35, 0.20, 0.25, 0.20, "gk_vol_60 rvol_10_60 mom_accel_21_63 log_amihud_20"),
    "ccvol_bspread_amihud": (0.30, 0.20, 0.25, 0.25, "cc_vol_60 beta_spread_60 mom_accel_21_63 log_amihud_20"),
    "cat_amihud_idio": (0.30, 0.35, 0.35, "cat_surge_hold_20 log_amihud_20 idio_vol_60"),
}


def formula(key):
    *weights, names = MIX[key]
    return " + ".join(f"{w:g}×rank({k})" for w, k in zip(weights, names.split(), strict=True))


def _smooth(a, n):
    """Wilder seeded with a simple mean, restarting on gaps, bounded to 269 TRs."""
    values = a.to_numpy()
    last = np.zeros(a.shape[1])
    count = np.zeros_like(last)
    hist = np.empty_like(values)
    out = np.empty_like(values)
    for i, row in enumerate(values):
        ok = np.isfinite(row)
        count = np.where(ok, count + 1, 0)
        last = np.where(~ok, 0, np.where(count <= n, last + row, (1 - 1 / n) * last + row * (1 / n)))
        last = np.where(count == n, last / n, last)
        out[i] = hist[i] = np.where(count >= n, last, np.nan)
        mask = count > 269
        if mask.any():
            j = i - 268
            out[i, mask] += (1 - 1 / n) ** (269 - n) * (values[j : j + n, mask].mean(axis=0) - hist[j + n - 1, mask])
    return pd.DataFrame(out, index=a.index, columns=a.columns)


def equities(x, market, active_only=False):
    cn = market == "CN"
    c, o, h, low, v, b, a = (x[k] for k in "close open high low volume benchmark amount".split())
    r = c / c.shift() - 1
    m = b / b.shift() - 1
    f = {f"ret{n}": c / c.shift(n) - 1 for n in (21, 60, 63, 126)}
    mask = (m > 0) & r.notna()

    def total(y):
        return y.where(mask, 0).rolling(60, min_periods=60 if cn else 1).sum()

    count = total(mask.astype(float))
    if cn:
        vm = total(m * m) / count - (total(m) / count) ** 2
        cov = total(r * m) / count - total(r) / count * (total(m) / count)
        f["beta_up_60"] = (cov / vm).where((count >= 15) & (vm > 1e-8))
        vm = (m * m).rolling(20).mean() - m.rolling(20).mean() ** 2
        cov = (r * m).rolling(20).mean() - r.rolling(20).mean() * m.rolling(20).mean()
        vr = (r * r).rolling(20).mean() - r.rolling(20).mean() ** 2
        f["idio_vol_20"] = np.sqrt((vr - (cov / vm.where(vm > 0)) ** 2 * vm).clip(lower=1e-10)) * np.sqrt(252)

        def rms(y):
            return np.sqrt((y * y).rolling(20).mean()) + 1e-5

        f["up_vol_ratio_20"] = np.log(rms(r.clip(lower=0)) / rms(r.clip(upper=0)))
        f["log_amihud_20"] = np.log((abs(r) / a.clip(lower=1)).rolling(20).mean() + 1e-15)
        eligible = (a.rolling(20).mean() >= 1e8) & c.notna()
    else:
        den = count * total(m * m) - total(m) ** 2
        f["beta_up_60"] = (
            ((count * total(m * r) - total(m) * total(r)) / den).clip(-2, 4).where((count >= 5) & (den > 1e-16))
        )
        vs = m.rolling(60).var()
        cov = ((r * m).rolling(60).mean() - r.rolling(60).mean() * m.rolling(60).mean()) * (60 / 59)
        beta = (cov / vs.where(vs > 0)).clip(-2, 4)
        f["idio_vol_60"] = np.sqrt((r.rolling(60).var() - beta * beta * vs).clip(lower=1e-10)) * np.sqrt(252)
        vr = v / v.rolling(20).mean().clip(lower=1)
        dvol = a.where(a > 0, c * v)
        impact = abs(r) / (dvol.rolling(20).mean() * vr.clip(lower=0.05)).clip(lower=1e4)
        ok = f["ret21"].notna()
        f["log_amihud_20"] = np.log(impact.rolling(20).mean().clip(lower=1e-16)).where(ok)
        up, down = (vr.fillna(0).where(sign * r > 0, 0).rolling(20).sum() + 0.5 for sign in (1, -1))
        f["up_vol_ratio_20"] = np.log(up / down).where(ok)
        f["mom_accel_21_63"] = (1 + f["ret21"]) ** 3 / (1 + f["ret63"]).clip(lower=0.25) - 1
        adv10, adv60 = (dvol.rolling(n).mean().clip(lower=1e4) for n in (10, 60))
        f["rvol_10_60"] = np.log(adv10 / adv60).where(f["ret60"].notna())
    if not active_only:
        hl = np.log(h / low) ** 2
        gk = (0.5 * hl - (2 * np.log(2) - 1) * np.log(c / o) ** 2).where((h >= low) & c.notna())
        pk = (hl / (4 * np.log(2))).where((h >= low) & c.notna())
        cc = r.rolling(60).std() * np.sqrt(252)
        if cn:
            f["pk_vol_60"] = np.sqrt(pk.rolling(60).mean() * 252)
            g = np.sqrt(gk.clip(lower=0).rolling(60).mean() * 252)
            f["gk_cc_ratio_60"] = -np.log(cc.where(cc > 0) / g.where(g > 0))
            f["neg_clv_5"] = -((c - low) / (h - low)).where(h > low, 0.5).where(c.notna()).rolling(5).mean()
            f["neg_ret5_clean"] = -(c / c.shift(5) - 1)
            tr = np.maximum(h, c.shift()) - np.minimum(low, c.shift())
            f["vcp_contraction"] = -_smooth(tr, 5).shift() / _smooth(tr, 20).shift().clip(lower=1e-8)
            f["neg_resid_ret_40"] = b / b.shift(40) - c / c.shift(40)
            f["rev_intraday_20"] = -np.log(c / o).rolling(20).sum()
            f["neg_adv_ratio"] = -a.rolling(5).mean() / a.rolling(20).mean()
            ratio = tr.rolling(5).mean() / tr.rolling(20).mean().clip(lower=1e-8)
            f["vq20"] = 100 * np.exp(-0.5 * ((ratio - 1.1).clip(lower=0) / 0.8) ** 2)
            path = c.diff().abs().rolling(20).sum()
            f["signed_er_20"] = c.diff(20) / path.where(path > 1e-12)
            ret40 = c / c.shift(40) - 1
            f["sortino_40"] = ret40 / np.sqrt((r.clip(upper=0) ** 2).rolling(40).mean() * 252).clip(lower=0.08)
            f["calmar_pk_40"] = ret40 / f["pk_vol_60"].clip(lower=0.10)
        else:
            valid = (m < 0) & r.notna()
            den = (m * m).where(valid, 0).rolling(60).sum()
            num = (r * m).where(valid, 0).rolling(60).sum()
            ok60 = f["ret60"].notna()
            f["beta_dn_60"] = (num / den).clip(-3, 5).where(ok60 & (den > 1e-8))
            f["beta_spread_60"] = beta - f["beta_dn_60"]
            for key, var in [("pk_vol_60", pk), ("gk_vol_60", gk)]:
                f[key] = np.sqrt(252 * var.rolling(60).mean().clip(lower=1e-10)).where(ok60)
            f["cc_vol_60"] = cc.where(ok60)
            f["cc_gk_ratio_60"] = -np.log(f["gk_vol_60"].clip(lower=1e-6) / cc.clip(lower=1e-6))
            cat = c * 0
            for i in range(20):
                drift = c / c.shift(i).clip(lower=1e-6) - 1
                event = r.shift(i)
                cat = np.maximum(
                    cat, (event * np.exp(drift.clip(-0.3, 0.5))).where((c > low.shift(i)) & (event > 0.06), 0)
                )
            f["cat_surge_hold_20"] = cat.where(ok)
    for key, (*weights, names) in MIX.items():
        if cn != (key in ("rev_coil_score", "ab2_pb_pk_gkcc", "r9x4_fuse")):
            continue
        if active_only and key not in (*US, "r9x4_fuse"):
            continue

        def rank(k):
            val = f[k].where(eligible) if cn else f[k]
            return val.rank(axis=1, pct=True) * (100 if cn else 1)

        f[key] = sum(w * rank(k) for w, k in zip(weights, names.split(), strict=True))
    return f


CN_KEYS = "vcp_contraction rev_coil_score log_amihud_20 idio_vol_20 beta_up_60 up_vol_ratio_20 pk_vol_60 gk_cc_ratio_60 signed_er_20 sortino_40 calmar_pk_40 neg_clv_5 ab2_pb_pk_gkcc r9x4_fuse".split()
US_KEYS = "idio_vol_60 beta_up_60 beta_dn_60 log_amihud_20 up_vol_ratio_20 gk_vol_60 pk_vol_60 cc_vol_60 cc_gk_ratio_60 mom_accel_21_63 rvol_10_60 idio_beta_mh amihud_idio_60 amihud_upvol_60 rvol_accel_idio_126 gk_rvol_accel ccvol_bspread_amihud cat_amihud_idio cat_surge_hold_20".split()
PERP_LINKS = {
    "squeeze_macro_12h": (M, Y),
    "pullback_in_4h_trend_1h": (),
    "crypto_vchan_168h": (AD, Y),
    "semi_vol_asym_72h": (AD, Y),
    "mtf_bo_pb_4h_score": (),
    "cc_gk_ratio_72h": (AD,),
    "gk_vol_exp_trend_168h": (AD,),
    "dual_dense_gk_cc_168h": (),
    "ac3_early_exp_score": (AD,),
}
KEYS = {"CN": CN_KEYS, "US": US_KEYS, "PERP": list(PERP_LINKS)}
LABELS = {
    "vcp_contraction": ("波幅收缩", "−lag(ATR5 / ATR20)"),
    "rev_coil_score": ("反转蓄势", ""),
    "log_amihud_20": ("非流动性", "log(mean20(|r| / 成交额))，美股用 ADV20 × 相对量估计"),
    "idio_vol_20": ("20日特质波动", "年化残差标准差，沪深300基准"),
    "idio_vol_60": ("60日特质波动", "年化残差标准差，标普500基准"),
    "beta_up_60": ("上行贝塔", "60日基准上涨日条件回归斜率"),
    "beta_dn_60": ("下行贝塔", "60日基准下跌日无截距回归斜率"),
    "up_vol_ratio_20": ("上行强度比", "A股正负收益均方根对数比，美股涨跌日相对量对数比"),
    "pk_vol_60": ("高低价波动", "√(252 × mean60(log(H/L)² / (4 log 2)))"),
    "gk_vol_60": ("GK 波动", "√(252 × mean60(0.5 log(H/L)² − (2 log 2 − 1) log(C/O)²))"),
    "cc_vol_60": ("收盘波动", "std60(r) × √252"),
    "cc_gk_ratio_60": ("收盘与 GK 波动比", "log(CC60 / GK60)"),
    "gk_cc_ratio_60": ("GK 与收盘波动比", "log(GK60 / CC60)"),
    "signed_er_20": ("有向效率", "Δ20 C / sum20(|ΔC|)"),
    "sortino_40": ("下行风险调整动量", "ret40 / max(年化下行波动40, 8%)"),
    "calmar_pk_40": ("区间波动调整动量", "ret40 / max(PK60, 10%)"),
    "neg_clv_5": ("收盘位置反转", "−mean5((C−L)/(H−L))"),
    "ab2_pb_pk_gkcc": ("波幅回踩复合", ""),
    "r9x4_fuse": ("双创非流动性融合", ""),
    "mom_accel_21_63": ("动量加速", "(1+ret21)³ / max(1+ret63,0.25) − 1"),
    "rvol_10_60": ("相对成交额", "log(ADV10 / ADV60)"),
    "idio_beta_mh": ("特质波动与上行贝塔", ""),
    "amihud_idio_60": ("非流动性与特质波动", ""),
    "amihud_upvol_60": ("非流动性与上行量", ""),
    "rvol_accel_idio_126": ("量能加速与特质动量", ""),
    "gk_rvol_accel": ("GK 量能加速", ""),
    "ccvol_bspread_amihud": ("收盘波动与贝塔差", ""),
    "cat_amihud_idio": ("跳涨保持与流动性", ""),
    "cat_surge_hold_20": ("跳涨保持", "近20日涨幅>6%且今收仍高于事件低点时，取涨幅 × exp(后续收益截断至[−0.3,0.5])的最大值，缺事件为0"),
    "squeeze_macro_12h": ("宏观挤压突破", "12小时布林带宽分位低点 ≤ 35%，48小时突破或通道释放"),
    "pullback_in_4h_trend_1h": ("四小时趋势回踩", "四小时趋势 × (0.6 + 0.4 × tanh(回踩深度) × 恢复系数)"),
    "crypto_vchan_168h": ("波动通道", "(C − EMA168) / 日ATR14"),
    "semi_vol_asym_72h": ("半波动不对称", "(上行RMS − 下行RMS) / (上行RMS + 下行RMS)"),
    "mtf_bo_pb_4h_score": ("多周期突破回踩", "四小时方向 × (0.42 + 0.2趋势 + 0.18回踩恢复 + 0.2效率)"),
    "cc_gk_ratio_72h": ("小时收盘与 GK 波动比", "clip(log(CC72 / GK72), −2, 2)"),
    "gk_vol_exp_trend_168h": ("GK 扩张趋势", "方向 × GK24/GK168 × (1 + 0.5 × 收盘波动比对数截断值)"),
    "dual_dense_gk_cc_168h": ("双波动强度", "方向 × (0.55 × GK方向强度 + 0.45 × CC/GK分位)"),
    "ac3_early_exp_score": ("早期波动扩张", "通道方向 × 前24小时压缩 × 4小时扩张差 × 收盘波动修正"),
}


def register_evolution(add):
    from .perp_evolution import panels

    for key, (label, expr) in LABELS.items():
        markets = tuple(m for m, keys in KEYS.items() if key in keys)
        perp = key in PERP_LINKS
        links = list(PERP_LINKS.get(key, ()))
        if key == "log_amihud_20":
            links.append(MR)
        for group, strategy in US.items():
            if key == group or key in MIX[group][-1].split():
                links.append(strategy)

        def compute(x, *, factor=key, market=markets[0]):
            return (panels(x) if market == "PERP" else equities(x, market))[factor]

        add(
            key,
            label,
            "复合" if key in MIX else "量价",
            expr or formula(key),
            "十二轮演进，闭合小时线与年化资金费率" if perp else "十二轮演进，A股按流动性池、美股按趋势池排名",
            "close open high low funding_rate" if perp else "close open high low volume benchmark amount",
            compute,
            markets=markets,
            strategies=tuple(links),
        )
