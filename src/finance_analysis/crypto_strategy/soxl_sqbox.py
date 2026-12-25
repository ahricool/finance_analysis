"""Causal SOXLUSDT 3h Squeeze-Box S=2 breakout strategy with 4% hard stop and 12h time exit."""

from datetime import UTC, datetime
from decimal import Decimal
import math

from finance_analysis.contracts.metrics import MINUTE
from finance_analysis.crypto_strategy.flexible_leverage import drawdown_brake, safety_ceiling, symbol_cap
from finance_analysis.database.models.crypto_simulation import SimulationTrade
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa
from finance_analysis.paper_trade.strategy import D

SOXL_SQBOX = "soxl_sqbox_3h_s2_1x"
SYMBOL = "SOXLUSDT"

BOX_MINUTES = 180
RV_MINUTES = 1440
MIN_RV_PAIRS = int(RV_MINUTES * 0.90)
MIN_SIGNAL_BARS = MIN_RV_PAIRS + 2
ATR_MINUTES = 20
RVOL_MINUTES = 60

MAX_COMP_RATIO = 0.95
MIN_DIST_H = 0.08
MAX_DIST_H = 0.15
MIN_BODY_RATIO = 0.55
MIN_CLOSE_POS = 0.75
MIN_RVOL = 2.5

STOP_PCT = D("0.04")
MAX_HOLD_MS = 720 * MINUTE
COOLDOWN_MS = 15 * MINUTE
MARGIN_WEIGHT = D("0.80")
RISK_BUDGET_SL = 0.20
BRAKE_START = 0.10
BRAKE_FULL = 0.35
BRAKE_FLOOR = 0.40
DECISION_GRACE_MS = 15_000
MIN_TRADE_NOTIONAL = D(15)
INITIAL_EQUITY = D(1000)


def _closed_bars(rows, end: int) -> list[tuple[int, float, float, float, float, float, float]]:
    """Parse strictly closed, valid 1m candles ending before `end`, sorted by timestamp."""
    by_ts = {}
    for row in rows or ():
        if not isinstance(row, dict) or row.get("closed") is not True:
            continue
        bar = fa.parse_candle(row)
        if bar is None or bar[0] >= end or bar[0] % MINUTE:
            continue
        by_ts[bar[0]] = bar
    return [by_ts[ts] for ts in sorted(by_ts)]


