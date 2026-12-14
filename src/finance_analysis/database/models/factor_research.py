"""Immutable shared, reviewed factor experiments. No account relationships."""

from sqlalchemy import Column, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB

from finance_analysis.database.base import Base


class FactorResearch(Base):
    __tablename__ = "factor_research"
    id = Column(String(32), primary_key=True)
    market = Column(String(8), nullable=False)
    created = Column(DateTime(timezone=True), nullable=False)
    payload = Column(JSONB, nullable=False)
    __table_args__ = (Index("ix_factor_research_market_created", "market", "created", "id"),)
