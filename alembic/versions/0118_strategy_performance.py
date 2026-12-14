"""Preserve new excursion observations and bound performance history reads."""

from alembic import op
import sqlalchemy as sa

revision = "0118_strategy_performance"
down_revision = "0117_strategy_pools_leverage"
branch_labels = depends_on = None

INDEXES = (
    ("ix_simulation_strategy_close", "crypto_simulation_trade", ["strategy", "closed"]),
    ("ix_execution_period_symbol", "contract_execution", ["period_id", "symbol"]),
    ("ix_paper_snapshot_time", "paper_account_snapshot", ["observed_at"]),
    ("ix_live_snapshot_time", "live_account_snapshot", ["observed_at"]),
    ("ix_paper_records_window", "paper_exchange_record", ["kind", "symbol", "timestamp"]),
    ("ix_live_records_window", "live_exchange_record", ["kind", "symbol", "timestamp"]),
)


def upgrade():
    op.create_table(
        "crypto_simulation_funding",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("strategy", sa.String(32), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("timestamp", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.Numeric(), nullable=False),
        sa.Column("cost", sa.Numeric(), nullable=False),
    )
    op.create_index("ix_sim_funding_window", "crypto_simulation_funding", ["strategy", "timestamp"])
    op.add_column("crypto_simulation_trade", sa.Column("performance", sa.JSON(), nullable=True))
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns)


def downgrade():
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
    op.drop_table("crypto_simulation_funding")
    op.drop_column("crypto_simulation_trade", "performance")
