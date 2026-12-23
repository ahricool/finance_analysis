"""Forward simulation of the 20/10-day Donchian breakout and two-unit pyramid."""

from dataclasses import dataclass
from decimal import Decimal
from math import fsum

from finance_analysis.contracts.metrics import DAY, HOUR, MINUTE
from finance_analysis.crypto_strategy import protection
from finance_analysis.crypto_strategy.dual_alpha_beta import SLIP_RATE, fee_rate_for, _causal_annualized_funding_series
from finance_analysis.crypto_strategy.catalog import (
    RESEARCH_ROUND,
    CATALOG,
    TURTLE,
    leverage_parameters,
    FLEX_GROSS_CAP,
    MARGIN_ROOM,
    FIXED_FLOOR,
    TURTLE_ADD,
    TURTLE_STEP,
    TURTLE_CAP,
    TURTLE_FUNDING,
    TURTLE_RISK,
    TURTLE_SLOT,
    TURTLE_UNITS,
)
from finance_analysis.crypto_strategy.flexible_leverage import drawdown_brake, turtle_leverage, safety_ceiling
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

    def edge(self, high, low):
        if self.trend == 1 and high >= self.upper:
            return 1
        if self.trend == -1 and low <= self.lower:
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
    return Levels(
        D(atr),
        trend,
        D(max(b[2] for b in bars[-20:])),
        D(min(b[3] for b in bars[-20:])),
        D(max(b[2] for b in bars[-10:])),
        D(min(b[3] for b in bars[-10:])),
        abs(last - (max(b[2] for b in bars[-20:]) + min(b[3] for b in bars[-20:])) / 2) / atr,
    )


def funding_7d(rows, day):
    """The current UTC day, including its first settlement, is invisible."""
    past = [
        r for r in rows if isinstance(r, dict) and str(r.get("timestamp", "")).isdigit() and int(r["timestamp"]) < day
    ]
    hourly = _causal_annualized_funding_series(list(range(day - 7 * DAY, day, HOUR)), past, None)
    return fsum(hourly) / len(hourly) if hourly else 0.0


def _room(positions, equity, flex, level, cap, adding, symbol):
    gross = margin = D(0)
    for trade in positions.values():
        p = trade.profile
        lev = max(1, int(p.get("leverage", 1))) if flex else 1
        qty = D(p.get("flex_units", trade.quantity * lev)) if flex else trade.quantity
        value = abs(qty) * D(p.get("mark_price", trade.entry))
        gross += value
        margin += value / lev
    cost = (SLIP_RATE + fee_rate_for(symbol) * (1 + SLIP_RATE)) * D("1.001")
    budget = D(MARGIN_ROOM) if flex else D(1)
    if adding:
        return D(".98") * min(cap * equity - gross, (budget * equity - margin) * level)
    return min((cap * equity - gross) / (1 + cap * cost), (budget * equity - margin) * level / (1 + budget * level * cost))


def _flex_position(t):
    p = t.profile
    return D(p.get("flex_units", t.quantity * int(p.get("leverage", 0)))), D(p.get("flex_basis", t.entry))


def _flex_equity(positions, wallet):
    for t in positions.values():
        units, basis = _flex_position(t)
        wallet += units * (D(t.profile.get("mark_price", t.entry)) - basis)
    return wallet


def _margin_breached(positions, wallet, prices, *, flexible=False):
    """Stress the same instant across the book, including gaps through protection."""
    maintenance = D(0)
    for sym, t in positions.items():
        p = t.profile
        price = prices.get(sym, D(p.get("mark_price", t.entry)))
        qty, basis = _flex_position(t) if flexible else (t.quantity, t.entry)
        if not qty:
            continue
        pnl = qty * (price - basis)
        wallet += pnl
        maintenance += abs(qty * price) * D(".01")
        lev = max(1, int(p.get("leverage", 1)))
        if flexible and abs(qty * basis) / lev + pnl <= abs(qty * price) * D(".01"):
            t.profile = dict(p, isolated_touch=True)
    return wallet <= maintenance


