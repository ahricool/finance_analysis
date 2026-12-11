"""NYSE calendar, causal OHLC execution, shared allocation and venue protection parity."""
from dataclasses import replace
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import execution, simulation
from finance_analysis.crypto_strategy.soxl_backtest import run_backtest
from finance_analysis.crypto_strategy.soxl_history import HistoryCache, prior_context, prior_sessions, session_summary
from finance_analysis.crypto_strategy.soxl_micro_flag import (
    DEFAULT, KEY, MINUTE, SYMBOL, Context, State, bounds, candle, evaluate_step, opening_setup, protect,
)
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.paper_trade.strategy import D
from tests.crypto_strategy.test_simulation import _init_sim_schema

DAY = date(2026, 11, 24)
CTX = Context(D(100), D(".02"))
RULE = {"symbol": SYMBOL, "status": "TRADING", "contractType": "TRADIFI_PERPETUAL",
        "quoteAsset": "USDT", "marginAsset": "USDT", "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": ".000001"},
            {"filterType": "LOT_SIZE", "stepSize": ".000000000001"}]}


def tape(day, side=1, outcome="EOD_CLOSE"):
    start, end = bounds(day)
    closes = [D(100) + D(".2") * (i + 1) for i in range(12)] + list(map(D, [102.4, 102.3, 102.2, 103]))
    if outcome == "INVALIDATED":
        closes[13] = D(98)
    closes.extend([closes[-1]] * ((end - start) // MINUTE - len(closes)))
    bars = []
    prev = D(100)
    for index, close in enumerate(closes):
        high, low = max(close, prev) + D(".01"), min(close, prev) - D(".01")
        if outcome == "STOP_LOSS" and index == 16:
            high, low = D(110), D(95)  # even though both locks also fall inside this minute
        if outcome == "RATCHET_LOCK":
            if index == 16:
                high, close = D(104.5), D(104)
            elif index == 17:
                high, low, close = D(106), D(104), D(105)
            elif index == 18:
                high, low, close = D(106), D(103), D(104)
        prices = (prev, high, low, close) if side > 0 else (200-prev, 200-low, 200-high, 200-close)
        bars.append(dict(timestamp=start + index * MINUTE, **dict(zip(("open", "high", "low", "close"), prices)),
                         volume=1, closed=True))
        prev = close
    return bars


def test_calendar_atr_and_opening_wick():
    summer, _ = bounds(date(2026, 7, 6))
    winter, _ = bounds(DAY)
    assert summer % 86400000 == (13 * 60 + 30) * MINUTE
    assert winter % 86400000 == (14 * 60 + 30) * MINUTE
    assert bounds(date(2026, 11, 26)) is None and bounds(date(2026, 11, 28)) is None
    assert bounds(date(2026, 11, 27))[1] % 86400000 == 18 * 60 * MINUTE
    data = tape(DAY)
    dirty = dict(data[0], high=130, turnover=120)
    clean = candle(dirty, winter)
    assert clean.high == clean.close and clean.turnover < 101 and dirty["high"] == 130
    assert candle(dict(data[0], high=107), winter).high == 107
    assert candle(dict(data[1], turnover=0), winter) is None
    assert candle(dict(data[1], turnover="100.05"), winter).turnover == D("100.05")
    days = prior_sessions(DAY)
    summaries = dict.fromkeys(days, (D(105), D(98), D(100)))
    summaries[days[0]] = (D(132), D(128), D(130))
    summaries[DAY] = (D(999), D(1), D(500))
    assert prior_context(DAY, summaries) == Context(D(100), (32 + 13 * D(7)) / 14 / 100)
    del summaries[days[4]]
    assert prior_context(DAY, summaries) is None
    assert session_summary(DAY, [*data, dict(data[-1], timestamp=winter-1, high=999)]) == (
        D("103.01"), D("99.99"), D(103))
    assert session_summary(DAY, data[:-1]) is None


def test_impulse_boundaries_and_causal_entry():
    start, _ = bounds(DAY)
    rows = {r["timestamp"]: r for r in tape(DAY)}
    def phase(n, ctx=CTX, cfg=DEFAULT):
        return opening_setup(rows, start, start + n * MINUTE, ctx, cfg)[0]
    assert phase(12, cfg=replace(DEFAULT, min_imp=D(".024"), min_eff=D(1))) == "ARMED"
    assert phase(12, cfg=replace(DEFAULT, min_imp=D(".02401"))) == "DISQUALIFIED"
    assert phase(12, Context(D(101), D(".02"))) == "DISQUALIFIED"
    assert phase(15) == "ARMED" and phase(16) == "READY" and phase(17) == "EXPIRED"
    rows[start + 14 * MINUTE] = dict(rows[start + 14 * MINUTE], open=D("102.2"))
    assert phase(16) == "ARMED"
    rows[start] = dict(rows[start], close=D(98), low=D(98))
    assert phase(12) == "DISQUALIFIED"  # same net impulse, longer path
    rows[start] = tape(DAY)[0]
    for row in list(rows.values())[:12]:
        row.update(high=110, turnover=106)
    assert phase(12) == "DISQUALIFIED"
    rows[start]["closed"] = False
    assert phase(12) == "WAITING_BARS"


@pytest.mark.parametrize("side", [1, -1])
def test_stop_cap_and_bar_order(side):
    start, _ = bounds(DAY)
    rows = {r["timestamp"]: r for r in tape(DAY, side)}
    now = start + 16 * MINUTE
    for cap, distance in ((D(".04"), D(".04")), (None, D(".12"))):
        state = evaluate_step(State(), rows, now, D(100), Context(D(100), D(".1")),
                              replace(DEFAULT, max_sl_pct=cap)).state
        assert state.side == side and D(state.stop) == 100 * (1 - side * distance)
        bar = candle(dict(rows[now], open=100, high=130, low=70, close=100), start)
        decision = protect(state, bar)
        assert decision.reason == "STOP_LOSS" and decision.fill == D(state.stop)
    assert evaluate_step(State(), rows, now, D(100), None).state.phase == "WAITING_RTH_HISTORY"


@pytest.mark.asyncio
async def test_history_uses_only_prior_rth_and_reuses_completed_sessions(monkeypatch):
    client = AsyncMock()
    async def klines(sym, interval, start, limit, end):
        assert sym == SYMBOL and interval == "1m" and end < bounds(DAY)[0]
        return [dict(timestamp=t, open=100, high=105, low=95, close=100, volume=2)
                for t in range(start, end, MINUTE)]
    client.klines.side_effect = klines
    monkeypatch.setattr("finance_analysis.crypto_strategy.soxl_history.BinanceClient", lambda: client)
    cache = HistoryCache()
    assert cache.get(bounds(DAY)[0]) is None
    await cache.task
    assert cache.get(bounds(DAY)[0]) == Context(D(100), D(".1"))
    await cache.refresh(DAY)
    assert client.klines.await_count == 15
    await cache.close()


@pytest.mark.parametrize(("side", "reason", "day"), [
    (1, "RATCHET_LOCK", DAY), (-1, "RATCHET_LOCK", DAY),
    (1, "STOP_LOSS", DAY), (-1, "STOP_LOSS", DAY),
    (1, "EOD_CLOSE", DAY), (-1, "EOD_CLOSE", date(2026, 11, 27)), (1, "INVALIDATED", DAY),
])
def test_ledger_and_venue_targets_match_replay(side, reason, day):
    data = tape(day, side, reason)
    replay = run_backtest(data, {day: CTX}, fee_bps=4)
    market = create_engine("sqlite://")
    _init_sim_schema(market)
    changes, previous, visible = [], (0, "0"), []
    with Session(market, autoflush=False) as session:
        for index, row in enumerate(data):
            ts, price = row["timestamp"], row["open"]
            if index > 21 and ts < bounds(day)[1] - 11 * MINUTE:
                visible.append(row)
                continue
            snap = {"quote": {"timestamp": ts, "price": str(price)}, "bars": visible, "rth_context": CTX}
            simulation.advance_portfolio(session, KEY, {SYMBOL: snap, "BTCUSDT": snap}, ts)
            simulation.publish_allocation(session, KEY, ts)
            account = session.get(SimulationAccount, KEY)
            targets = account.allocation["targets"]
            assert targets.keys() <= {SYMBOL}
            target = targets.get(SYMBOL, {})
            weight, stop = int(D(target.get("weight", 0))), target.get("stop_price", previous[1])
            if previous != (weight, stop):
                trade = session.scalar(select(SimulationTrade))
                event = "MICRO_FLAG" if not previous[0] else trade.reason or ""
                changes.append((ts, weight, stop, event))
                for equity in (D(500), D(2500)):  # Paper and Live consume the frozen signed model weight.
                    actual = D(previous[0]) * equity / price
                    delta, reducing, _ = execution.order_delta(actual, D(weight), equity, price, RULE, leverage=1)
                    assert abs((actual + delta) * price / equity - weight) < D("1e-10")
                    if not weight:
                        assert reducing and actual + delta == 0
                    else:
                        assert abs(execution._rounded_stop_trigger(RULE, stop, weight) - D(stop)) < D(".000001")
            previous = weight, stop
            visible.append(row)
        assert changes == replay["changes"]
        trades = session.scalars(select(SimulationTrade)).all()
        assert len(trades) == len(replay["trades"]) == (reason != "INVALIDATED")
        if trades:
            trade, ref = trades[0], replay["trades"][0]
            assert (trade.opened, trade.closed, trade.reason) == (ref["opened"], ref["closed"], reason)
            assert abs(trade.exit - ref["exit"]) < D("1e-8")
            assert replay["gross_return"] > replay["net_return"]
            if reason == "RATCHET_LOCK":
                assert [c[1] for c in changes] == [side, side, side, 0]
            elif reason == "EOD_CLOSE":
                assert trade.closed == bounds(day)[1] - 10 * MINUTE


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["paper", "live"])
@pytest.mark.parametrize("side", [1, -1])
async def test_exchange_replaces_sub_deadband_ratchet_and_submits_exact_stop(monkeypatch, env, side):
    held = [{"symbol": SYMBOL, "positionSide": "BOTH", "positionAmt": str(side), "markPrice": str(100 + side)}]
    view = {"positions": held, "open_algos": [], "open_orders": []}
    stop = str(100 + side * D(".08"))
    model = {"strategy": KEY, "targets": {SYMBOL: {"stop_price": stop, "weight": str(side)}}}
    order = {"side": "SELL" if side > 0 else "BUY", "quantity": "1", "triggerPrice": "100"}
    working = [{"id": "old", "symbol": SYMBOL, "action": "STOP", "status": "WORKING",
                "payload": {"order": order, "exchange_id": "1"}}]
    client, leader = AsyncMock(), AsyncMock()
    leader.renew.return_value = True
    client.positions.return_value = held
    client.protect.return_value = {"clientAlgoId": "new", "symbol": SYMBOL, "algoId": "2"}
    monkeypatch.setattr(execution.commands, "claim_stop_cancel", Mock(return_value=True))
    monkeypatch.setattr(execution.commands, "claim_order", Mock(return_value="new"))
    monkeypatch.setattr(execution.commands, "transition", Mock())
    args = env, client, leader, view, [RULE], model, {SYMBOL: D(side)}
    held[0]["markPrice"] = str(D(stop) + D(side) * D(".000001"))
    assert not await execution.maintain_stop(*args, working, SYMBOL)
    client.cancel_stop.assert_not_awaited()
    held[0]["markPrice"] = str(100 + side)
    assert await execution.maintain_stop(*args, working, SYMBOL)
    client.cancel_stop.assert_awaited_once_with("1")
    assert await execution.maintain_stop(*args, [], SYMBOL)
    submitted = client.protect.await_args.args[0]
    assert D(submitted["triggerPrice"]) == D(stop)
    assert submitted["side"] == order["side"] and submitted["reduceOnly"] == "true"


def test_weekend_holiday_and_multi_session_reset():
    days = [DAY, date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 28)]
    rows = []
    for day in days:
        delta = (day - DAY).days * 86400000
        if not bounds(day):
            rows.extend(dict(r, timestamp=r["timestamp"] + delta) for r in tape(DAY))
        else:
            rows.extend(tape(day))
    report = run_backtest(rows, dict.fromkeys(days, CTX))
    assert [t["closed"] for t in report["trades"]] == [bounds(d)[1] - 10 * MINUTE for d in days if bounds(d)]


