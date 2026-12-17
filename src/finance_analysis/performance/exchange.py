"""Binance one-way accounting, including external reductions of strategy positions."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from decimal import Decimal as D, InvalidOperation
from itertools import chain

from finance_analysis.crypto_strategy import ownership
from finance_analysis.crypto_strategy.ownership import number
from .metrics import Trade, UNKNOWN


def mark_events(samples):
    for stamp, marks in samples:
        if not stamp or not marks:
            continue
        try:
            time = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
        if time.tzinfo is None:
            continue
        yield int(time.timestamp() * 1000), marks


@dataclass
class Position:
    opened: datetime
    version: str
    mode: str
    leverage: int | None
    reason: str
    capital: float | None = None
    qty: D = D(0)
    basis: D = D(0)
    fees: D = D(0)
    carry: D = D(0)
    slip: D | None = D(0)
    mfe: float | None = None
    mae: float | None = None

    def mark(self, price):
        if price and self.qty:
            try:
                mark = number(price)
            except (ValueError, InvalidOperation):
                return
            if mark <= 0:
                return
            move = float((mark / self.basis - 1) * (1 if self.qty > 0 else -1))
            self.mfe = max(self.mfe or 0, move)
            self.mae = min(self.mae or 0, move)

    def apply(self, symbol, at, dq, price, fee, slip, reason, realized):
        if not self.qty or dq * self.qty > 0:
            self.basis = (self.qty * self.basis + dq * price) / (self.qty + dq)
            self.qty += dq
            self.fees += fee
            self.slip = self.slip + slip if self.slip is not None and slip is not None else None
            return None
        if self.mfe is not None:
            self.mark(price)
        share = -dq / self.qty
        fees = self.fees * share + fee
        carry = self.carry * share
        slippage = float(self.slip * share + slip) if self.slip is not None and slip is not None else None
        self.qty += dq
        self.fees *= 1 - share
        self.carry *= 1 - share
        if self.slip is not None:
            self.slip *= 1 - share
        return Trade(
            symbol,
            self.opened,
            at,
            float(-dq),
            float(self.basis),
            float(price),
            float(realized),
            float(fees),
            float(carry),
            slippage,
            self.mfe,
            self.mae,
            self.leverage,
            self.reason,
            reason,
            capital=self.capital,
        )


def merge_fills(rows):
    """One closing order is one observation even when Binance reports multiple matches."""
    if len(rows) == 1:
        return rows[0]
    qty = sum(t.quantity for t in rows)
    return replace(
        rows[-1],
        quantity=qty,
        entry=sum(t.quantity * t.entry for t in rows) / qty,
        exit=sum(t.quantity * t.exit for t in rows) / qty,
        gross=sum(t.gross for t in rows),
        fee=sum(t.fee for t in rows),
        funding=sum(t.funding for t in rows),
        slippage=None if any(t.slippage is None for t in rows) else sum(t.slippage for t in rows),
    )


def replay(commands, records, samples, warnings):
    book = ownership.replay(commands, records)
    if book.invalid:
        warnings.add("策略指令与成交无法核对，已跳过相关标的")
    positions = {}
    marks = chain(mark_events(samples), [(float("inf"), {})])
    stamp, prices = next(marks)
    fragments = defaultdict(list)
    for event in book.events:
        r, cmd = event.record, event.command
        sym, p = r.symbol, r.payload
        if sym in book.invalid:
            continue
        try:
            while stamp < r.timestamp:
                for code, pos in positions.items():
                    pos.mark(prices.get(code))
                stamp, prices = next(marks)
            pos = positions.get(sym)
            if r.kind == "income":
                pos.carry -= event.cash_flow()
                continue
            data = cmd.payload if cmd else {}
            price, dq = number(p["price"]), event.quantity
            at = datetime.fromtimestamp(r.timestamp / 1000, UTC)
            stop = cmd and cmd.action == "STOP"
            ref = data["order"].get("triggerPrice") if stop else data.get("reference")
            slip = (price - number(ref)) * dq if ref else None
            if not pos:
                leverage = data.get("confirmed_leverage", data.get("leverage"))
                capital = event.entry_equity()
                pos = positions[sym] = Position(
                    at, data.get("version", UNKNOWN), data.get("mode", "unknown"),
                    int(leverage) if leverage else None, "组合目标开仓", float(capital),
                )
            reason = "手动平仓" if not cmd else "保护止损" if stop else {
                "exit": "反向平仓", "trim_before_leverage": "调杠杆前减仓",
            }.get(data.get("leg"), "目标减仓" if pos.qty + dq else "目标平仓")
            realized = -dq * (price - pos.basis) if pos.qty * dq < 0 else D(0)
            row = pos.apply(sym, at, dq, price, -event.cash_flow(), slip, reason, realized)
            if row:
                fragments[sym, str(p["orderId"])].append((pos.version, pos.mode, row))
            if not pos.qty:
                positions.pop(sym, None)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            book.invalid.add(sym)
            fragments.pop((sym, str(p.get("orderId"))), None)
            positions.pop(sym, None)
            warnings.add("成交或资金字段不完整，已跳过该标的后续记录")
    for group in fragments.values():
        version, mode, _ = group[0]
        yield version, mode, merge_fills([t for _, _, t in group])
