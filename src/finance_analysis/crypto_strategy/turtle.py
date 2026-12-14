"""Forward simulation of the 20/10-day Donchian boundary probe and three-unit pyramid."""
from dataclasses import dataclass
from decimal import Decimal

from finance_analysis.contracts.metrics import DAY, MINUTE
from finance_analysis.crypto_strategy.catalog import RESEARCH_ROUND, CATALOG, TURTLE, leverage_parameters
from finance_analysis.crypto_strategy.flexible_leverage import turtle_leverage
from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa
from finance_analysis.paper_trade.strategy import D


@dataclass(frozen=True)
class Levels:
    atr: Decimal
    trend: int
    upper: Decimal
    lower: Decimal
    exit_high: Decimal
    exit_low: Decimal

    strength: float = 0.0

    def edge(self, close):
        if self.trend == 1 and close >= self.upper - self.atr / 2:
            return 1
        if self.trend == -1 and close <= self.lower + self.atr / 2:
            return -1
        return 0

    def trail(self, side):
        return self.exit_low if side == 1 else self.exit_high


def daily_levels(rows, day):
    """Use the consecutive, traded UTC daily prefix ending strictly before the given day."""
    by_stamp = {}
    for row in rows:
        bar = fa.parse_candle(row)
        if bar and bar[0] < day and bar[6] > 0:
            by_stamp[bar[0]] = bar
    bars = []
    stamp = day - DAY
    while stamp in by_stamp:
        bars.append(by_stamp[stamp])
        stamp -= DAY
    if len(bars) < 20:
        return None
    bars = fa.normalize_splits(list(reversed(bars)))
    previous = bars[0][1]
    atr = bars[0][2] - bars[0][3]
    for _, _, high, low, close, _, _ in bars:
        tr = max(high - low, abs(high - previous), abs(low - previous))
        atr += (tr - atr) / 20
        previous = close
    if atr <= 0:
        return None
    last = bars[-1][4]
    trend = int(last > max(bars[-6][4], bars[-16][4])) - int(last < min(bars[-6][4], bars[-16][4]))
    return Levels(D(atr), trend, D(max(b[2] for b in bars[-20:])), D(min(b[3] for b in bars[-20:])),
                  D(max(b[2] for b in bars[-10:])), D(min(b[3] for b in bars[-10:])),
                  abs(last - (max(b[2] for b in bars[-20:]) + min(b[3] for b in bars[-20:])) / 2) / atr)


def _minute_close(bars, end):
    for bar in reversed(bars):
        if bar.get("timestamp") == end - MINUTE and bar.get("closed") is True:
            parsed = fa.parse_candle(bar)
            if parsed and parsed[6] > 0:
                return D(parsed[4])
    return None


def advance(session, account, snapshots, quotes, positions, equity, now, tradable):
    end = now // MINUTE * MINUTE
    day = end // DAY * DAY
    levels = {s: daily_levels(snap.get("daily", []), day) for s, snap in snapshots.items() if s in CATALOG[TURTLE]["declared_symbols"]}
    state = {s: value for s, value in (account.signal_state or {}).items() if s in snapshots or s in positions}
    peak = max(equity, D((account.signal_state or {}).get("peak_equity", 1000)))
    state["peak_equity"] = str(peak)
    drawdown = float(1 - equity / peak)
    stopped = set()
    for sym, trade in list(positions.items()):
        side = 1 if trade.quantity > 0 else -1
        profile = dict(trade.profile)
        stop = D(profile["stop_price"])
        quote = quotes.get(sym)
        if levels.get(sym) and quote and int(quote["timestamp"]) >= day:
            stop = fa.tighten_stop_price(stop, levels[sym].trail(side), side)
            trade.profile = {**profile, "stop_price": str(stop)}
        if quote and side * (D(quote["price"]) - stop) <= 0:
            px = D(quote["price"])
            trade.closed, trade.exit, trade.reason = now, px, "CHANNEL_STOP"
            trade.profit = trade.quantity * (px - trade.entry)
            trade.profile = {**trade.profile, "exit_quote_time": int(quote["timestamp"])}
            account.realized += trade.profit
            stopped.add(sym)
            del positions[sym]
            state[sym] = {**state.get(sym, {}), "stopped": end}

    gross = sum((abs(t.quantity) * D(t.profile["mark_price"]) for t in positions.values()), D(0))
    has_signal_data = False
    for sym in CATALOG[TURTLE]["declared_symbols"]:
        lv = levels.get(sym)
        if lv is None or sym not in quotes or int(quotes[sym]["timestamp"]) < end:
            continue
        old = state.get(sym, {})
        if old.get("end") == end:
            has_signal_data = True
            continue
        snap = snapshots[sym]
        close = _minute_close(snap.get("bars", []), end)
        # At midnight the just-closed minute belongs to yesterday. Size at today's N.
        signal_lv = lv if end != day else daily_levels(snap.get("daily", []), day - DAY)
        if close is None or signal_lv is None:
            continue
        has_signal_data = True
        edge = signal_lv.edge(close)
        state[sym] = {"end": end, "edge": edge}
        if sym in stopped or old.get("stopped") == end or equity <= 0:
            continue
        trade = positions.get(sym)
        px = D(quotes[sym]["price"])
        held = D(0)
        units = 0
        if trade is None:
            if edge == 0 or edge == old.get("edge"):
                continue
            side = edge
        else:
            side = 1 if trade.quantity > 0 else -1
            units = trade.profile["units"]
            if units >= 3 or side * (close - D(trade.profile["last_fill"])) < signal_lv.atr / 2:
                continue
            held = abs(trade.quantity)
        notional = min(equity * D("0.0075") * px / (2 * lv.atr), equity * D("0.35") - held * px, equity - gross)
        if notional < 15 or not tradable(session, sym):
            continue
        size = notional / px
        stop = fa.tighten_stop_price(px - side * 2 * lv.atr, lv.trail(side), side)
        if side * (px - stop) <= 0:
            continue
        if trade is not None:
            stop = fa.tighten_stop_price(D(trade.profile["stop_price"]), stop, side)
        estimated_fill = px * (1 + side * D(".00015"))
        lev = turtle_leverage(sym, abs(estimated_fill - stop) / estimated_fill, unit=units+1, channel_strength=signal_lv.strength,
                              drawdown=drawdown, basis_distance=side*(trade.entry-stop)/trade.entry if trade else None,
                              **leverage_parameters(TURTLE))
        if trade is None:
            trade = SimulationTrade(strategy=account.strategy, symbol=sym, opened=now, quantity=side * size,
                                    entry=px, stage=0, performance={"version": RESEARCH_ROUND, "reason": "通道试仓"})
            session.add(trade)
            positions[sym] = trade
        else:
            stop = fa.tighten_stop_price(D(trade.profile["stop_price"]), stop, side)
            trade.entry = (held * trade.entry + size * px) / (held + size)
            trade.quantity += side * size
        trade.profile = {"units": units + 1, "leverage": lev, "last_fill": str(px), "stop_price": str(stop),
                         "mark_price": str(px), "mark_time": int(quotes[sym]["timestamp"])}
        gross += notional

    if account.signal_state != state:
        account.signal_state = state
    if has_signal_data:
        account.decision = end
    account.status = "RUNNING" if has_signal_data or positions else "WAITING_BARS"