def signal(rows, end: int) -> dict | None:
    """Evaluate strictly causal S=2 SqBox 3h entry on the closed 1m bar ending at `end`.

    S=2 requires BOTH:
      1. Weekday UTC (Monday-Friday) to avoid thin weekend order books.
      2. Fresh early breakout depth in [0.08 * H, 0.15 * H) rather than an overextended chase.
    Plus 3h volatility compression (comp_ratio <= 0.95), strong breakout candle
    (body_ratio >= 0.55, close_pos >= 0.75), volume surge (rvol60 >= 2.5), and 24h VWAP alignment.
    """
    bars = _closed_bars(rows, end)
    if len(bars) < MIN_SIGNAL_BARS:
        return None
    trigger = bars[-1]
    trigger_ts, op, hi, lo, cl, _, qt = trigger
    if trigger_ts != end - MINUTE or qt <= 0.0:
        return None

    # F1: Weekday UTC check (skip Saturday=5, Sunday=6).
    if datetime.fromtimestamp(trigger_ts / 1000, UTC).weekday() >= 5:
        return None

    # Prior bars strictly inside the trailing 24h window [trigger_ts - 1440m, trigger_ts).
    window_start = trigger_ts - RV_MINUTES * MINUTE
    prior_all = [b for b in bars[:-1] if b[0] >= window_start]
    if len(prior_all) < BOX_MINUTES:
        return None
    box_bars = prior_all[-BOX_MINUTES:]
    # Require contiguous 1m grid across the 3h box (which also contains the 21-bar ATR20 slice).
    if box_bars[-1][0] != trigger_ts - MINUTE:
        return None
    if box_bars[-1][0] - box_bars[0][0] != (BOX_MINUTES - 1) * MINUTE:
        return None

    upper = max(b[2] for b in box_bars)
    lower = min(b[3] for b in box_bars)
    box_h = upper - lower
    prior_close = box_bars[-1][4]
    if box_h <= 0.0 or prior_close <= 0.0:
        return None

    # Trigger close must break outside the frozen 3h box.
    if cl > upper:
        side = 1
        level = upper
    elif cl < lower:
        side = -1
        level = lower
    else:
        return None

    # 20m ATR over box_bars[-20:] using the immediately preceding close.
    atr_slice = box_bars[-(ATR_MINUTES + 1) :]
    if len(atr_slice) < ATR_MINUTES + 1:
        return None
    tr_sum = 0.0
    for prev_b, cur_b in zip(atr_slice, atr_slice[1:]):
        pc = prev_b[4]
        tr_sum += max(cur_b[2] - cur_b[3], abs(cur_b[2] - pc), abs(cur_b[3] - pc))
    atr20 = tr_sum / ATR_MINUTES
    if atr20 <= 0.0 or box_h < 2.0 * atr20:
        return None

    # 24h realized volatility (adjacent log returns) and 24h turnover-weighted VWAP.
    var24 = 0.0
    adj_pairs = 0
    pv_sum = 0.0
    bv_sum = 0.0
    prev_ts = None
    prev_cl = None
    for b in prior_all:
        bts, _, bhi, blo, bcl, _, bqt = b
        if prev_ts is not None and bts == prev_ts + MINUTE and prev_cl > 0.0 and bcl > 0.0:
            r = math.log(bcl / prev_cl)
            var24 += r * r
            adj_pairs += 1
        prev_ts = bts
        prev_cl = bcl
        if bqt > 0.0:
            tp = (bhi + blo + bcl) / 3.0
            if tp > 0.0:
                pv_sum += bqt
                bv_sum += bqt / tp
    if adj_pairs < MIN_RV_PAIRS or var24 <= 0.0 or bv_sum <= 0.0:
        return None
    rv24 = math.sqrt(var24)
    vwap24 = pv_sum / bv_sum

    # 3h box volatility compression ratio relative to 24h realized volatility.
    comp_ratio = (box_h / prior_close) / (rv24 * math.sqrt(BOX_MINUTES / RV_MINUTES))
    if comp_ratio > MAX_COMP_RATIO:
        return None

    # F3 (S=2): Fresh early breakout band [0.08 * H, 0.15 * H).
    dist_h = side * (cl - level) / box_h
    if not (MIN_DIST_H <= dist_h < MAX_DIST_H):
        return None

    # Strong directional breakout bar.
    span = hi - lo
    if span <= 0.0:
        return None
    body_ratio = side * (cl - op) / span
    close_pos = ((cl - lo) if side > 0 else (hi - cl)) / span
    if body_ratio < MIN_BODY_RATIO or close_pos < MIN_CLOSE_POS:
        return None

    # Volume surge vs trailing 60m mean turnover and 24h VWAP alignment.
    avg_qt60 = sum(b[6] for b in box_bars[-RVOL_MINUTES:]) / RVOL_MINUTES
    if avg_qt60 <= 0.0:
        return None
    rvol60 = qt / avg_qt60
    if rvol60 < MIN_RVOL:
        return None
    if side * (cl - vwap24) <= 0.0:
        return None

    return {
        "side": side,
        "trigger": level,
        "box_h": box_h,
        "atr20": atr20,
        "comp_ratio": comp_ratio,
        "dist_h": dist_h,
        "body_ratio": body_ratio,
        "close_pos": close_pos,
        "rvol60": rvol60,
        "vwap24": vwap24,
        "rv24": rv24,
    }


def pre_entry_leverage(drawdown: float, stop_pct: float = float(STOP_PCT), *, exchange_max_leverage: int = 10) -> int:
    """Strictly causal pre-entry 1-10x leverage for S=2 SOXL SqBox trades."""
    d = max(0.008, float(stop_pct))
    ceiling = min(safety_ceiling(d), symbol_cap(SYMBOL), exchange_max_leverage)
    if ceiling < 1:
        return 0
    brake = drawdown_brake(drawdown, BRAKE_START, BRAKE_FULL, BRAKE_FLOOR)
    raw = (RISK_BUDGET_SL / d) * brake
    return min(ceiling, max(1, int(raw + 0.5)))


def _flex_position(trade: SimulationTrade) -> tuple[Decimal, Decimal]:
    prof = trade.profile or {}
    lev = int(prof.get("leverage", 1) or 1)
    units = D(prof["flex_units"]) if prof.get("flex_units") is not None else D(trade.quantity) * lev
    basis = D(prof["flex_basis"]) if prof.get("flex_basis") is not None else D(trade.entry)
    return units, basis


def _flex_equity(trade: SimulationTrade | None, flex_wallet: Decimal) -> Decimal:
    if trade is None:
        return flex_wallet
    prof = trade.profile or {}
    mark = D(prof["mark_price"]) if prof.get("mark_price") is not None else D(trade.entry)
    units, basis = _flex_position(trade)
    return max(D(0), flex_wallet + units * (mark - basis))


