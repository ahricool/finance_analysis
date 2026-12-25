"""Frozen score vectors, DB-only scheduling and next-open CN account transitions."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import event

from finance_analysis.interfaces.api.v1.schemas.stock_strategies import Detail, Overview
from finance_analysis.market_review.trading_calendar import get_trading_days_between
from finance_analysis.stock_strategies.cn_raw_panel import (
    PARK_GROUPS,
    _market20,
    _rank,
    _trend,
    raw_inputs,
    rotation,
    weighted_log_regression,
)
from finance_analysis.stock_strategies.engine import advance, initial_state
from finance_analysis.stock_strategies.features import indicators
from finance_analysis.stock_strategies.inputs import InputLoader
from finance_analysis.stock_strategies.registry import HISTORICAL_STRATEGIES, definition
from finance_analysis.stock_strategies.service import StockStrategyService
from finance_analysis.stock_strategies.signals import decide
from .helpers import inputs
from .test_service_api import lock

DUAL = definition("cn_dual20_r2_etf", "CN")
ALL = definition("cn_allmarket_p60_n5", "CN", HISTORICAL_STRATEGIES)
DAY = date(2026, 12, 15)
BENCH = "510300.SH"
A, B, MAIN = "688001.SH", "301001.SZ", "600001.SH"
ETFS = tuple(PARK_GROUPS)
STOCKS = (A, B, MAIN, "600002.SH", "600003.SH", "600004.SH")


def panel(day=DAY):
    data = inputs(day, {c: (100, 100) for c in (*STOCKS, *ETFS, BENCH)}, market="CN")
    data.stocks, data.etfs, data.benchmark = STOCKS, ETFS, BENCH
    data.regimes = {20: dict(score=65)}
    data.trends = {p: {} for p in (20, 40, 60)}
    for code in STOCKS:
        data.features[code].update(history_count=60, median_amount=1e8, previous_high=99)
        data.trends[20][code] = dict(volatility_quality=40)
        data.trends[40][code] = dict(trend_score=60, rs_score=50, weighted_r2=0.9 if code == A else 0.1)
        data.trends[60][code] = dict(trend_score=65 if code == MAIN else 60, rs_score=50)
    for i, code in enumerate(ETFS):
        data.instruments[code]["type"] = "ETF"
        data.rotation[code] = dict(
            overheated=False, absolute_trend_eligible=True, ma20_ratio=0.12, composite_score=90 - i
        )
        for n in (20, 40):
            data.trends[n][code] = dict(trend_score=60, rs_score=50)
    return data


def bear(data):
    data.etf_regime = "NEUTRAL"
    data.features[BENCH]["ma200"] = 100
    return data


def step(spec, data, state=None):
    state, snapshot = advance(spec, state or initial_state(), data, DAY)

    def check_native(item):
        assert not isinstance(item, np.generic)
        if isinstance(item, (dict, list)):
            for child in (item.values() if isinstance(item, dict) else item):
                check_native(child)

    check_native([state, snapshot])
    json.dumps([state, snapshot], allow_nan=False)
    return state, snapshot["payload"]


def test_frozen_e574705d_vectors_no_live_imports():
    # Golden values from an offline comparison with the original 42-member formulas.
    closes = 100 * np.exp(np.random.default_rng(3).normal(0.002, 0.02, (43, 61)).cumsum(axis=1))
    b = closes[-1]
    assert _market20(b, closes[:-1])["score"] == 72.9007
    rows, regime, _ = rotation(dict(enumerate(closes[:-1])), b)
    assert regime == "RISK_ON"
    assert rows[0]["composite_score"] == pytest.approx(23.509796514784373)
    for n, expected in [
        (20, (28.4872, 27.2468, 0.008459099723194585)),
        (40, (38.8081, 31.028, 0.1622590026571502)),
        # Frozen extrapolation at 15/30/60, not a live Trend60 snapshot.
        (60, (46.4979, 43.1407, 0.5660664292069593)),
    ]:
        fits = [weighted_log_regression(c, n) for c in closes[:-1]]
        rank = _rank({i: f[0] for i, f in enumerate(fits)})[0]
        row = _trend(closes[0], b, n, *fits[0], rank)
        assert (row["trend_score"], row["rs_score"], row["weighted_r2"]) == pytest.approx(expected)
    sessions = [DAY - timedelta(days=i) for i in reversed(range(61))]
    bars = [
        dict(date=d, open=v, close=v, high=v + 1, low=v - 1, volume=1e6, amount=0) for d, v in zip(sessions, closes[0])
    ]
    f = indicators(bars, sessions, raw_db=True)
    assert f["volatility_quality"] == pytest.approx(98.31649478986924)
    assert f["median_amount"] == pytest.approx(np.median(closes[0, -20:]) * 1e6)
    assert f["liquidity"] == pytest.approx(np.mean(closes[0, -20:]) * 1e6)
    falling = np.arange(100.0, 39.0, -1)
    funds, regime, _ = rotation({A: falling, B: falling}, falling)
    assert regime == "RISK_OFF" and not funds[A]["absolute_trend_eligible"]
    assert funds[A]["composite_score"] == funds[B]["composite_score"] == 50
    rising = falling[::-1].copy()
    rising[-1] *= 1.10
    assert rotation({A: rising}, rising)[0][A]["overheated"]


class Bars:
    db = None

    def __init__(self):
        self.days = []
        self.panel_calls = 0

    def daily_groups(self, codes, start, end):
        self.days.append(end)
        sessions = get_trading_days_between("cn", start, end)
        assert len(sessions) == 270
        for code in codes:
            slope = {A: 0.004, B: 0.003, MAIN: -0.001}.get(code, 0.001)
            anchor = sessions.index(DAY)
            prices = [100 * np.exp(slope * (i - anchor)) for i in range(len(sessions))]
            yield code, [
                dict(date=d, open=p, high=p * 1.0001, low=p * 0.999, close=p, volume=2e6,
                     amount=getattr(self, "turnover", None))
                for d, p in zip(sessions, prices)
            ]

    def market_context(self, *_):
        self.panel_calls += 1
        raise AssertionError("panel tables unavailable")


def raw_loader():
    bars = Bars()
    loader = InputLoader(repository=bars, resolver=SimpleNamespace())
    loader.freeze = lambda market: dict(
        stocks=[A, B, MAIN], etfs=list(ETFS), breadth=[A, B, MAIN], instruments=panel().instruments, hash="frozen"
    )
    return loader


def settle_raw(repository):
    loader = raw_loader()
    service = StockStrategyService(repository, loader, (DUAL, ALL), lock)
    for i in range(3):
        now = datetime(2026, 12, 15 + i, 12, tzinfo=timezone.utc)
        result = service.run("CN", now=now)
        assert result["success"] == 2, result
    assert loader.repo.days == [DAY + timedelta(days=i) for i in range(3)]
    assert loader.repo.panel_calls == 0
    overview = Overview.model_validate(service.overview("CN"))
    for item in overview.items:
        assert item.start_date == DAY and item.strategy.version == "1" and item.strategy.raw_db
        assert item.latest.payload.provenance["source"] == "raw_db"
        assert not item.latest.payload.fills and item.recent_fills[0].trade_date == date(2026, 12, 16)
        detail = Detail.model_validate(service.detail(item.strategy.key, "CN", limit=1))
        assert detail.recent_fills == item.recent_fills
        assert detail.latest.payload.positions[A].leg == "stock"
        assert detail.curve[0].nav == 1e6
        assert detail.latest.payload.plan.market.stock_on
    return service


def test_missing_panel_tables_and_quiet_day_batched_overview(repository):
    service = settle_raw(repository)
    statements = []
    with repository.db.get_session() as session:
        event.listen(session.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    service.overview("CN")
    assert len(statements) == 4
    assert all("trend_following" not in s and "etf_market_rotation" not in s for s in statements)


def test_loader_raw_only_and_mixed_legacy_panel_failure(repository):
    loader = raw_loader()
    data = loader.load("CN", DAY, loader.freeze("CN"), raw_db=True)
    assert data.trends[60][A]["trend_score"] > 60 and data.trends[60][A]["rs_score"] > 50
    assert data.trends[40][A]["weighted_r2"] == pytest.approx(1)
    assert data.trends[20][A]["volatility_quality"] >= 40 and data.rotation
    assert loader.repo.panel_calls == 0
    service = StockStrategyService(repository, loader, (definition("hybrid_score60", "CN"), DUAL, ALL), lock)
    result = service.run("CN", now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc))
    assert result["success"] == 2 and result["failed"] == 1
    assert loader.repo.panel_calls == 1 and loader.repo.days == [DAY, DAY]


def test_dual_filters_r2_and_tilt_after_execution_checks():
    data = panel()
    data.regimes[20]["score"] = 60
    data.trends[40][B]["trend_score"] = 70
    state, ledger = step(DUAL, data)
    assert [(c["code"], c["score"]) for c in ledger["plan"]["candidates"]] == [(A, 73.5), (B, 71.5)]
    tomorrow = panel(date(2026, 12, 16))
    filled, ledger = step(DUAL, tomorrow, state)
    assert [f["amount"] for f in ledger["fills"]] == [650000, 350000]
    assert filled["cash"] == 0 and filled["positions"][A]["opened_date"] == "2026-12-16"
    tomorrow.features[B]["open"] = 120
    filled, ledger = step(DUAL, tomorrow, state)
    assert filled["cash"] == 500000 and ledger["blocked"][0]["code"] == B
    for key, value in (
        ("high", 119.7),
        ("previous_high", 100),
        ("median_amount", 1e8 - 1),
        ("low20", 101),
        ("history_count", 59),
    ):
        d = panel()
        d.features[A][key] = value
        assert [c["code"] for c in decide(DUAL, initial_state(), d)["candidates"]] == [B]
    data.trends[20][A]["volatility_quality"] = 39.99
    data.trends[40][B]["rs_score"] = 49.99
    assert not decide(DUAL, initial_state(), data)["candidates"]


@pytest.mark.parametrize("fast", [True, False])
def test_persisted_weak_counter_and_immediate_kill(fast):
    state, _ = step(DUAL, panel())
    d = panel(date(2026, 12, 16))
    d.etf_regime = "RISK_OFF" if fast else "NEUTRAL"
    state, ledger = step(DUAL, d, state)
    assert bool(ledger["plan"]["exits"][A]) == fast
    assert state["macro_bad"] == 1
    d = panel(date(2026, 12, 17))
    d.regimes[20]["score"] = 54
    state, ledger = step(DUAL, d, state)
    assert state["macro_bad"] == 2
    if fast:
        assert not state["positions"] and all(f["action"] == "SELL" for f in ledger["fills"])
    else:
        assert ledger["plan"]["exits"][A]
        d.regimes[20]["score"] = 55
        assert decide(DUAL, state, d)["macro_bad"] == 0


def test_park_groups_trailing_stop_and_preemption_before_next_open():
    data = bear(panel())
    assert len(PARK_GROUPS) == 6
    state, ledger = step(DUAL, data)
    assert [c["code"] for c in ledger["plan"]["candidates"]] == [c for c in ETFS if c != "515220.SH"]
    d = panel(date(2026, 12, 16))
    d.trends[20][B]["volatility_quality"] = 0
    state, ledger = step(DUAL, d, state)
    oldest = min(ETFS[:2])
    assert state["positions"][oldest]["stop"] == 87.5
    assert ledger["plan"]["exits"][oldest] == ["防御ETF让位给强势股票"]
    assert sum(map(bool, ledger["plan"]["exits"].values())) == 1
    tomorrow = panel(date(2026, 12, 17))
    _, ledger = step(DUAL, tomorrow, state)
    assert [(f["action"], f["leg"]) for f in ledger["fills"]] == [("SELL", "park"), ("BUY", "stock")]
    tomorrow.features[oldest]["open"] = np.nan
    blocked, ledger = step(DUAL, tomorrow, state)
    assert not ledger["fills"] and blocked["positions"][oldest]["pending_exit"]
    assert sum(map(bool, ledger["plan"]["exits"].values())) == 2
    state["positions"] = {"517520.SH": dict(leg="park", opened_date=DAY.isoformat())}
    assert all(r["code"] != "515220.SH" for r in decide(DUAL, state, data)["candidates"])
    data.rotation["517520.SH"]["overheated"] = True
    assert decide(DUAL, state, data)["exits"]["517520.SH"]


@pytest.mark.parametrize("spec,period", [(DUAL, 20), (ALL, 40)])
def test_force_specific_horizon_not_preempted_and_exit(spec, period):
    data = panel()
    data.etf_regime = "NEUTRAL"
    fund = ETFS[0]
    data.features[fund].update(previous_close=101, vol20=0.05)
    data.trends[60 - period][fund]["trend_score"] = 0
    state, ledger = step(spec, data)
    assert ledger["plan"]["candidates"][0]["score"] == pytest.approx(3)
    assert ledger["plan"]["candidates"][0]["leg"] == "force"
    d = panel(date(2026, 12, 16))
    state, ledger = step(spec, d, state)
    assert not ledger["plan"]["exits"][fund]
    assert ledger["fills"][0]["amount"] == 1e6 / spec.slots
    d.features[fund]["force"] = 0.1
    assert decide(spec, state, d)["exits"][fund]
    d.features[fund]["force"] = -1
    d.features[BENCH]["mom126"] = 0
    assert decide(spec, state, d)["exits"][fund]
    data.features[fund]["liquidity"] = 49999999
    assert bool(decide(spec, initial_state(), data)["candidates"]) == (spec == DUAL)


def test_all_market_five_slots_p60_gate_and_cash():
    d = panel()
    d.features[MAIN]["previous_high"] = 150
    d.trends[40][MAIN]["trend_score"] = 0
    state, ledger = step(ALL, d)
    assert ledger["plan"]["candidates"][0]["code"] == MAIN
    d.regimes[20]["score"] = 64.999
    assert not decide(ALL, initial_state(), d)["candidates"]
    d = panel(date(2026, 12, 16))
    state, ledger = step(ALL, d, state)
    assert len(state["positions"]) == 5 and {f["amount"] for f in ledger["fills"]} == {200000}
    d.regimes[20]["score"] = 59.99
    assert all(decide(ALL, state, d)["exits"].values())
    d.regimes[20]["score"] = 65
    d.etf_regime = "NEUTRAL"
    assert all(decide(ALL, state, d)["exits"].values())
    d = bear(panel(date(2026, 12, 17)))
    state, ledger = step(ALL, d, state)
    assert all(ledger["plan"]["exits"].values()) and not ledger["plan"]["candidates"]
    state, ledger = step(ALL, bear(panel(date(2026, 12, 18))), state)
    assert state["cash"] == 1e6 and not state["positions"]


def test_preemption_uses_open_date_and_accounts_for_atr_sells():
    state, _ = step(DUAL, bear(panel()))
    state, _ = step(DUAL, bear(panel(date(2026, 12, 16))), state)
    older, newer = ETFS[1], ETFS[0]
    state["positions"][older]["opened_date"] = DAY.isoformat()
    d = panel(date(2026, 12, 17))
    d.trends[40][B]["trend_score"] = 59
    _, ledger = step(DUAL, d, state)
    assert ledger["plan"]["exits"] == {older: ["防御ETF让位给强势股票"], newer: []}
    d.features[newer]["close"] = 87
    _, ledger = step(DUAL, d, state)
    assert ledger["plan"]["exits"] == {newer: ["收盘跌破此前ATR跟踪线"], older: []}


def test_prior_atr_line_and_donchian_or_one_free_slot():
    state, _ = step(DUAL, panel())
    d = panel(date(2026, 12, 16))
    d.features[A].update(atr=1, close=95)
    d.features[B]["low20"] = 101
    state, ledger = step(DUAL, d, state)
    assert not ledger["plan"]["exits"][A] and state["positions"][A]["stop"] == 97
    assert ledger["plan"]["exits"][B] == ["收盘跌破此前20日低点"]
    d = panel(date(2026, 12, 17))
    d.features[A]["close"] = 96
    d.prices[A]["2026-12-16"] = 95
    state, ledger = step(DUAL, d, state)
    assert ledger["plan"]["exits"][A] == ["收盘跌破此前ATR跟踪线"]
    assert ledger["fills"][0]["action"] == "SELL" and state["cash"] == 350000


def test_raw_origin_and_first_day_no_backfill(repository):
    loader = raw_loader()
    service = StockStrategyService(repository, loader, (DUAL, ALL), lock)
    result = service.run("CN", now=datetime(2026, 12, 14, 12, tzinfo=timezone.utc))
    assert result["results"] == [] and loader.repo.days == []
    assert repository.state(DUAL, "CN") is None and repository.state(ALL, "CN") is None
    for spec in (DUAL, ALL):
        assert definition(spec.key, "US") is None
        assert spec.observation_start == DAY
        assert spec.source_id("CN") in {"M4_A_4_2", "HIST_1020_CN2"}


def test_stock_daily_sql_stream_once_with_empty_formal_panels(repository):
    from sqlalchemy import insert
    from finance_analysis.database.models.stock import Instrument, StockDaily
    from finance_analysis.database.models.etf_rotation import ETFMarketRotationSnapshot
    from finance_analysis.database.models.trend_following import TrendFollowingSnapshot, TrendFollowingSummary

    with repository.db.get_session() as session:
        engine = session.get_bind()
    panels = (TrendFollowingSummary, TrendFollowingSnapshot, ETFMarketRotationSnapshot)
    for model in (Instrument, StockDaily, *panels):
        model.__table__.create(engine)
    frozen = raw_loader().freeze("CN")
    codes = [*frozen["stocks"], *frozen["etfs"], BENCH]
    start = get_trading_days_between("cn", DAY - timedelta(days=550), DAY)[-270]
    with engine.begin() as conn:
        for i, (code, rows) in enumerate(Bars().daily_groups(codes, start, DAY), 1):
            conn.execute(
                insert(Instrument.__table__).values(
                    id=i,
                    code=code,
                    native_code=code.split(".")[0],
                    name="样本",
                    market="CN",
                    currency="CNY",
                    instrument_type="STOCK" if code in STOCKS else "ETF",
                    source="test",
                )
            )
            conn.execute(
                insert(StockDaily.__table__),
                [dict(r, id=i * 1000 + j, instrument_id=i, data_source="test") for j, r in enumerate(rows)],
            )
    statements = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    loader = InputLoader(repository=repository, resolver=SimpleNamespace())
    loader.freeze = lambda market: frozen
    service = StockStrategyService(repository, loader, (DUAL, ALL), lock)
    result = service.run("CN", now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc))
    assert result["success"] == 2, result
    assert sum("JOIN stock_daily" in s for s in statements) == 1
    assert not any(model.__tablename__ in s for model in panels for s in statements)
    for spec in (DUAL, ALL):
        plan = repository.state(spec, "CN")["payload"]["plan"]
        assert plan["market"]["stock_on"] and plan["candidates"][0]["code"] == A


def test_observed_scores_survive_a_gap_but_exclude_today_suspension():
    loader = raw_loader()
    data = loader.load_daily("CN", DAY, loader.freeze("CN"), raw_db=True)
    sessions = get_trading_days_between("cn", DAY - timedelta(days=550), DAY)[-270:]
    _, rows = next(Bars().daily_groups([A], sessions[0], DAY))
    # One missing session ten days ago, plus a wider recent range to test the actual TR denominator.
    del rows[-11]
    for row in rows[-5:]:
        row.update(high=row["close"] + 1.2, low=row["close"] - 1.2)
    f = data.features[A] = indicators(rows, sessions, raw_db=True)
    expected = indicators(rows, [r["date"] for r in rows], raw_db=True)
    assert f["valid"] and f["history_count"] == 269
    assert f["median_amount"] == pytest.approx(np.median([r["close"] * r["volume"] for r in rows[-20:]]))
    tr = [max(r["high"], prev["close"]) - min(r["low"], prev["close"]) for prev, r in zip(rows[-21:-1], rows[-20:])]
    ratio = np.mean(tr[-5:]) / np.mean(tr)
    assert f["volatility_quality"] == pytest.approx(100 * np.exp(-0.5 * ((ratio - 1.1) / 0.8) ** 2))
    assert 0 < f["volatility_quality"] < 100
    assert all(np.isnan(f[k]) for k in ("ma200", "low20", "ema50", "atr", "liquidity"))
    assert "slope20" not in f  # Do not leak observed scores into the legacy calendar window.
    scored = raw_inputs(data)
    data.features[A] = expected
    reference = raw_inputs(data)
    for period in (20, 40, 60):
        assert scored.trends[period][A] == pytest.approx(reference.trends[period][A])
    assert scored.regimes[20]["ready"] == 3
    data.features[A] = indicators(rows[:-1], sessions, raw_db=True)
    stale = raw_inputs(data)
    assert stale.regimes[20]["ready"] == 2
    assert all(A not in stale.trends[n] for n in (20, 40, 60))


def test_all_market_v_bottom_stock_gate_independent_of_benchmark():
    d = panel()
    d.features[BENCH].update(ma200=110, mom126=-0.1)
    d.features[ETFS[0]]["previous_close"] = 101
    state, ledger = step(ALL, d)
    plan = ledger["plan"]
    assert plan["market"]["stock_on"] and not plan["market"]["force_on"]
    assert not plan["market"]["cash_only"] and {c["leg"] for c in plan["candidates"]} == {"stock"}
    d = panel(date(2026, 12, 16))
    d.features[BENCH]["ma200"] = 100
    d.regimes[20]["score"] = 60
    state, ledger = step(ALL, d, state)
    assert len(state["positions"]) == 5
    assert ledger["plan"]["market"]["cash_only"] and not any(ledger["plan"]["exits"].values())
    d.etf_regime = "RISK_OFF"
    assert all(r == ["ETF非RISK_ON或市场分20低于60"] for r in decide(ALL, state, d)["exits"].values())


@pytest.mark.parametrize("trigger", ["rule", "pending", "atr"])
def test_park_replacement_is_conditional_on_actual_open_sale(trigger, monkeypatch):
    old, replacement = "517520.SH", "515220.SH"
    first = bear(panel())
    first.etfs = (old,)
    state, _ = step(DUAL, first)
    second = bear(panel(date(2026, 12, 16)))
    second.etfs = (old, replacement, ETFS[-1])
    if trigger == "pending":
        second.etfs = (old,)
    if trigger in ("rule", "pending"):
        second.rotation[old]["overheated"] = True
    elif trigger == "atr":
        second.features[old]["close"] = 86
    state, _ = step(DUAL, second, state)
    tomorrow = bear(panel(date(2026, 12, 17)))
    if trigger == "pending":
        tomorrow.etfs = (old, replacement, ETFS[-1])
        tomorrow.features[old]["open"] = np.nan
        state, _ = step(DUAL, tomorrow, state)
        tomorrow = bear(panel(date(2026, 12, 18)))
    elif trigger == "atr":
        tomorrow.prices[old]["2026-12-16"] = 86
    assert [c["code"] for c in state["plan"]["candidates"]] == [replacement, ETFS[-1]]
    sold, ledger = step(DUAL, tomorrow, state)
    assert set(sold["positions"]) == {replacement, ETFS[-1]}
    assert [f["action"] for f in ledger["fills"]] == ["SELL", "BUY", "BUY"]
    if trigger == "rule":
        # ETF bars carry no explicit exchange limits. Exercise the resolver with a supplied band.
        from finance_analysis.market_review import price_limits

        resolve = price_limits.resolve_price_limit_rule

        def exchange_limits(**kwargs):
            if kwargs["code"] == old:
                kwargs.update(explicit_limit_up=110, explicit_limit_down=90)
            return resolve(**kwargs)

        monkeypatch.setattr(price_limits, "resolve_price_limit_rule", exchange_limits)
        tomorrow.features[old].update(open=90, previous_close=100)
    else:
        tomorrow.features[old]["open"] = np.nan
    blocked, ledger = step(DUAL, tomorrow, state)
    assert set(blocked["positions"]) == {old, ETFS[-1]}
    assert [(b["action"], b["code"]) for b in ledger["blocked"]] == [("SELL", old), ("BUY", replacement)]
    assert blocked["positions"][old]["pending_exit"]


def test_open_rechecks_selected_park_groups_and_keeps_scanning():
    d = bear(panel())
    state, _ = step(DUAL, d)
    items = {row["code"]: row for row in state["plan"]["candidates"]}
    resource = items["517520.SH"]
    state["plan"]["candidates"] = [resource, dict(resource, code="515220.SH"), items[ETFS[0]]]
    filled, ledger = step(DUAL, bear(panel(date(2026, 12, 16))), state)
    assert set(filled["positions"]) == {"517520.SH", ETFS[0]}
    assert ledger["blocked"][0]["code"] == "515220.SH"


def test_large_cross_section_caps_ranked_stocks_and_funds_separately():
    d = panel()
    d.stocks = tuple(f"600{i:03d}.SH" for i in range(52))
    d.etfs = tuple(f"510{i:03d}.SH" for i in range(13))
    for i, code in enumerate(d.stocks):
        d.features[code] = dict(d.features[A])
        d.instruments[code] = dict(name="股票", type="STOCK")
        d.trends[60][code] = dict(trend_score=60 + i / 2, rs_score=55)
    for i, code in enumerate(d.etfs):
        d.features[code] = dict(d.features[ETFS[0]], previous_close=101, mom126=0.1 + i / 100)
        d.instruments[code] = dict(name="基金", type="ETF")
        d.trends[40][code] = dict(trend_score=60, rs_score=50)
    state, ledger = step(ALL, d)
    plan = state["plan"]
    assert plan == ledger["plan"]
    assert plan["market"]["stock_candidates_total"] == 52
    assert plan["market"]["fund_candidates_total"] == 13
    assert [c["code"] for c in plan["candidates"]] == list(d.stocks[::-1][:40] + d.etfs[::-1][:10])


def test_default_roster_advances_four_new_cn_accounts(repository):
    loader = raw_loader()
    loader.repo.turnover = 2e8
    service = StockStrategyService(repository, loader, lock_factory=lock)
    result = service.run("CN", now=datetime(2026, 12, 28, 12, tzinfo=timezone.utc))
    assert result["success"] == 4, result
    assert repository.state(ALL, "CN") is None
    assert repository.state(definition(ALL.key, "CN"), "CN")["last_date"] == date(2026, 12, 28)
    assert repository.state(DUAL, "CN") is None
    assert loader.repo.panel_calls == 0
    with pytest.raises(ValueError, match="未知策略"):
        service.run("CN", DUAL.key)
