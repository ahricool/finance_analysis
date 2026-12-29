"""Fixed-horizon asset outcomes and self-financing, close-only comparisons."""

from datetime import date
from statistics import mean, median

from .indicators import bounds
from .signals import signals

FEE = 0.0005
HORIZONS = (20, 60, 120, 252)


def evaluate(events, days, prices):
    positions = {d: i for i, d in enumerate(days)}
    groups = {(side, n): [] for side in ("A", "B") for n in HORIZONS}
    for e in events:
        e["outcomes"] = []
        if e["action"] not in ("A", "B", "start"):
            continue
        side = "B" if e["action"] == "B" else "A"
        anchor = e["executed"]
        base = prices.get(anchor)
        for n in HORIZONS:
            i = positions.get(anchor, len(days)) + n
            end = days[i] if i < len(days) else None
            dest = prices.get(end)
            result = dict(horizon=n, end=end, a=None, b=None, excess=None)
            if not base and e["status"] != "待执行":
                status = "缺基准"
            elif not end:
                status = "未到期"
            elif not dest:
                status = "缺目标日"
            else:
                a, b = [dest[k] / base[k] - 1 for k in (0, 1)]
                diff = (a - b) if side == "A" else (b - a)
                result.update(a=a, b=b, excess=diff)
                groups[side, n].append(diff)
                status = "均亏损" if max(a, b) < 0 else "有效"
            e["outcomes"].append(dict(**result, status=status))
    return [
        dict(
            side=side,
            horizon=n,
            count=len(v),
            win_rate=mean(x > 0 for x in v) if v else None,
            average=mean(v) if v else None,
            median=median(v) if v else None,
            worst=min(v) if v else None,
        )
        for (side, n), v in groups.items()
    ]


def simulate(rows, events, prices, rule, *, entries=None):
    staged = rule == "staged"
    plans = {e["planned"]: e for e in events}
    cash = 1.0
    a = b = budget = 0.0
    active = investing = False
    buys = spent = rounds = switches = 0
    entry = None
    last_switch = None
    spans = []
    lost = False
    for i, p in enumerate(rows):
        day = p["day"]
        quote = prices.get(day)
        event = plans.get(day)
        p.update(nav=None, weights=None)
        if not quote:
            if event:
                event["status"] = "未执行 · 缺报价"
            if staged and (event or (investing and spent < 500)):
                lost = True
            continue
        if lost:
            p.update(stage="缺数", reason="定投或执行日缺报价，需补数重放")
            if event:
                event["status"] = "未执行 · 定投缺口"
            continue
        x, y = quote
        if not active:
            if not p["ratio"]:
                continue
            active = True
            if not staged:
                a, b, cash = (
                    (1 / x, 0.0, 0.0)
                    if rule == "hold_a"
                    else (0.0, 1 / y, 0.0)
                    if rule == "hold_b"
                    else (0.5 / x, 0.5 / y, 0.0)
                )
        if event:
            action = event["action"]
            if staged and action in ("stop", "half", "B") and entry is None:
                event["status"] = "未执行 · 无起始仓"
            else:
                event.update(executed=day, status="已模拟")
                if action in ("start", "A", "B"):
                    if entries is not None:
                        entries[i] = ("B" if action == "B" else "A", cash + a * x + b * y)
                    switches += 1
                    if last_switch is not None:
                        spans.append(i - last_switch)
                    last_switch = i
                if action in ("start", "A"):
                    cash += b * y * (1 - FEE)
                    b = 0.0
                    entry = i
                    if staged:
                        investing = True
                        budget = cash / 500
                        spent = 0
                    else:
                        a += cash / (1 + FEE) / x
                        cash = 0.0
                elif action == "stop":
                    investing = False
                elif action == "half":
                    a /= 2
                    cash += a * x * (1 - FEE)
                elif action == "B":
                    rounds += int(entry is not None)
                    entry = None
                    cash += a * x * (1 - FEE)
                    b += cash / (1 + FEE) / y
                    cash = a = 0.0
        if investing and spent < 500:
            amount = min(cash, budget) if spent < 499 else cash
            a += amount / (1 + FEE) / x
            cash -= amount
            spent += 1
            buys += 1
        nav = cash + a * x + b * y
        p.update(nav=nav, weights=[a * x / nav, b * y / nav, cash / nav])
        if p.get("stage") == "观察" and switches:
            p["stage"] = "模拟持有"
    return dict(
        switches=switches,
        cycles=rounds,
        open_cycle=entry is not None,
        leading_partial=bool(events and events[0]["action"] == "B" and events[0]["executed"]),
        average_hold=mean(spans) if spans else None,
        buys=buys,
        weights=rows[-1]["weights"] if rows else None,
    )


