"""Classify historical messages and require a category on every insert."""

from alembic import op
import sqlalchemy as sa

revision = "0114_notification_types"
down_revision = "0113_contract_risk_state"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("notification", sa.Column("message_type", sa.String(11)))
    op.execute("""UPDATE notification SET message_type = CASE
        WHEN route_type = 'system_error' THEN 'system'
        WHEN route_type = 'report' THEN 'research'
        WHEN title LIKE '%回撤%熔断%' THEN 'risk'
        WHEN title LIKE '%财经日历%' THEN 'calendar'
        WHEN title LIKE '%短线机会%' THEN 'opportunity'
        WHEN title LIKE '日内模拟%' OR title LIKE '%策略模拟%'
             OR title LIKE 'Paper Trade %' OR title LIKE 'Live Trade %' THEN 'trade'
        ELSE 'market' END""")
    with op.batch_alter_table("notification") as batch:
        batch.alter_column("message_type", existing_type=sa.String(11), nullable=False)
        batch.create_check_constraint("notification_message_type", "message_type IN ('research', 'calendar', 'opportunity', 'trade', 'risk', 'market', 'system')")


def downgrade():
    with op.batch_alter_table("notification") as batch:
        batch.drop_constraint("notification_message_type", type_="check")
        batch.drop_column("message_type")
