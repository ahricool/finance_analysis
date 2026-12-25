"""Signal-specific delivery, including the real notification transaction and Redis consumer."""
import asyncio
import json
from datetime import timedelta
from unittest.mock import Mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference as Preference
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.repositories import opportunity_alert as preferences
from finance_analysis.intraday_options import opportunity_alert
from finance_analysis.notification.routing import TelegramTopic
from tests.intraday_options.test_opportunity_tracking import START, bar, signal
from tests.market_stream.fakes import FakeRedis


def database():
    db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for table in (Preference, Notification, Instrument, FuturesContract):
        table.__table__.create(db)
    with Session(db) as session, session.begin():
        session.add(Instrument(code="AAPL.US", native_code="AAPL", market="US", currency="USD",
                               instrument_type="STOCK", name="苹果", source="fixture"))
        session.add(FuturesContract(symbol="AAPLUSDT", category="EQUITY", underlying_symbol="AAPL.US"))
        session.add(Preference(symbol="AAPL.US", kind_enabled_at={"box_retest": None, "box_breakout": None}))
        session.add(Preference(symbol="AAPLUSDT", kind_enabled_at={"box_retest": None}))
    return db


def sample():
    signals = [signal(), signal("box_retest", status="extended"), signal("trend_recovery", direction="bearish")]
    return dict(bar(1, signals), price=100.25, change_pct=-1.25,
                structure={"kind": "breakout_up", "phase": "confirmed"},
                summary={"score": 72, "direction": "bullish", "state": "continuing"},
                windows=[dict(minutes=n, direction=1, score=n + 30, data_status="ready") for n in (5, 15, 30, 60)])


def test_same_close_filters_before_tracking_and_dispatches_each_symbol_once(monkeypatch):
    db = database()
    now = START + timedelta(minutes=1, seconds=2)
    service = Mock()
    monkeypatch.setattr(opportunity_alert, "get_notification_service", lambda: service)

    def record(rows, at):
        with Session(db) as session, session.begin():
            return preferences.record_batch(session, rows, at)

    monkeypatch.setattr(opportunity_alert, "record_observations", record)

    async def run():
        redis, pending = FakeRedis(), asyncio.Queue()
        for _ in range(2):
            for symbol in ("AAPL.US", "AAPLUSDT", "OFF.US"):
                data = dict(sample(), contract=symbol == "AAPLUSDT")
                await opportunity_alert.queue_observation(redis, symbol, data, now, now)
            await opportunity_alert.dispatch_minute(redis, now, pending)
        assert pending.qsize() == 2
        with Session(db) as session:
            assert len(session.scalars(select(Notification)).all()) == 2
            while not pending.empty():
                message = pending.get_nowait()
                assert session.get(Notification, message[0]).content == message[2]
                opportunity_alert.push(message)

    asyncio.run(run())
    calls = service.push_existing.call_args_list
    assert len(calls) == 2
    assert all(call.kwargs["topic"] == TelegramTopic.OPPORTUNITIES for call in calls)
    assert len({call.kwargs["dedup_key"] for call in calls}) == 2
    stock, contract = [call.args[0] for call in calls]
    assert "AAPL.US - 苹果" in stock and "AAPLUSDT" not in stock
    assert "AAPLUSDT（AAPL.US - 苹果）" in contract
    assert "箱体突破 · 偏多 · 首次确认" in stock and "箱体突破" not in contract
    assert "当日涨跌幅 -1.25%" in stock and "24h涨跌幅 -1.25%" in contract
    for body in (stock, contract):
        assert "顺势回撤恢复" not in body and "多空冲突" not in body
        assert "当前形态 箱体向上突破" in body and "突破位回测 · 偏多 · 首次延伸" in body
        assert "最新价 100.25" in body and "趋势质量 72分 · 偏多 · 趋势持续" in body
        assert all(f"{n}m ↑{n + 30}分" in body for n in (5, 15, 30, 60))
        assert "参考价 100 · 保护位 99" in body


