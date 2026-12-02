from datetime import UTC, datetime, timedelta
import json

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference as Preference
from finance_analysis.database.repositories.opportunity_alert import record_batch, set_enabled, tracking_views
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.intraday_options.opportunity_tracking import alert_candidates, transition

START = datetime(2026, 11, 30, 12, tzinfo=UTC)


def at(n):
    return (START + timedelta(minutes=n)).isoformat()


def signal(kind="box_breakout", direction="bullish", minute=0, status="confirmed"):
    return dict(kind=kind, direction=direction, structure_id=f"{kind}:{direction}:{minute}", status=status,
                invalidation=99 if direction == "bullish" else 101, trigger=100, quality_score=83,
                breakout_alert_score=None, expires_at=at(minute + 10))


def bar(n, signals=(), direction="bullish", low=99.5, high=100.5, close=100):
    return dict(at=at(n), trend=direction, candles=[[at(n), low, high, close]], signals=list(signals))


def test_all_confirmations_and_first_extensions_including_secondary_and_low_scoring_breakouts():
    kinds = ["pivot_breakout", "midday_wave_breakout", "box_breakout", "box_retest", "trend_continuation",
             "trend_recovery"]
    branches = [dict(signal(kind), confirmed_at=at(0)) for kind in kinds]
    data = dict(reference=False, branches=branches, as_of=at(0), primary=branches[0])
    assert alert_candidates(data) == branches
    assert not alert_candidates({**data, "as_of": at(1)})
    extended = [dict(s, status="extended", extended_at=at(1)) for s in branches]
    assert alert_candidates({**data, "as_of": at(1), "branches": extended}) == extended
    assert not alert_candidates({**data, "reference": True})


@pytest.mark.parametrize("opening,new", [("bearish", "bullish"), ("bullish", "bearish"),
                                          ("bullish", "neutral"), ("bearish", "neutral")])
def test_direction_changes_end_tracking_even_after_shape_expiry(opening, new):
    state, _ = transition(None, bar(0, [signal(direction=opening)], opening))
    waiting, alert = transition(state, bar(11, direction=None))
    assert waiting["position"] and alert is None
    exited, alert = transition(waiting, bar(12, direction=new))
    assert exited["position"] is None and alert["exit"]["direction"] == opening
    assert transition(exited, bar(13, direction=new))[1] is None


@pytest.mark.parametrize("direction", ["bullish", "bearish"])
def test_ratchet_checks_old_stop_first_and_recovers_missed_candle(direction):
    sign = 1 if direction == "bullish" else -1
    state, _ = transition(None, bar(0, [signal(direction=direction)], direction))
    sample = bar(3, direction=direction)
    sample["candles"] = [[at(1), 99.5 if sign == 1 else 98, 102 if sign == 1 else 100.5, 100 + 2 * sign],
                         [at(2), 100.9 if sign == 1 else 98, 102 if sign == 1 else 99.1, 100 + sign],
                         *sample["candles"]]
    exited, alert = transition(state, sample)
    assert exited["position"] is None
    assert alert["exit"] == {"at": at(2), "direction": direction, "reason": "触及保护位",
                             "stop": 100 + sign, "entry": 100, "opened_at": at(0)}
    extension = dict(signal(direction=direction), status="extended")
    flat, observed = transition(exited, bar(4, [extension], direction))
    assert flat["position"] is None and observed["signals"] == [extension]


def test_reverse_confirmation_and_stop_are_reported_together():
    state, _ = transition(None, bar(0, [signal()]))
    opposite = signal(direction="bearish", minute=1)
    reverse, event = transition(state, bar(1, [opposite], "bearish", low=98))
    assert reverse["position"]["direction"] == "bearish"
    assert "触及保护位" in event["exit"]["reason"] and "出现反向形态" in event["exit"]["reason"]


