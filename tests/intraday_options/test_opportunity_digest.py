from datetime import UTC, datetime, timedelta
from decimal import Decimal
import asyncio
import json

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from finance_analysis.contracts import service as contracts
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference as Preference
from finance_analysis.database.repositories import opportunity_alert as preferences
from finance_analysis.database.repositories import intraday_simulation
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.intraday_options import opportunity_alert, runtime
from finance_analysis.integrations.market_data.realtime_state.models import CandleState
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.intraday_options.opportunity_report import render_digest
from finance_analysis.intraday_options.config import VERSION
from tests.market_stream.fakes import FakeRedis

BOUNDARY = datetime(2026, 11, 30, 12, 15, tzinfo=UTC)
NOW = BOUNDARY + timedelta(seconds=20)
NAMES = {"QQQ.US": "纳指100 ETF", "AAPL.US": "苹果"}


def option_row(boundary=BOUNDARY):
    return {
        "source": "options", "symbol": "QQQ.US", "last_price": 631.25, "change_pct": 0.72,
        "quote_status": "ready", "data_status": "ready", "opportunity_eligible": True,
        "result": {
            "version": VERSION, "as_of": boundary.isoformat(), "score": 72, "direction": "bullish",
            "state": "continuing",
            "windows": [{"minutes": n, "score": v, "direction": 1, "return_pct": move,
                         "data_status": "ready", "missing_bars": 0}
                        for n, v, move in [(5, 54, .12), (15, 78, .48), (30, 73, .65), (60, 69, .91)]],
            "structure": {"kind": "uptrend", "phase": "continuing"},
        },
        "ranked_opportunity": {"kind": "trend_recovery", "direction": "bullish", "quality_score": 86,
                               "trigger": 630.30, "invalidation": 628.50},
    }


def contract_row(boundary=BOUNDARY):
    stamp = int(boundary.timestamp() * 1000)
    return {
        "source": "contract", "symbol": "BTCUSDT", "category": "COIN", "observed_at": NOW,
        "quote": {"price": 84251.2, "change_pct": -1.25, "timestamp": stamp},
        "analysis": {
            "as_of": stamp, "score": 65, "direction": "bearish", "state": "pullback",
            "windows": {str(n): {"score": v, "direction": -1, "returnPct": move,
                                 "dataStatus": "ready", "missingBars": 0}
                        for n, v, move in [(5, 44, -.12), (15, 71, -.55), (30, 70, -.86), (60, 61, -1.12)]},
            "structure": {"kind": "downtrend", "phase": "pullback"},
            "trend_1m": {"state": "below", "streak": 12},
            "pattern_1m": {"status": "active", "signal": {"pattern_name": "空头趋势延续"}},
            "opportunity": None,
        },
        "list_metrics": {key: {"value": value, "timestamp": stamp} for key, value in
                         {"price_change": -.0112, "oi_change": .018, "buy_share": .43, "account_ratio": 1.12}.items()},
    }


def test_render_summary_matches_tables_and_labels_partial_or_old_windows():
    old = {**option_row(BOUNDARY - timedelta(minutes=1)), "symbol": "AAPL.US"}
    text = render_digest(BOUNDARY, [option_row(), contract_row(), old], NAMES, {})
    assert "偏多 1" in text and "偏空 1" in text and "数据不足/延迟 1" in text
    assert "QQQ.US - 纳指100 ETF +0.48%" in text and "BTCUSDT -0.55%" in text
    assert "15m ↑78分 +0.48%" in text and "15m ↓71分 -0.55%" in text
    assert "顺势回撤恢复 · 偏多 86分" in text and "触发 630.3 · 失效 628.5" in text
    assert "趋势持续 空12" in text and "1h 主动买入 43.00% · 账户多空比 1.12倍" in text
    assert "分钟行情截至" in text and "近15分钟趋势" in text
    assert "AAPL.US - 苹果" in text
    assert text.count("顺势回撤恢复 · 偏多 86分") == 1


def test_contract_details_sort_by_overall_trend_score_then_symbol_with_missing_last():
    rows = []
    for symbol, score in [("XRPUSDT", 85), ("ADAUSDT", None), ("DOGEUSDT", 0), ("SOLUSDT", 85)]:
        row = contract_row()
        row["symbol"] = symbol
        row["analysis"]["score"] = score
        rows.append(row)
    text = render_digest(BOUNDARY, rows, {}, {})
    headings = [line for line in text.splitlines() if line.endswith(" · 加密货币")]
    assert headings == [f"**{symbol}** · 加密货币" for symbol in ("SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT")]


