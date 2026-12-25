"""Forward-only contract simulations. Every preset owns a separate transactional ledger."""
import asyncio
from decimal import Decimal
from datetime import datetime, timezone
import json
import logging
import time

import httpx

from sqlalchemy import select

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.contracts.cache import key, read_strategy_minutes
from finance_analysis.crypto_strategy import (
    dual_alpha_beta,
    evolution,
    orthogonal,
    protection,
    soxl_sqbox,
    tradfi_trend_recovery,
    turtle,
    venue_model,
)
from finance_analysis.crypto_strategy.catalog import (
    ACTIVE_CATALOG,
    CATALOG,
    CORR_SWING,
    DUAL_ALPHA_BETA,
    FLEX_GROSS_CAP,
    INTERVAL_SECONDS,
    execution_round,
    SOXL_SQBOX,
    SYMBOL,
    TRADFI,
    TURTLE,
    config,
    decision_period_ms,
    strategy_metadata,
    strategy_rules,
)
from finance_analysis.crypto_strategy.flexible_leverage import holding_ceiling, rebalance_quantity, resized_basis
from finance_analysis.database import DatabaseManager
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod
from finance_analysis.database.models.notification import TradeAlertPreference
from finance_analysis.notification import simulation as alerts
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.repositories import contracts
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core
from finance_analysis.paper_trade.strategy import D, MINUTE
from finance_analysis.integrations.crypto.account_records import usdt_perpetual_symbols
from finance_analysis.integrations.crypto.binance_demo import REST as DEMO_REST
from finance_analysis.integrations.crypto.binance_live import REST as LIVE_REST

logger = logging.getLogger(__name__)
INITIAL_EQUITY = D(1000)
MAX_QUOTE_AGE = 15_000
PORTFOLIO_WINDOW_MS = 180_000
TRADFI_READY_GRACE_MS = 120_000
MIN_TRADE_NOTIONAL = D(15)
PROTECTIVE_REASONS = frozenset({
    "STOP_LOSS",
    "INITIAL_STOP",
    "RATCHET_LOCK",
    "RATCHET_TRAIL",
    "STALL_EXIT",
    "MAX_LOSS",
})

_UNIVERSE_CACHE: tuple[float, list[str], set[str]] = (0.0, [], set())
_UNIVERSE_EXPIRES_AT: float = 0.0
_LAST_GOOD_ELIGIBLE: tuple[float, set[str]] = (0.0, set())
_LAST_GOOD_TTL_SECONDS = 900.0
_DAILY_CACHE: dict[str, tuple[int, list[dict]]] = {}
_HOURLY_CACHE = dual_alpha_beta.HourlyFundingCache()
_QUOTE_WATERMARKS: dict[tuple[int, str, int], dict[str, int]] = {}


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


def _tradfi_actively_trading_at_boundary(snap: dict, closed_1m: list, end: int, now: int) -> bool:
    """Keep evidence of a trade across minute rollovers within the decision window."""
    cur_min = now // MINUTE * MINUTE
    return any(
        end <= ts < cur_min and op > 0 and close > 0 and turnover > 0
        for ts, op, _, _, close, _, turnover in closed_1m
    ) or (cur_min >= end and dual_alpha_beta._is_symbol_actively_trading(snap, now))


def _tradfi_ready_candidates(candidates: dict, end: int, now: int) -> dict | None:
    """Return None to retry the entire decision before scoring a partial universe."""
    ready = {}
    for sym, snap in candidates.items():
        closed_1m = dual_alpha_beta._parse_closed_1m_bars(snap)
        traded = _tradfi_actively_trading_at_boundary(snap, closed_1m, end, now)
        fresh = bool(snap.get("hourly")) and dual_alpha_beta._hourly_is_fresh_for(snap, end)
        if fresh and traded:
            ready[sym] = snap
        elif (not fresh and now - end < TRADFI_READY_GRACE_MS) or (not traded and now - end < MINUTE):
            if not dual_alpha_beta._is_proven_closed_at_boundary(snap, closed_1m, end, now):
                return None
    return ready


def _contract_tradable_in_db(session, symbol: str) -> bool:
    """Verify shared contract row still exists under shared lock so concurrent delete cannot freeze new trades."""
    stmt = select(FuturesContract.symbol).where(FuturesContract.symbol == symbol).with_for_update(read=True)
    return symbol in session.info.get("eligible_symbols", {symbol}) and session.scalar(stmt) is not None


def _trade_mark_price(trade: SimulationTrade) -> Decimal:
    prof = trade.profile if isinstance(trade.profile, dict) else {}
    if prof.get("mark_price") is not None:
        return D(prof["mark_price"])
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


def _clear_dab_sleeves_if_needed(account: SimulationAccount) -> None:
    if isinstance(account.signal_state, dict) and isinstance(account.signal_state.get("sleeves"), dict):
        cleared = {
            k: {**v, "positions": {}}
            for k, v in account.signal_state["sleeves"].items()
        }
        account.signal_state = {**account.signal_state, "sleeves": cleared}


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
            if isinstance(account.signal_state, dict) and "flex_wallet" in account.signal_state and t.symbol == soxl_sqbox.SYMBOL:
                account.signal_state = soxl_sqbox.settle_external_close(account.signal_state, t, m_px)
        else:
            prof["pending_exit_reason"] = "MAX_LOSS"
            t.profile = prof
    account.decision = end
    account.status = "MAX_LOSS"


