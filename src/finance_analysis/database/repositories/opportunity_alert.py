"""Shared per-symbol opt-ins for rolling opportunity alerts."""
import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.core.time import coerce_aware_utc, utc_now
from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference
from finance_analysis.database.session import DatabaseManager

logger = logging.getLogger(__name__)


def clear_preferences(session, symbol):
    session.execute(delete(OpportunityAlertPreference).where(OpportunityAlertPreference.symbol == symbol))


def enabled_kinds(session, symbol):
    pref = session.get(OpportunityAlertPreference, symbol)
    return sorted(pref.kind_enabled_at) if pref else []


def subscribed_stocks():
    """Include active stock alerts even if the last personal watch-list entry disappears."""
    with DatabaseManager.get_instance().session_scope() as session:
        return [
            symbol for symbol, kinds in session.execute(select(
                OpportunityAlertPreference.symbol, OpportunityAlertPreference.kind_enabled_at,
            ))
            if kinds and symbol.endswith((".SH", ".SZ", ".BJ", ".US", ".HK"))
        ]


def subscribed_contracts():
    """Return contract symbols with at least one enabled opportunity alert kind."""
    with DatabaseManager.get_instance().session_scope() as session:
        return {
            symbol for symbol, kinds in session.execute(select(
                OpportunityAlertPreference.symbol, OpportunityAlertPreference.kind_enabled_at,
            ))
            if kinds and not symbol.endswith((".SH", ".SZ", ".BJ", ".US", ".HK"))
        }


def set_kind(session, symbol, kind, enabled):
    # Serialize edits to the shared symbol, including simultaneous first subscriptions.
    if enabled:
        stmt = insert(OpportunityAlertPreference).values(symbol=symbol, enabled_at=utc_now())
        # Lock even an existing row until the read/modify/write finishes, including a concurrent last disable.
        session.execute(stmt.on_conflict_do_update(index_elements=["symbol"], set_={"symbol": symbol}))
    pref = session.get(OpportunityAlertPreference, symbol, with_for_update=True, populate_existing=True)
    if pref is None:
        return []
    kinds = dict(pref.kind_enabled_at)
    if enabled:
        now = utc_now()
        if not kinds:
            pref.enabled_at = now
            pref.tracking = None
        kinds.setdefault(kind, now.isoformat())
    else:
        kinds.pop(kind, None)
    if kinds:
        pref.kind_enabled_at = kinds
    else:
        session.delete(pref)
        session.flush()
    return sorted(kinds)


def tracking_views(session):
    views = {}
    for symbol, kinds, state in session.execute(select(
        OpportunityAlertPreference.symbol, OpportunityAlertPreference.kind_enabled_at, OpportunityAlertPreference.tracking,
    )):
        if not kinds:
            continue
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
    from finance_analysis.intraday_options.opportunity_tracking import transition

    # Lock enabled rows in a stable order. A retry or second leader sees the committed minute.
    preferences = session.scalars(select(OpportunityAlertPreference).where(
        OpportunityAlertPreference.symbol.in_(rows)
    ).order_by(OpportunityAlertPreference.symbol).with_for_update()).all()
    alerts = {}
    for pref in preferences:
        if not pref.kind_enabled_at:
            continue
        try:
            sample = json.loads(rows[pref.symbol])
            at = datetime.fromisoformat(sample["at"])
            if at > now or (pref.enabled_at and at < coerce_aware_utc(pref.enabled_at)):
                continue
            if now - at >= timedelta(minutes=1):
                sample["signals"] = []
            elif sample["signals"]:
                active = {kind for kind, since in pref.kind_enabled_at.items()
                          if since is None or at >= datetime.fromisoformat(since)}
                sample["signals"] = [s for s in sample["signals"] if s["kind"] in active]
            pref.tracking, event = transition(pref.tracking, sample)
            if event and event["signals"]:
                alerts[pref.symbol] = (sample, pref.tracking)
        except Exception:
            logger.exception("短线机会状态更新失败，跳过异常样本: %s", pref.symbol)
    return _save_alerts(session, alerts) if alerts else []


def _save_alerts(session, alerts):
    """Persist one notification per symbol in the same transaction as its minute transition."""
    from finance_analysis.database.models.contracts import FuturesContract
    from finance_analysis.database.models.notification import Notification
    from finance_analysis.database.repositories.stock import InstrumentRepository
    from finance_analysis.intraday_options.opportunity_report import render_alert

    contracts = [symbol for symbol, (sample, _) in alerts.items() if sample.get("contract")]
    anchors = dict(session.execute(select(FuturesContract.symbol, FuturesContract.underlying_symbol).where(
        FuturesContract.symbol.in_(contracts)
    )).all()) if contracts else {}
    names = InstrumentRepository.names_in_session(session, [
        anchors.get(symbol) or symbol for symbol in alerts
    ])
    messages = []
    for symbol, (sample, state) in alerts.items():
        title, content = render_alert(symbol, anchors.get(symbol), names, sample, state)
        row = Notification(uid=None, message_type="opportunity", route_type="alert", severity="info",
                           title=title, content=content)
        session.add(row)
        messages.append(row)
    session.flush()
    return [(row.id, row.title, row.content, row.severity) for row in messages]
