from datetime import datetime

from sqlalchemy import DateTime, String, literal, select, union_all

from finance_analysis.database.models.factor_research import FactorResearch as Run


def save(session, record):
    session.add(
        Run(id=record["id"], market=record["market"], created=datetime.fromisoformat(record["created"]), payload=record)
    )
    session.flush()


def history(session, market, offset, limit, seed):
    # Order the packaged study and imported runs together before pagination.
    stored = select(Run.id, Run.created, Run.payload["failure"].astext.label("failure")).where(
        Run.market == market, Run.id != seed["id"]
    )
    packaged = select(
        literal(seed["id"], String),
        literal(datetime.fromisoformat(seed["created"]), DateTime(timezone=True)),
        literal(None, String),
    )
    combined = union_all(stored, packaged).subquery()
    rows = session.execute(
        select(combined).order_by(combined.c.created.desc(), combined.c.id.desc()).offset(offset).limit(limit)
    )
    return [dict(row._mapping) for row in rows]


def detail(session, market, identifier):
    return session.scalar(select(Run.payload).where(Run.market == market, Run.id == identifier))
