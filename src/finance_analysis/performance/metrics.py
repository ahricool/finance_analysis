"""Closed-trade performance. Ratios are fractions and costs are positive when adverse."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from math import fsum, sqrt
from statistics import fmean, stdev

UNKNOWN = "未知"


@dataclass(frozen=True)
class Trade:
    symbol: str
    opened: datetime
    closed: datetime
    quantity: float  # signed, at the closing price scale
    entry: float
    exit: float
    gross: float  # execution prices already reflect slippage
    fee: float | None = None
    funding: float | None = None
    slippage: float | None = None
    mfe: float | None = None
    mae: float | None = None
    leverage: int | None = None
    entry_reason: str = UNKNOWN
    exit_reason: str = UNKNOWN
    regime: str = UNKNOWN
    name: str | None = None
    capital: float | None = None
    entry_score: float | None = None
    factor_bucket: str = UNKNOWN

    @property
    def pnl(self):
        return self.gross - (self.fee or 0) - (self.funding or 0)

    @property
    def duration(self):
        return (self.closed - self.opened).total_seconds()

    @property
    def notional_rate(self):
        return self.pnl / (self.entry * abs(self.quantity))

    @property
    def rate(self):
        return self.pnl / self.capital if self.capital else self.notional_rate

    @property
    def capture(self):
        return self.notional_rate / self.mfe if self.mfe and self.mfe > 0 else None

    def detail(self):
        return dict(**asdict(self), pnl=self.pnl, duration=self.duration, rate=self.rate, capture=self.capture)


def holding(seconds):
    for limit, label in [(3600, "<1小时"), (14400, "1–4小时"), (86400, "4–24小时"), (604800, "1–7天")]:
        if seconds < limit:
            return label
    return "≥7天"


def bucket(rate):
    for limit, label in [(-0.05, "<−5%"), (-0.02, "−5~−2%"), (0, "−2~0%"), (0.02, "0~2%"), (0.05, "2~5%")]:
        if rate < limit:
            return label
    return "≥5%"


def mean_known(values):
    known = [x for x in values if x is not None]
    return fmean(known) if known else None


def total(rows, key):
    values = [getattr(t, key) for t in rows]
    return None if None in values else fsum(values)


def quality(rows):
    wins = [t.pnl for t in rows if t.pnl > 0]
    losses = [-t.pnl for t in rows if t.pnl < 0]
    streak = worst = 0
    for t in rows:
        streak = streak + 1 if t.pnl < 0 else 0
        worst = max(worst, streak)
    pnl = fsum(t.pnl for t in rows)
    captured = [t for t in rows if t.capture is not None]
    capture = fsum(t.notional_rate for t in captured) / fsum(t.mfe for t in captured) if captured else None
    return dict(
        count=len(rows),
        pnl=pnl,
        win_rate=len(wins) / len(rows),
        profit_factor=fsum(wins) / fsum(losses) if losses else None,
        payoff=fmean(wins) / fmean(losses) if wins and losses else None,
        expectancy=pnl / len(rows),
        loss_streak=worst,
        duration=fmean(t.duration for t in rows),
        mfe=mean_known(t.mfe for t in rows),
        mae=mean_known(t.mae for t in rows),
        capture=capture,
        mfe_count=sum(t.mfe is not None for t in rows),
        mae_count=sum(t.mae is not None for t in rows),
        capture_count=sum(t.capture is not None for t in rows),
        gross=total(rows, "gross"),
        fee=total(rows, "fee"),
        funding=total(rows, "funding"),
        slippage=total(rows, "slippage"),
    )


def contribution(rows, base):
    return fsum(t.pnl / (t.capital or base) for t in rows) if base else None


def breakdown(rows, base):
    groups = defaultdict(list)
    for t in rows:
        for key, value in (
            ("symbol", f"{t.symbol} - {t.name}" if t.name else t.symbol),
            ("side", "做多" if t.quantity > 0 else "做空"),
            ("regime", t.regime),
            ("factor_bucket", t.factor_bucket),
            ("holding", holding(t.duration)),
            ("entry", t.entry_reason),
            ("exit", t.exit_reason),
            ("leverage", f"{t.leverage}×" if t.leverage else UNKNOWN),
            ("distribution", bucket(t.rate)),
        ):
            groups[key, value].append(t)
    for (key, label), trades in groups.items():
        stats = quality(trades)
        yield dict(dimension=key, label=label, contribution=contribution(trades, base), **stats)


def calculate(trades, base: float | None, start: datetime, end: datetime):
    """Use entry equity for exchange fills and fixed reference capital for simulations. Combine simultaneous closes before drawdown."""
    rows = sorted((t for t in trades if start <= t.closed < end), key=lambda t: t.closed)
    if not rows:
        return None
    stats = quality(rows)
    curve = []
    peak = 1.0
    max_dd = 0.0
    pnl = rate = 0.0
    daily = {}

    def point(at):
        nonlocal peak, max_dd
        nav = 1 + rate if base else None
        dd = None
        if nav is not None:
            peak = max(peak, nav)
            dd = nav / peak - 1
            max_dd = min(dd, max_dd)
            daily[at.astimezone(UTC).date()] = nav
        curve.append(dict(time=at, pnl=pnl, nav=nav, drawdown=dd))

    point(start)
    for at, group in groupby(rows, key=lambda t: t.closed):
        group = list(group)
        pnl += fsum(t.pnl for t in group)
        rate += contribution(group, base) or 0
        point(at)
    point(end)
    elapsed = (end - start).total_seconds() / 86400
    cagr = sharpe = None
    if base and elapsed >= 30 and min(daily.values()) > 0 and max_dd > -1:
        cagr = (1 + rate) ** (365 / elapsed) - 1
        prev = 1.0
        returns = []
        day = start.astimezone(UTC).date()
        while day <= (end - timedelta(microseconds=1)).astimezone(UTC).date():
            current = daily.get(day, prev)
            returns.append(current / prev - 1)
            prev = current
            day += timedelta(days=1)
        vol = stdev(returns)
        if vol:
            sharpe = fmean(returns) / vol * sqrt(365)
    costs = [stats[k] for k in ("fee", "funding", "slippage")]
    return dict(
        **stats,
        start=start,
        end=end,
        base=base,
        rate=rate if base else None,
        cagr=cagr,
        max_drawdown=max_dd if base else None,
        sharpe=sharpe,
        calmar=cagr / abs(max_dd) if cagr is not None and max_dd else None,
        cost_drag=(fsum((t.fee + t.funding + t.slippage) / (t.capital or base) for t in rows)
                   if base and None not in costs else None),
        curve=curve,
        groups=list(breakdown(rows, base)),
        trades=[t.detail() for t in reversed(rows)],
    )