def test_pending_eod_publishes_flat_before_quote_and_survives_restart():
    day = date(2026, 11, 27)
    data = tape(day)
    market = create_engine("sqlite://")
    _init_sim_schema(market)
    tick = data[16]["timestamp"]
    cutoff = bounds(day)[1] - 10 * MINUTE
    for ts, quote, expected in [(tick, "103", 1), (tick + 5000, "103", 1), (cutoff, None, 0), (cutoff + 5000, "104", 0)]:
        with Session(market) as session, session.begin():
            q = {"timestamp": ts, "price": quote} if quote else None
            snap = {SYMBOL: {"quote": q, "bars": data[:16], "rth_context": CTX}}
            simulation.advance_portfolio(session, KEY, snap, ts)
            simulation.publish_allocation(session, KEY, ts)
            account = session.get(SimulationAccount, KEY)
            assert len(account.allocation["targets"]) == expected
            trade = session.scalars(select(SimulationTrade)).one()
            if ts == cutoff:
                assert trade.closed is None and account.signal_state["pending_exit"] == "EOD_CLOSE"
            if ts > cutoff:
                assert trade.closed == ts and trade.reason == "EOD_CLOSE"


@pytest.mark.parametrize("side", [1, -1])
def test_offset_poll_uses_only_observed_post_fill_extremes(side):
    data = tape(DAY, side, "RATCHET_LOCK")
    replay = run_backtest(data, {DAY: CTX})
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    with Session(engine) as session:
        for index in range(16, 21):
            t = data[index]["timestamp"]
            def tick(now, price):
                snap = {"quote": {"timestamp": now, "price": price}, "bars": data[:index], "rth_context": CTX}
                simulation.advance_portfolio(session, KEY, {SYMBOL: snap}, now)
                simulation.publish_allocation(session, KEY, now)
                return session.get(SimulationAccount, KEY)
            account = tick(t + 3250, data[index]["open"])
            if index == 16:
                # The first minute's full high/low includes an extreme from BEFORE our actual fill.
                best = data[index]["high" if side > 0 else "low"]
                data[index]["high" if side > 0 else "low"] = 150 if side > 0 else 50
                tick(t + 53_250, best)
                assert account.signal_state["stage"] == 0
            if index in (17, 18):
                assert account.signal_state["stage"] == index - 16
                assert account.allocation["targets"][SYMBOL]["stop_price"] == replay["changes"][index - 16][2]
        trade = session.scalars(select(SimulationTrade)).one()
        assert trade.reason == replay["trades"][0]["reason"]
        assert trade.closed == replay["trades"][0]["closed"] + 3250
        assert abs(trade.exit - replay["trades"][0]["exit"]) < D("1e-8")


