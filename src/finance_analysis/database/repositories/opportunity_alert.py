"""Shared per-symbol opt-ins for rolling opportunity alerts."""
import json
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, text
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
        record_batch(session, rows, now)


def record_batch(session, rows, now):
    from finance_analysis.intraday_options.opportunity_tracking import transition

    # Lock enabled rows in a stable order. A retry or second leader sees the committed minute.
    preferences = session.scalars(select(OpportunityAlertPreference).where(
        OpportunityAlertPreference.symbol.in_(rows)
    ).order_by(OpportunityAlertPreference.symbol).with_for_update()).all()
    for pref in preferences:
        sample = json.loads(rows[pref.symbol])
        at = datetime.fromisoformat(sample["at"])
        if pref.enabled_at and at < coerce_aware_utc(pref.enabled_at):
            continue
        if now - at >= timedelta(minutes=1):
            sample["signals"] = []
        pref.tracking, _ = transition(pref.tracking, sample)


def _enabled_preferences(boundary):
    return select(OpportunityAlertPreference).where(or_(
        OpportunityAlertPreference.enabled_at.is_(None),
        OpportunityAlertPreference.enabled_at <= boundary,
    )).order_by(OpportunityAlertPreference.symbol)


def enabled_symbols(boundary):
    with DatabaseManager.get_instance().session_scope() as session:
        query = _enabled_preferences(boundary).with_only_columns(OpportunityAlertPreference.symbol)
        return list(session.scalars(query))


def save_digest(boundary, rows):
    with DatabaseManager.get_instance().session_scope() as session:
        return record_digest(session, boundary, rows)


def record_digest(session, boundary, rows):
    """Commit one shared notification per quarter, using the currently enabled switches."""
    from finance_analysis.database.models.notification import Notification
    from finance_analysis.database.repositories.stock import InstrumentRepository
    from finance_analysis.intraday_options.opportunity_report import digest_title, render_digest

    title = digest_title(boundary)
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext('rolling-opportunity-digest'))"))
    if session.scalar(select(Notification.id).where(
        Notification.uid.is_(None), Notification.route_type == "alert",
        Notification.created_at >= boundary, Notification.title == title,
    ).limit(1)) is not None:
        return None

    preferences = session.scalars(_enabled_preferences(boundary).where(
        OpportunityAlertPreference.symbol.in_(rows)
    ).with_for_update()).all()
    if not preferences:
        return None
    selected = [rows[pref.symbol] for pref in preferences]
    names = InstrumentRepository.names_in_session(session, [
        code for row in selected for code in (row["symbol"], row.get("underlying_symbol")) if code
    ])
    tracking = {pref.symbol: pref.tracking or {} for pref in preferences}
    content = render_digest(boundary, selected, names, tracking)
    row = Notification(uid=None, message_type="opportunity",
                       route_type="alert", severity="info", title=title, content=content)
    session.add(row)
    session.flush()
    return row.id, row.title, row.content, row.severity
