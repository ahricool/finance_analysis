"""Shared unlevered portfolio targets and isolated Live/Demo exchange commands."""
from alembic import op
import sqlalchemy as sa

revision = "0108_contract_execution"
down_revision = "0107_simulation_signal_state"
branch_labels = depends_on = None


def upgrade():
    op.add_column("crypto_simulation_account", sa.Column("allocation", sa.JSON()))
    op.create_table(
        "contract_execution",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("environment", sa.String(8), nullable=False),
        sa.Column("period_id", sa.Integer()),
        sa.Column("revision", sa.BigInteger()),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(128)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contract_exec_env_status", "contract_execution", ["environment", "status"])
    # Previously the Live switch enabled observation only. Execution requires the administrator's new opt-in.
    op.execute("UPDATE live_trade_control SET enabled = false, updated_at = CURRENT_TIMESTAMP WHERE enabled")
    op.execute("UPDATE paper_strategy SET enabled = false, status = 'LEGACY_EXIT_ONLY'")
    op.execute("UPDATE paper_intent SET status = 'BLOCKED', reason = 'STRATEGY_UPGRADED' "
               "WHERE status = 'QUEUED' AND action = 'SIGNAL'")


def downgrade():
    op.drop_table("contract_execution")
    op.drop_column("crypto_simulation_account", "allocation")