def test_batch_commits_all_enabled_symbols_and_messages_once_and_rollback_is_retryable(monkeypatch):
    db = create_engine("sqlite://")
    for table in (Preference, FuturesContract, Notification):
        table.__table__.create(db)
    monkeypatch.setattr(InstrumentRepository, "names_in_session", lambda session, codes: {"AAPL.US": "苹果"})
    symbols = ["AAPL.US", "NVDA.US", "C.US", "D.US", "BTCUSDT", "OFF.US"]
    rows = {s: json.dumps(bar(0, [signal(), signal("trend_recovery")])) for s in symbols}
    with Session(db) as session, session.begin():
        session.add_all(Preference(symbol=s) for s in symbols[:-1])
        session.add(FuturesContract(symbol="EQUITYUSDT", category="EQUITY", underlying_symbol="AAPL.US"))
        session.add(Preference(symbol="EQUITYUSDT"))
        rows["EQUITYUSDT"] = rows["AAPL.US"]
    with Session(db) as session:
        assert len(record_batch(session, rows, START)) == 6
        session.rollback()
    with Session(db) as session, session.begin():
        msgs = record_batch(session, rows, START)
        assert len(msgs) == 6 and any(m[1].startswith("AAPL.US - 苹果") for m in msgs)
        assert any(m[1].startswith("EQUITYUSDT（AAPL.US - 苹果）") for m in msgs)
        assert all("箱体突破" in m[2] and "顺势回撤恢复" in m[2] for m in msgs)
    with Session(db) as session, session.begin():
        assert record_batch(session, rows, START) == []
        states = tracking_views(session)
        assert "OFF.US" not in states and states["BTCUSDT"]["stop"] == 99
        set_enabled(session, "BTCUSDT", False)
        assert "BTCUSDT" not in tracking_views(session)
        assert len(session.scalars(select(Notification)).all()) == 6


def test_migration_preserves_existing_optins():
    db = create_engine("sqlite://")
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0112_opportunity_tracking").module
    with db.begin() as conn:
        conn.exec_driver_sql("create table opportunity_alert_preference (symbol varchar(32) primary key)")
        conn.exec_driver_sql("insert into opportunity_alert_preference values ('AAPL.US')")
        with Operations.context(MigrationContext.configure(conn)):
            revision.upgrade()
            row = conn.exec_driver_sql("select symbol, tracking, enabled_at from opportunity_alert_preference").one()
            assert row == ("AAPL.US", None, None)
            revision.downgrade()
        assert [c["name"] for c in inspect(conn).get_columns("opportunity_alert_preference")] == ["symbol"]


def test_range_transition_with_new_shapes_ends_tracking_and_requires_an_independent_setup():
    state, _ = transition(None, bar(0, [signal()]))
    opposite = signal(direction="bearish", minute=1)
    flat, event = transition(state, bar(1, [opposite], "neutral"))
    assert flat["position"] is None and "趋势转震荡" in event["exit"]["reason"]
    assert event["signals"] == [opposite]
    old, event = transition(flat, bar(2, [dict(opposite, status="extended")], "neutral"))
    assert old["position"] is None and old["last_exit"] == flat["last_exit"]
    new, event = transition(old, bar(3, [signal(direction="bearish", minute=3)], "bearish"))
    assert new["position"]["opened_at"] == at(3)


def test_conflicting_shapes_notify_once_without_opening_two_positions():
    both = [signal(), signal("trend_recovery", "bearish")]
    flat, event = transition(None, bar(0, both))
    assert flat["position"] is None and event["signals"] == both and "冲突" in event["action"]
    assert transition(flat, bar(0, both))[1] is None


def test_followup_never_relaxes_stop_or_mutates_previous_state():
    state, _ = transition(None, bar(0, [signal()]))
    new = dict(signal("box_retest", minute=1), invalidation=98)
    kept, event = transition(state, bar(1, [new], close=100.5))
    assert new["structure_id"] not in state["position"]["structures"]
    assert kept["position"]["entry"] == 100 and kept["position"]["stop"] == 99
    assert event["action"] == "继续跟踪"


