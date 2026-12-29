from datetime import date, timedelta

import pytest

from finance_analysis.style_ratios.catalog import PRESETS, definition
from finance_analysis.style_ratios.evaluation import (
    FEE,
    compare,
    evaluate,
    metrics,
    simulate,
)
from finance_analysis.style_ratios.indicators import bounds, indicators
from finance_analysis.style_ratios.signals import signals

CFG = definition("CN", "159915.SZ", "515080.SH", "测试", "个人", "staged", 0.4, 0.7, 5, 0.6)


def raw(seq):
    return [dict(day=str(date(2023, 1, 1) + timedelta(days=i)), ratio=v) for i, v in enumerate(seq)]


def test_only_etfs_and_normalized():
    assert len(PRESETS) == 20
    assert all(p["signals"] == p["proxies"] and len(p["signals"]) == 2 for p in PRESETS.values())
    assert all(c.endswith(".US") for p in PRESETS.values() if p["market"] == "US" for c in p["signals"])
    rows = indicators([1, 2, 3], {1: 1450, 2: 1595, 3: 0}, {1: 5600, 2: 5600, 3: 1})
    assert rows[0]["raw"] == pytest.approx(0.25892857)
    assert rows[0]["ratio"] == 1 and rows[1]["ratio"] == pytest.approx(1.1)
    assert rows[2]["ratio"] is None
    assert not any(p["lower"] for p in PRESETS.values())


def test_strict_raw_precision_and_reset():
    rows, events = signals(raw([0.39, 0.38, 0.4, 0.39, 0.39]), "fixed", CFG)
    assert rows[-1]["progress"] == 2 and not events
    assert rows[-1]["distance_pct"] == pytest.approx(0.4 / 0.39 - 1)
    assert signals(raw([0.39996] * 5), "fixed", CFG)[0][-1]["stage"] == "待执行"
    assert signals(raw([0.39] * 4 + [None, 0.39]), "fixed", CFG)[0][-1]["progress"] == 1


def test_next_session_cost_and_no_repeat():
    seq = [0.3] * 9 + [0.8] * 6
    days = ["2026-09-23", "2026-09-24", "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-09"]
    days.extend(f"2026-10-{d}" for d in [12, 13, 14, 15, 16, 19, 20, 21, 22])
    points = raw(seq)
    for i, d in enumerate(days):
        points[i]["day"] = d
    rows, events = signals(points, "fixed", CFG)
    assert [e["action"] for e in events] == ["A", "B"]
    prices = {r["day"]: (1 if i < 5 else 2, 1) for i, r in enumerate(rows)}
    result = simulate(rows, events, prices, "fixed")
    assert events[0]["executed"] == days[5]
    assert rows[4]["weights"] == [0.5, 0.5, 0]
    assert rows[5]["nav"] == pytest.approx(1 + 0.5 * (1 - FEE) / (1 + FEE))
    assert rows[-1]["nav"] == pytest.approx(rows[5]["nav"] * (1 - FEE) / (1 + FEE))
    assert result["cycles"] == 1
    rows, events = signals(points[:5], "fixed", CFG, days[5])
    simulate(rows, events, prices, "fixed")
    assert events[0]["executed"] is None and events[0]["planned"] == days[5]
    rows, events = signals(points, "fixed", CFG)
    del prices[days[5]]
    simulate(rows, events, prices, "fixed")
    assert events[0]["executed"] is None and rows[5]["nav"] is None


def test_dynamic_windows_no_lookahead():
    a = {i: 1.0 for i in range(1300)}
    b = a.copy()
    a[120] = 2
    data = indicators(range(1300), a, b)
    assert bounds(data[120], "trend", CFG) == (0.98, 1.02)
    assert data[251]["rank1"] is None and data[252]["rank1"] == 251 / 252
    assert data[1260]["rank5"] == 1259 / 1260 and data[755]["rank3"] is None
    a[1299] = 1e6
    assert indicators(range(1300), a, b)[:-1] == data[:-1]
    a.pop(100)
    b.pop(100)
    b.pop(103)
    data = indicators(range(1300), a, b)
    assert data[100]["ratio"] is data[103]["ratio"] is data[355]["p20"] is None
    assert data[356]["p20"] == 1


