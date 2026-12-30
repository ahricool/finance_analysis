"""One public price matrix, with all rolling calculations preceding display slicing."""

import json
from bisect import bisect_left
from dataclasses import asdict
from hashlib import sha256
from math import fsum, isfinite

from dateutil.relativedelta import relativedelta

from . import data
from .catalog import PRESETS
from .risk_appetite import change, component, composite, ratio
from .rotation_config import BENCHMARK, CATEGORIES, RISK, RRG, WEIGHTS


def quadrant(x, y):
    if abs(x - 100) <= RRG.tolerance or abs(y - 100) <= RRG.tolerance:
        return "boundary"
    if x > 100:
        return "leading" if y > 100 else "weakening"
    return "improving" if y > 100 else "lagging"


def trajectory(prices, benchmark, days):
    q, strength, rows = [], [], []
    streak = duration = 0
    last = previous = None
    for i, (p, b) in enumerate(zip(prices, benchmark, strict=True)):
        value = ratio(p, b)
        streak = streak + 1 if value else 0
        x = y = zone = None
        if streak > RRG.mean:
            avg = fsum(v / RRG.mean for v in q[-RRG.mean :])
            x = ratio(value, avg)
            x = x * 100 if x and isfinite(x * 100) else None
        if streak > RRG.mean + RRG.momentum:
            y = ratio(x, strength[-RRG.momentum])
            y = y * 100 if y and isfinite(y * 100) else None
        strength.append(x)
        q.append(value)
        if y:
            zone = quadrant(x, y)
            last = days[i]
        duration = (duration + 1 if previous == zone else 1) if zone else 0
        old = rows[i - 5] if i >= 5 and zone and rows[i - 5]["zone"] else None
        own, base = change(prices, i), change(benchmark, i)
        reason = (
            None if zone else "both" if not p and not b else "benchmark" if not b else "asset" if not p else "history"
        )
        rows.append(
            dict(
                x=x if zone else None,
                y=y,
                zone=zone,
                previous=previous,
                duration=duration or None,
                dx=x - old["x"] if old else None,
                dy=y - old["y"] if old else None,
                own=own,
                excess=own - base if own is not None and base is not None else None,
                reason=reason,
                last_valid=last if not zone else None,
            )
        )
        previous = zone
    return rows


def columns(rows, start):
    return {k: [row[k] for row in rows[start:]] for k in rows[0]}


def analyze(session, market, as_of=None, window="1y"):
    end = data.target(market, as_of)
    base = BENCHMARK[market]
    pairs = [
        dict(pair_key=k, name=p["name"], signals=p["signals"]) for k, p in PRESETS.items() if p["market"] == market
    ]
    codes = list(dict.fromkeys([base, *(c for p in pairs for c in p["signals"])]))
    days, _, values, legs = data.load(session, market, set(codes), end)
    prices = {c: [values[c].get(day) for day in days] for c in codes}
    weights = WEIGHTS[market]
    version_input = [
        market,
        end,
        days,
        base,
        pairs,
        weights,
        asdict(RRG),
        asdict(RISK),
        prices,
        [(c, CATEGORIES[c], legs[c]["source"]) for c in codes],
    ]
    version = sha256(json.dumps(version_input, default=str, allow_nan=False).encode()).hexdigest()
    months = {"3m": 3, "1y": 12, "3y": 36, "5y": 60}
    visible = 0 if window == "all" else bisect_left(days, end - relativedelta(months=months[window]))
    start = max(0, visible - max(RRG.tails) + 1)

    assets = []
    for code in codes[1:]:
        points = trajectory(prices[code], prices[base], days)
        first = next((d for d, p in zip(days, points) if p["zone"]), None)
        assets.append(dict(leg=legs[code], category=CATEGORIES[code], first_point=first, **columns(points, start)))

    series = []
    for key, direction, _ in weights:
        a, b = PRESETS[key]["signals"]
        q = [ratio(x, y) for x, y in zip(prices[a], prices[b])]
        series.append(list(component(q, direction)))
    risk = composite([pct for _, _, pct in weights], series)
    components = [
        dict(pair_key=k, direction=d, weight=w / 100, **columns(rows, start))
        for (k, d, w), rows in zip(weights, series)
    ]
    anchor = next((price for price in prices[base][visible:] if price), None)
    for i, row in enumerate(risk):
        relative = ratio(prices[base][i], anchor) if i >= visible else None
        row["benchmark_index"] = relative * 100 if relative and isfinite(relative * 100) else None
        row["benchmark20"] = change(prices[base], i)
    last_valid = next((d for d, r in zip(reversed(days), reversed(risk)) if r["score"] is not None), None)
    meta = dict(
        market=market,
        target=end,
        visible_from=days[visible],
        offset=visible - start,
        window=window,
        benchmark=legs[base],
        last_valid=last_valid,
        rrg_version=RRG.version,
        risk_version=RISK.version,
        data_version=version,
    )
    return dict(
        meta=meta, sessions=days[start:], assets=assets, pairs=pairs, components=components, risk=columns(risk, start)
    )
