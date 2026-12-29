"""Style ratio ETF facts, publications and private preferences."""

import sqlalchemy as sa

from alembic import op
from finance_analysis.database.models.style_ratios import (
    StyleNotice,
    StylePair,
    StylePreference,
)
from finance_analysis.database.models.universe import UniverseMember
from finance_analysis.database.style_seed import seed_style as seed

revision = "0123_style_ratios"
down_revision = "0122_opportunity_alert_kinds"
branch_labels = None
depends_on = None
TABLES = [StylePair, StylePreference, StyleNotice]


def upgrade():
    connection = op.get_bind()
    for model in TABLES:
        model.__table__.create(connection, checkfirst=True)
    seed(connection)


def downgrade():
    connection = op.get_bind()
    connection.execute(sa.delete(UniverseMember).where(UniverseMember.source == "STYLE_RATIO"))
    for model in reversed(TABLES):
        model.__table__.drop(connection, checkfirst=True)