@pytest.mark.parametrize("zero", ["0.000", "0.0", 0])
def test_silent_minutes_are_distinct_from_missing_or_broken_minutes(zero):
    data = tape(DAY)
    start = data[0]["timestamp"]
    # Insert a silent minute before the flag, then resume with three consecutive real minutes.
    for row in data[12:]:
        row["timestamp"] += MINUTE
    silent = dict(data[11], timestamp=start + 12 * MINUTE, volume=zero, turnover=zero)
    rows = {r["timestamp"]: r for r in [*data, silent]}
    assert opening_setup(rows, start, start + 17 * MINUTE, CTX, DEFAULT) == ("READY", 1)
    rows[silent["timestamp"]] = dict(silent, low=-1)
    assert opening_setup(rows, start, start + 17 * MINUTE, CTX, DEFAULT) == ("WAITING_BARS", 0)
    fresh = tape(DAY)
    fresh[-1].update(volume=zero, turnover=zero, close="103.005")
    assert session_summary(DAY, fresh)[2] == fresh[-2]["close"]
    assert session_summary(DAY, [dict(row, volume=zero) for row in fresh]) is None
    assert session_summary(DAY, [*fresh[:-1], dict(fresh[-1], high=-1)]) is None
    assert candle(dict(fresh[0], turnover=None, quote_volume="100.1"), start).turnover == D("100.1")
