"""Account performance within each persisted strategy period, including the open one."""

import math
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.crypto_strategy.catalog import CATALOG
from finance_analysis.crypto_strategy.risk import parse_equity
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


def _positions(payload: dict) -> dict[str, Decimal] | None:
    if not payload.get("complete") or not isinstance(payload.get("positions"), list):
        return None
    result = {}
    for position in payload["positions"]:
        try:
            qty = Decimal(str(position["positionAmt"]))
            symbol = position["symbol"]
        except (InvalidOperation, KeyError, TypeError):
            return None
        if not qty.is_finite() or not isinstance(symbol, str) or not symbol or symbol in result:
            return None
        if qty:
            result[symbol] = qty
    return result


class _Period:
    def __init__(self, row: CryptoStrategyPeriod):
        self.row = row
        self.start = coerce_aware_utc(row.started_at)
        self.end = coerce_aware_utc(row.ended_at)
        self.as_of = self.end
        self.equity = row.end_equity if self.end else None
        self.peak = row.start_equity
        self.drawdown = None
        self.count = 0
        self.quantities: dict[str, Decimal] = {}
        self.last_trade = self.start
        self.held = timedelta()
        # Strategy selection requires a flat account. Closed periods also settle flat.
        self.expected: dict[str, Decimal] | None = {}
        self.valid_fills = True

    def observe(self, equity: Decimal | None):
        if equity is None:
            return
        self.peak = max(self.peak, equity)
        if self.peak > 0:
            self.drawdown = max(self.drawdown or Decimal(0), (self.peak - equity) / self.peak)

    def sample(self, time: datetime, payload: dict):
        if self.end and time >= self.end:
            return
        equity = parse_equity(payload)
        if equity is not None and not math.isfinite(float(equity)):
            equity = None
        self.observe(equity)
        if not self.end:
            self.as_of, self.equity = time, equity
            self.expected = _positions(payload)

    def fill(self, time: datetime, symbol: str, payload: dict):
        if self.as_of is None or time > self.as_of or (self.end and time == self.end):
            return
        self.count += 1
        try:
            qty = Decimal(str(payload["qty"]))
        except (InvalidOperation, KeyError, TypeError):
            self.valid_fills = False
            return
        if (
            not symbol
            or payload.get("side") not in ("BUY", "SELL")
            or not qty.is_finite()
            or qty <= 0
            or payload.get("positionSide", "BOTH") != "BOTH"
        ):
            self.valid_fills = False
            return
        # Accumulate the union of all open intervals, including shorts and partial closes.
        if self.quantities:
            self.held += time - self.last_trade
        self.last_trade = time
        net = self.quantities.get(symbol, Decimal(0)) + (qty if payload["side"] == "BUY" else -qty)
        if net:
            self.quantities[symbol] = net
        else:
            self.quantities.pop(symbol, None)

    def result(self):
        if self.end:
            self.observe(self.equity)  # Frozen settlement can fall between minute samples.
        initial = self.row.start_equity
        profit = self.equity - initial if self.equity is not None else None
        change = profit / initial if profit is not None and initial > 0 else None
        seconds = (self.as_of - self.start).total_seconds() if self.as_of else None
        holding = None
        if self.as_of and self.valid_fills and self.quantities == self.expected:
            held = self.held + (self.as_of - self.last_trade if self.quantities else timedelta())
            holding = held.total_seconds()
        return {
            "id": self.row.id,
            "strategy": self.row.strategy,
            "name": CATALOG.get(self.row.strategy, {}).get("name", self.row.strategy),
            "started_at": self.start,
            "ended_at": self.end,
            "as_of": self.as_of,
            "start_equity": initial,
            "equity": self.equity,
            "profit": profit,
            "return_rate": change,
            "annualized_return": _annualized(change, seconds),
            "max_drawdown": self.drawdown,
            "duration_seconds": seconds,
            "holding_seconds": holding,
            "trade_count": self.count if self.as_of else None,
            "trades_per_day": self.count * DAY / seconds if seconds else None,
        }


def performance(db: Session, environment: history.Environment) -> list[dict]:
    periods = [_Period(row) for row in history.periods(db, environment)]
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
    for stamp, symbol, payload in history.trades(db, environment, starts[0]):
        time = datetime.fromtimestamp(stamp / 1000, UTC)
        index = bisect_right(starts, time) - 1
        if index >= 0:
            periods[index].fill(time, symbol, payload)
    return [p.result() for p in reversed(periods)]