def test_one_shared_commit_retry_and_switch_filtering(monkeypatch):
    engine = create_engine("sqlite://")
    for table in (Preference, Notification):
        table.__table__.create(engine)
    monkeypatch.setattr(InstrumentRepository, "names_in_session", lambda session, codes: NAMES)
    rows = {r["symbol"]: r for r in [option_row(), contract_row()]}
    rows["OFF.US"] = {**option_row(), "symbol": "OFF.US"}
    rows["LATE.US"] = {**option_row(), "symbol": "LATE.US"}
    with Session(engine) as session, session.begin():
        session.add_all([Preference(symbol="QQQ.US"), Preference(symbol="BTCUSDT", enabled_at=BOUNDARY),
                         Preference(symbol="LATE.US", enabled_at=NOW)])
    with Session(engine) as session:
        msg = preferences.record_digest(session, BOUNDARY, rows)
        assert "QQQ.US" in msg[2] and "BTCUSDT" in msg[2]
        assert "OFF.US" not in msg[2] and "LATE.US" not in msg[2]
        session.rollback()
    with Session(engine) as session, session.begin():
        msg = preferences.record_digest(session, BOUNDARY, rows)
        assert msg is not None
    with Session(engine) as session, session.begin():
        assert preferences.record_digest(session, BOUNDARY, rows) is None
        assert len(session.scalars(select(Notification)).all()) == 1
        preferences.set_enabled(session, "BTCUSDT", False)
        later = preferences.record_digest(session, BOUNDARY + timedelta(minutes=15), rows)
        assert "BTCUSDT" not in later[2] and "LATE.US" in later[2]
        preferences.set_enabled(session, "QQQ.US", False)
        preferences.set_enabled(session, "LATE.US", False)
        assert preferences.record_digest(session, BOUNDARY + timedelta(minutes=30), rows) is None


def test_quarter_boundary_waits_for_close_and_does_not_backfill():
    assert opportunity_alert.due_boundary(BOUNDARY - timedelta(seconds=1)) is None
    assert opportunity_alert.due_boundary(BOUNDARY) is None
    assert opportunity_alert.due_boundary(NOW) == BOUNDARY
    assert opportunity_alert.due_boundary(BOUNDARY + timedelta(seconds=59)) == BOUNDARY
    assert opportunity_alert.due_boundary(BOUNDARY + timedelta(minutes=1)) is None
    assert opportunity_alert.due_boundary(NOW + timedelta(minutes=15)) == BOUNDARY + timedelta(minutes=15)


def test_dispatch_reads_enabled_table_rows_and_fallback(monkeypatch):
    async def run():
        redis = FakeRedis()

        async def mget(keys):
            return [await redis.get(key) for key in keys]

        redis.mget = mget
        row = option_row()
        result = row["result"]
        result["opportunities"] = {"primary": None, "branches": [], "reasons": [], "reference": False}
        await redis.set(runtime.result_key("QQQ.US"), json.dumps(result))
        contract = contract_row()
        await redis.set(contracts.key("BTCUSDT", "quote"), json.dumps(contract["quote"]))
        await redis.set(contracts.key("BTCUSDT", "analysis"), json.dumps(contract["analysis"]))
        bars = []
        for n in range(15):
            start = BOUNDARY - timedelta(minutes=15 - n)
            price = Decimal("100") + Decimal(n) / 10
            bars.append(CandleState(symbol="AAPL.US", bar_time=start, confirmed=True, trade_session="pre",
                                    received_at=start + timedelta(minutes=1), source="longbridge",
                                    open=price, high=price + Decimal(".1"), low=price,
                                    close=price + Decimal(".1"), volume=1000, turnover=None))
        await RealtimeStateRepository(redis).upsert_bars("AAPL.US", bars)
        captured = {}

        def save(boundary, rows):
            captured.update(rows)
            return "committed"

        monkeypatch.setattr(opportunity_alert, "enabled_symbols", lambda _: ["QQQ.US", "BTCUSDT", "AAPL.US"])
        monkeypatch.setattr(contracts.repository, "contracts", lambda: [
            {"symbol": "BTCUSDT", "category": "COIN"}, {"symbol": "OFFUSDT", "category": "COIN"},
        ])
        monkeypatch.setattr(contracts, "now_ms", lambda: int(NOW.timestamp() * 1000))
        monkeypatch.setattr(intraday_simulation, "load_universe_symbols", lambda: ("QQQ.US",))
        monkeypatch.setattr(opportunity_alert, "save_digest", save)
        assert await opportunity_alert.dispatch_digest(redis, BOUNDARY, NOW) == "committed"
        assert set(captured) == {"QQQ.US", "BTCUSDT", "AAPL.US"}
        assert captured["QQQ.US"]["result"]["score"] == 72
        assert captured["BTCUSDT"]["analysis"]["score"] == 65
        assert captured["AAPL.US"]["source"] == "stock"
        fallback = captured["AAPL.US"]["result"]
        assert fallback["as_of"] == BOUNDARY.isoformat()
        assert next(w for w in fallback["windows"] if w["minutes"] == 15)["data_status"] == "ready"
        monkeypatch.setattr(opportunity_alert, "enabled_symbols", lambda _: [])
        assert await opportunity_alert.dispatch_digest(redis, BOUNDARY, NOW) is None

    asyncio.run(run())