def test_no_digest_no_retroactive_alert_and_no_notification_for_protection_alone(monkeypatch):
    db = database()
    with Session(db) as session, session.begin():
        now = START + timedelta(minutes=1, seconds=3)
        monkeypatch.setattr(preferences, "utc_now", lambda: now)
        preferences.set_kind(session, "AAPLUSDT", "box_breakout", True)

        def record(data, at=now):
            return preferences.record_batch(session, {"AAPLUSDT": json.dumps(data)}, at)

        assert not record(bar(1, [signal()]))
        assert not record(bar(1, [signal("trend_recovery")]))
        assert len(record(bar(2, [signal()]), START + timedelta(minutes=2))) == 1
        assert not record(bar(3, low=98), START + timedelta(minutes=3))
        assert preferences.tracking_views(session)["AAPLUSDT"]["exit"]["reason"] == "触及保护位"
        assert not record(bar(15), START + timedelta(minutes=15))
        assert len(session.scalars(select(Notification)).all()) == 1


def test_contract_collector_preserves_ticker_and_uses_only_closed_minutes(monkeypatch):
    from datetime import datetime

    from finance_analysis.contracts import service as contracts
    from tests.intraday_options.test_structure import oscillation, prices

    bars = prices(oscillation() + [101.3, 101.4, 90])
    now = bars[-1].bar_time + timedelta(seconds=2)
    stamp = int(now.timestamp() * 1000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(contracts, "now_ms", lambda: stamp)
    monkeypatch.setattr(contracts, "datetime", Clock)

    async def run():
        redis = FakeRedis()
        collector = contracts.ContractCollector(redis, None)
        symbol = "AAPLUSDT"
        collector.minutes[symbol] = {}
        for b in bars:
            row = dict(timestamp=int(b.bar_time.timestamp() * 1000), closed=b is not bars[-1],
                       open=float(b.open), high=float(b.high), low=float(b.low), close=float(b.close),
                       volume=b.volume, turnover=0)
            collector.update_minute(symbol, row, stamp)
        await collector.flush()
        assert symbol in collector.awaiting_quote
        key = opportunity_alert.minute_key(stamp // 60_000)
        assert not json.loads(next(iter((await redis.hgetall(key)).values())))["signals"]
        await redis.hdel(key, *await redis.hgetall(key))
        collector.accept_event(dict(s=symbol, e="24hrTicker", E=stamp, c="101.55", P="2.25", q="20"), {symbol}, stamp)
        await collector.flush()
        items = await redis.hgetall(opportunity_alert.minute_key(stamp // 60_000))
        assert len(items) == 1
        data = json.loads(next(iter(items.values())))
        assert data["contract"] and data["price"] == 101.55 and data["change_pct"] == 2.25
        assert data["candles"][-1][-1] == 101.4
        assert data["signals"] and data["at"] == bars[-1].bar_time.isoformat()
        assert len(data["windows"]) == 4

    asyncio.run(run())


def test_late_stock_quote_can_only_restore_signals_before_the_next_close(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from finance_analysis.market_stream import service as stream
    from tests.intraday_options.test_rolling_analysis import quote

    async def check():
        for seconds in [3, 60]:
            redis = FakeRedis()
            now = START + timedelta(minutes=1)
            monkeypatch.setattr(stream, "utc_now", lambda: now)
            owner = SimpleNamespace(quotes={}, awaiting_quote={}, repository=SimpleNamespace(redis=redis),
                                    lease_lost=False)
            await stream._queue_stock_alert(owner, "SPY.US", sample())
            waiting = owner.awaiting_quote["SPY.US"]
            now += timedelta(seconds=seconds)
            owner.quotes["SPY.US"] = quote(now)
            if seconds < 60:
                redis.fail_execute = True
                with pytest.raises(RuntimeError, match="redis unavailable"):
                    await stream._queue_stock_alert(owner, "SPY.US", waiting, retry=True)
                waiting = owner.awaiting_quote["SPY.US"]
            await stream._queue_stock_alert(owner, "SPY.US", waiting, retry=True)
            assert not owner.awaiting_quote
            signals = [json.loads(row) for bucket in redis.hashes.values() for row in bucket.values()
                       if json.loads(row)["signals"]]
            assert len(signals) == int(seconds < 60)
            if signals:
                assert signals[0]["price"] == 100.5

    asyncio.run(check())


def test_contract_collector_prunes_unsubscribed_alerts_and_ignores_zero_vol_flat_bars(monkeypatch):
    from datetime import datetime

    from finance_analysis.contracts import service as contracts
    from finance_analysis.contracts.analysis import summarize
    from finance_analysis.intraday_options.alert_window import contract_minutes
    from tests.intraday_options.test_structure import oscillation, prices

    bars = prices(oscillation() + [101.3, 101.4])
    now = bars[-1].bar_time + timedelta(minutes=1, seconds=2)
    stamp = int(now.timestamp() * 1000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(contracts, "now_ms", lambda: stamp)
    monkeypatch.setattr(contracts, "datetime", Clock)

    async def run():
        redis = FakeRedis()
        collector = contracts.ContractCollector(redis, None, alert_symbols_loader=lambda: {"SUBUSDT"})
        await collector.refresh_alert_symbols()
        for symbol in ("SUBUSDT", "UNSUBUSDT"):
            collector.minutes[symbol] = {}
            for b in bars:
                row = dict(
                    timestamp=int(b.bar_time.timestamp() * 1000),
                    closed=True,
                    open=float(b.open),
                    high=float(b.high),
                    low=float(b.low),
                    close=float(b.close),
                    volume=b.volume,
                    turnover=0,
                )
                collector.update_minute(symbol, row, stamp)
            collector.quotes[symbol] = dict(price=101.4, change_pct=1.0, timestamp=stamp)
        await collector.flush()
        items = await redis.hgetall(opportunity_alert.minute_key(stamp // 60_000))
        assert {k.rsplit("|", 1)[-1] for k in items} == {"SUBUSDT"}
        payload = json.loads(next(iter(items.values())))
        assert payload["signals"]
        assert all("breakout_alert_score" not in s for s in payload["signals"])

    asyncio.run(run())

    # Zero-volume flat candles must be excluded from contract_minutes and marked non-observed.
    flat_rows = [
        dict(
            timestamp=int(b.bar_time.timestamp() * 1000),
            closed=True,
            open=100.0,
            high=100.0,
            low=100.0,
            close=100.0,
            volume=0.0,
            turnover=0.0,
        )
        for b in bars
    ]
    assert contract_minutes(flat_rows, stamp) == []
    summary = summarize("FLATUSDT", flat_rows, stamp, include_alerts=True)
    assert summary["alert_observation"] is None


def test_record_batch_isolates_corrupt_symbol_and_collector_isolates_bad_analysis(monkeypatch):
    from datetime import datetime
    from finance_analysis.contracts import service as contracts

    # 1. Corrupt JSON for one symbol must not block or roll back another symbol in record_batch.
    db = database()
    now = START + timedelta(minutes=1, seconds=2)
    with Session(db) as session, session.begin():
        rows = {
            "AAPL.US": "{not-valid-json",
            "AAPLUSDT": json.dumps(dict(sample(), contract=True)),
        }
        msgs = preferences.record_batch(session, rows, now)
        assert len(msgs) == 1
        assert "AAPLUSDT" in msgs[0][1]

    # 2. A failing summarize() for one contract must not crash flush() or drop sibling symbols.
    stamp = int(now.timestamp() * 1000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(contracts, "now_ms", lambda: stamp)
    monkeypatch.setattr(contracts, "datetime", Clock)
    monkeypatch.setattr(
        contracts,
        "summarize",
        lambda sym, *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
        if sym == "BADUSDT"
        else {"as_of": stamp, "alert_observation": None},
    )

    async def run_flush():
        redis = FakeRedis()
        collector = contracts.ContractCollector(redis, None)
        collector.minutes["BADUSDT"] = {}
        collector.minutes["OKUSDT"] = {}
        collector.dirty.update({("BADUSDT", "analysis"), ("OKUSDT", "analysis")})
        await collector.flush()
        assert await redis.get(contracts.key("OKUSDT", "analysis")) is not None
        assert await redis.get(contracts.key("BADUSDT", "analysis")) is None

    asyncio.run(run_flush())


