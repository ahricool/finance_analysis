from datetime import UTC, datetime, timedelta
import json

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.database.models.notification import Notification
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference as Preference
from finance_analysis.database.repositories.opportunity_alert import record_batch, set_kind, tracking_views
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


def test_all_confirmations_trigger_while_extensions_are_suppressed():
    kinds = ["pivot_breakout", "midday_wave_breakout", "box_breakout", "box_retest", "trend_continuation",
             "trend_recovery"]
    branches = [dict(signal(kind), confirmed_at=at(0)) for kind in kinds]
    data = dict(reference=False, branches=branches, as_of=at(0), primary=branches[0])
    assert alert_candidates(data) == branches
    assert not alert_candidates({**data, "as_of": at(1)})
    extended = [dict(s, status="extended", extended_at=at(1)) for s in branches]
    assert alert_candidates({**data, "as_of": at(1), "branches": extended}) == []
    assert not alert_candidates({**data, "reference": True})


@pytest.mark.parametrize("opening,new", [("bearish", "bullish"), ("bullish", "bearish"),
                                          ("bullish", "neutral"), ("bearish", "neutral")])
def test_direction_changes_end_tracking_even_after_shape_expiry(opening, new):
    state, _ = transition(None, bar(0, [signal(direction=opening)], opening))
    waiting, alert = transition(state, bar(11, direction=None))
    assert waiting["position"] and alert is None
    if new == "neutral":
        # Neutral/conflict requires 3 consecutive closed minutes before ending tracking.
        s1, a1 = transition(waiting, bar(12, direction=new))
        s2, a2 = transition(s1, bar(13, direction=new))
        assert s1["position"] and a1 is None and s2["position"] and a2 is None
        exited, alert = transition(s2, bar(14, direction=new))
        next_min = 15
    else:
        exited, alert = transition(waiting, bar(12, direction=new))
        next_min = 13
    assert exited["position"] is None and alert["exit"]["direction"] == opening
    assert transition(exited, bar(next_min, direction=new))[1] is None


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


def test_batch_tracks_enabled_symbols_and_commits_once_per_symbol_and_minute():
    db = create_engine("sqlite://")
    for table in (Preference, Notification, Instrument):
        table.__table__.create(db)
    symbols = ["AAPL.US", "NVDA.US", "BTCUSDT", "OFF.US"]
    rows = {s: json.dumps(bar(0, [signal(), signal("trend_recovery")])) for s in symbols}
    with Session(db) as session, session.begin():
        session.add_all(Preference(symbol=s, kind_enabled_at={"box_breakout": None, "trend_recovery": None}) for s in symbols[:-1])
    with Session(db) as session:
        record_batch(session, rows, START)
        assert tracking_views(session)["BTCUSDT"]["stop"] == 99
        session.rollback()
    with Session(db) as session, session.begin():
        assert tracking_views(session)["BTCUSDT"]["stop"] is None
        record_batch(session, rows, START)
    with Session(db) as session, session.begin():
        record_batch(session, rows, START)
        states = tracking_views(session)
        assert "OFF.US" not in states and states["BTCUSDT"]["stop"] == 99
        assert len(states["AAPL.US"]["signals"]) == 2
        set_kind(session, "BTCUSDT", "box_breakout", False)
        set_kind(session, "BTCUSDT", "trend_recovery", False)
        assert "BTCUSDT" not in tracking_views(session)
        assert len(session.scalars(select(Notification)).all()) == 3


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
    assert flat["position"] is None and "出现反向形态" in event["exit"]["reason"]
    assert event["signals"] == [opposite]
    assert event["action"] == "风险优先，观察"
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
        set_kind(session, "AAPL.US", "box_breakout", True)
        set_kind(session, "AAPL.US", "box_breakout", False)
        monkeypatch.setattr(opportunity_alert, "utc_now", lambda: START + timedelta(seconds=3))
        set_kind(session, "AAPL.US", "box_breakout", True)
        record_batch(session, {"AAPL.US": json.dumps(bar(0, [signal()]))}, START + timedelta(seconds=5))
        assert tracking_views(session)["AAPL.US"]["as_of"] is None


def test_freshness_quote_recovery_and_committed_state_survives_redis_ack_failure(monkeypatch):
    import asyncio
    from finance_analysis.intraday_options import opportunity_alert
    from tests.market_stream.fakes import FakeRedis

    state = None
    events = []

    def record(rows, now):
        nonlocal state
        state, event = transition(state, json.loads(rows["S.US"]))
        if event:
            events.append(event)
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
        assert not state["position"] and not events
        await queue(redis, "S.US", sample, START, START + timedelta(seconds=2))
        await queue(redis, "S.US", sample, None, START + timedelta(seconds=2))

        async def fail_ack(*args):
            raise RuntimeError("lost Redis connection")
        with monkeypatch.context() as patch:
            patch.setattr(redis, "hdel", fail_ack)
            with pytest.raises(RuntimeError):
                await opportunity_alert.dispatch_minute(redis, START + timedelta(seconds=3), pending)
        assert events.pop(0)["action"] == "开始跟踪"
        await opportunity_alert.dispatch_minute(redis, START + timedelta(seconds=5), pending)
        assert pending.qsize() == 1
        assert not events
        next_minute = START + timedelta(minutes=1)
        received = next_minute + timedelta(minutes=5)
        await queue(redis, "S.US", bar(1, [signal("box_retest", minute=1)], low=98), None, received)
        await opportunity_alert.dispatch_minute(redis, received, pending)
        exit_event = events.pop(0)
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



