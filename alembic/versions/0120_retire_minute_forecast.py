"""Drop stock and contract minute forecast opt-ins, preserving daily forecasts and alerts."""

import sqlalchemy as sa
from alembic import op

revision = "0120_retire_minute_forecast"
down_revision = "0119_factor_research"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("minute_forecast_preference")


def downgrade():
    op.create_table("minute_forecast_preference", sa.Column("symbol", sa.String(32), primary_key=True))
