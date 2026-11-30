"""Forward-only contract simulations. Every preset owns a separate transactional ledger."""
import asyncio
from dataclasses import dataclass
from decimal import Decimal
import json
import logging
import time

from sqlalchemy import select

from finance_analysis.contracts.service import key, read_json
from finance_analysis.crypto_strategy.catalog import (
    CATALOG,
    INTERVAL_SECONDS,
    SYMBOL,
    config,
    decision_period_ms,
)
from finance_analysis.database import DatabaseManager
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.database.repositories import contracts
from finance_analysis.paper_trade.strategies import fa_core_multiscale as fa_core, perpetual_drive as drive
from finance_analysis.paper_trade.strategy import D, MINUTE, PERIOD, STRATEGIES, closed_closes

logger = logging.getLogger(__name__)
INITIAL_EQUITY = D(1000)
MAX_QUOTE_AGE = 15_000
PORTFOLIO_WINDOW_MS = 180_000

_UNIVERSE_CACHE: tuple[float, list[str]] = (0.0, [])
_DAILY_CACHE: dict[str, tuple[int, list[dict]]] = {}


@dataclass(frozen=True)
class MarketTick:
    now: int
    price: Decimal
    bars: list
    benchmark: list


def confirmed(rows, now):
    end = now // MINUTE * MINUTE
    return [row for row in rows if row.get("closed") is True and row["timestamp"] < end]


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
        quantity = D(settings["notional"]) / price
        session.add(SimulationTrade(strategy=strategy, symbol=settings["symbol"], opened=now, entry=price,
                                    quantity=quantity if direction == "LONG" else -quantity,
                                    profile=evidence.get("exit_profile"), stage=0))
    if account.realized <= -D(settings["max_loss"]):
        account.status = "MAX_LOSS"


def _trade_mark_price(trade: SimulationTrade, fallback_price: Decimal | None) -> Decimal:
    prof = trade.profile if isinstance(trade.profile, dict) else {}
    if prof.get("mark_price") is not None:
        return D(prof["mark_price"])
    if fallback_price is not None:
        return D(fallback_price)
    return D(trade.entry)