def advance(session, account, snapshots, quotes, positions, equity, now, tradable):
    end = now // MINUTE * MINUTE
    day = end // DAY * DAY
    pool = CATALOG[TURTLE]["declared_symbols"]
    levels = {s: daily_levels(snap.get("daily", []), day) for s, snap in snapshots.items() if s in pool}
    state = dict(account.signal_state or {})
    peak = max(equity, D(state.get("peak_equity", 1000)))
    state["peak_equity"] = str(peak)
    policy = leverage_parameters(TURTLE)
    drawdown = float(1 - equity / peak)
    brake = D(drawdown_brake(drawdown, policy["brake_start"], policy["brake_full"], FIXED_FLOOR))
    wallet = D(1000) + account.realized
    flex_wallet = D(state.get("flex_wallet", wallet))
    flex_open = _flex_equity(positions, flex_wallet)
    flex_peak = max(flex_open, D(state.get("flex_peak", 1000)))
    state["flex_peak"] = str(flex_peak)
    flex_dd = float(1 - flex_open / flex_peak)
    stress = {}
    for sym, t in positions.items():
        lv = levels.get(sym)
        side = 1 if t.quantity > 0 else -1
        p = dict(t.profile)
        if "entry_r" not in p:
            # Existing positions keep their tighter stop and original unit count.
            p.update(
                anchor=str(t.entry),
                entry_r=str(lv.atr if lv else max(t.entry * D(".005"), abs(t.entry - D(p["stop_price"])) / 2)),
                peak_bar=end - MINUTE,
            )
            t.profile = p
        stop = D(p["stop_price"])
        for is_bar, stamp, o, h, low in protection.observations(
            snapshots.get(sym, {}), t.opened, dict(p), now, quotes.get(sym)
        ):
            active = D(p.get("bar_stop", stop)) if is_bar else stop
            if lv and stamp >= day:
                active = fa.tighten_stop_price(active, lv.trail(side), side)
            worst = max(low, min(o, active)) if side > 0 else min(h, max(o, active))
            stress.setdefault(stamp, {})[sym] = worst
    if positions and (
        any(_margin_breached(positions, wallet, prices) for prices in stress.values())
        or _margin_breached(positions, wallet, {})
    ):
        from .simulation import _liquidate_for_max_loss

        _liquidate_for_max_loss(account, list(positions.values()), quotes, now, end)
        return
    # Margin is tested separately. A leveraged gap must not liquidate the fixed book.
    if (
        positions
        and "flex_liquidated_at" not in state
        and any(_margin_breached(positions, flex_wallet, prices, flexible=True) for prices in (*stress.values(), {}))
    ):
        state["flex_liquidated_at"] = now
        flex_wallet = D(0)
        for trade in positions.values():
            trade.profile = dict(trade.profile, flex_units="0", leverage=0)
    stopped = set()
    for sym, t in list(positions.items()):
        lv = levels.get(sym)
        units, basis = _flex_position(t)
        closed = protection.monitor(
            session, account, t, TURTLE, snapshots.get(sym, {}), quotes.get(sym), now, (day, lv) if lv else None
        )
        remaining, _ = _flex_position(t)
        if remaining != units:
            flex_wallet += (units - remaining) * (D(t.profile["tp1_price"]) - basis)
        if closed:
            flex_wallet += remaining * (t.exit - basis)
            del positions[sym]
            stopped.add(sym)
            state[sym] = {"end": end}
    flex_equity = _flex_equity(positions, flex_wallet)
    state.update(flex_wallet=str(flex_wallet), flex_equity=str(flex_equity))
    equity = (
        D(1000)
        + account.realized
        + sum(t.quantity * (D(t.profile.get("mark_price", t.entry)) - t.entry) for t in positions.values())
    )
    if equity <= 0:
        from .simulation import _liquidate_for_max_loss

        _liquidate_for_max_loss(account, list(positions.values()), quotes, now, end)
        return
    ready = False
    for sym in pool:
        lv = levels.get(sym)
        if not lv or sym not in quotes or int(quotes[sym]["timestamp"]) < end or sym in stopped:
            continue
        snap = snapshots[sym]
        bar = next(
            (
                fa.parse_candle(b)
                for b in reversed(snap.get("bars", []))
                if b.get("closed") and b.get("timestamp") == end - MINUTE
            ),
            None,
        )
        if not bar or bar[6] <= 0:
            continue
        ready = True
        if state.get(sym, {}).get("end") == end and sym not in positions:
            continue
        signal = lv if end != day else daily_levels(snap["daily"], day - DAY)
        if not signal:
            continue
        state[sym] = {"end": end}
        t = positions.get(sym)
        high, low = D(bar[2]), D(bar[3])
        px = D(quotes[sym]["price"])
        if t:
            p = dict(t.profile)
            side = 1 if t.quantity > 0 else -1
            risk = D(p["entry_r"])
            trigger = D(p["last_fill"]) + side * risk * D(TURTLE_STEP)
            crossed = bar[0] >= t.opened and side * ((high if side > 0 else low) - trigger) >= 0
            if (
                p["units"] >= TURTLE_UNITS
                or protection.protected(p, t.stage)
                or (not crossed and side * (px - trigger) < 0)
            ):
                continue
            stop = fa.tighten_stop_price(D(p["stop_price"]), px - side * 2 * risk, side)
            lev = int(p["leverage"])
            if side * (px - stop) <= 0:
                continue
            base = abs(t.quantity) * px * D(TURTLE_ADD)
            flex = abs(D(p.get("flex_units", t.quantity * lev))) * px * D(TURTLE_ADD)
            if lev > safety_ceiling(abs(px - stop) / px):
                flex = D(0)
            fixed_cap = D(1)
        else:
            if "hourly_synced_at" in snap and not snap["hourly_synced_at"]:
                # The cache is not initialized. Retry this minute when the first refresh arrives.
                state.pop(sym, None)
                continue
            side = signal.edge(high, low)
            if not side or side * funding_7d(snap.get("funding_history") or [], bar[0] // DAY * DAY) > TURTLE_FUNDING:
                continue
            risk = signal.atr
            raw = 2 * risk / px
            distance = max(D(".005"), min(raw, D(TURTLE_CAP)))
            stop = fa.tighten_stop_price(px * (1 - side * distance), lv.trail(side), side)
            if side * (px - stop) <= 0:
                continue
            lev = turtle_leverage(
                sym, distance, channel_strength=signal.strength, drawdown=flex_dd, sizing_distance=raw, **policy
            )
            if not lev:
                continue
            slot = min(D(TURTLE_SLOT), D(TURTLE_RISK) / max(D(".01"), raw))
            base = equity * slot * brake
            flex_scale = (
                lev if lev > 1 else D(drawdown_brake(flex_dd, policy["brake_start"], policy["brake_full"], FIXED_FLOOR))
            )
            flex = flex_equity * slot * flex_scale
            fixed_cap = brake
            p = dict(anchor=str(px), entry_r=str(risk), units=0, peak_price=str(px), peak_bar=bar[0])
        base = min(base, _room(positions, equity, False, 1, fixed_cap, bool(t), sym))
        flex = min(flex, _room(positions, flex_equity, True, lev, D(FLEX_GROSS_CAP[TURTLE]), bool(t), sym))
        if flex < 20:
            # A full flexible book must not veto a fixed-account unit.
            flex = D(0)
            if not t:
                lev = 0
        if base < 20 or not tradable(session, sym):
            continue
        size = side * base / px
        flex_units = side * flex / px
        flex_basis = px
        if t:
            held, old_basis = _flex_position(t)
            if held:
                flex_basis = (old_basis * held + px * flex_units) / (held + flex_units)
            flex_units += held
            t.entry = (t.quantity * t.entry + size * px) / (t.quantity + size)
            t.quantity += size
        else:
            t = SimulationTrade(
                strategy=account.strategy,
                symbol=sym,
                opened=now,
                quantity=size,
                entry=px,
                stage=0,
                performance={"version": RESEARCH_ROUND, "reason": "通道突破"},
            )
            session.add(t)
            positions[sym] = t
        t.profile = dict(
            p,
            units=p["units"] + 1,
            leverage=lev,
            flex_units=str(flex_units),
            flex_basis=str(flex_basis),
            last_fill=str(px),
            stop_price=str(stop),
            mark_price=str(px),
            mark_time=int(quotes[sym]["timestamp"]),
        )
    account.signal_state = state
    if ready:
        account.decision = end
    account.status = "RUNNING" if ready or positions else "WAITING_BARS"
