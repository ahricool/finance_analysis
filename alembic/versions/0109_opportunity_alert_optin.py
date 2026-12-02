"""Default all rolling opportunity alerts to off; persist explicit symbol opt-ins."""

from alembic import op
import sqlalchemy as sa

revision = "0109_opportunity_alert_optin"
down_revision = "0108_contract_execution"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "opportunity_alert_preference",
        sa.Column("symbol", sa.String(32), primary_key=True),
    )


def downgrade():
    op.drop_table("opportunity_alert_preference")