def advance_portfolio(session, strategy: str, snapshots: dict[str, dict], now: int, *, ledger=None):
    """Mark and protect one simulated portfolio, then act on its own closed-bar schedule."""
    ledger = ledger or strategy
    declared = CATALOG[strategy]["declared_symbols"]
    account = session.get(SimulationAccount, ledger, with_for_update=True)
    is_new_account = account is None
    if account is None:
        account = SimulationAccount(strategy=ledger, started=now, evaluated=0, realized=D(0), status="WAITING")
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
        .where(SimulationTrade.strategy == ledger, SimulationTrade.closed.is_(None))
        .order_by(SimulationTrade.id)
    ))

    # Retired legs still receive marks and exits. Only declared symbols may enter ranking or new orders.
    held = {t.symbol for t in open_trades}
    snapshots = {s: snap for s, snap in snapshots.items() if s in declared or s in held}
    watermarks = _symbol_quote_watermarks(
        session, ledger, account, open_trades, is_new_account=is_new_account,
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

    if not valid_quotes and (strategy not in (TURTLE, SOXL_SQBOX) or not open_trades or in_max_loss):
        # Confirmed bars still carry stop and TP events during a quote outage.
        if not in_max_loss and strategy in (CORR_SWING, TRADFI, *evolution.STRATEGIES):
            for t in open_trades:
                if fa_core.valid_profile(t.profile or {}, risk_bounds=settings.get("risk_bounds")):
                    protection.monitor(session, account, t, strategy, snapshots.get(t.symbol, {}), None, now)
        account.status = "MAX_LOSS" if in_max_loss else "WAITING_QUOTE"
        session.flush()
        return

    latest_q_ts = max((int(q["timestamp"]) for q in valid_quotes.values()), default=0)
    _record_quote_watermarks(session, ledger, account, valid_quotes)
    if SYMBOL in valid_quotes:
        account.price = D(valid_quotes[SYMBOL]["price"])
    elif valid_quotes and account.price is None:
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
            if strategy != SOXL_SQBOX and t.performance and t.entry > 0:
                move = float((m_px / t.entry - 1) * (1 if t.quantity > 0 else -1))
                t.performance = {**t.performance, "mfe": max(move, t.performance.get("mfe", 0)),
                                 "mae": min(move, t.performance.get("mae", 0))}
            prof["mark_price"] = str(m_px)
            prof["mark_time"] = int(q["timestamp"])
            t.profile = prof
        else:
            m_px = _trade_mark_price(t)
        total_floating += t.quantity * (m_px - t.entry)

    # 2. Portfolio max-loss circuit breaker & 5s 2-tier 24h-ATR ratchet check
    if in_max_loss or (open_trades and min(total_floating, account.realized + total_floating) <= -max_loss):
        _liquidate_for_max_loss(account, open_trades, valid_quotes, now, end)
        _clear_dab_sleeves_if_needed(account)
        session.flush()
        return

    equity = INITIAL_EQUITY + account.realized + total_floating
    if strategy != DUAL_ALPHA_BETA:
        for trade in open_trades:
            if trade.symbol not in declared and trade.symbol in valid_quotes:
                px = D(valid_quotes[trade.symbol]["price"])
                trade.closed, trade.exit, trade.reason = now, px, "UNIVERSE_EXIT"
                trade.profit = trade.quantity * (px - trade.entry)
                account.realized += trade.profit
                if strategy == SOXL_SQBOX:
                    account.signal_state = soxl_sqbox.settle_external_close(account.signal_state or {}, trade, px)
        open_trades = [trade for trade in open_trades if trade.closed is None]
    if strategy == TURTLE:
        turtle.advance(session, account, snapshots, valid_quotes, {t.symbol: t for t in open_trades},
                       equity, now, _contract_tradable_in_db)
        session.flush()
        return
    if strategy == SOXL_SQBOX:
        soxl_sqbox.advance(
            session,
            account,
            snapshots,
            valid_quotes,
            {t.symbol: t for t in open_trades},
            equity,
            now,
            _contract_tradable_in_db,
        )
        session.flush()
        surviving_soxl = list(session.scalars(
            select(SimulationTrade)
            .where(SimulationTrade.strategy == ledger, SimulationTrade.closed.is_(None))
            .order_by(SimulationTrade.id)
        ))
        rem_fl = sum((t.quantity * (_trade_mark_price(t) - t.entry) for t in surviving_soxl), D(0))
        if account.realized <= -max_loss or (
            surviving_soxl and min(rem_fl, account.realized + rem_fl) <= -max_loss
        ):
            _liquidate_for_max_loss(account, surviving_soxl, valid_quotes, now, end)
            session.flush()
        return
    if strategy == DUAL_ALPHA_BETA:
        dual_alpha_beta.advance(
            session,
            account,
            snapshots,
            valid_quotes,
            open_trades,
            INITIAL_EQUITY,
            now,
            _contract_tradable_in_db,
        )
        session.flush()
        surviving_dab = list(session.scalars(
            select(SimulationTrade)
            .where(SimulationTrade.strategy == ledger, SimulationTrade.closed.is_(None))
            .order_by(SimulationTrade.id)
        ))
        rem_fl = sum((t.quantity * (_trade_mark_price(t) - t.entry) for t in surviving_dab), D(0))
        if account.realized <= -max_loss or (
            surviving_dab and min(rem_fl, account.realized + rem_fl) <= -max_loss
        ):
            _liquidate_for_max_loss(account, surviving_dab, valid_quotes, now, end)
            _clear_dab_sleeves_if_needed(account)
            session.flush()
        return

    state = dict(account.signal_state) if isinstance(account.signal_state, dict) else {}
    peak = D(state.get("peak_equity", INITIAL_EQUITY))
    if equity > peak:
        peak = equity
        state["peak_equity"] = str(peak)
        account.signal_state = state
    drawdown = float(max(D(0), 1 - equity / peak)) if peak > 0 else 0.0

    if settings.get("bt_bph"):
        state["book"] = orthogonal.throttle(
            state.get("book"), now // MINUTE, float(equity), float(INITIAL_EQUITY), settings["bt_bph"]
        )
        account.signal_state = dict(state)
        settings["leverage_parameters"]["risk_budget_sl"] *= state["book"]["mult"]

    closed_protective_now: set[str] = set()
    for t in open_trades:
        q = valid_quotes.get(t.symbol)
        prof = dict(t.profile or {})
        if not fa_core.valid_profile(prof, risk_bounds=settings.get("risk_bounds")):
            continue
        if protection.monitor(session, account, t, strategy, snapshots.get(t.symbol, {}), q, now):
            closed_protective_now.add(t.symbol)

    # Explicit flush so autoflush=False production sessions persist stops before window queries
    session.flush()

    surviving = [t for t in open_trades if t.closed is None]
    rem_floating = sum((t.quantity * (_trade_mark_price(t) - t.entry) for t in surviving), D(0))
    if account.realized <= -max_loss or (
        surviving and min(rem_floating, account.realized + rem_floating) <= -max_loss
    ):
        _liquidate_for_max_loss(account, surviving, valid_quotes, now, end)
        session.flush()
        return

    account.status = "RUNNING"

    # 3. Slow `eval_minutes` boundary portfolio evaluation & weight rebalance
    if session.info.get("eligible_symbols") == set():
        return
    if not (15_000 <= now - end <= PORTFOLIO_WINDOW_MS) or account.decision == end:
        return

    cooldown_start = end - int(settings.get("cooldown_minutes", 0)) * MINUTE
    stopped_this_window = closed_protective_now | set(session.scalars(
        select(SimulationTrade.symbol).where(
            SimulationTrade.strategy == ledger,
            SimulationTrade.closed.is_not(None),
            SimulationTrade.closed >= cooldown_start,
            SimulationTrade.reason.in_(PROTECTIVE_REASONS),
        )
    ))

    has_explicit_eligible = "eligible_symbols" in session.info
    eligible = session.info.get("eligible_symbols", snapshots)

    # Close surviving positions whose symbol is confirmed removed from the common tradable universe
    # BEFORE computing cross-sectional features so removed symbols don't distort means/counts or stay frozen forever.
    if has_explicit_eligible and eligible:
        still_surviving: list[SimulationTrade] = []
        for t in surviving:
            if t.symbol not in eligible and t.symbol in valid_quotes:
                q = valid_quotes[t.symbol]
                m_px = D(q["price"])
                q_ts = int(q["timestamp"])
                fl = t.quantity * (m_px - t.entry)
                t.profile = {
                    **dict(t.profile or {}),
                    "mark_price": str(m_px),
                    "mark_time": q_ts,
                    "exit_quote_time": q_ts,
                }
                t.closed, t.exit, t.reason, t.profit = now, m_px, "UNIVERSE_EXIT", fl
                account.realized += fl
            else:
                still_surviving.append(t)
        surviving = still_surviving

    if account.realized <= -max_loss:
        _liquidate_for_max_loss(account, surviving, valid_quotes, now, end)
        session.flush()
        return

    feats = []
    surviving_syms = {t.symbol for t in surviving}
    score_candidates = set(eligible) | surviving_syms
    candidates = {s: snap for s, snap in snapshots.items() if s in declared and s in score_candidates}
    if strategy == TRADFI:
        candidates = _tradfi_ready_candidates(candidates, end, now)
        if candidates is None:
            return
    if strategy in orthogonal.PARAMS and now - end < TRADFI_READY_GRACE_MS:
        # Allow asynchronous cache refresh before locking the cross-section at a UTC boundary.
        if any(not snap.get("hourly") or not dual_alpha_beta._hourly_is_fresh_for(snap, end)
               for snap in candidates.values()):
            account.status = "WAITING_BARS"
            return
    if strategy in evolution.STRATEGIES:
        feats = [f for f in evolution.score(strategy, snapshots, end, declared) if f["symbol"] in candidates]
        candidates = {}
    for sym, snap in candidates.items():
        if strategy == TRADFI:
            feat = tradfi_trend_recovery.features(sym, snap["hourly"], end)
            if feat is not None:
                feats.append(feat)
            continue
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

    if strategy == TRADFI or strategy in evolution.STRATEGIES:
        scored = {f["symbol"]: f for f in feats}
    else:
        scored = fa_core.score_universe(feats, settings)

    # Distinguish unscoreable/unquoted open trades (frozen, never false TREND_EXIT) from scoreable ones
    frozen_trades: list[SimulationTrade] = []
    rebalanceable: dict[str, SimulationTrade] = {}
    for t in surviving:
        if t.symbol not in scored or t.symbol not in valid_quotes or t.symbol in rebalanceable:
            frozen_trades.append(t)
        else:
            rebalanceable[t.symbol] = t

    clusters, groups = fa_core.CLUSTER_MAP, fa_core.PAIR_GROUP_MAP
    if strategy in orthogonal.PARAMS:
        clusters, groups = evolution.CLUSTERS, {}
    frozen_syms = {t.symbol for t in frozen_trades}
    frozen_clusters: dict[int, int] = {}
    frozen_pgs: set[int] = set()
    for t in frozen_trades:
        cid = clusters.get(t.symbol, 6)
        frozen_clusters[cid] = frozen_clusters.get(cid, 0) + 1
        pg = groups.get(t.symbol, 0)
        if pg > 0:
            frozen_pgs.add(pg)

    top_k = int(settings.get("top_k", 3))
    max_picks = max(0, top_k - len(frozen_trades))
    incumbents = {sym: (1 if t.quantity > 0 else -1) for sym, t in rebalanceable.items()}
    unexecutable_new = {
        sym for sym in scored
        if (sym not in eligible)
        or (sym not in rebalanceable and (sym not in valid_quotes or sym in stopped_this_window))
    }
    closes = contracts.hourly_closes(session, list(scored), end - 21 * fa_core.DAY, end)
    for sym in scored:
        hourly = snapshots[sym].get("hourly")
        if hourly:
            bars = dual_alpha_beta._parse_hourly_bars(hourly, end)
            closes[sym] = {b[0] + fa_core.HOUR: b[4] for b in bars if b[6] > 0}
    held_distances = {}
    if strategy == CORR_SWING:
        for sym, trade in rebalanceable.items():
            stop = (trade.profile or {}).get("stop_price")
            if stop is not None:
                mark = D(valid_quotes[sym]["price"])
                held_distances[sym] = float(incumbents[sym] * (mark - D(stop)) / mark)
    levels = {}
    targets = fa_core.select_portfolio(
        scored,
        incumbents,
        settings,
        max_picks=max_picks,
        initial_clusters=frozen_clusters,
        initial_pair_groups=frozen_pgs,
        blocked_symbols=frozen_syms | unexecutable_new,
        hourly_closes=closes,
        leverages=levels, held_distances=held_distances,
        end=end,
        drawdown=drawdown,
    )
    if has_explicit_eligible and eligible:
        targets = {sym: w for sym, w in targets.items() if sym in eligible}

    # Persist lightweight decision audit snapshot for post-hoc diagnostics
    top_audit = sorted(scored.values(), key=lambda item: -abs(float(item.get("entry_score", 0.0) or 0.0)))[:6]
    next_state = dict(account.signal_state) if isinstance(account.signal_state, dict) else {}
    next_state["peak_equity"] = str(peak)
    if settings.get("bt_bph"):
        next_state["book_multiplier"] = state["book"]["mult"]
    next_state["last_decision"] = {
        "end": end,
        "targets": {sym: round(w, 6) for sym, w in targets.items()},
        "top": [
            {
                "symbol": item.get("symbol"),
                "hold": item.get("hold_score"),
                "entry": item.get("entry_score"),
                "macro": item.get("macro_score"),
                "meso": item.get("meso_score"),
                "r_unit": round(float(item.get("r_unit", 0.0) or 0.0), 4),
                "allow": item.get("allow_entry"),
            }
            for item in top_audit
        ],
    }
    account.signal_state = next_state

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
    cur_floating = sum((t.quantity * (_trade_mark_price(t) - t.entry) for t in active_open), D(0))
    equity = INITIAL_EQUITY + account.realized + cur_floating

    if account.realized <= -max_loss or (
        active_open and min(cur_floating, account.realized + cur_floating) <= -max_loss
    ):
        _liquidate_for_max_loss(account, active_open, valid_quotes, now, end)
        session.flush()
        return

    max_gross = D(str(settings["max_gross_weight"]))
    if strategy in evolution.STRATEGIES:
        max_gross = D(settings["leverage_parameters"]["margin_room"])
    max_slot = D(str(settings.get("max_slot_weight", "0.45")))
    tiered = settings.get("universe_policy", "all19_tiered") == "all19_tiered"
    frozen_gross = sum((abs(t.quantity) * _trade_mark_price(t) for t in frozen_trades), D(0))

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

    # The 1× ledger retains its original open/close sizing. Store the flexible
    # contract count separately so Mode B can resize without changing fixed accounts.
    flex_scale = D(1)
    if strategy == CORR_SWING:
        for sym, trade in rebalanceable.items():
            if sym in levels and protection.protected(trade.profile or {}, trade.stage):
                levels[sym] = min(levels[sym], int((trade.profile or {}).get("leverage", 0)))
        gross = sum((abs(D(str(w))) * levels.get(sym, 0) for sym, w in targets.items()), D(0))
        frozen_units_gross = sum(abs(D((t.profile or {}).get("flex_units", t.quantity * int((t.profile or {}).get("leverage", 0)))))
                                 * _trade_mark_price(t) for t in frozen_trades)
        available_gross = max(D(0), equity * D(FLEX_GROSS_CAP[strategy]) - frozen_units_gross)
        if gross and equity > 0:
            flex_scale = min(D(1), available_gross / (equity * gross))
        wanted_margin = sum((abs(D(w)) for w in targets.values()), D(0))
        if wanted_margin and equity > 0:
            frozen_margin = sum(
                abs(D(t.profile["flex_units"])) * _trade_mark_price(t) / int(t.profile["leverage"])
                if t.profile and "flex_units" in t.profile and t.profile.get("leverage")
                else abs(t.quantity) * _trade_mark_price(t)
                for t in frozen_trades
            )
            available = max(D(0), equity * D(settings["leverage_parameters"]["margin_room"]) - frozen_margin)
            flex_scale = min(flex_scale, available / (equity * wanted_margin))
        for sym, trade in rebalanceable.items():
            profile = dict(trade.profile or {})
            if sym not in desired_notional or not profile.get("stop_price"):
                continue
            mark = D(valid_quotes[sym]["price"])
            side = incumbents[sym]
            basis = D(profile.get("flex_basis", trade.entry))
            level = min(levels.get(sym, 0), holding_ceiling(side, mark, basis, D(profile["stop_price"]),
                                                           dual_alpha_beta.SLIP_RATE))
            guarded = protection.protected(profile, trade.stage)
            if level:
                held_units = D(profile.get("flex_units", trade.quantity * int(profile.get("leverage", 0))))
                desired_units = side * desired_notional[sym] * flex_scale * level / mark
                units = rebalance_quantity(held_units, desired_units, mark, allow_increase=not guarded)
                basis = resized_basis(held_units, units, basis, mark * (1 + side * dual_alpha_beta.SLIP_RATE))
                trade.profile = {**profile, "leverage": level, "flex_units": str(units), "flex_basis": str(basis)}
    reserved = frozen_gross
    if settings.get("open_close_only", False):
        # Preserve original size and ratchet on retained legs; allocate only remaining capacity to new legs.
        for sym, trade in rebalanceable.items():
            desired_notional.pop(sym, None)
            reserved += abs(trade.quantity) * _trade_mark_price(trade)
    avail_gross = max(D(0), max_gross * equity - reserved)
    total_desired = sum(desired_notional.values(), D(0))
    gross_scale = min(D(1), avail_gross / total_desired) if total_desired > D(0) else D(0)
    if strategy in evolution.STRATEGIES:
        # LEAD15 routes in declared order after gross scaling. Remaining margin
        # is checked per fill, with a reserve for fees and adverse slippage.
        targets = {s: targets[s] for s in declared if s in targets}
        final_notional = desired_notional
    else:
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
            strategy=ledger,
            symbol=sym,
            opened=t.opened, performance=t.performance,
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
                (abs(o.quantity) * _trade_mark_price(o) for s, o in rebalanceable.items() if s != sym),
                D(0),
            )
            max_allowed = min(slot_caps[sym] * equity, max(cur_notional, max_gross * equity - other_gross))
            tgt_notional = min(final_notional[sym], max_allowed)
            diff = tgt_notional - cur_notional
            if diff <= D("0.01") or (strategy == CORR_SWING and protection.protected(t.profile or {}, t.stage)):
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
            cid = clusters.get(t.symbol, 6)
            cl_used[cid] = cl_used.get(cid, 0) + 1
            pg = groups.get(t.symbol, 0)
            if pg > 0:
                pg_used.add(pg)

        cur_open_count = len(frozen_trades) + len(rebalanceable)
        cur_used_gross = frozen_gross + sum(
            (abs(t.quantity) * _trade_mark_price(t) for t in rebalanceable.values()), D(0),
        )
        for sym, w in targets.items():
            if cur_open_count >= top_k:
                break
            if sym in rebalanceable or sym in frozen_syms or sym in stopped_this_window or sym not in final_notional:
                continue
            cid = clusters.get(sym, 6)
            pg = groups.get(sym, 0)
            if cl_used.get(cid, 0) >= cluster_cap or (pg > 0 and pg in pg_used):
                continue
            rem_gross = max(D(0), max_gross * equity - cur_used_gross)
            if strategy in evolution.STRATEGIES:
                friction = dual_alpha_beta.fee_rate_for(sym) + dual_alpha_beta.SLIP_RATE
                rem_gross /= 1 + friction * D("1.001")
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
            )
            prof["leverage"] = levels.get(sym, 1)
            if strategy == CORR_SWING:
                side = 1 if w > 0 else -1
                prof["flex_basis"] = str(px * (1 + side * dual_alpha_beta.SLIP_RATE))
                prof["flex_units"] = str(signed_qty * flex_scale * prof["leverage"])
            prof["mark_price"] = str(px)
            prof["mark_time"] = q_ts
            session.add(SimulationTrade(
                strategy=ledger,
                symbol=sym,
                opened=now, performance={"version": execution_round(strategy), "reason": "组合选仓"},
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


def _row_stop_tightened(old_targets: dict, row: SimulationTrade) -> bool:
    if row.symbol not in old_targets:
        return False
    new_raw = (row.profile or {}).get("stop_price")
    old_raw = (old_targets.get(row.symbol) or {}).get("stop_price")
    if new_raw is None:
        return False
    if old_raw is None:
        return True
    try:
        new_stop, old_stop = D(new_raw), D(old_raw)
    except (ValueError, ArithmeticError):
        return False
    return (row.quantity > 0 and new_stop > old_stop) or (row.quantity < 0 and new_stop < old_stop)


def _stops_tightened(old_targets: dict, rows: list[SimulationTrade]) -> bool:
    return any(_row_stop_tightened(old_targets, row) for row in rows)


def _with_directory_status(allocation, eligible):
    """Restrict fresh risk without losing a held leg or minting a fresh trade revision."""
    if eligible is None:
        return allocation
    held = set(allocation.get("targets", {})) | set(allocation.get("flexible_targets", {}))
    blocked = sorted(held.difference(eligible))
    if allocation.get("entry_blocked", []) == blocked:
        return allocation
    updated = dict(allocation)
    if blocked:
        updated["entry_blocked"] = blocked
    else:
        updated.pop("entry_blocked", None)
    return updated


def _update_guards(strategy, rows, sleeves, allocation):
    for row in rows:
        guarded = _allocation_guarded(strategy, row, sleeves)
        for section in ("targets", "flexible_targets"):
            target = allocation.get(section, {}).get(row.symbol)
            if target is None:
                continue
            if guarded:
                target["guarded"] = True
            elif sleeves:
                # A copied target may still carry an earlier all-protected state.
                target.pop("guarded", None)


def _allocation_guarded(strategy, row, sleeves):
    if strategy == DUAL_ALPHA_BETA and sleeves:
        # The net stage is the maximum. A fresh sleeve can still increase the position.
        same_side = [
            leg
            for sleeve in sleeves.values()
            if (leg := sleeve["positions"].get(row.symbol)) and D(leg["qty"]) * row.quantity > 0
        ]
        return bool(same_side) and all(protection.protected(leg) for leg in same_side)
    return strategy != TRADFI and protection.protected(row.profile or {}, row.stage)


def publish_allocation(session, strategy, now, *, ledger=None):
    """Freeze signed NAV weights when the model trades, completes a rebalance window, or tightens a stop."""
    ledger = ledger or strategy
    session.flush()
    account = session.get(SimulationAccount, ledger)
    if account is None or account.evaluated != now:
        return
    rows = list(session.scalars(select(SimulationTrade).where(
        SimulationTrade.strategy == ledger, SimulationTrade.closed.is_(None),
    )))
    rows = [r for r in rows if r.symbol in CATALOG[strategy]["declared_symbols"]]
    old = account.allocation or {}
    directory = session.info.get("eligible_symbols")
    sleeves = (account.signal_state or {}).get("sleeves") if strategy == DUAL_ALPHA_BETA else None
    flex_positions = dual_alpha_beta.flexible_sleeve_positions(sleeves) if sleeves else {}
    if strategy in (CORR_SWING, TURTLE):
        for row in rows:
            profile = row.profile or {}
            level = int(profile.get("leverage", 0))
            if level and profile.get("stop_price"):
                units = D(profile.get("flex_units", row.quantity * level))
                flex_positions[row.symbol] = (units / level, _trade_mark_price(row), D(profile["stop_price"]), level)
    separate_flex = bool(sleeves) or strategy in (CORR_SWING, TURTLE)
    flex_quantities = {s: str(q.normalize()) for s, (q, _, _, _) in flex_positions.items()}
    quantities = {r.symbol: str(D(r.quantity).normalize()) for r in rows}
    window_changed = strategy == CORR_SWING and old.get("decision") != account.decision
    qty_changed = not old or quantities != old.get("quantities") or any(
        "leverage" not in target for target in old.get("targets", {}).values())
    stops_changed = bool(old) and not qty_changed and not window_changed and _stops_tightened(old.get("targets") or {}, rows)
    if separate_flex:
        qty_changed = qty_changed or flex_quantities != old.get("flexible_quantities") or any(
            old.get("flexible_targets", {}).get(sym, {}).get("leverage") != level
            for sym, (_, _, _, level) in flex_positions.items()
        )
        flex_stops_changed = any(str(stop) != old.get("flexible_targets", {}).get(s, {}).get("stop_price")
                                 for s, (_, _, stop, _) in flex_positions.items())
        if qty_changed:
            stops_changed = False
        elif flex_stops_changed:
            stops_changed = True
    if not qty_changed and not window_changed:
        current = _with_directory_status(old, directory)
        if current is not old:
            account.allocation = old = current
        if not stops_changed:
            return
    if stops_changed:
        # Preserve revision and weights so exchange execution only tightens protective stops without re-sending market orders.
        old_targets = old.get("targets") or {}
        updated_targets = {sym: dict(val) for sym, val in old_targets.items()}
        changed = False
        for row in rows:
            stop = (row.profile or {}).get("stop_price")
            if stop is not None and _row_stop_tightened(old_targets, row):
                updated_targets[row.symbol]["stop_price"] = str(stop)
                changed = True
        if separate_flex:
            old = {**old, "flexible_targets": {s: ({**t, "stop_price": str(flex_positions[s][2])} if s in flex_positions else t)
                                              for s, t in old.get("flexible_targets", {}).items()}}
            changed = True
        if changed:
            allocation = {**old, "targets": updated_targets}
            _update_guards(strategy, rows, sleeves, allocation)
            account.allocation = allocation
        return
    # On upgrade, existing holdings are valuable history, not fresh entry instructions.
    revision = now if old or account.started == now else (account.decision or account.started)
    old_quantities = old.get("quantities") or {}
    old_targets = old.get("targets") or {}
    old_rev = int(old.get("revision") or 0)
    equity = INITIAL_EQUITY + account.realized + sum((r.quantity * (_trade_mark_price(r) - r.entry) for r in rows), D(0))
    targets = {}
    eligible = session.info.get("eligible_symbols", quantities) or old.get("targets", {})
    for row in rows:
        price = _trade_mark_price(row)
        if equity <= 0 or row.symbol not in eligible:
            continue
        target = {"weight": str(row.quantity * price / equity), "price": str(price)}
        profile = row.profile or {}
        level = int(profile.get("leverage", 0))
        target["leverage"] = max(1, min(20, level))
        target["flexible_eligible"] = level > 0 and profile.get("stop_price") is not None
        target["stop_price"] = profile.get("stop_price")
        previous = old_targets.get(row.symbol, {})
        changed = old_quantities.get(row.symbol) != quantities[row.symbol]
        target["qty_revision"] = revision if changed else int(previous.get("qty_revision") or old_rev or revision)
        if not changed and previous.get("reduce_fraction"):
            target["reduce_fraction"] = previous["reduce_fraction"]
        targets[row.symbol] = target
    allocation = {"revision": revision, "decision": account.decision, "quantities": quantities, "targets": targets}
    if separate_flex:
        # M02 used the common allocation before v3. Preserve its last instruction
        # across a restart until a decision actually changes units or leverage.
        prior_targets = old.get("flexible_targets", old_targets if strategy == CORR_SWING else {})
        prior_quantities = old.get("flexible_quantities", old_quantities if strategy == CORR_SWING else {})
        flex_targets = {}
        # An unavailable directory must not turn surviving legs into liquidation instructions.
        # Retain only previously published symbols that are still held by the model.
        flex_eligible = session.info.get("eligible_symbols", flex_positions) or prior_targets
        flex_equity = D((account.signal_state or {}).get("flex_equity", equity)) if strategy == TURTLE else equity
        for symbol, (qty, px, stop, level) in flex_positions.items():
            if flex_equity <= 0 or symbol not in flex_eligible:
                continue
            previous = prior_targets.get(symbol, {})
            previous_qty = prior_quantities.get(symbol)
            if previous_qty == flex_quantities[symbol] and level == previous.get("leverage"):
                flex_targets[symbol] = {**previous, "stop_price": str(stop)}
                continue
            weight = str(qty * px / flex_equity)
            flex_targets[symbol] = {"weight": weight, "price": str(px), "stop_price": str(stop), "leverage": level,
                                    "qty_revision": revision}
            if previous_qty is not None and previous.get("leverage"):
                # Apply the band to the exchange account after its own sizing and lot rounding.
                # A sleeve entry or exit still passes through to the net contract position.
                flex_targets[symbol]["rebalance"] = (symbol in quantities and
                                                     quantities[symbol] == old_quantities.get(symbol))
                # Multiplying a repeating margin quantity back by its setting may round at Decimal precision.
                old_units = D(previous_qty) * previous["leverage"]
                if abs(qty * level - old_units) <= abs(old_units) * D("1e-24"):
                    flex_targets[symbol]["hold_quantity"] = True
        if strategy == CORR_SWING:
            # Legacy holdings without a usable stop retain their target until the next scored decision.
            flex_targets.update({s: t for s, t in targets.items() if s not in flex_positions and not t["flexible_eligible"]})
        allocation.update(flexible_targets=flex_targets, flexible_quantities=flex_quantities)
    if strategy in orthogonal.PARAMS:
        allocation["book_multiplier"] = (account.signal_state or {}).get("book_multiplier", 1.)
    _update_guards(strategy, rows, sleeves, allocation)
    for row in rows:
        if (row.profile or {}).get("tp1_time") != now:
            continue
        for prefix in ("", "flexible_"):
            target = allocation.get(prefix + "targets", {}).get(row.symbol)
            # A legacy M02 flexible target can alias its fixed target without independent units.
            if not target or row.symbol not in allocation[prefix + "quantities"]:
                continue
            previous = old.get(prefix + "targets", {}).get(row.symbol, {})
            before = D(old.get(prefix + "quantities", {}).get(row.symbol, 0))
            after = D(allocation[prefix + "quantities"][row.symbol])
            if prefix:
                before *= previous.get("leverage", 1)
                after *= target["leverage"]
            if before * after > 0 and abs(after) < abs(before):
                target["reduce_fraction"] = str(1 - after / before)
    if "manual_exits" in old:
        allocation["manual_exits"] = old["manual_exits"]
    account.allocation = _with_directory_status(allocation, directory)


def _fill_alert(session, strategy, now, before):
    positions = list(session.scalars(select(SimulationTrade).where(
        SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None),
    ).order_by(SimulationTrade.symbol)))
    fills = []
    for t in session.scalars(select(SimulationTrade).where(
        SimulationTrade.strategy == strategy, SimulationTrade.closed == now,
    ).order_by(SimulationTrade.id)):
        side = "平多" if t.quantity > 0 else "平空"
        fills.append(f"{side} {t.symbol} · {abs(t.quantity):.8f} × {t.exit:.6f} USDT · "
                     f"本笔盈亏 {t.profit:+.2f} USDT · {t.reason}")
    floating = D(0)
    holdings = []
    for t in positions:
        mark = _trade_mark_price(t)
        previous = before.get(t.id, D(0))
        if abs(t.quantity) > abs(previous):
            side = "开多" if t.quantity > 0 else "开空"
            fills.append(f"{side} {t.symbol} · {abs(t.quantity - previous):.8f} × {mark:.6f} USDT")
        pnl = t.quantity * (mark - t.entry)
        floating += pnl
        holdings.append(f"{t.symbol} {'多' if t.quantity > 0 else '空'} {abs(t.quantity):.8f} · "
                        f"均价 {t.entry:.6f} · 标记价 {mark:.6f} · 浮盈亏 {pnl:+.2f} USDT")
    if not fills:
        return None
    realized = session.get(SimulationAccount, strategy).realized
    total = realized + floating
    title = f"合约策略模拟 · {CATALOG[strategy]['name']} · 成交"
    return alerts.record(session, title, [
        datetime.fromtimestamp(now / 1000, timezone.utc).isoformat(), *fills,
        f"账户权益 {INITIAL_EQUITY + total:.2f} USDT · 累计总收益 {total:+.2f} USDT（{total / INITIAL_EQUITY:+.2%}）",
        f"已实现 {realized:+.2f} USDT · 浮盈亏 {floating:+.2f} USDT", "当前持仓", *(holdings or ["空仓"]),
    ])


def settle_portfolio(strategy: str, snapshots: dict[str, dict], now: int, eligible=None, stop=None):
    if stop is not None and stop.is_set():
        return
    with DatabaseManager.get_instance().session_scope() as session:
        if eligible is not None:
            session.info["eligible_symbols"] = eligible
        public = strategy in ACTIVE_CATALOG
        # A disabled Paper period still needs fresh marks, reductions and protective stops.
        # Only switching away ends its dependency on this shared model and detached ledgers.
        if not public:
            selected = select(CryptoStrategyPeriod.id).where(
                CryptoStrategyPeriod.strategy == strategy, CryptoStrategyPeriod.ended_at.is_(None),
            )
            if session.scalar(selected.limit(1)) is None:
                return
        enabled = session.get(TradeAlertPreference, f"contract:{strategy}") if public else None
        before = None
        if enabled and coerce_aware_utc(enabled.enabled_at).timestamp() * 1000 <= now:
            account = session.get(SimulationAccount, strategy, with_for_update=True)
            if account and now <= account.evaluated:
                return
            before = dict(session.execute(select(SimulationTrade.id, SimulationTrade.quantity).where(
                SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None),
            )).all())
        advance_portfolio(session, strategy, snapshots, now)
        publish_allocation(session, strategy, now)
        venue_model.advance_detached(session, strategy, snapshots, now)
        message = _fill_alert(session, strategy, now, before) if before is not None else None
    if message and (stop is None or not stop.is_set()):
        return alerts.push(message)


