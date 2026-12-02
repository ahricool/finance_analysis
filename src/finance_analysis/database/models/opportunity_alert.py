"""Persistent per-symbol opt-ins for the shared rolling opportunity alerts."""

from sqlalchemy import Column, String

from finance_analysis.database.base import Base


class OpportunityAlertPreference(Base):
    __tablename__ = "opportunity_alert_preference"

    symbol = Column(String(32), primary_key=True)
