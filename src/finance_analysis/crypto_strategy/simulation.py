"""Forward-only contract simulations. Every preset owns a separate transactional ledger."""
import asyncio
from dataclasses import dataclass
from decimal import Decimal
import json
import logging
import time

from sqlalchemy import select

from finance_analysis.contracts.service import key, read_strategy_minutes
from finance_analysis.crypto_strategy.catalog import (
    CATALOG,
    INTERVAL_SECONDS,
    SYMBOL,
    config,
    decision_period_ms,
)
from finance_analysis.database import DatabaseManager
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.repositories import contracts
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core, perpetual_drive as drive
from finance_analysis.paper_trade.strategy import D, MINUTE, PERIOD, STRATEGIES, closed_closes

logger = logging.getLogger(__name__)
INITIAL_EQUITY = D(1000)
MAX_QUOTE_AGE = 15_000
PORTFOLIO_WINDOW_MS = 180_000
MIN_TRADE_NOTIONAL = D(15)
PROTECTIVE_REASONS = frozenset({
    "STOP_LOSS",
    "INITIAL_STOP",
    "RATCHET_LOCK",
    "RATCHET_TRAIL",
    "MAX_LOSS",
    "DRIVE_STOP",
})

_UNIVERSE_CACHE: tuple[float, list[str]] = (0.0, [])
_DAILY_CACHE: dict[str, tuple[int, list[dict]]] = {}
_QUOTE_WATERMARKS: dict[tuple[int, str, int], dict[str, int]] = {}


@dataclass(frozen=True)
class MarketTick:
    now: int
    price: Decimal
    bars: list
    benchmark: list


