"""Persist per-environment peak equity and 15% drawdown circuit breaker state."""
from alembic import op
import sqlalchemy as sa

revision = "0113_contract_risk_state"
down_revision = "0112_opportunity_tracking"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "contract_risk_state",
        sa.Column("environment", sa.String(8), primary_key=True),
        sa.Column("peak_equity", sa.Numeric(), nullable=True),
        sa.Column("peak_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trigger_equity", sa.Numeric(), nullable=True),
        sa.Column("trigger_drawdown", sa.Numeric(), nullable=True),
        sa.Column("liquidating", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("contract_risk_state")
