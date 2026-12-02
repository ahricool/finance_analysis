"""Remove obsolete per-user delivery endpoints and bot credentials."""

from alembic import op

revision = "0111_forum_notifications"
down_revision = "0110_trade_alerts"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "sqlite":
        op.execute("UPDATE users SET extra = json_remove(extra, '$.notification') "
                   "WHERE json_type(extra, '$.notification') IS NOT NULL")
        return
    op.execute("UPDATE users SET extra = extra - 'notification' WHERE extra ? 'notification'")


def downgrade():
    raise RuntimeError("Removed delivery credentials cannot be restored.")