def test_neutral_entry_survives_brief_neutral_and_exits_after_three_consecutive_bars():
    state, event = transition(None, bar(0, [signal()], direction="neutral"))
    assert event["action"] == "开始跟踪"
    s1, e1 = transition(state, bar(1, direction="neutral"))
    assert s1["position"] is not None and e1 is None
    # Replaying the same minute must not double-count non_aligned_bars.
    s1_dup, e1_dup = transition(s1, bar(1, direction="neutral"))
    assert s1_dup["position"]["non_aligned_bars"] == 1 and e1_dup is None
    # Returning to aligned trend resets the counter.
    aligned, _ = transition(s1_dup, bar(2, direction="bullish"))
    assert aligned["position"]["non_aligned_bars"] == 0
    # Three consecutive neutral bars end tracking.
    n1, _ = transition(aligned, bar(3, direction="neutral"))
    n2, _ = transition(n1, bar(4, direction="neutral"))
    assert n2["position"] is not None
    n3, exit_event = transition(n2, bar(5, direction="neutral"))
    assert n3["position"] is None and exit_event["exit"]["reason"] == "趋势转震荡"


def test_counter_trend_signal_does_not_open_tracking_and_cofiring_uses_widest_stop():
    # Bullish confirmation while trend is explicitly bearish observes without opening a position.
    state, event = transition(None, bar(0, [signal(direction="bullish")], direction="bearish"))
    assert state["position"] is None and event["action"] == "逆势形态，观察"

    # Co-firing bullish shapes pick the widest stop (min invalidation), not the tightest.
    wide = dict(signal("box_breakout", "bullish", minute=1), invalidation=98.0)
    tight = dict(signal("pivot_breakout", "bullish", minute=1), invalidation=99.8)
    opened, ev = transition(None, bar(1, [wide, tight], direction="bullish", close=100.0))
    assert ev["action"] == "开始跟踪"
    assert opened["position"]["stop"] == 98.0 and opened["position"]["risk"] == 2.0

    # Co-firing bearish shapes pick the widest stop (max invalidation).
    b_wide = dict(signal("box_breakout", "bearish", minute=2), invalidation=102.0)
    b_tight = dict(signal("pivot_breakout", "bearish", minute=2), invalidation=100.2)
    b_opened, b_ev = transition(None, bar(2, [b_wide, b_tight], direction="bearish", close=100.0))
    assert b_ev["action"] == "开始跟踪"
    assert b_opened["position"]["stop"] == 102.0 and b_opened["position"]["risk"] == 2.0


def test_late_quote_after_same_close_exit_keeps_risk_priority_and_emits_once():
    state, _ = transition(None, bar(0, [signal()]))
    risk, _ = transition(state, bar(1, low=98))
    latest = bar(1, [signal("pivot_breakout", minute=1)], low=98)
    recovered, event = transition(risk, latest)
    assert event["exit"]["reason"] == "触及保护位" and event["signals"] == latest["signals"]
    assert event["action"] == "风险优先，观察" and not recovered["position"]
    assert transition(recovered, latest)[1] is None


def test_backfill_replays_original_stop_then_tightens_without_looking_ahead():
    from finance_analysis.intraday_options.alert_window import pack_history

    state, _ = transition(None, bar(0, [signal()]))
    advanced, _ = transition(state, bar(2, high=103, close=102))
    assert advanced["position"]["stop"] == 101
    stamp = int(START.timestamp() // 60)
    for low, breached in ((99.5, False), (98, True)):
        now = bar(3, low=101.5, high=103, close=102)
        now["history_24h"] = pack_history([(stamp+1, low, 100.5, 100), (stamp+2, 99.5, 103, 102),
                                           (stamp+3, 101.5, 103, 102)])
        latest, event = transition(advanced, now)
        if breached:
            assert latest["position"] is None and event["exit"]["at"] == at(1)
            assert event["exit"]["stop"] == 99
        else:
            assert event is None and latest["position"]["stop"] == 101


def test_same_close_revision_detects_breach_before_ratchet_without_duplicate_alert():
    state, _ = transition(None, bar(0, [signal()]))
    risk, _ = transition(state, bar(1, high=103, close=102))
    same, _ = transition(risk, bar(1, high=103, close=102))
    assert same["position"]["stop"] == 101
    changed = bar(1, [signal("pivot_breakout", minute=1)], low=98, high=103, close=102)
    latest, event = transition(risk, changed)
    assert not latest["position"] and event["action"] == "风险优先，观察"
    assert transition(latest, changed)[1] is None
