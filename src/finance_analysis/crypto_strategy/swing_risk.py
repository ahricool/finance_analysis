"""M02 portfolio volatility from aligned, signed, prior-volatility-standardized hourly returns."""
import math
from statistics import variance

from finance_analysis.contracts.metrics import DAY, HOUR


def _standardized_returns(closes, end):
    previous_time, previous_close = None, None
    ewm_var = 0.005 ** 2
    result = {}
    for stamp, close in sorted(closes.items()):
        if stamp > end or not math.isfinite(close) or close <= 0:
            continue
        if previous_time == stamp - HOUR:
            ret = max(-0.25, min(0.25, math.log(close / previous_close)))
            if stamp > end - 14 * DAY:
                z = ret / max(0.0008, math.sqrt(ewm_var))
                result[stamp] = max(-3.5, min(3.5, z))
            ewm_var = 0.97 * ewm_var + 0.03 * ret ** 2
        previous_time, previous_close = stamp, close
    return result


def gross_target(chosen, norm_weights, hourly_closes, end, drawdown, strong_count, universe_size, settings):
    risks = [w * max(0.12, item["r_unit"] * math.sqrt(365))
             for w, (_, _, _, item) in zip(norm_weights, chosen)]
    total = sum(risks)
    prior = 0.55 * sum(r ** 2 for r in risks) + 0.45 * total ** 2
    estimate = prior
    if len(chosen) >= 2:
        samples = {}
        for risk, (sym, side, _, _) in zip(risks, chosen):
            weight = risk / total
            for stamp, z in _standardized_returns(hourly_closes.get(sym, {}), end).items():
                signed_sum, coverage = samples.get(stamp, (0.0, 0.0))
                samples[stamp] = (signed_sum + weight * side * z, coverage + weight)
        series = [value / weight for value, weight in samples.values() if weight >= 0.70]
        if len(series) >= 96:
            phi = max(0.35, min(0.98, variance(series)))
            estimate = 0.60 * phi * total ** 2 + 0.40 * prior
    target_vol = settings["target_port_vol"] * max(0.35, 1 - max(0, drawdown - 0.04) / 0.18)
    cap = settings["max_gross_leverage"] * min(1.0, len(chosen) / max(2, settings["top_k"] * 0.65))
    if universe_size >= 4 and strong_count / universe_size < 0.15:
        cap *= 0.65
    return min(cap, target_vol / math.sqrt(max(estimate, 1e-4)))