def advance_portfolio(session, strategy: str, snapshots: dict[str, dict], now: int):
    """Advance a multi-contract FA-core portfolio preset on 5s marks and `eval_minutes` boundaries."""
    account = session.get(SimulationAccount, strategy, with_for_update=True)
    if account is None:
        account = SimulationAccount(strategy=strategy, started=now, evaluated=0, realized=D(0), status="WAITING")
        session.add(account)
    if now <= account.evaluated:
        return
    account.evaluated = now

    settings = config(strategy)
    period_ms = decision_period_ms(settings)
    end = now // period_ms * period_ms

    fresh_quotes: dict[str, dict] = {}
    for sym, snap in snapshots.items():
        q = snap.get("quote")
        if not isinstance(q, dict):
            continue
        try:
            q_ts = int(q["timestamp"])
            q_px = D(q["price"])
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        if 0 <= now - q_ts <= MAX_QUOTE_AGE and q_px > 0:
            fresh_quotes[sym] = q

    open_trades = list(session.scalars(
        select(SimulationTrade)
        .where(SimulationTrade.strategy == strategy, SimulationTrade.closed.is_(None))
        .order_by(SimulationTrade.id)
    ))

    if not fresh_quotes:
        account.status = "WAITING_QUOTE"
        return

    latest_q_ts = max(int(q["timestamp"]) for q in fresh_quotes.values())
    if account.quote_time and latest_q_ts < account.quote_time and not any(
        t.symbol in fresh_quotes and int(fresh_quotes[t.symbol]["timestamp"]) >= int((t.profile or {}).get("mark_time", 0))
        for t in open_trades
    ):
        account.status = "WAITING_QUOTE"
        return

    anchor_q = fresh_quotes.get(SYMBOL) or next(iter(fresh_quotes.values()))
    account.price = D(anchor_q["price"])
    account.quote_time = max(account.quote_time or 0, latest_q_ts)

    # 1. Update marks & close-confirmed peaks on every open position
    total_floating = D(0)
    for t in open_trades:
        prof = dict(t.profile or {})
        q = fresh_quotes.get(t.symbol)
        if q and int(q["timestamp"]) >= int(prof.get("mark_time", 0) or 0):
            m_px = D(q["price"])
            prof["mark_price"] = str(m_px)
            prof["mark_time"] = int(q["timestamp"])
            bars_sym = snapshots.get(t.symbol, {}).get("bars") or []
            if bars_sym and fa_core.valid_profile(prof):
                last_b = bars_sym[-1]
                prof, t.stage = fa_core.advance_peak(
                    prof, t.stage, t.entry, last_b["close"], int(last_b["timestamp"]), t.quantity,
                )
                ext = fa_core.trailing_meso_extension(bars_sym, int(last_b["timestamp"]) + MINUTE)
                if ext is not None:
                    prof["meso_ext"] = f"{ext:.3f}"
            t.profile = prof
        else:
            m_px = _trade_mark_price(t, None)
        total_floating += t.quantity * (m_px - t.entry)

    # 2. Portfolio max-loss circuit breaker & 5s 2-tier 24h-ATR ratchet check
    max_loss = D(settings["max_loss"])
    in_max_loss = account.status == "MAX_LOSS" or account.realized <= -max_loss
    if open_trades and (in_max_loss or min(total_floating, account.realized + total_floating) <= -max_loss):
        for t in open_trades:
            q = fresh_quotes.get(t.symbol)
            if not q:
                continue
            m_px = D(q["price"])
            fl = t.quantity * (m_px - t.entry)
            t.closed, t.exit, t.reason, t.profit = now, m_px, "MAX_LOSS", fl
            account.realized += fl
        account.decision = end
        account.status = "MAX_LOSS"
        return

    for t in open_trades:
        q = fresh_quotes.get(t.symbol)
        if not q:
            continue
        m_px = D(q["price"])
        fl = t.quantity * (m_px - t.entry)
        prof = t.profile if isinstance(t.profile, dict) else {}
        reason = None
        if fl <= -abs(t.quantity) * t.entry * D(settings["stop_pct"]) / D(100):
            reason = "STOP_LOSS"
        elif fa_core.valid_profile(prof):
            climax = float(prof.get("meso_ext", 0.0) or 0.0) >= 3.2
            t.stage, triggered, r_rsn = fa_core.ratchet_check(
                prof, t.stage, t.entry, m_px, t.quantity, climax=climax,
            )
            if triggered:
                reason = r_rsn
        if reason:
            t.closed, t.exit, t.reason, t.profit = now, m_px, reason, fl
            account.realized += fl

    if account.realized <= -max_loss:
        account.status = "MAX_LOSS"
        return

    account.status = "RUNNING"

    # 3. Slow `eval_minutes` boundary portfolio evaluation & slot rotation
    if not (15_000 <= now - end <= PORTFOLIO_WINDOW_MS) or account.decision == end:
        return

    stopped_this_window = set(session.scalars(
        select(SimulationTrade.symbol).where(
            SimulationTrade.strategy == strategy,
            SimulationTrade.closed.is_not(None),
            SimulationTrade.closed >= end,
        )
    ))

    feats = []
    for sym, snap in snapshots.items():
        if sym not in fresh_quotes:
            continue
        f = fa_core.contract_features(
            sym,
            snap.get("bars") or [],
            snap.get("daily") or [],
            end,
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
    surviving = [t for t in open_trades if t.closed is None]
    incumbents = {t.symbol: (1 if t.quantity > 0 else -1) for t in surviving}
    targets = fa_core.select_portfolio(scored, incumbents, settings)

    # Close positions whose slow trend decayed (`hold_score < hold_th`) or reversed
    for t in surviving:
        tgt_w = targets.get(t.symbol, 0.0)
        if tgt_w == 0.0 or (t.quantity > 0) != (tgt_w > 0):
            q = fresh_quotes.get(t.symbol)
            if not q:
                continue
            m_px = D(q["price"])
            fl = t.quantity * (m_px - t.entry)
            rsn = "OPPOSITE_SIGNAL" if tgt_w != 0.0 else "TREND_EXIT"
            t.closed, t.exit, t.reason, t.profit = now, m_px, rsn, fl
            account.realized += fl

    surviving = [t for t in surviving if t.closed is None]
    held_syms = {t.symbol for t in surviving}
    rem_slots = max(0, int(settings.get("top_k", 3)) - len(surviving))
    cl_used: dict[int, int] = {}
    pg_used: set[int] = set()
    for t in surviving:
        cid = fa_core.CLUSTER_MAP.get(t.symbol, 6)
        cl_used[cid] = cl_used.get(cid, 0) + 1
        pg = fa_core.PAIR_GROUP_MAP.get(t.symbol, 0)
        if pg > 0:
            pg_used.add(pg)

    rem_floating = sum(
        (t.quantity * (_trade_mark_price(t, None) - t.entry) for t in surviving), D(0),
    )
    equity = INITIAL_EQUITY + account.realized + rem_floating
    used_gross = sum((abs(t.quantity) * _trade_mark_price(t, None) for t in surviving), D(0))

    if equity > D(50) and account.realized > -max_loss and rem_slots > 0:
        max_gross = D(str(settings["max_gross_leverage"]))
        cluster_cap = int(settings.get("cluster_cap", 2))
        rem_budget = max(D(0), max_gross * equity - used_gross)
        new_reqs = []
        for sym, w in targets.items():
            if len(new_reqs) >= rem_slots:
                break
            if sym in held_syms or sym in stopped_this_window or sym not in fresh_quotes:
                continue
            cid = fa_core.CLUSTER_MAP.get(sym, 6)
            pg = fa_core.PAIR_GROUP_MAP.get(sym, 0)
            if cl_used.get(cid, 0) >= cluster_cap or (pg > 0 and pg in pg_used):
                continue
            new_reqs.append((sym, w))
            cl_used[cid] = cl_used.get(cid, 0) + 1
            if pg > 0:
                pg_used.add(pg)

        req_total = sum((D(str(f"{abs(w):.8f}")) * equity for _, w in new_reqs), D(0))
        scale = min(D(1), rem_budget / req_total) if req_total > D(0) else D(0)
        for sym, w in new_reqs:
            if scale <= D(0):
                break
            notional = D(str(f"{abs(w):.8f}")) * equity * scale
            if notional < D(15):
                continue
            px = D(fresh_quotes[sym]["price"])
            qty = notional / px
            prof = fa_core.exit_profile(scored[sym]["r_unit"], settings, px, apply_stop_cap=False)
            prof["mark_price"] = str(px)
            prof["mark_time"] = int(fresh_quotes[sym]["timestamp"])
            session.add(SimulationTrade(
                strategy=strategy,
                symbol=sym,
                opened=now,
                entry=px,
                quantity=qty if w > 0 else -qty,
                profile=prof,
                stage=0,
            ))

    account.decision = end
    if account.realized <= -max_loss:
        account.status = "MAX_LOSS"


def settle(strategy, bars, benchmark, quote, now):
    with DatabaseManager.get_instance().session_scope() as session:
        advance(session, strategy, bars, benchmark, quote, now)


def settle_portfolio(strategy: str, snapshots: dict[str, dict], now: int):
    with DatabaseManager.get_instance().session_scope() as session:
        advance_portfolio(session, strategy, snapshots, now)


async def _shared_symbols() -> list[str]:
    global _UNIVERSE_CACHE
    mono = time.monotonic()
    if mono - _UNIVERSE_CACHE[0] < 60.0 and _UNIVERSE_CACHE[1]:
        return _UNIVERSE_CACHE[1]
    rows = await asyncio.to_thread(contracts.contracts)
    syms = sorted({r["symbol"] for r in rows} | {SYMBOL, drive.BENCHMARK})
    _UNIVERSE_CACHE = (mono, syms)
    return syms


async def _daily_bars_cached(symbols: list[str], now: int) -> dict[str, list[dict]]:
    hour_bucket = now // fa_core.HOUR
    stale_keys = [k for k, (hb, _) in _DAILY_CACHE.items() if hb != hour_bucket]
    for k in stale_keys:
        _DAILY_CACHE.pop(k, None)
    missing = [s for s in symbols if s not in _DAILY_CACHE]
    if missing:
        fetched = await asyncio.gather(*(asyncio.to_thread(contracts.daily, s, 16) for s in missing))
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
    minutes_all = await asyncio.gather(*(read_json(redis, key(sym, "minute"), []) for sym in symbols))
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
