"""Shared per-symbol opt-ins for rolling opportunity alerts."""
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.session import DatabaseManager


def set_enabled(session, symbol, enabled):
    if enabled:
        session.execute(insert(OpportunityAlertPreference).values(symbol=symbol).on_conflict_do_nothing())
    else:
        session.execute(delete(OpportunityAlertPreference).where(OpportunityAlertPreference.symbol == symbol))


def enabled_symbols(symbols):
    with DatabaseManager.get_instance().get_session() as session:
        column = OpportunityAlertPreference.symbol
        return dict(session.execute(select(column, Instrument.name).outerjoin(
            Instrument, Instrument.code == column
        ).where(column.in_(symbols))).all())