def metrics(rows, rule, stats, invalid):
    nav = [r["nav"] for r in rows]
    result = dict(
        rule=rule, **stats, curve=nav, total=None, annual=None, drawdown=None, peak=None, trough=None, delta=None
    )
    if invalid or None in nav:
        return result
    high = nav[0]
    peak = rows[0]["day"]
    result.update(drawdown=0.0, peak=peak, trough=peak, total=nav[-1] / high - 1)
    elapsed = (date.fromisoformat(rows[-1]["day"]) - date.fromisoformat(peak)).days
    if elapsed:
        result["annual"] = (nav[-1] / nav[0]) ** (365.25 / elapsed) - 1
    for r in rows:
        if r["nav"] > high:
            high, peak = r["nav"], r["day"]
        dd = r["nav"] / high - 1
        if dd < result["drawdown"]:
            result.update(drawdown=dd, peak=peak, trough=r["day"])
    return result


def compare(points, prices, cfg, start=None):
    result = dict(start=None, days=[], rows=[], sensitivity=[], fee=FEE, warmup=0, reason=None)
    offset = next(
        (
            i
            for i, p in enumerate(points)
            if p["day"] >= (start or "")
            and p["day"] in prices
            and p["ratio"]
            and all(bounds(p, r, cfg)[0] is not None for r in cfg["rules"])
        ),
        None,
    )
    if offset is None:
        return dict(result, reason="无共同可计算区间或历史不足")
    window = points[offset:]
    days = [p["day"] for p in window]
    invalid = next(
        (
            p["day"]
            for p in window
            if p["day"] not in prices or not p["ratio"] or any(bounds(p, r, cfg)[0] is None for r in cfg["rules"])
        ),
        None,
    )
    result.update(
        start=days[0], days=days, warmup=offset, reason=f"{invalid} 起有缺口，完整区间绩效不可用" if invalid else None
    )

    def run(rule, settings):
        if rule in ("hold_a", "hold_b", "equal"):
            rows, events = [dict(p) for p in window], []
        else:
            rows, events = signals(window, rule, settings)
        stats = simulate(rows, events, prices, rule)
        return metrics(rows, rule, stats, invalid)

    rows = [run(rule, cfg) for rule in [*cfg["rules"], "hold_a", "hold_b", "equal"]]
    for row in rows:
        if row["annual"] is not None:
            row["delta"] = row["annual"] - rows[-1]["annual"]
    result["rows"] = rows
    if cfg["signals"] == ["588300.SH", "515080.SH"] and cfg["lower"]:
        checks = [
            ("fixed", "lower", cfg["lower"] * v) for v in (0.9, 1, 1.1, 1.2, 1.3) if cfg["lower"] * v < cfg["upper"]
        ]
    elif "staged" in cfg["rules"]:
        checks = [
            ("staged", "upper", cfg["upper"] * v) for v in (13 / 14, 1, 15 / 14) if cfg["upper"] * v > cfg["stop"]
        ]
    else:
        checks = []
    for rule, key, value in checks:
        item = run(rule, dict(cfg, **{key: value}))
        item.pop("curve")
        result["sensitivity"].append(dict(item, parameter=value))
    return result
