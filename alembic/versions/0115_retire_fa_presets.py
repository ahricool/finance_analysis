"""Retire three FA contract presets and their strategy-owned ledgers."""
from alembic import op

revision = "0115_retire_fa_presets"
down_revision = "0114_notification_types"
branch_labels = None
depends_on = None

RETIRED = "('fa_core_elite_1x', 'fa_core_growth_155x', 'fa_strict_trigger_1h')"


def upgrade():
    for env in ("paper", "live"):
        op.execute(f"""
            UPDATE {env}_trade_control SET enabled = false, updated_at = CURRENT_TIMESTAMP
            WHERE enabled AND EXISTS (
                SELECT 1 FROM crypto_strategy_period WHERE environment = '{env}'
                  AND ended_at IS NULL AND strategy IN {RETIRED}
            )
        """)

    # CHECK rows only carry a period. Other commands may also carry a strategy tag.
    owned = f"""(period_id IN (SELECT id FROM crypto_strategy_period WHERE strategy IN {RETIRED})
                 OR payload ->> 'strategy' IN {RETIRED})"""
    # Preserve the exchange client ID and order facts for reconciliation and any existing
    # protection. An order sent before the upgrade may still fill after the migration.
    if op.get_context().dialect.name == "postgresql":
        receipt = """CAST((CAST(payload AS jsonb) - ARRAY['strategy', 'weight', 'equity'])
                          || jsonb_build_object('reconcile_only', true) AS json)"""
    else:
        receipt = """json_set(json_remove(payload, '$.strategy', '$.weight', '$.equity'),
                              '$.reconcile_only', json('true'))"""
    op.execute(f"""
        UPDATE contract_execution SET period_id = NULL, revision = NULL, reason = NULL,
            payload = {receipt}
        WHERE {owned} AND action IN ('MARKET', 'STOP')
          AND status IN ('SENDING', 'UNKNOWN', 'ACCEPTED', 'WORKING', 'CANCELING')
    """)
    op.execute(f"DELETE FROM contract_execution WHERE {owned}")
    op.execute(f"DELETE FROM trade_alert_preference WHERE substr(scope, 1, 9) = 'contract:' "
               f"AND substr(scope, 10) IN {RETIRED}")
    op.execute("""
        DELETE FROM notification WHERE uid IS NULL AND message_type = 'trade' AND title IN (
            '合约策略模拟 · FA 核心精选 · 成交', '合约策略模拟 · FA 核心精选 1x · 成交',
            '合约策略模拟 · FA 核心进取 · 成交', '合约策略模拟 · FA 核心进取 1.55x · 成交',
            '合约策略模拟 · FA 顺势突破 1h · 成交'
        )
    """)
    for table in ("crypto_simulation_trade", "crypto_simulation_account", "crypto_strategy_period"):
        op.execute(f"DELETE FROM {table} WHERE strategy IN {RETIRED}")


def downgrade():
    raise RuntimeError("Retired FA contract strategy history cannot be restored by a downgrade")
