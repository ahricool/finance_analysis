"""One replaceable publication per pair. Daily quotes remain shared market facts."""

import sqlalchemy as sa

from finance_analysis.core.time import utc_now
from finance_analysis.database.base import Base


class StylePair(Base):
    __tablename__ = "style_pair"
    key = sa.Column(sa.String(64), primary_key=True)
    uid = sa.Column(sa.BigInteger, index=True)
    market = sa.Column(sa.String(2), nullable=False)
    position = sa.Column(sa.Integer, nullable=False, default=100)
    config = sa.Column(sa.JSON, nullable=False)
    summary = sa.Column(sa.JSON)
    events = sa.Column(sa.JSON)
    issue = sa.Column(sa.Text)
    updated = sa.Column(sa.DateTime(timezone=True))


class StylePreference(Base):
    __tablename__ = "style_preference"
    key = sa.Column(sa.ForeignKey("style_pair.key", ondelete="CASCADE"), primary_key=True)
    uid = sa.Column(sa.BigInteger, primary_key=True)
    favorite = sa.Column(sa.Boolean, nullable=False, default=False)
    rule = sa.Column(sa.String(16))
    since = sa.Column(sa.DateTime(timezone=True))


class StyleNotice(Base):
    __tablename__ = "style_notice"
    key = sa.Column(sa.ForeignKey("style_pair.key", ondelete="CASCADE"), primary_key=True)
    uid = sa.Column(sa.BigInteger, primary_key=True)
    version = sa.Column(sa.String(64), primary_key=True)
    day = sa.Column(sa.Date, primary_key=True)
    action = sa.Column(sa.String(16), primary_key=True)
    created = sa.Column(sa.DateTime(timezone=True), default=utc_now, nullable=False)
