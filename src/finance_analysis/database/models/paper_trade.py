"""Demo account facts and trading switch; legacy single-contract strategy/intent tables are retired."""

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Index, Integer, JSON, String

from finance_analysis.core.time import utc_now
from finance_analysis.database.base import Base


class PaperExchangeRecord(Base):
    __tablename__ = "paper_exchange_record"
    __table_args__ = (Index("ix_paper_records_window", "kind", "symbol", "timestamp"),)

    kind = Column(String(16), primary_key=True)
    symbol = Column(String(32), primary_key=True)
    exchange_id = Column(String(80), primary_key=True)
    timestamp = Column(BigInteger, nullable=False, index=True)
    payload = Column(JSON, nullable=False)


class PaperAccountSnapshot(Base):
    __tablename__ = "paper_account_snapshot"
    __table_args__ = (Index("ix_paper_snapshot_time", "observed_at"),)

    id = Column(Integer, primary_key=True)
    observed_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    payload = Column(JSON, nullable=False)


class PaperTradeControl(Base):
    __tablename__ = "paper_trade_control"

    leverage_mode = Column(String(16), nullable=False, server_default="fixed", default="fixed")

    id = Column(Integer, primary_key=True)
    account_alias = Column(String(128), nullable=True)
    enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
