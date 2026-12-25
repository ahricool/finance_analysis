from sqlalchemy import BigInteger, Boolean, JSON, Column, DateTime, Index, Integer, Numeric, String, text

from finance_analysis.database.base import Base


class CryptoStrategyPeriod(Base):
    __tablename__ = "crypto_strategy_period"
    __table_args__ = (Index("uq_crypto_strategy_active", "environment", unique=True,
                            postgresql_where=text("ended_at IS NULL"), sqlite_where=text("ended_at IS NULL")),)

    id = Column(Integer, primary_key=True)
    environment = Column(String(8), nullable=False)
    strategy = Column(String(32), nullable=False)
    actor_id = Column(Integer, nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True))
    start_equity = Column(Numeric(), nullable=False)
    end_equity = Column(Numeric())


class ContractExecution(Base):
    """One durable exchange instruction. The exchange client ID is the primary key."""
    __tablename__ = "contract_execution"
    __table_args__ = (Index("ix_contract_exec_env_status", "environment", "status"),
                      Index("ix_execution_period_symbol", "period_id", "symbol"))

    id = Column(String(36), primary_key=True)
    environment = Column(String(8), nullable=False)
    period_id = Column(Integer)
    revision = Column(BigInteger)
    symbol = Column(String(32), nullable=False)
    action = Column(String(16), nullable=False)
    status = Column(String(20), nullable=False)
    payload = Column(JSON, nullable=False)
    reason = Column(String(128))
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class ContractRiskState(Base):
    """Persisted account liquidation state and historical account drawdown observations."""
    __tablename__ = "contract_risk_state"

    environment = Column(String(8), primary_key=True)
    peak_equity = Column(Numeric(), nullable=True)
    peak_observed_at = Column(DateTime(timezone=True), nullable=True)
    triggered_at = Column(DateTime(timezone=True), nullable=True)
    trigger_equity = Column(Numeric(), nullable=True)
    trigger_drawdown = Column(Numeric(), nullable=True)
    liquidating = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    notified_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False)
