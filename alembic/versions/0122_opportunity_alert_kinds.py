"""Start all individual shape alerts disabled, including legacy digest subscribers."""
from alembic import op
import sqlalchemy as sa

revision = "0122_opportunity_alert_kinds"
down_revision = "0121_tradfi_strategy_key"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy subscriptions remain dormant. Never convert a digest opt-in to live pushes.
    op.add_column("opportunity_alert_preference", sa.Column(
        "kind_enabled_at", sa.JSON(), nullable=False, server_default="{}",
    ))


def downgrade():
    op.drop_column("opportunity_alert_preference", "kind_enabled_at")
