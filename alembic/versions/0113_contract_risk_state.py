"""Add contract_risk_state and retire legacy single-contract paper_strategy/paper_intent tables.

If legacy paper_strategy/paper_intent records existed or the latest paper_account_snapshot shows
open positions/orders/algos, disable Paper auto-trading and mark
`contract_risk_state(environment='paper', liquidating=True)` so Trader immediately cancels
legacy orders/stops and market-closes all legacy positions on startup.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from alembic import op
import sqlalchemy as sa

revision = "0113_contract_risk_state"
down_revision = "0112_opportunity_tracking"
branch_labels = None
depends_on = None


def _table_has_rows(conn, table_name: str) -> bool:
    return conn.execute(sa.text(f"SELECT 1 FROM {table_name} LIMIT 1")).first() is not None


def _snapshot_has_exposure(conn) -> bool:
    raw = conn.execute(sa.text("SELECT payload FROM paper_account_snapshot ORDER BY id DESC LIMIT 1")).scalar()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    if not isinstance(raw, dict):
        return False
    if raw.get("open_orders") or raw.get("open_algos"):
        return True
    for pos in raw.get("positions") or []:
        if not isinstance(pos, dict):
            continue
        try:
            if Decimal(str(pos.get("positionAmt", "0"))) != 0:
                return True
        except (InvalidOperation, ValueError, TypeError):
            return True
    return False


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

    if op.get_context().as_sql:
        op.drop_table("paper_intent")
        op.drop_table("paper_strategy")
        return

    conn = op.get_bind()
    insp = sa.inspect(conn)
    has_legacy_strategy = insp.has_table("paper_strategy")
    has_legacy_intent = insp.has_table("paper_intent")
    has_paper_snapshot = insp.has_table("paper_account_snapshot")
    legacy_present = (
        (has_legacy_strategy and _table_has_rows(conn, "paper_strategy"))
        or (has_legacy_intent and _table_has_rows(conn, "paper_intent"))
        or (has_paper_snapshot and _snapshot_has_exposure(conn))
    )
    if legacy_present:
        now = datetime.now(timezone.utc)
        if insp.has_table("paper_trade_control"):
            conn.execute(
                sa.text("UPDATE paper_trade_control SET enabled = :disabled, updated_at = :now"),
                {"disabled": False, "now": now},
            )
        conn.execute(
            sa.text(
                "INSERT INTO contract_risk_state (environment, liquidating, updated_at) "
                "VALUES (:env, :liquidating, :now)"
            ),
            {"env": "paper", "liquidating": True, "now": now},
        )
    if has_legacy_intent:
        op.drop_table("paper_intent")
    if has_legacy_strategy:
        op.drop_table("paper_strategy")


def downgrade():
    raise RuntimeError("0113_contract_risk_state is irreversible: dropped legacy paper_strategy/paper_intent tables")
