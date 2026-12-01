"""Independent forward simulation accounts and their round-trip ledger."""
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, JSON, Numeric, String

from finance_analysis.database.base import Base


class SimulationAccount(Base):
    __tablename__ = "crypto_simulation_account"

    strategy = Column(String(32), primary_key=True)
    started = Column(BigInteger, nullable=False)
    evaluated = Column(BigInteger, nullable=False)
    decision = Column(BigInteger)
    signal_state = Column(JSON)  # Strategy-specific state committed with the decision and fills
    allocation = Column(JSON)  # Latest committed portfolio decision, shared across execution venues
    quote_time = Column(BigInteger)
    price = Column(Numeric)
    realized = Column(Numeric, nullable=False)
    status = Column(String(32), nullable=False)


class SimulationTrade(Base):
    __tablename__ = "crypto_simulation_trade"

    id = Column(Integer, primary_key=True)
    strategy = Column(ForeignKey("crypto_simulation_account.strategy"), nullable=False, index=True)
    symbol = Column(String(32), nullable=False)
    opened = Column(BigInteger, nullable=False)
    closed = Column(BigInteger)
    quantity = Column(Numeric, nullable=False)  # signed contract quantity
    entry = Column(Numeric, nullable=False)
    exit = Column(Numeric)
    profit = Column(Numeric)
    reason = Column(String(32))
    profile = Column(JSON)
    stage = Column(Integer, nullable=False)
