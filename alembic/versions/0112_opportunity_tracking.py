"""Keep rolling alert position state with the shared symbol opt-in."""
from alembic import op
import sqlalchemy as sa

revision = "0112_opportunity_tracking"
down_revision = "0111_forum_notifications"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("opportunity_alert_preference", sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("opportunity_alert_preference", sa.Column("tracking", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("opportunity_alert_preference", "tracking")
    op.drop_column("opportunity_alert_preference", "enabled_at")
