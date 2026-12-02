"""Opt-in venue trade alerts and exchange fill idempotency."""

from alembic import op
import sqlalchemy as sa

revision = "0110_trade_alerts"
down_revision = "0109_opportunity_alert_optin"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "trade_alert_preference",
        sa.Column("scope", sa.String(96), primary_key=True),
        sa.Column("uid", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "trade_alert_receipt",
        sa.Column("scope", sa.String(16), primary_key=True),
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("fill_id", sa.String(80), primary_key=True),
    )


def downgrade():
    op.drop_table("trade_alert_receipt")
    op.drop_table("trade_alert_preference")
