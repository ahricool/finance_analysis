"""Append-only shared factor experiment archive."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0119_factor_research"
down_revision = "0118_strategy_performance"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "factor_research",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("market", sa.String(8), nullable=False),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_index("ix_factor_research_market_created", "factor_research", ["market", "created", "id"])


def downgrade():
    op.drop_table("factor_research")
