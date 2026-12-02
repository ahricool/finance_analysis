"""Shared per-symbol opt-ins for rolling opportunity alerts."""
import json
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.core.time import coerce_aware_utc, utc_now
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference
from finance_analysis.database.session import DatabaseManager


def set_enabled(session, symbol, enabled):
    if enabled:
        session.execute(insert(OpportunityAlertPreference).values(symbol=symbol, enabled_at=utc_now()).on_conflict_do_nothing())
    else:
        session.execute(delete(OpportunityAlertPreference).where(OpportunityAlertPreference.symbol == symbol))


def tracking_views(session):
    views = {}
    for symbol, state in session.execute(select(OpportunityAlertPreference.symbol, OpportunityAlertPreference.tracking)):
        state = state or {}
        position = state.get("position")
        event = state.get("last_event") or {}
        views[symbol] = {
            "as_of": state.get("as_of"), "direction": position and position["direction"],
            "entry": position and position["entry"], "stop": position and position["stop"],
            "opened_at": position and position["opened_at"], "event_at": event.get("at"),
            "action": event.get("action"), "exit": state.get("last_exit"),
            "signals": [{k: s[k] for k in ("kind", "direction", "status")} for s in event.get("signals", [])],
        }
    return views


def record_observations(rows, now):
    with DatabaseManager.get_instance().session_scope() as session:
        return record_batch(session, rows, now)


def record_batch(session, rows, now):
    from finance_analysis.database.models.contracts import FuturesContract
    from finance_analysis.database.models.notification import Notification
    from finance_analysis.database.repositories.stock import InstrumentRepository
    from finance_analysis.intraday_options.opportunity_tracking import transition
    from finance_analysis.intraday_options.opportunity_report import render

    # Lock enabled rows in a stable order. A retry or second leader sees the committed minute.
    preferences = session.scalars(select(OpportunityAlertPreference).where(
        OpportunityAlertPreference.symbol.in_(rows)
    ).order_by(OpportunityAlertPreference.symbol).with_for_update()).all()
    events = []
    for pref in preferences:
        sample = json.loads(rows[pref.symbol])
        at = datetime.fromisoformat(sample["at"])
        if pref.enabled_at and at < coerce_aware_utc(pref.enabled_at):
            continue
        if now - at >= timedelta(minutes=1):
            sample["signals"] = []
        state, event = transition(pref.tracking, sample)
        pref.tracking = state
        if event:
            events.append((pref.symbol, state, event))
    if not events:
        return []
    symbols = [symbol for symbol, _, _ in events]
    anchors = dict(session.execute(select(FuturesContract.symbol, FuturesContract.underlying_symbol)
                                   .where(FuturesContract.symbol.in_(symbols))).all())
    names = InstrumentRepository.names_in_session(session, [*symbols, *anchors.values()])
    messages = []
    for symbol, state, event in events:
        title, content = render(symbol, anchors.get(symbol), names, state, event)
        row = Notification(uid=None, route_type="alert", severity="warning" if event["exit"] else "info",
                           title=title, content=content)
        session.add(row)
        messages.append(row)
    session.flush()
    return [(m.id, m.title, m.content, m.severity) for m in messages]
