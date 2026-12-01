"""Persist simulation high-water marks and per-contract channel latches."""
from alembic import op
from sqlalchemy import Column, JSON

revision = "0107_simulation_signal_state"
down_revision = "0106_retire_contract_presets"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("crypto_simulation_account", Column("signal_state", JSON))


def downgrade():
    op.drop_column("crypto_simulation_account", "signal_state")
