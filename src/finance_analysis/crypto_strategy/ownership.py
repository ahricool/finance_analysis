"""Replay one flat-start USD-M period. Never infer ownership from a net position alone."""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal as D

from finance_analysis.database.models.crypto_strategy import ContractExecution
from finance_analysis.database.models.live_trade import LiveExchangeRecord
from finance_analysis.database.models.paper_trade import PaperExchangeRecord

Record = PaperExchangeRecord | LiveExchangeRecord


def number(value):
    x = D(str(value))
    if not x.is_finite():
        raise ValueError("invalid amount")
    return x


@dataclass
class Event:
    record: Record
    command: ContractExecution | None
    quantity: D  # signed strategy quantity change, zero for funding
    share: D  # fraction of the exchange fill or funding charge attributable to FA

    def cash_flow(self):
        """Signed USDT fees or funding, independent of quantity reconciliation."""
        p = self.record.payload
        if self.quantity:
            if p["commissionAsset"] != "USDT":
                raise ValueError
            return -number(p["commission"]) * self.share
        if p["asset"] != "USDT":
            raise ValueError
        return number(p["income"]) * self.share

    def entry_equity(self):
        if not self.command:
            raise ValueError("missing opening instruction")
        capital = number(self.command.payload["equity"])
        if capital <= 0:
            raise ValueError
        return capital


@dataclass
class Book:
    net: dict[str, D] = field(default_factory=dict)
    owned: dict[str, D] = field(default_factory=dict)
    entries: dict[str, dict] = field(default_factory=dict)
    remaining_scale: dict[str, D] = field(default_factory=dict)
    reduced: dict[str, int] = field(default_factory=dict)
    released: dict[str, Record] = field(default_factory=dict)
    invalid: set[str] = field(default_factory=set)
    events: list[Event] = field(default_factory=list)

    def matches(self, symbol, amount):
        return symbol not in self.invalid and self.net.get(symbol, 0) == amount

    def apply(self, row, command):
        sym, p = row.symbol, row.payload
        old = self.net.get(sym, D(0))
        owned = self.owned.get(sym, D(0))
        if row.kind == "income":
            if owned and p.get("incomeType") == "FUNDING_FEE":
                self.events.append(Event(row, None, D(0), owned / old))
            return
        if not p.get("orderId") or number(p["price"]) <= 0:
            raise ValueError
        qty = number(p["qty"])
        if qty <= 0 or p["side"] not in ("BUY", "SELL") or p.get("positionSide", "BOTH") != "BOTH":
            raise ValueError
        delta = qty if p["side"] == "BUY" else -qty
        self.net[sym] = old + delta
        if command:
            data = command.payload
            if data["order"]["side"] != p["side"] or data["reduce_only"] != (old * delta < 0):
                raise ValueError
            if data["reduce_only"]:
                if qty > abs(owned):
                    raise ValueError
            elif not owned:
                if old:
                    raise ValueError
                self.entries[sym] = data
                self.remaining_scale[sym] = D(1)
                self.released.pop(sym, None)
                self.reduced.pop(sym, None)
        elif owned * delta < 0:
            # BOTH cannot distinguish lots. Retire FA units first, never inherit the reverse leg.
            delta = -owned if qty >= abs(owned) else delta
            self.remaining_scale[sym] *= (owned + delta) / owned
            self.reduced[sym] = row.timestamp
            if owned + delta == 0:
                self.released[sym] = row
        else:
            return
        self.events.append(Event(row, command, delta, abs(delta) / qty))
        if owned + delta:
            self.owned[sym] = owned + delta
        else:
            self.owned.pop(sym, None)
            self.entries.pop(sym, None)
            self.remaining_scale.pop(sym, None)


def replay(commands, records):
    book = Book()
    by_order = {}
    remaining = defaultdict(D)
    for c in commands:
        p = c.payload
        if p.get("reconcile_only"):
            continue
        if c.status in {"SENDING", "ACCEPTED", "UNKNOWN", "CANCELING"}:
            book.invalid.add(c.symbol)
        try:
            qty = number(p.get("filled", 0))
            if not qty:
                continue
            oid = p.get("child_id" if c.action == "STOP" else "exchange_id")
            key = c.symbol, str(oid)
            if qty < 0 or not oid or key in by_order:
                raise ValueError
            by_order[key] = c
            remaining[key] = qty
        except (ValueError, ArithmeticError):
            book.invalid.add(c.symbol)

    def sequence(r):
        return r.timestamp, r.kind == "trade", int(r.exchange_id) if r.exchange_id.isdecimal() else 0

    for r in sorted(records, key=sequence):
        try:
            key = r.symbol, str(r.payload.get("orderId"))
            cmd = by_order.get(key) if r.kind == "trade" else None
            if cmd:
                remaining[key] -= number(r.payload["qty"])
            book.apply(r, cmd)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            book.invalid.add(r.symbol)
    book.invalid.update(sym for (sym, _), qty in remaining.items() if qty)
    return book