def _open_simulation_symbols() -> set[str]:
    with DatabaseManager.get_instance().get_session() as session:
        return set(session.scalars(
            select(SimulationTrade.symbol).where(SimulationTrade.closed.is_(None)).distinct()
        ))


def current_strategy_symbols(environment=None, tradable=None):
    """Eligible directory from this Trader leader, excluding legacy positions retained only for marks."""
    checked, _, eligible = _UNIVERSE_CACHE
    if environment:
        from finance_analysis.crypto_strategy import commands
        from finance_analysis.crypto_strategy.leverage import registered_strategy_symbols
        with commands.scope(environment) as session:
            if tradable is not None:
                eligible = set(tradable)
            elif not checked or time.monotonic() - checked >= 90:
                return []
            return registered_strategy_symbols(session, environment, eligible)
    if not checked or time.monotonic() - checked >= 90:
        return []
    return sorted(eligible)


async def _shared_symbols() -> tuple[list[str], set[str]]:
    global _UNIVERSE_CACHE, _UNIVERSE_EXPIRES_AT, _LAST_GOOD_ELIGIBLE
    mono = time.monotonic()
    if 0 < _UNIVERSE_CACHE[0] and mono < _UNIVERSE_EXPIRES_AT and mono - _UNIVERSE_CACHE[0] < 60.0:
        return _UNIVERSE_CACHE[1], _UNIVERSE_CACHE[2]
    rows, open_syms = await asyncio.gather(
        asyncio.to_thread(contracts.contracts),
        asyncio.to_thread(_open_simulation_symbols),
    )
    declared = {s for p in CATALOG.values() for s in p["declared_symbols"]}
    shared_set = declared.intersection(r["symbol"] for r in rows)
    async with httpx.AsyncClient(timeout=12) as http:
        async def directory(base):
            response = await http.get(base + "/fapi/v1/exchangeInfo")
            response.raise_for_status()
            return usdt_perpetual_symbols(r for r in response.json()["symbols"] if r.get("status") == "TRADING")

        try:
            demo, live = await asyncio.gather(directory(DEMO_REST), directory(LIVE_REST))
            eligible = shared_set & demo & live
            if eligible:
                _LAST_GOOD_ELIGIBLE = (mono, set(eligible))
            ttl = 60.0
        except (httpx.HTTPError, ValueError, KeyError):
            if _LAST_GOOD_ELIGIBLE[0] > 0 and mono - _LAST_GOOD_ELIGIBLE[0] < _LAST_GOOD_TTL_SECONDS:
                eligible = shared_set & _LAST_GOOD_ELIGIBLE[1]
                logger.warning("Contract directory unavailable; reusing last known directory (%d symbols)", len(eligible))
            else:
                logger.warning("Contract directory unavailable; continuing protection of existing model positions")
                eligible = set()
            # Retry sooner (30s) on directory outage without distorting `checked_at`.
            ttl = 30.0
    syms = sorted(eligible | open_syms)
    _UNIVERSE_CACHE = (mono, syms, eligible)
    _UNIVERSE_EXPIRES_AT = mono + ttl
    return syms, eligible


