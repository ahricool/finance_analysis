"""Add independent crypto strategy simulation accounts and ledger."""
from alembic import op
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, JSON, Numeric, String

revision = "0105_crypto_simulation"
down_revision = "0104_utc_evidence_cutoff"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "crypto_simulation_account",
        Column("strategy", String(32), primary_key=True),
        Column("started", BigInteger, nullable=False),
        Column("evaluated", BigInteger, nullable=False),
        Column("decision", BigInteger),
        Column("quote_time", BigInteger),
        Column("price", Numeric),
        Column("realized", Numeric, nullable=False),
        Column("status", String(32), nullable=False),
    )
    op.create_table(
        "crypto_simulation_trade",
        Column("id", Integer, primary_key=True),
        Column("strategy", String(32), ForeignKey("crypto_simulation_account.strategy"), nullable=False, index=True),
        Column("symbol", String(32), nullable=False),
        Column("opened", BigInteger, nullable=False),
        Column("closed", BigInteger),
        Column("quantity", Numeric, nullable=False),
        Column("entry", Numeric, nullable=False),
        Column("exit", Numeric),
        Column("profit", Numeric),
        Column("reason", String(32)),
        Column("profile", JSON),
        Column("stage", Integer, nullable=False),
    )


def downgrade():
    op.drop_table("crypto_simulation_trade")
    op.drop_table("crypto_simulation_account")