def test_staged_budget_same_confirmation_and_reentry():
    rows, events = signals(raw([0.3] * 510 + [0.9] * 10 + [0.55] * 6 + [0.39] * 6), "staged", CFG)
    assert [e["action"] for e in events] == ["start", "stop", "half", "B", "start"]
    assert events[1]["planned"] == events[2]["day"]
    stats = simulate(rows, events, {r["day"]: (1.0, 1.0) for r in rows}, "staged")
    assert stats["buys"] == 501 and stats["cycles"] == 1 and stats["open_cycle"]
    assert min(r["weights"][2] for r in rows) >= 0
    assert rows[509]["weights"] == pytest.approx([1, 0, 0])
    assert rows[517]["weights"][0] == pytest.approx(1 / (2 - FEE))
    assert rows[525]["weights"] == [0, 1, 0]
    assert rows[5]["nav"] == pytest.approx(499 / 500 + 1 / 500 / (1 + FEE))
    rows, events = signals(raw([0.39] * 5 + [0.5] * 10 + [0.61] * 10 + [0.3] * 20), "staged", CFG)
    stats = simulate(rows, events, {r["day"]: (1.0, 1.0) for r in rows}, "staged")
    assert stats["buys"] == 15 and stats["cycles"] == 0


@pytest.mark.parametrize(("action", "sign"), [("A", 1), ("B", -1)])
def test_horizons_and_missing(action, sign):
    days = list(range(62))
    prices = {0: (1, 1), 1: (100, 100), 21: (110, 104), 61: (82, 90)}
    events = [dict(action=action, executed=1, status="已模拟"), dict(action="stop")]
    groups = evaluate(events, days, prices)
    x = events[0]["outcomes"]
    assert x[0]["excess"] == pytest.approx(0.06 * sign)
    assert x[1]["status"] == "均亏损" and x[2]["status"] == "未到期" and x[2]["a"] is None
    assert sum(g["count"] for g in groups) == 2 and not events[1]["outcomes"]
    del prices[21]
    evaluate(events, days, prices)
    assert events[0]["outcomes"][0]["status"] == "缺目标日"
    events[0]["executed"] = None
    evaluate(events, days, prices)
    assert events[0]["outcomes"][0]["status"] == "缺基准"


def test_shared_start_warmup_and_gap():
    days = [date(2021, 1, 1) + timedelta(days=i) for i in range(300)]
    points = indicators(days, dict.fromkeys(days, 1.0), dict.fromkeys(days, 1.0))
    prices = {str(d): (1, 1) for d in days}
    prices[str(days[-1])] = (2, 1)
    result = compare(points, prices, CFG)
    assert result["warmup"] == 252 and len(result["sensitivity"]) == 3
    assert all(row["curve"][0] == 1 for row in result["rows"])
    assert result["rows"][-1]["weights"] == pytest.approx([2 / 3, 1 / 3, 0])
    assert result["rows"][-1]["total"] == 0.5
    prices.pop(str(days[-2]))
    assert all(row["annual"] is None for row in compare(points, prices, CFG)["rows"])
    result = metrics([dict(day=str(d), nav=v) for d, v in zip(days, [1, 2, 1.2, 1.4])], "x", {}, False)
    assert result["drawdown"] == pytest.approx(-0.4)
    assert result["peak"] == str(days[1]) and result["trough"] == str(days[2])


def test_missed_installment_never_moves_to_another_day():
    rows, events = signals(raw([0.3] * 7 + [None, 0.3]), "staged", CFG)
    stats = simulate(rows, events, {r["day"]: (1.0, 1.0) for r in rows if r["ratio"]}, "staged")
    assert stats["buys"] == 2
    assert rows[-1]["stage"] == "缺数" and not rows[-1]["weights"]


def test_small_dividend_and_longer_retention(monkeypatch):
    from types import SimpleNamespace

    from finance_analysis.tasks.celery.jobs.market_data_sync import service as sync

    days = [date(2026, 12, d) for d in (21, 22, 23)]
    repo = SimpleNamespace(
        daily_closes=lambda *_: dict.fromkeys(days, 100), earliest_daily_date=lambda _: date(2015, 1, 2)
    )
    service = sync.MarketDataSyncService(
        "US", stock_repository=repo, universe_resolver=object(), market_data_service=object()
    )
    fund = SimpleNamespace(id=2, code="QQQ.US")
    bars = [SimpleNamespace(trade_date=d, close=99.9) for d in days]
    assert service._has_adjustment_scale_change(fund, bars)
    assert not service._has_adjustment_scale_change(SimpleNamespace(id=1, code="XYZ.US"), bars)
    monkeypatch.setattr(sync, "get_completed_trading_days", lambda *_: [days[-1]])
    monkeypatch.setattr(sync, "get_trading_days_between", lambda m, s, e: [s, e])
    assert service._extended_days([fund])[0] == date(2015, 1, 2)
