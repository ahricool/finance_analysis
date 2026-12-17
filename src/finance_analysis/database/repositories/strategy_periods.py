"""Read the account's full-resolution samples and deduplicated fills in chronological order."""

from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.database.models.crypto_strategy import ContractExecution, CryptoStrategyPeriod as Period
from finance_analysis.database.repositories.performance import VENUES

Environment = Literal["paper", "live"]


def periods(db: Session, environment: Environment):
    # Switches and new account syncs can commit between queries. Use one consistent
    # snapshot for the three streams in the dedicated request session.
    bind = db.get_bind()
    if isinstance(bind, Engine) and bind.dialect.name == "postgresql" and not db.in_transaction():
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    return db.scalars(
        select(Period).where(Period.environment == environment).order_by(Period.started_at, Period.id)
    ).all()


def samples(db: Session, environment: Environment, start: datetime):
    _, model = VENUES[environment]
    # A minute bucket can receive a later sync that crosses the switch boundary.
    query = (
        select(model.observed_at, model.payload)
        .where(model.observed_at >= start - timedelta(minutes=1))
        .order_by(model.observed_at, model.id)
    )
    return db.execute(query.execution_options(yield_per=1000))


def instructions(db, period):
    return db.scalars(select(ContractExecution).where(
        ContractExecution.environment == period.environment, ContractExecution.period_id == period.id,
        ContractExecution.action.in_(("MARKET", "STOP")),
    )).all()


def records(db, period, commands, *, funding=True):
    symbols = {r.symbol for r in commands if r.payload.get("filled")}
    if not symbols:
        return []
    model, _ = VENUES[period.environment]
    kind = model.kind == "trade"
    if funding:
        kind = kind | ((model.kind == "income") & (model.payload["incomeType"].as_string() == "FUNDING_FEE"))
    query = select(model).where(
        kind, model.symbol.in_(symbols),
        model.timestamp >= int(coerce_aware_utc(period.started_at).timestamp() * 1000),
    )
    if period.ended_at:
        query = query.where(model.timestamp < int(coerce_aware_utc(period.ended_at).timestamp() * 1000))
    return db.scalars(query).all()