def test_reenabled_symbol_skips_observations_before_reenable(monkeypatch):
    from finance_analysis.database.repositories import opportunity_alert
    db = create_engine("sqlite://")
    Preference.__table__.create(db)
    with Session(db) as session, session.begin():
        monkeypatch.setattr(opportunity_alert, "utc_now", lambda: START)
        set_enabled(session, "AAPL.US", True)
        set_enabled(session, "AAPL.US", False)
        monkeypatch.setattr(opportunity_alert, "utc_now", lambda: START + timedelta(seconds=3))
        set_enabled(session, "AAPL.US", True)
        assert record_batch(session, {"AAPL.US": json.dumps(bar(0, [signal()]))}, START + timedelta(seconds=5)) == []
        assert tracking_views(session)["AAPL.US"]["as_of"] is None


def test_freshness_quote_recovery_and_committed_message_survives_redis_ack_failure(monkeypatch):
    import asyncio
    from finance_analysis.intraday_options import opportunity_alert
    from tests.market_stream.fakes import FakeRedis

    state = None

    def record(rows, now):
        nonlocal state
        state, event = transition(state, json.loads(rows["S.US"]))
        return [event] if event else []

    async def run():
        redis = FakeRedis()
        pending = asyncio.Queue()
        sample = bar(0, [signal()])
        queue = opportunity_alert.queue_observation
        await queue(redis, "S.US", sample, START, START - timedelta(seconds=2))
        await opportunity_alert.dispatch_minute(redis, START, pending)
        assert state is None
        await queue(redis, "S.US", sample, START - timedelta(seconds=61), START)
        await opportunity_alert.dispatch_minute(redis, START, pending)
        assert not state["position"] and pending.empty()
        await queue(redis, "S.US", sample, START, START + timedelta(seconds=2))
        await queue(redis, "S.US", sample, None, START + timedelta(seconds=2))

        async def fail_ack(*args):
            raise RuntimeError("lost Redis connection")
        with monkeypatch.context() as patch:
            patch.setattr(redis, "hdel", fail_ack)
            with pytest.raises(RuntimeError):
                await opportunity_alert.dispatch_minute(redis, START + timedelta(seconds=3), pending)
        assert pending.get_nowait()["action"] == "开始跟踪"
        await opportunity_alert.dispatch_minute(redis, START + timedelta(seconds=5), pending)
        assert pending.empty()
        next_minute = START + timedelta(minutes=1)
        received = next_minute + timedelta(minutes=5)
        await queue(redis, "S.US", bar(1, [signal("box_retest", minute=1)], low=98), None, received)
        await opportunity_alert.dispatch_minute(redis, received, pending)
        exit_event = pending.get_nowait()
        assert exit_event["exit"]["reason"] == "触及保护位" and exit_event["exit"]["at"] == at(1)
        assert exit_event["signals"] == []

    monkeypatch.setattr(opportunity_alert, "record_observations", record)
    asyncio.run(run())


def test_revised_candle_cannot_repeat_previously_reported_stage():
    confirmed = signal()
    state, _ = transition(None, bar(0, [confirmed]))
    state, repeated = transition(state, bar(1, [confirmed]))
    assert repeated is None
    extended = dict(confirmed, status="extended")
    state, first_extension = transition(state, bar(2, [extended]))
    assert first_extension["signals"] == [extended]
    assert transition(state, bar(3, [extended]))[1] is None



def test_assumed_direction_is_the_baseline_even_if_the_entry_background_was_neutral():
    state, event = transition(None, bar(0, [signal()], direction="neutral"))
    assert event["action"] == "开始跟踪"
    state, event = transition(state, bar(1, direction="neutral"))
    assert state["position"] is None and event["exit"]["reason"] == "趋势转震荡"
