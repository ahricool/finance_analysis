"""Bulk reads for private and public ETF research."""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import defer

from ..models.stock import Instrument, StockDaily
from ..models.style_ratios import StylePair, StylePreference


def visible(session, uid, market=None, key=None):
    query = (
        select(StylePair, StylePreference)
        .outerjoin(StylePreference, and_(StylePreference.key == StylePair.key, StylePreference.uid == uid))
        .options(defer(StylePair.events))
    )
    query = query.where(or_(StylePair.uid.is_(None), StylePair.uid == uid))
    if market:
        query = query.where(StylePair.market == market)
    if key:
        query = query.where(StylePair.key == key)
    return session.execute(query.order_by(StylePair.position, StylePair.key)).all()


def jobs(session, market, key=None):
    query = select(StylePair).where(StylePair.market == market)
    if key:
        query = query.where(StylePair.key == key)
    return session.scalars(query.options(defer(StylePair.events))).all()


def etf_sources(session, codes, start, end):
    query = (
        select(Instrument.code, StockDaily.data_source, func.min(StockDaily.date), func.max(StockDaily.date))
        .join(Instrument, Instrument.id == StockDaily.instrument_id)
        .where(Instrument.code.in_(codes), StockDaily.date.between(start, end))
        .group_by(Instrument.code, StockDaily.data_source)
    )
    return session.execute(query).all()
