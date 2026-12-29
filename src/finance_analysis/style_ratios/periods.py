"""Holding intervals from executed switches in the full single-rule simulation."""


def holding_periods(rows, entries, rule):
    if not rows:
        return []

    # Close the previous interval before charging the new switch. Include the
    # new switch costs and all subsequent installments in the next interval.
    starts = {0: ("cash" if rule == "staged" else "equal", 1.0), **entries}
    boundaries = list(starts)
    periods = []
    for ordinal, begin in enumerate(boundaries):
        side, opening = starts[begin]
        ongoing = ordinal == len(boundaries) - 1
        end = len(rows) - 1 if ongoing else boundaries[ordinal + 1]
        first, last = rows[begin], rows[end]
        nav = [row["nav"] for row in rows[begin : end + 1]]
        if not ongoing:
            nav[-1] = starts[end][1]
        gap = None in nav
        total = opposite = excess = drawdown = None
        if not gap:
            total = nav[-1] / opening - 1
            high = opening
            drawdown = 0.0
            for value in nav:
                high = max(high, value)
                drawdown = min(drawdown, value / high - 1)
            if side in ("A", "B"):
                other = "b" if side == "A" else "a"
                opposite = last[other] / first[other] - 1
                excess = total - opposite
        periods.append(
            dict(
                side=side,
                start=first["day"],
                end=last["day"],
                days=end - begin,
                ongoing=ongoing,
                gap=gap,
                total=total,
                opposite=opposite,
                excess=excess,
                drawdown=drawdown,
            )
        )
    return periods