def settle_external_close(state: dict, trade: SimulationTrade, price: Decimal) -> dict:
    """Update shadow flexible wallet/peak when a trade closes outside `advance()` (e.g. MANUAL_EXIT)."""
    next_state = dict(state or {})
    units, basis = _flex_position(trade)
    flex_wallet = max(D(0), D(next_state.get("flex_wallet", INITIAL_EQUITY)) + units * (D(price) - basis))
    flex_peak = max(D(next_state.get("flex_peak", INITIAL_EQUITY)), flex_wallet)
    next_state.update(flex_wallet=str(flex_wallet), flex_equity=str(flex_wallet), flex_peak=str(flex_peak))
    return next_state


def _close_trade(account, trade: SimulationTrade, price: Decimal, now: int, quote_time: int, reason: str) -> None:
    prof = dict(trade.profile or {})
    prof.update(mark_price=str(price), mark_time=quote_time, exit_quote_time=quote_time)
    trade.profile = prof
    trade.closed = now
    trade.exit = price
    trade.reason = reason
    trade.profit = trade.quantity * (price - trade.entry)
    account.realized += trade.profit


def _update_excursions(trade: SimulationTrade, perf: dict, mfe: float, mae: float, side: int, entry: Decimal, px: Decimal) -> tuple[float, float]:
    if entry > 0:
        move = float(side * (px / entry - 1))
        mfe = max(mfe, move)
        mae = min(mae, move)
        trade.performance = {**perf, "mfe": mfe, "mae": mae}
    return mfe, mae


def _monitor_open(account, trade: SimulationTrade, snap: dict, quote: dict | None, now: int) -> bool:
    """Monitor 4% hard stop and 12h time limit across post-entry closed 1m bars and live quote."""
    prof = dict(trade.profile or {})
    side = 1 if trade.quantity > 0 else -1
    entry = D(trade.entry)
    stop = D(prof["stop_price"]) if prof.get("stop_price") else entry * (1 - side * STOP_PCT)
    prof["stop_price"] = str(stop)
    last_bar = max(int(trade.opened) - 1, int(prof.get("peak_bar", -1)))
    deadline = int(trade.opened) + MAX_HOLD_MS
    end = now // MINUTE * MINUTE

    perf = dict(trade.performance or {})
    mfe = float(perf.get("mfe", 0.0))
    mae = float(perf.get("mae", 0.0))

    bars = _closed_bars(snap.get("bars"), end)
    for ts, op, hi, lo, cl, _, qt in bars:
        if ts <= last_bar or qt <= 0.0:
            continue
        last_bar = ts
        prof["peak_bar"] = ts
        o_d, h_d, l_d, c_d = D(op), D(hi), D(lo), D(cl)
        bar_close_ms = ts + MINUTE
        # Check open gap past stop first without polluting MFE/MAE with post-exit intrabar prices.
        if side * (o_d - stop) <= 0:
            _update_excursions(trade, perf, mfe, mae, side, entry, o_d)
            trade.profile = prof
            _close_trade(account, trade, o_d, now, bar_close_ms, "STOP_LOSS")
            return True
        adverse = l_d if side > 0 else h_d
        if side * (adverse - stop) <= 0:
            _update_excursions(trade, perf, mfe, mae, side, entry, stop)
            trade.profile = prof
            _close_trade(account, trade, stop, now, bar_close_ms, "STOP_LOSS")
            return True
        if entry > 0:
            fav_px = h_d if side > 0 else l_d
            mfe = max(mfe, float(side * (fav_px / entry - 1)))
            mae = min(mae, float(side * (adverse / entry - 1)))
            trade.performance = {**perf, "mfe": mfe, "mae": mae}
        if bar_close_ms >= deadline:
            trade.profile = prof
            _close_trade(account, trade, c_d, now, bar_close_ms, "TIME_EXIT")
            return True

    if quote is not None:
        mark = D(quote["price"])
        q_ts = int(quote["timestamp"])
        mfe, mae = _update_excursions(trade, perf, mfe, mae, side, entry, mark)
        if side * (mark - stop) <= 0:
            trade.profile = prof
            _close_trade(account, trade, mark, now, q_ts, "STOP_LOSS")
            return True
        if now >= deadline:
            trade.profile = prof
            _close_trade(account, trade, mark, now, q_ts, "TIME_EXIT")
            return True

    trade.profile = prof
    return False


