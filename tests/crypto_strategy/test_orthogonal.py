"""End-to-end through the portfolio decision and published quantities, with no exchange access."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import catalog, evolution, protection, simulation
from finance_analysis.crypto_strategy.orthogonal import FLOW, RV, HOUR, throttle
from finance_analysis.database.models.contracts import FuturesContract, FuturesMetricSample
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade
from finance_analysis.paper_trade.strategies.fa_core_multiscale import exit_profile

END = 552 * HOUR


def history(symbols):
    result = {}
    for j, symbol in enumerate(symbols):
        hours = []
        sign = (-1) ** j
        for i in range(552):
            price = 100 * np.exp(sign * (i - 552) * 0.001 + 0.0005 * np.sin(i + j))
            hours.append(
                dict(
                    timestamp=i * HOUR,
                    open=price,
                    close=price,
                    high=price * 1.001,
                    low=price * 0.999,
                    volume=100,
                    turnover=100 * price,
                    taker_buy_turnover=(50 + sign * 15) * price,
                )
            )
        events = [dict(timestamp=i * HOUR, rate=sign * 0.00001 * (j + 1)) for i in range(0, 552, 8)]
        result[symbol] = dict(hourly=hours, funding_history=events, quote=dict(timestamp=END + 20000, price=price))
    return result


@pytest.mark.parametrize("key,period,count,top,tag", [(FLOW, 720, 5, 2, "P6A06"), (RV, 1440, 15, 4, "S4B05")])
def test_real_hourly_to_portfolio(key, period, count, top, tag):
    cfg = catalog.config(key)
    symbols = cfg["declared_symbols"]
    assert len(symbols) == count and cfg["eval_minutes"] == period and cfg["top_k"] == top
    assert catalog.strategy_metadata(key)["research_id"] == tag
    snaps = history(symbols)
    scores = evolution.score(key, snaps, END, symbols)
    assert len(scores) == count
    if key == RV:
        assert sum(x["entry_score"] > 0 for x in scores) == sum(x["entry_score"] < 0 for x in scores) == 2
    else:
        assert all(x["entry_score"] * (-1) ** j > 0 for j, x in enumerate(scores))
    for snap in snaps.values():
        snap["hourly"].append(dict(snap["hourly"][-1], timestamp=END, close=999))
        snap["funding_history"] += [snap["funding_history"][-1], dict(timestamp=END, rate=99)]
    assert evolution.score(key, snaps, END, symbols) == scores
    engine = create_engine("sqlite://")
    for table in (FuturesContract, FuturesMetricSample, SimulationAccount, SimulationTrade):
        table.__table__.create(engine)
    now = END + 20000
    with Session(engine, autoflush=False) as session, session.begin():
        session.add_all([FuturesContract(symbol=sym, category="COIN") for sym in symbols])
        session.flush()
        simulation.advance_portfolio(session, key, snaps, now)
        simulation.publish_allocation(session, key, now)
        account = session.get(SimulationAccount, key)
        assert account.decision == END and account.allocation["book_multiplier"] == 1
        positions = list(session.scalars(select(SimulationTrade)))
        assert 0 < len(positions) <= top
        assert set(account.allocation["targets"]) == {p.symbol for p in positions}
        assert all(t.performance["version"] == "2026-12-26-orthogonal-high-cagr" for t in positions)
        assert all(t.profile["stop_price"] and "leverage" in t.profile for t in positions)


def test_funding_and_flow_missing_do_not_fake_a_short():
    symbols = catalog.config(FLOW)["declared_symbols"]
    snaps = history(symbols)
    snaps[symbols[0]]["funding_history"] = []
    del snaps[symbols[1]]["hourly"][-1]["taker_buy_turnover"]
    scores = {r["symbol"]: r for r in evolution.score(FLOW, snaps, END, symbols)}
    assert symbols[0] not in scores and scores[symbols[1]]["entry_score"] == 0


def test_policy_and_retired_continuity():
    for k in (catalog.M01, catalog.Y107):
        assert k in catalog.CATALOG and k in catalog.ACTIVE_CATALOG
        catalog.require_selectable(k)
        assert catalog.config(k)["eval_minutes"] == 480
    with pytest.raises(ValueError):
        catalog.require_selectable(catalog.DUAL_ALPHA_BETA)
    assert catalog.config(RV)["incumbent_bonus"] == 0.16 and not catalog.config(RV)["require_hold_align"]
    assert catalog.TP[FLOW] == (2.8, 0.30)
    assert float(catalog.config(FLOW)["trail_r"]) == 1.90


def test_stall_and_book_release():
    cfg = catalog.config(FLOW)
    profile = exit_profile(0.02, cfg, 100, signed_quantity=1)
    account = SimpleNamespace(realized=Decimal(0))
    trade = SimpleNamespace(entry=Decimal(100), quantity=Decimal(1), stage=0, opened=0, profile=profile)
    for now in (72 * HOUR - 1, 72 * HOUR):
        closed = protection.monitor(Mock(), account, trade, FLOW, {}, dict(timestamp=now, price=100), now)
        assert closed == (now == 72 * HOUR)
    assert trade.reason == "STALL_EXIT"
    state = throttle(None, 0, 100, 100, 8)
    state = throttle(state, 1, 90, 100, 8)
    assert state["mult"] == 0.5
    for tick in range(2, 98):
        state = throttle(state, tick, 100, 100, 8)
        assert state["mult"] == (0.5 if tick < 97 else 1.0)
