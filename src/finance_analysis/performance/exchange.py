"""Binance one-way accounting. Only FA-owned, reconciled market and stop-child fills enter P&L."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from decimal import Decimal as D, InvalidOperation
from itertools import chain

from .metrics import Trade, UNKNOWN


def number(value):
    x = D(str(value))
    if not x.is_finite():
        raise ValueError("invalid amount")
    return x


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
    by_order = {}
    for c in commands:
        p = c.payload
        oid = p.get("child_id" if c.action == "STOP" else "exchange_id")
        if oid and not p.get("reconcile_only"):
            by_order[c.symbol, str(oid)] = c
    # A partially synchronized order cannot establish quantity ownership.
    totals = defaultdict(lambda: D(0))
    for r in records:
        if r.kind == "trade":
            try:
                totals[r.symbol, str(r.payload.get("orderId"))] += number(r.payload["qty"])
            except (KeyError, ValueError, InvalidOperation):
                warnings.add("成交字段缺失，相关仓位未计入")
    net = defaultdict(lambda: D(0))
    positions = {}
    marks = chain(mark_events(samples), [(float("inf"), {})])
    stamp, prices = next(marks)
    blocked = set()
    fragments = defaultdict(list)
    matched = defaultdict(lambda: D(0))

    def sequence(r):
        return r.timestamp, r.kind == "trade", int(r.exchange_id) if r.exchange_id.isdecimal() else 0

    for r in sorted(records, key=sequence):
        sym, p = r.symbol, r.payload
        if sym in blocked:
            continue
        try:
            while stamp < r.timestamp:
                for code, pos in positions.items():
                    pos.mark(prices.get(code))
                stamp, prices = next(marks)
            pos = positions.get(sym)
            if r.kind == "income":
                if pos and p.get("incomeType") == "FUNDING_FEE":
                    if p.get("asset") != "USDT":
                        raise ValueError
                    pos.carry -= number(p["income"])
                continue
            order = sym, str(p["orderId"])
            cmd = by_order.get(order)
            qty, price = number(p["qty"]), number(p["price"])
            if qty <= 0 or price <= 0 or p["side"] not in ("BUY", "SELL"):
                raise ValueError
            dq = qty if p["side"] == "BUY" else -qty
            old = net[sym]
            net[sym] += dq
            if not cmd or (old and not pos):
                positions.pop(sym, None)
                warnings.add("已剔除外部或未匹配成交及混合仓位，直至该标的回到空仓")
                continue
            data = cmd.payload
            closing = old * dq < 0
            if (
                totals[order] != number(data["filled"])
                or p.get("commissionAsset") != "USDT"
                or data["order"]["side"] != p["side"]
                or data["reduce_only"] != closing
                or old * net[sym] < 0
                or p.get("positionSide", "BOTH") != "BOTH"
                or (not closing and number(p["realizedPnl"]) != 0)
            ):
                positions.pop(sym, None)
                warnings.add("已排除未对齐的成交、非 USDT 佣金或归属不清的仓位")
                continue
            at = datetime.fromtimestamp(r.timestamp / 1000, UTC)
            stop = cmd.action == "STOP"
            ref = data["order"].get("triggerPrice") if stop else data.get("reference")
            slip = (price - number(ref)) * dq if ref else None
            if not pos:
                leverage = data.get("confirmed_leverage", data.get("leverage"))
                pos = positions[sym] = Position(
                    at,
                    data.get("version", UNKNOWN),
                    data.get("mode", "unknown"),
                    int(leverage) if leverage else None,
                    "组合目标开仓",
                )
            reason = (
                "保护止损"
                if stop
                else {"exit": "反向平仓", "trim_before_leverage": "调杠杆前减仓"}.get(
                    data.get("leg"), "目标减仓" if net[sym] else "目标平仓"
                )
            )
            row = pos.apply(sym, at, dq, price, number(p["commission"]), slip, reason, number(p["realizedPnl"]))
            if row:
                fragments[order].append(row)
                matched[order] += qty
                if matched[order] == totals[order]:
                    yield pos.version, pos.mode, merge_fills(fragments.pop(order))
            if not net[sym]:
                positions.pop(sym, None)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            blocked.add(sym)
            positions.pop(sym, None)
            warnings.add("成交或资金字段不完整，已跳过该标的后续记录")