async def _daily_bars_cached(symbols: list[str], now: int) -> dict[str, list[dict]]:
    # The 00:30 UTC daily sync can finish partway through the first hour.
    interval = 5 * MINUTE if now % fa_core.DAY < fa_core.HOUR else fa_core.HOUR
    expires = (now // interval + 1) * interval
    for sym in _DAILY_CACHE.keys() - set(symbols):
        del _DAILY_CACHE[sym]
    missing = [s for s in symbols if _DAILY_CACHE.get(s, (0, []))[0] <= now]
    fetched = await asyncio.gather(*(asyncio.to_thread(contracts.daily, s, 120) for s in missing),
                                   return_exceptions=True)
    for sym, rows in zip(missing, fetched):
        if isinstance(rows, Exception):
            logger.warning("Simulation daily history unavailable for %s", sym, exc_info=rows)
            # Other contracts and quote-only stops still advance. Retry the failed symbol independently.
            _DAILY_CACHE[sym] = (now + MINUTE, [])
        else:
            _DAILY_CACHE[sym] = (expires, rows)
    return {s: _DAILY_CACHE[s][1] for s in symbols}


async def load_market_snapshots(
    redis,
    symbols: list[str],
    now: int,
    *,
    include_daily: bool = True,
    include_hourly: bool = False,
) -> dict[str, dict]:
    pipe = redis.pipeline(transaction=False)
    for sym in symbols:
        pipe.get(key(sym, "quote"))
        pipe.get(key(sym, "metrics"))
        pipe.get(key(sym, "book"))
    raw = await pipe.execute()
    minutes_all = await asyncio.gather(*(read_strategy_minutes(redis, sym, now) for sym in symbols))
    daily_map = await _daily_bars_cached(symbols, now) if include_daily else {}
    if include_hourly:
        # O(1) non-blocking read; background `HourlyFundingCache.run()` handles all REST fetches & retries.
        _HOURLY_CACHE.set_symbols(symbols)

    snapshots: dict[str, dict] = {}
    cur_min = (now // MINUTE) * MINUTE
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
        if include_hourly:
            synced_at, h_rows, f_rows = _HOURLY_CACHE.get(sym)
        else:
            synced_at, h_rows, f_rows = None, [], []
        current_bar = next(
            (
                bar for bar in reversed(minutes_all[idx])
                if isinstance(bar, dict) and bar.get("timestamp") == cur_min
            ),
            None,
        )
        snapshots[sym] = {
            "symbol": sym,
            "quote": quote if isinstance(quote, dict) else None,
            "bars": confirmed(minutes_all[idx], now),
            "current_bar": current_bar,
            "daily": daily_map.get(sym, []),
            "hourly": h_rows,
            "hourly_synced_at": synced_at if include_hourly else None,
            "funding_history": f_rows,
            "buy_share": buy_share,
            "funding_rate": quote.get("funding_rate") if isinstance(quote, dict) else None,
            "spread_bps": book.get("spread_bps") if isinstance(book, dict) else None,
        }
    return snapshots


async def run(redis, stop):
    deliveries = set()
    refresher = asyncio.create_task(_HOURLY_CACHE.run(stop))
    try:
        while not stop.is_set():
            start = time.monotonic()
            try:
                symbols, eligible = await _shared_symbols()
                if stop.is_set():
                    break
                _HOURLY_CACHE.set_symbols(symbols)
                now = time.time_ns() // 1_000_000
                snapshots = await load_market_snapshots(redis, symbols, now, include_hourly=True)
                if stop.is_set():
                    break
                tasks = [
                    asyncio.to_thread(settle_portfolio, strategy, snapshots, now, eligible, stop)
                    for strategy in CATALOG
                ]
                results = await asyncio.gather(*tasks, return_exceptions=True)
                # The notification executor is shared. Join only futures
                # submitted by this runtime, including siblings of a failed settlement.
                for result in results:
                    if result is not None and not isinstance(result, BaseException):
                        delivery = asyncio.wrap_future(result)
                        deliveries.add(delivery)
                        delivery.add_done_callback(deliveries.discard)
                for strategy, result in zip(CATALOG, results):
                    if isinstance(result, Exception):
                        if stop.is_set():
                            raise result
                        logger.error("Contract simulation %s failed", strategy, exc_info=result)
            except Exception:
                if stop.is_set():
                    raise
                logger.exception("Contract simulation cycle failed")
            try:
                await asyncio.wait_for(stop.wait(), max(0, INTERVAL_SECONDS - (time.monotonic() - start)))
            except TimeoutError:
                pass
    finally:
        refresher.cancel()
        await asyncio.gather(refresher, return_exceptions=True)
        await asyncio.gather(*deliveries)


def overview():
    items = []
    now = time.time_ns() // 1_000_000
    with DatabaseManager.get_instance().get_session() as session:
        for strategy, preset in ACTIVE_CATALOG.items():
            cfg = config(strategy)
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
                    mark = _trade_mark_price(pos)
                    unrl = pos.quantity * (mark - pos.entry)
                    floating += unrl
                    open_positions.append({
                        "symbol": pos.symbol,
                        "quantity": pos.quantity,
                        "entry": pos.entry,
                        "mark": mark,
                        "unrealized": unrl,
                        "stage": pos.stage,
                        "units": (pos.profile or {}).get("units"),
                        "stop_price": (pos.profile or {}).get("stop_price"),
                    })
            items.append({
                "strategy": strategy,
                "name": preset["name"],
                "description": preset["description"],
                "declared_symbols": preset["declared_symbols"],
                "symbol": cfg["scope_symbol"],
                "portfolio": cfg["portfolio"],
                "parameters": cfg,
                "metadata": strategy_metadata(strategy),
                "rules": strategy_rules(strategy),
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
                        "units": (t.profile or {}).get("units"),
                        **{k: getattr(t, k) for k in (
                            "opened", "closed", "quantity", "entry", "exit", "reason", "profit",
                        )},
                    }
                    for t in trades
                ],
            })
    return {"initial_equity": INITIAL_EQUITY, "items": items}