def advance(session, account, snapshots, quotes, positions, equity, now, tradable):
    """Advance SOXLUSDT SqBox 3h S=2 strategy on every tick and closed 1m boundary."""
    from sqlalchemy import select
    from finance_analysis.crypto_strategy.catalog import RESEARCH_ROUND

    state = dict(account.signal_state) if isinstance(account.signal_state, dict) else {}
    snap = snapshots.get(SYMBOL) or {}
    quote = quotes.get(SYMBOL)
    trade = positions.get(SYMBOL)

    wallet = INITIAL_EQUITY + account.realized
    flex_wallet = D(state.get("flex_wallet", wallet))
    peak = D(state.get("peak_equity", INITIAL_EQUITY))
    flex_peak = D(state.get("flex_peak", INITIAL_EQUITY))

    if trade is not None:
        units, basis = _flex_position(trade)
        closed = _monitor_open(account, trade, snap, quote, now)
        if closed:
            settled_eq = INITIAL_EQUITY + account.realized
            peak = max(peak, settled_eq)
            flex_wallet = max(D(0), flex_wallet + units * (D(trade.exit) - basis))
            flex_peak = max(flex_peak, flex_wallet)
            state.update(
                peak_equity=str(peak),
                flex_wallet=str(flex_wallet),
                flex_equity=str(flex_wallet),
                flex_peak=str(flex_peak),
            )
            account.signal_state = state
            account.status = "RUNNING"
            return
        peak = max(peak, equity)
        flex_now = _flex_equity(trade, flex_wallet)
        flex_peak = max(flex_peak, flex_now)
        state.update(
            peak_equity=str(peak),
            flex_wallet=str(flex_wallet),
            flex_equity=str(flex_now),
            flex_peak=str(flex_peak),
        )
        account.signal_state = state
        account.status = "WAITING_QUOTE" if quote is None else "RUNNING"
        return

    peak = max(peak, equity)
    flex_peak = max(flex_peak, flex_wallet)
    flex_dd = float(max(D(0), 1 - flex_wallet / flex_peak)) if flex_peak > 0 else 0.0
    state.update(
        peak_equity=str(peak),
        flex_wallet=str(flex_wallet),
        flex_equity=str(flex_wallet),
        flex_peak=str(flex_peak),
    )
    account.signal_state = state

    end = now // MINUTE * MINUTE
    bars = snap.get("bars") or ()
    closed_bars = _closed_bars(bars, end)
    has_latest = bool(closed_bars) and closed_bars[-1][0] == end - MINUTE
    has_fresh_quote = quote is not None and int(quote["timestamp"]) >= end

    if len(closed_bars) < MIN_SIGNAL_BARS or not has_latest:
        account.status = "WAITING_BARS"
        if end > (account.decision or 0) and now - end >= DECISION_GRACE_MS:
            account.decision = end
        return
    if not has_fresh_quote:
        account.status = "WAITING_QUOTE"
        if end > (account.decision or 0) and now - end >= DECISION_GRACE_MS:
            account.decision = end
        return

    account.status = "RUNNING"
    if end <= (account.decision or 0):
        return
    if session.info.get("eligible_symbols") == set():
        return

    account.decision = end
    if equity <= 0:
        return
    if not tradable(session, SYMBOL):
        return

    # Enforce 15m cooldown after the most recent closed trade on this ledger.
    last_closed = session.scalar(
        select(SimulationTrade.closed)
        .where(SimulationTrade.strategy == account.strategy, SimulationTrade.closed.is_not(None))
        .order_by(SimulationTrade.closed.desc())
        .limit(1)
    )
    if last_closed is not None and now - int(last_closed) < COOLDOWN_MS:
        return

    sig = signal(bars, end)
    if sig is None:
        return

    px = D(quote["price"])
    q_ts = int(quote["timestamp"])
    notional = equity * MARGIN_WEIGHT
    if px <= 0 or notional < MIN_TRADE_NOTIONAL:
        return

    side = sig["side"]
    signed_qty = (notional / px) * side
    stop = px * (1 - side * STOP_PCT)
    lev = pre_entry_leverage(flex_dd)
    if lev < 1:
        return

    flex_units = (flex_wallet * MARGIN_WEIGHT * lev / px) * side
    prof = {
        "stop_price": str(stop),
        "r_unit": str(STOP_PCT),
        "leverage": lev,
        "flex_units": str(flex_units),
        "flex_basis": str(px),
        "entry_time": now,
        "mark_price": str(px),
        "mark_time": q_ts,
        "peak_bar": end - MINUTE,
        "comp_ratio": round(sig["comp_ratio"], 4),
        "dist_h": round(sig["dist_h"], 4),
        "rvol60": round(sig["rvol60"], 2),
    }
    session.add(
        SimulationTrade(
            strategy=account.strategy,
            symbol=SYMBOL,
            opened=now,
            entry=px,
            quantity=signed_qty,
            profile=prof,
            performance={"version": RESEARCH_ROUND, "reason": "SOXL 3h SqBox S2 突破", "mfe": 0.0, "mae": 0.0},
            stage=0,
        )
    )
