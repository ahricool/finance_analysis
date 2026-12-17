"""Strategy-only performance within each persisted strategy period, including the open one."""

import math
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.crypto_strategy.catalog import CATALOG
from finance_analysis.crypto_strategy.risk import parse_equity
from finance_analysis.crypto_strategy.ownership import number, replay
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod
from finance_analysis.database.repositories import strategy_periods as history

DAY = 86_400


def _annualized(change: Decimal | None, seconds: float | None) -> float | None:
    if change is None or not seconds or change < -1:
        return None
    if change == -1:
        return -1.0
    try:
        rate = math.expm1(math.log1p(float(change)) * (365 * DAY / seconds))
    except (OverflowError, ValueError):
        return None
    return rate if math.isfinite(rate * 100) else None


class _Period:
    def __init__(self, db, row: CryptoStrategyPeriod):
        self.row = row
        self.start = coerce_aware_utc(row.started_at)
        self.end = coerce_aware_utc(row.ended_at)
        self.as_of = self.end
        self.equity = row.end_equity if self.end else None
        commands = history.instructions(db, row)
        self.book = replay(commands, history.records(db, row, commands))
        self.valid = not self.book.invalid
        self.events = iter(self.book.events)
        self.next = next(self.events, None)
        self.positions = {}
        self.peak = Decimal(1)
        self.drawdown = Decimal(0)
        self.cash = self.realized_rate = Decimal(0)
        self.profit = self.rate = None
        self.count = 0
        self.last_trade = self.start
        self.held = timedelta()
        self.latest = None

    def apply(self, event):
        row, delta = event.record, event.quantity
        symbol, p = row.symbol, row.payload
        at = datetime.fromtimestamp(row.timestamp / 1000, UTC)
        if self.positions:
            self.held += at - self.last_trade
        self.last_trade = at
        change = event.cash_flow()
        if delta:
            self.count += 1
            price = number(p["price"])
            if symbol not in self.positions:
                self.positions[symbol] = Decimal(0), price, event.entry_equity()
            qty, basis, capital = self.positions[symbol]
            if qty * delta < 0:
                change -= delta * (price - basis)
            else:
                basis = (qty * basis + delta * price) / (qty + delta)
            if qty + delta:
                self.positions[symbol] = qty + delta, basis, capital
            else:
                del self.positions[symbol]
        else:
            capital = self.positions[symbol][2]
        self.cash += change
        self.realized_rate += change / capital
        if not self.positions:
            self.observe_rate(self.realized_rate)

    def observe(self, time, marks):
        self.profit = self.rate = None
        if not self.valid:
            return
        while self.next and self.next.record.timestamp <= int(time.timestamp() * 1000):
            try:
                self.apply(self.next)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                self.valid = False
                return
            self.next = next(self.events, None)
        profit, rate = self.cash, self.realized_rate
        for symbol, (qty, basis, capital) in self.positions.items():
            try:
                price = number(marks[symbol])
                if price <= 0:
                    return
            except (KeyError, ValueError, ArithmeticError):
                return
            pnl = qty * (price - basis)
            profit += pnl
            rate += pnl / capital
        self.profit, self.rate = profit, rate
        self.observe_rate(rate)

    def observe_rate(self, rate):
        nav = 1 + rate
        self.peak = max(self.peak, nav)
        self.drawdown = max(self.drawdown, 1 - nav / self.peak)

    def sample(self, time, payload):
        if self.end and time >= self.end:
            return
        if not self.end:
            self.as_of, self.equity = time, parse_equity(payload)
            if self.equity is not None and not math.isfinite(float(self.equity)):
                self.equity = None
            self.latest = payload
        marks = payload.get("marks") or {p["symbol"]: p.get("markPrice") for p in payload.get("positions", [])}
        self.observe(time, marks)

    def result(self):
        if self.end:
            self.observe(self.end, {})
            self.valid &= not self.positions
        elif not self.latest or not self.latest.get("complete") or self.next:
            self.valid = False
        elif self.book.net:
            try:
                amounts = {p["symbol"]: number(p["positionAmt"]) for p in self.latest["positions"]}
                self.valid &= all(amounts.get(s, 0) == q for s, q in self.book.net.items())
            except (KeyError, TypeError, ValueError, ArithmeticError):
                self.valid = False
        seconds = (self.as_of - self.start).total_seconds() if self.as_of else None
        holding = None
        if self.as_of and self.valid:
            held = self.held + (self.as_of - self.last_trade if self.positions else timedelta())
            holding = held.total_seconds()
        change = self.rate if self.valid else None
        return {
            "id": self.row.id,
            "strategy": self.row.strategy,
            "name": CATALOG.get(self.row.strategy, {}).get("name", self.row.strategy),
            "started_at": self.start,
            "ended_at": self.end,
            "as_of": self.as_of,
            "start_equity": self.row.start_equity,
            "equity": self.equity,
            "profit": self.profit if self.valid else None,
            "return_rate": change,
            "annualized_return": _annualized(change, seconds),
            "max_drawdown": self.drawdown if change is not None else None,
            "duration_seconds": seconds,
            "holding_seconds": holding,
            "trade_count": self.count if self.valid else None,
            "trades_per_day": self.count * DAY / seconds if self.valid and seconds else None,
        }


def settled_profit(db, row):
    """The catalog needs only the final, realized amount. Avoid scanning minute samples there."""
    return _Period(db, row).result()["profit"]


def performance(db: Session, environment: history.Environment) -> list[dict]:
    periods = [_Period(db, row) for row in history.periods(db, environment)]
    if not periods:
        return []
    starts = [p.start for p in periods]
    for observed, payload in history.samples(db, environment, starts[0]):
        if not isinstance(payload, dict):
            continue
        try:
            time = coerce_aware_utc(datetime.fromisoformat(payload.get("synced_at")))
        except (ValueError, TypeError):
            time = coerce_aware_utc(observed)
        index = bisect_right(starts, time) - 1
        if index >= 0:
            periods[index].sample(time, payload)
    return [p.result() for p in reversed(periods)]
