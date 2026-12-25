"""Persistent per-symbol opt-ins for the shared rolling opportunity alerts."""

from sqlalchemy import Column, DateTime, JSON, String

from finance_analysis.database.base import Base


class OpportunityAlertPreference(Base):
    __tablename__ = "opportunity_alert_preference"

    symbol = Column(String(32), primary_key=True)
    enabled_at = Column(DateTime(timezone=True), nullable=True)
    kind_enabled_at = Column(JSON, nullable=False, server_default="{}")
    tracking = Column(JSON, nullable=True)