def confirmed(rows, now):
    end = now // MINUTE * MINUTE
    out = []
    for row in rows:
        if not isinstance(row, dict) or row.get("closed") is not True:
            continue
        try:
            ts = int(row["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts < end:
            out.append(row)
    return out


def is_portfolio(strategy: str) -> bool:
    return bool(config(strategy).get("portfolio"))


def evaluate_tick(strategy, settings, tick, previous_decision):
    # Both legacy presets aggregate minute candles into 5m signals.
    # Keep their decision cadence local to the adapter, independent of the scheduler.
    end = tick.now // PERIOD * PERIOD
    if not tick.bars or tick.bars[-1]["timestamp"] != tick.now // MINUTE * MINUTE - MINUTE:
        return "WAITING_BARS", None
    if not 15_000 <= tick.now - end <= 90_000 or previous_decision == end:
        return "RUNNING", None
    signal = decision(strategy, settings, tick)
    return ("RUNNING" if signal else "WAITING_BARS"), signal


def decision(strategy, settings, tick):
    bars, benchmark, now = tick.bars, tick.benchmark, tick.now
    if strategy == drive.TYPE:
        return drive.evaluate(bars, benchmark, contracts.daily(settings["symbol"], 17), now, settings,
                              require_forming=False)
    closed = closed_closes(bars, now, settings["slow"] * 3 + 1, require_forming=False)
    if closed:
        stamp, closes = closed
        direction, evidence = STRATEGIES[strategy](closes, settings)
        return stamp, direction, evidence
    return None


def protective_exit(trade, price, floating, realized, settings):
    if min(floating, realized + floating) <= -D(settings["max_loss"]):
        return "MAX_LOSS"
    if floating <= -abs(trade.quantity) * trade.entry * D(settings["stop_pct"]) / 100:
        return "STOP_LOSS"
    if trade.profile:
        trade.stage, triggered = drive.ratchet(trade.profile, trade.stage, trade.entry, price, trade.quantity)
        if triggered:
            return "DRIVE_STOP"
    return None


def advance(session, strategy, bars, benchmark, quote, now):
    account = session.get(SimulationAccount, strategy, with_for_update=True)
    if account is None:
        account = SimulationAccount(strategy=strategy, started=now, evaluated=0, realized=D(0))
        session.add(account)
    if now <= account.evaluated:
        return
    account.evaluated = now
    if (not quote or not 0 <= now - quote["timestamp"] <= MAX_QUOTE_AGE
            or (account.quote_time and quote["timestamp"] < account.quote_time) or D(quote["price"]) <= 0):
        account.status = "WAITING_QUOTE"
        return
    settings = config(strategy)
    price = account.price = D(quote["price"])
    account.quote_time = quote["timestamp"]
    account.status = "RUNNING"
    trade = session.scalar(select(SimulationTrade).where(
        SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None)))
    floating = trade.quantity * (price - trade.entry) if trade else D(0)
    reason = protective_exit(trade, price, floating, account.realized, settings) if trade else None
    direction, evidence = None, {}
    if reason:
        # A protective exit consumes this decision window even after a restart.
        account.decision = now // PERIOD * PERIOD
    else:
        tick = MarketTick(now, price, bars, benchmark)
        account.status, signal = evaluate_tick(strategy, settings, tick, account.decision)
        if signal:
            account.decision, direction, evidence = signal
    if trade:
        if not reason and direction and strategy != drive.TYPE and (trade.quantity > 0) != (direction == "LONG"):
            reason = "OPPOSITE_SIGNAL"
        if reason:
            trade.closed, trade.exit, trade.reason, trade.profit = now, price, reason, floating
            account.realized += floating
    elif direction and account.realized > -D(settings["max_loss"]):
        if not _contract_tradable_in_db(session, settings["symbol"]):
            return
        quantity = D(settings["notional"]) / price
        session.add(SimulationTrade(strategy=strategy, symbol=settings["symbol"], opened=now, entry=price,
                                    quantity=quantity if direction == "LONG" else -quantity,
                                    profile=evidence.get("exit_profile"), stage=0))
    if account.realized <= -D(settings["max_loss"]):
        account.status = "MAX_LOSS"


def _contract_tradable_in_db(session, symbol: str) -> bool:
    """Verify shared contract row still exists under shared lock so concurrent delete cannot freeze new trades."""
    stmt = select(FuturesContract.symbol).where(FuturesContract.symbol == symbol).with_for_update(read=True)
    return session.scalar(stmt) is not None


def _trade_mark_price(trade: SimulationTrade, fallback_price: Decimal | None) -> Decimal:
    prof = trade.profile if isinstance(trade.profile, dict) else {}
    if prof.get("mark_price") is not None:
        return D(prof["mark_price"])
    if fallback_price is not None:
        return D(fallback_price)
    return D(trade.entry)


def _symbol_quote_watermarks(
    session,
    strategy: str,
    account: SimulationAccount,
    open_trades: list[SimulationTrade],
    *,
    is_new_account: bool,
) -> dict[str, int]:
    scope_key = (id(session.get_bind()), strategy, int(account.started))
    if is_new_account:
        _QUOTE_WATERMARKS.pop(scope_key, None)
    mem = _QUOTE_WATERMARKS.setdefault(scope_key, {})
    watermarks = dict(mem)
    for t in open_trades:
        if isinstance(t.profile, dict):
            mt = int(t.profile.get("mark_time", 0) or 0)
            if mt > watermarks.get(t.symbol, 0):
                watermarks[t.symbol] = mt
    recent_closed = session.scalars(
        select(SimulationTrade)
        .where(SimulationTrade.strategy == strategy, SimulationTrade.closed.is_not(None))
        .order_by(SimulationTrade.id.desc())
        .limit(200)
    )
    for t in recent_closed:
        if isinstance(t.profile, dict):
            ts = max(
                int(t.profile.get("mark_time", 0) or 0),
                int(t.profile.get("exit_quote_time", 0) or 0),
            )
            if ts > watermarks.get(t.symbol, 0):
                watermarks[t.symbol] = ts
    return watermarks


def _record_quote_watermarks(session, strategy: str, account: SimulationAccount, valid_quotes: dict[str, dict]) -> None:
    scope_key = (id(session.get_bind()), strategy, int(account.started))
    mem = _QUOTE_WATERMARKS.setdefault(scope_key, {})
    for sym, q in valid_quotes.items():
        q_ts = int(q["timestamp"])
        if q_ts > mem.get(sym, 0):
            mem[sym] = q_ts


def _has_pending_max_loss(open_trades: list[SimulationTrade]) -> bool:
    return any(
        isinstance(t.profile, dict) and t.profile.get("pending_exit_reason") == "MAX_LOSS"
        for t in open_trades
    )


def _liquidate_for_max_loss(
    account: SimulationAccount,
    open_trades: list[SimulationTrade],
    valid_quotes: dict[str, dict],
    now: int,
    end: int,
) -> None:
    """Close every leg with a valid quote and persist pending liquidation intent on remaining legs."""
    for t in open_trades:
        if t.closed is not None:
            continue
        prof = dict(t.profile or {})
        q = valid_quotes.get(t.symbol)
        if q is not None:
            m_px = D(q["price"])
            q_ts = int(q["timestamp"])
            fl = t.quantity * (m_px - t.entry)
            prof.pop("pending_exit_reason", None)
            prof.update({"mark_price": str(m_px), "mark_time": q_ts, "exit_quote_time": q_ts})
            t.profile = prof
            t.closed, t.exit, t.reason, t.profit = now, m_px, "MAX_LOSS", fl
            account.realized += fl
        else:
            prof["pending_exit_reason"] = "MAX_LOSS"
            t.profile = prof
    account.decision = end
    account.status = "MAX_LOSS"


def advance_portfolio(session, strategy: str, snapshots: dict[str, dict], now: int):
    """Advance a multi-contract FA-core portfolio preset on 5s marks and `eval_minutes` boundaries."""
    account = session.get(SimulationAccount, strategy, with_for_update=True)
    is_new_account = account is None
    if account is None:
        account = SimulationAccount(strategy=strategy, started=now, evaluated=0, realized=D(0), status="WAITING")
        session.add(account)
    if now <= account.evaluated:
        return
    account.evaluated = now

    settings = config(strategy)
    period_ms = decision_period_ms(settings)
    end = now // period_ms * period_ms
    max_loss = D(settings["max_loss"])

    open_trades = list(session.scalars(
        select(SimulationTrade)
        .where(SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None))
        .order_by(SimulationTrade.id)
    ))

    # Advance post-fill closed 1m peaks even if a tick has missing quotes so peaks are never skipped
    for t in open_trades:
        prof = dict(t.profile or {})
        if not fa_core.valid_profile(prof):
            continue
        bars_sym = snapshots.get(t.symbol, {}).get("bars") or []
        prof, t.stage = fa_core.advance_peaks_from_bars(
            prof, t.stage, t.entry, bars_sym, t.quantity, entry_time=int(t.opened), now=now,
        )
        ext = fa_core.trailing_meso_extension(bars_sym, (now // MINUTE) * MINUTE)
        if ext is not None:
            prof["meso_ext"] = f"{ext:.3f}"
        else:
            prof.pop("meso_ext", None)
        t.profile = prof

    watermarks = _symbol_quote_watermarks(
        session, strategy, account, open_trades, is_new_account=is_new_account,
    )
    valid_quotes: dict[str, dict] = {}
    for sym, snap in snapshots.items():
        q = snap.get("quote")
        if not isinstance(q, dict):
            continue
        try:
            q_ts = int(q["timestamp"])
            q_px = D(q["price"])
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        if 0 <= now - q_ts <= MAX_QUOTE_AGE and q_px > 0 and q_ts >= watermarks.get(sym, 0):
            valid_quotes[sym] = q

    in_max_loss = (
        account.status == "MAX_LOSS"
        or account.realized <= -max_loss
        or _has_pending_max_loss(open_trades)
    )

    if not valid_quotes:
        account.status = "MAX_LOSS" if in_max_loss else "WAITING_QUOTE"
        session.flush()
        return

    latest_q_ts = max(int(q["timestamp"]) for q in valid_quotes.values())
    _record_quote_watermarks(session, strategy, account, valid_quotes)
    if SYMBOL in valid_quotes:
        account.price = D(valid_quotes[SYMBOL]["price"])
    elif account.price is None:
        anchor_q = next(iter(valid_quotes.values()))
        account.price = D(anchor_q["price"])
    account.quote_time = max(account.quote_time or 0, latest_q_ts)

    # 1. Update marks on open positions using only validated monotonic quotes
    total_floating = D(0)
    for t in open_trades:
        prof = dict(t.profile or {})
        q = valid_quotes.get(t.symbol)
        if q is not None:
            m_px = D(q["price"])
            prof["mark_price"] = str(m_px)
            prof["mark_time"] = int(q["timestamp"])
            t.profile = prof
        else:
            m_px = _trade_mark_price(t, None)
        total_floating += t.quantity * (m_px - t.entry)

    # 2. Portfolio max-loss circuit breaker & 5s 2-tier 24h-ATR ratchet check
    if in_max_loss or (open_trades and min(total_floating, account.realized + total_floating) <= -max_loss):
        _liquidate_for_max_loss(account, open_trades, valid_quotes, now, end)
        session.flush()
        return

    closed_protective_now: set[str] = set()
    for t in open_trades:
        q = valid_quotes.get(t.symbol)
        if q is None:
            continue
        m_px = D(q["price"])
        q_ts = int(q["timestamp"])
        fl = t.quantity * (m_px - t.entry)
        prof = dict(t.profile or {})
        r_triggered = False
        r_rsn = None
        if fa_core.valid_profile(prof):
            climax = float(prof.get("meso_ext", 0.0) or 0.0) >= 3.2
            t.stage, r_triggered, r_rsn, prof = fa_core.ratchet_check(
                prof, t.stage, t.entry, m_px, t.quantity, climax=climax,
            )
            t.profile = prof
        reason = None
        if fl <= -abs(t.quantity) * t.entry * D(settings["stop_pct"]) / D(100):
            reason = "STOP_LOSS"
        elif r_triggered:
            reason = r_rsn
        if reason:
            prof.update({"mark_price": str(m_px), "mark_time": q_ts, "exit_quote_time": q_ts})
            t.profile = prof
            t.closed, t.exit, t.reason, t.profit = now, m_px, reason, fl
            account.realized += fl
            closed_protective_now.add(t.symbol)

    # Explicit flush so autoflush=False production sessions persist stops before window queries
    session.flush()

    surviving = [t for t in open_trades if t.closed is None]
    rem_floating = sum((t.quantity * (_trade_mark_price(t, None) - t.entry) for t in surviving), D(0))
    if account.realized <= -max_loss or (
        surviving and min(rem_floating, account.realized + rem_floating) <= -max_loss
    ):
        _liquidate_for_max_loss(account, surviving, valid_quotes, now, end)
        session.flush()
        return

    account.status = "RUNNING"

    # 3. Slow `eval_minutes` boundary portfolio evaluation & weight rebalance
    if not (15_000 <= now - end <= PORTFOLIO_WINDOW_MS) or account.decision == end:
        return

    stopped_this_window = closed_protective_now | set(session.scalars(
        select(SimulationTrade.symbol).where(
            SimulationTrade.strategy == strategy,
            SimulationTrade.closed.is_not(None),
            SimulationTrade.closed >= end,
            SimulationTrade.reason.in_(PROTECTIVE_REASONS),
        )
    ))

    feats = []
    for sym, snap in snapshots.items():
        f = fa_core.contract_features(
            sym,
            snap.get("bars") or [],
            snap.get("daily") or [],
            end,
            now=now,
            buy_share=snap.get("buy_share"),
            funding_rate=snap.get("funding_rate"),
            spread_bps=snap.get("spread_bps"),
        )
        if f is not None:
            feats.append(f)

    if not feats:
        account.status = "WAITING_BARS"
        return

    scored = fa_core.score_universe(feats, settings)

    # Distinguish unscoreable/unquoted open trades (frozen, never false TREND_EXIT) from scoreable ones
    frozen_trades: list[SimulationTrade] = []
    rebalanceable: dict[str, SimulationTrade] = {}
    for t in surviving:
        if t.symbol not in scored or t.symbol not in valid_quotes or t.symbol in rebalanceable:
            frozen_trades.append(t)
        else:
            rebalanceable[t.symbol] = t

    frozen_syms = {t.symbol for t in frozen_trades}
    frozen_clusters: dict[int, int] = {}
    frozen_pgs: set[int] = set()
    for t in frozen_trades:
        cid = fa_core.CLUSTER_MAP.get(t.symbol, 6)
        frozen_clusters[cid] = frozen_clusters.get(cid, 0) + 1
        pg = fa_core.PAIR_GROUP_MAP.get(t.symbol, 0)
        if pg > 0:
            frozen_pgs.add(pg)

    top_k = int(settings.get("top_k", 3))
    max_picks = max(0, top_k - len(frozen_trades))
    incumbents = {sym: (1 if t.quantity > 0 else -1) for sym, t in rebalanceable.items()}
    unexecutable_new = {
        sym for sym in scored
        if sym not in rebalanceable and (sym not in valid_quotes or sym in stopped_this_window)
    }
    targets = fa_core.select_portfolio(
        scored,
        incumbents,
        settings,
        max_picks=max_picks,
        initial_clusters=frozen_clusters,
        initial_pair_groups=frozen_pgs,
        blocked_symbols=frozen_syms | unexecutable_new,
    )

    # 3a. Close scoreable incumbents that genuinely lost signal (`tgt_w == 0`) or flipped sign
    for sym, t in list(rebalanceable.items()):
        tgt_w = targets.get(sym, 0.0)
        if tgt_w == 0.0 or (t.quantity > 0) != (tgt_w > 0):
            q = valid_quotes[sym]
            m_px = D(q["price"])
            q_ts = int(q["timestamp"])
            fl = t.quantity * (m_px - t.entry)
            rsn = "OPPOSITE_SIGNAL" if (tgt_w != 0.0 and sym not in stopped_this_window) else "TREND_EXIT"
            prof = {
                **dict(t.profile or {}),
                "mark_price": str(m_px),
                "mark_time": q_ts,
                "exit_quote_time": q_ts,
            }
            t.profile = prof
            t.closed, t.exit, t.reason, t.profit = now, m_px, rsn, fl
            account.realized += fl
            rebalanceable.pop(sym, None)

    active_open = frozen_trades + list(rebalanceable.values())
    cur_floating = sum((t.quantity * (_trade_mark_price(t, None) - t.entry) for t in active_open), D(0))
    equity = INITIAL_EQUITY + account.realized + cur_floating

    if account.realized <= -max_loss or (
        active_open and min(cur_floating, account.realized + cur_floating) <= -max_loss
    ):
        _liquidate_for_max_loss(account, active_open, valid_quotes, now, end)
        session.flush()
        return

    max_gross = D(str(settings["max_gross_leverage"]))
    max_slot = D(str(settings.get("max_slot_leverage", "0.45")))
    tiered = settings.get("universe_policy", "all19_tiered") == "all19_tiered"
    frozen_gross = sum((abs(t.quantity) * _trade_mark_price(t, None) for t in frozen_trades), D(0))

    desired_notional: dict[str, Decimal] = {}
    slot_caps: dict[str, Decimal] = {}
    if equity > D(0):
        for sym, w in targets.items():
            if sym not in valid_quotes:
                continue
            if sym not in rebalanceable and sym in stopped_this_window:
                continue
            wm = D(str(fa_core.WRAPPER_MULT.get(sym, 1.0))) if tiered else D(1)
            s_cap = max_slot / wm
            slot_caps[sym] = s_cap
            desired_notional[sym] = min(D(str(f"{abs(w):.8f}")), s_cap) * equity

    avail_gross = max(D(0), max_gross * equity - frozen_gross)
    total_desired = sum(desired_notional.values(), D(0))
    gross_scale = min(D(1), avail_gross / total_desired) if total_desired > D(0) else D(0)
    final_notional = {sym: nav * gross_scale for sym, nav in desired_notional.items()}

    # 3b. Execute TRIMs on same-direction incumbents first (releasing gross exposure & realizing slice PnL)
    for sym, t in list(rebalanceable.items()):
        if sym not in final_notional:
            continue
        q = valid_quotes[sym]
        px = D(q["price"])
        q_ts = int(q["timestamp"])
        cur_notional = abs(t.quantity) * px
        tgt_notional = final_notional[sym]
        if tgt_notional >= cur_notional:
            continue
        if tgt_notional < MIN_TRADE_NOTIONAL:
            fl = t.quantity * (px - t.entry)
            t.profile = {
                **dict(t.profile or {}),
                "mark_price": str(px),
                "mark_time": q_ts,
                "exit_quote_time": q_ts,
            }
            t.closed, t.exit, t.reason, t.profit = now, px, "REBALANCE_TRIM", fl
            account.realized += fl
            rebalanceable.pop(sym, None)
            continue
        diff = cur_notional - tgt_notional
        if diff <= D("0.01"):
            continue
        side = 1 if t.quantity > 0 else -1
        new_qty = (tgt_notional / px) * side
        closed_qty = t.quantity - new_qty
        realized_slice = closed_qty * (px - t.entry)
        account.realized += realized_slice
        slice_prof = {
            **dict(t.profile or {}),
            "mark_price": str(px),
            "mark_time": q_ts,
            "exit_quote_time": q_ts,
        }
        session.add(SimulationTrade(
            strategy=strategy,
            symbol=sym,
            opened=t.opened,
            closed=now,
            quantity=closed_qty,
            entry=t.entry,
            exit=px,
            profit=realized_slice,
            reason="REBALANCE_TRIM",
            profile=slice_prof,
            stage=t.stage,
        ))
        t.quantity = new_qty
        t.profile = {**dict(t.profile or {}), "mark_price": str(px), "mark_time": q_ts}

    # 3c. Execute ADDs on same-direction incumbents & open new target positions within risk caps
    if equity > D(50) and account.realized > -max_loss:
        for sym, t in list(rebalanceable.items()):
            if sym not in final_notional:
                continue
            q = valid_quotes[sym]
            px = D(q["price"])
            q_ts = int(q["timestamp"])
            cur_notional = abs(t.quantity) * px
            other_gross = frozen_gross + sum(
                (abs(o.quantity) * _trade_mark_price(o, None) for s, o in rebalanceable.items() if s != sym),
                D(0),
            )
            max_allowed = min(slot_caps[sym] * equity, max(cur_notional, max_gross * equity - other_gross))
            tgt_notional = min(final_notional[sym], max_allowed)
            diff = tgt_notional - cur_notional
            if diff <= D("0.01"):
                continue
            if not _contract_tradable_in_db(session, sym):
                continue
            side = 1 if t.quantity > 0 else -1
            new_qty = (tgt_notional / px) * side
            add_qty = new_qty - t.quantity
            new_entry = (abs(t.quantity) * t.entry + abs(add_qty) * px) / abs(new_qty)
            old_prof = dict(t.profile or {})
            prev_stop = fa_core._parsed_stop_price(old_prof)
            old_peak = D(old_prof["peak_price"]) if old_prof.get("peak_price") is not None else D(t.entry)
            lock_entry = str(old_prof.get("lock_entry", str(t.entry)))
            new_prof = fa_core.exit_profile(
                scored[sym]["r_unit"],
                settings,
                new_entry,
                entry_time=int(t.opened),
                signed_quantity=new_qty,
                apply_stop_cap=False,
            )
            new_prof["lock_entry"] = lock_entry
            new_prof["peak_price"] = str(old_peak)
            new_prof["peak_bar"] = str(old_prof.get("peak_bar", new_prof["peak_bar"]))
            mfe = (old_peak / new_entry - 1) * side
            mfe_stage = (
                2 if mfe >= D(new_prof["tier2_trigger"])
                else (1 if mfe >= D(new_prof["tier1_trigger"]) else 0)
            )
            new_stage = max(t.stage, mfe_stage)
            cand_stop = fa_core.candidate_stop_price(new_prof, new_stage, new_entry, new_qty)
            strict_stop = fa_core.tighten_stop_price(prev_stop, cand_stop, side)
            new_prof.update({
                "stop_price": str(strict_stop),
                "mark_price": str(px),
                "mark_time": q_ts,
            })
            t.entry = new_entry
            t.quantity = new_qty
            t.stage = new_stage
            t.profile = new_prof

        # Open new target positions
        cluster_cap = int(settings.get("cluster_cap", 2))
        cl_used = dict(frozen_clusters)
        pg_used = set(frozen_pgs)
        for t in rebalanceable.values():
            cid = fa_core.CLUSTER_MAP.get(t.symbol, 6)
            cl_used[cid] = cl_used.get(cid, 0) + 1
            pg = fa_core.PAIR_GROUP_MAP.get(t.symbol, 0)
            if pg > 0:
                pg_used.add(pg)

        cur_open_count = len(frozen_trades) + len(rebalanceable)
        cur_used_gross = frozen_gross + sum(
            (abs(t.quantity) * _trade_mark_price(t, None) for t in rebalanceable.values()), D(0),
        )
        for sym, w in targets.items():
            if cur_open_count >= top_k:
                break
            if sym in rebalanceable or sym in frozen_syms or sym in stopped_this_window or sym not in final_notional:
                continue
            cid = fa_core.CLUSTER_MAP.get(sym, 6)
            pg = fa_core.PAIR_GROUP_MAP.get(sym, 0)
            if cl_used.get(cid, 0) >= cluster_cap or (pg > 0 and pg in pg_used):
                continue
            rem_gross = max(D(0), max_gross * equity - cur_used_gross)
            notional = min(final_notional[sym], slot_caps[sym] * equity, rem_gross)
            if notional < MIN_TRADE_NOTIONAL:
                continue
            if not _contract_tradable_in_db(session, sym):
                continue
            q = valid_quotes[sym]
            px = D(q["price"])
            q_ts = int(q["timestamp"])
            qty = notional / px
            signed_qty = qty if w > 0 else -qty
            prof = fa_core.exit_profile(
                scored[sym]["r_unit"],
                settings,
                px,
                entry_time=now,
                signed_quantity=signed_qty,
                apply_stop_cap=False,
            )
            prof["mark_price"] = str(px)
            prof["mark_time"] = q_ts
            session.add(SimulationTrade(
                strategy=strategy,
                symbol=sym,
                opened=now,
                entry=px,
                quantity=signed_qty,
                profile=prof,
                stage=0,
            ))
            cur_open_count += 1
            cur_used_gross += notional
            cl_used[cid] = cl_used.get(cid, 0) + 1
            if pg > 0:
                pg_used.add(pg)

    account.decision = end
    session.flush()
    if account.realized <= -max_loss:
        account.status = "MAX_LOSS"


def settle(strategy, bars, benchmark, quote, now):
    with DatabaseManager.get_instance().session_scope() as session:
        advance(session, strategy, bars, benchmark, quote, now)


def settle_portfolio(strategy: str, snapshots: dict[str, dict], now: int):
    with DatabaseManager.get_instance().session_scope() as session:
        advance_portfolio(session, strategy, snapshots, now)


def _open_simulation_symbols() -> set[str]:
    with DatabaseManager.get_instance().get_session() as session:
        return set(session.scalars(
            select(SimulationTrade.symbol).where(SimulationTrade.closed.is_(None)).distinct()
        ))


async def _shared_symbols() -> list[str]:
    global _UNIVERSE_CACHE
    mono = time.monotonic()
    if mono - _UNIVERSE_CACHE[0] < 60.0 and _UNIVERSE_CACHE[1]:
        return _UNIVERSE_CACHE[1]
    rows, open_syms = await asyncio.gather(
        asyncio.to_thread(contracts.contracts),
        asyncio.to_thread(_open_simulation_symbols),
    )
    syms = sorted({r["symbol"] for r in rows} | open_syms | {SYMBOL, drive.BENCHMARK})
    _UNIVERSE_CACHE = (mono, syms)
    return syms


async def _daily_bars_cached(symbols: list[str], now: int) -> dict[str, list[dict]]:
    hour_bucket = now // fa_core.HOUR
    stale_keys = [k for k, (hb, _) in _DAILY_CACHE.items() if hb != hour_bucket]
    for k in stale_keys:
        _DAILY_CACHE.pop(k, None)
    missing = [s for s in symbols if s not in _DAILY_CACHE]
    if missing:
        fetched = await asyncio.gather(*(asyncio.to_thread(contracts.daily, s, 20) for s in missing))
        for sym, rows in zip(missing, fetched):
            _DAILY_CACHE[sym] = (hour_bucket, rows)
    return {s: _DAILY_CACHE.get(s, (hour_bucket, []))[1] for s in symbols}


def _in_any_portfolio_window(now: int) -> bool:
    for strat in CATALOG:
        if is_portfolio(strat):
            p_ms = decision_period_ms(strat)
            if 15_000 <= now % p_ms <= PORTFOLIO_WINDOW_MS:
                return True
    return False


async def load_market_snapshots(redis, symbols: list[str], now: int, *, include_daily: bool) -> dict[str, dict]:
    pipe = redis.pipeline(transaction=False)
    for sym in symbols:
        pipe.get(key(sym, "quote"))
        pipe.get(key(sym, "metrics"))
        pipe.get(key(sym, "book"))
    raw = await pipe.execute()
    minutes_all = await asyncio.gather(*(read_strategy_minutes(redis, sym, now) for sym in symbols))
    daily_map = await _daily_bars_cached(symbols, now) if include_daily else {}

    snapshots: dict[str, dict] = {}
    for idx, sym in enumerate(symbols):
        q_raw, m_raw, b_raw = raw[3 * idx], raw[3 * idx + 1], raw[3 * idx + 2]
        try:
            quote = json.loads(q_raw) if q_raw else None
        except (TypeError, ValueError):
            quote = None
        try:
            metrics = json.loads(m_raw) if m_raw else None
        except (TypeError, ValueError):
            metrics = None
        try:
            book = json.loads(b_raw) if b_raw else None
        except (TypeError, ValueError):
            book = None
        buy_share = ((metrics or {}).get("list_metrics", {}).get("buy_share") or {}).get("value")
        if buy_share is None and isinstance(metrics, dict):
            buy_share = metrics.get("buy_share")
        snapshots[sym] = {
            "symbol": sym,
            "quote": quote if isinstance(quote, dict) else None,
            "bars": confirmed(minutes_all[idx], now),
            "daily": daily_map.get(sym, []),
            "buy_share": buy_share,
            "funding_rate": quote.get("funding_rate") if isinstance(quote, dict) else None,
            "spread_bps": book.get("spread_bps") if isinstance(book, dict) else None,
        }
    return snapshots


async def run(redis, stop):
    while not stop.is_set():
        start = time.monotonic()
        try:
            symbols = await _shared_symbols()
            now = time.time_ns() // 1_000_000
            snapshots = await load_market_snapshots(
                redis, symbols, now, include_daily=_in_any_portfolio_window(now),
            )
            eth_snap = snapshots.get(SYMBOL, {})
            btc_snap = snapshots.get(drive.BENCHMARK, {})
            quote = eth_snap.get("quote")
            bars = eth_snap.get("bars", [])
            benchmark = btc_snap.get("bars", [])

            tasks = [
                asyncio.to_thread(settle_portfolio, strategy, snapshots, now)
                if is_portfolio(strategy)
                else asyncio.to_thread(settle, strategy, bars, benchmark, quote, now)
                for strategy in CATALOG
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for strategy, result in zip(CATALOG, results):
                if isinstance(result, Exception):
                    logger.error("Contract simulation %s failed", strategy, exc_info=result)
        except Exception:
            logger.exception("Contract simulation cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), max(0, INTERVAL_SECONDS - (time.monotonic() - start)))
        except TimeoutError:
            pass


def overview():
    items = []
    now = time.time_ns() // 1_000_000
    with DatabaseManager.get_instance().get_session() as session:
        for strategy, preset in CATALOG.items():
            cfg = config(strategy)
            portfolio_mode = bool(cfg.get("portfolio"))
            rows = session.execute(
                select(SimulationAccount, SimulationTrade)
                .outerjoin(SimulationTrade)
                .where(SimulationAccount.strategy == strategy)
                .order_by(SimulationTrade.id.desc())
                .limit(20)
            ).all()
            account = rows[0][0] if rows else None
            trades = [trade for _, trade in rows if trade is not None]
            open_rows = (
                list(session.scalars(
                    select(SimulationTrade)
                    .where(SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None))
                    .order_by(SimulationTrade.id.desc())
                ))
                if account else []
            )
            floating = D(0)
            open_positions = []
            if account:
                for pos in open_rows:
                    mark = _trade_mark_price(pos, account.price if not portfolio_mode else None)
                    unrl = pos.quantity * (mark - pos.entry)
                    floating += unrl
                    open_positions.append({
                        "symbol": pos.symbol,
                        "quantity": pos.quantity,
                        "entry": pos.entry,
                        "mark": mark,
                        "unrealized": unrl,
                        "stage": pos.stage,
                    })
            items.append({
                "strategy": strategy,
                "name": preset["name"],
                "symbol": cfg.get("scope_symbol", cfg["symbol"]),
                "portfolio": portfolio_mode,
                "research": preset.get("research"),
                "status": (
                    "WAITING" if not account
                    else "STALE" if now - account.evaluated > MAX_QUOTE_AGE
                    else account.status
                ),
                "started": account.started if account else None,
                "evaluated": account.evaluated if account else None,
                "quote_time": account.quote_time if account else None,
                "price": account.price if account else None,
                "realized": account.realized if account else None,
                "unrealized": floating if account else None,
                "equity": INITIAL_EQUITY + account.realized + floating if account else None,
                "open_positions": open_positions,
                "trades": [
                    {
                        "symbol": t.symbol,
                        "stage": t.stage,
                        **{k: getattr(t, k) for k in (
                            "opened", "closed", "quantity", "entry", "exit", "reason", "profit",
                        )},
                    }
                    for t in trades
                ],
            })
    return {"initial_equity": INITIAL_EQUITY, "items": items}
