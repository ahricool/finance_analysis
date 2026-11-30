"""Remove the two retired contract presets and their local strategy ledgers."""
from alembic import op

revision = "0106_retire_contract_presets"
down_revision = "0105_crypto_simulation"
branch_labels = None
depends_on = None

RETIRED = "('ema_cross', 'perpetual_drive')"
OBSOLETE_FIELDS = ("fast", "slow", "drive_range_pct", "drive_move_pct", "drive_efficiency", "drive_relative_pct")


def without_fields(column, keys):
    if op.get_context().dialect.name == "postgresql":
        fields = ", ".join(f"'{key}'" for key in keys)
        return f"CAST(CAST({column} AS jsonb) - ARRAY[{fields}] AS json)"
    paths = ", ".join(f"'$.{key}'" for key in keys)
    return f"json_remove({column}, {paths})"


def upgrade():
    # PaperIntent.strategy stores the contract symbol. Signals carry the actual preset
    # in their payload (implicitly EMA in the original format). Protection/exit intents
    # can instead be tied to an entry or to the Paper selection at creation time.
    # Catalog selections have always traded ETHUSDT. Earlier per-symbol configs were legacy.
    op.execute(f"""
        CREATE TEMPORARY TABLE retired_paper_intents AS
        SELECT i.id
        FROM paper_intent i
        LEFT JOIN paper_intent entry ON entry.id = (i.payload ->> 'entry_intent') AND entry.symbol = i.symbol
        LEFT JOIN paper_strategy cfg ON cfg.symbol = i.strategy
        WHERE i.strategy IS NOT NULL AND i.action IN ('SIGNAL', 'CLOSE', 'PROTECT', 'CANCEL')
          AND COALESCE(
            i.payload ->> 'strategy_type',
            CASE WHEN entry.id IS NOT NULL THEN COALESCE(entry.payload ->> 'strategy_type', 'ema_cross') END,
            CASE WHEN i.action = 'SIGNAL' OR i.bar_time IS NOT NULL THEN 'ema_cross' END,
            (SELECT p.strategy FROM crypto_strategy_period p
             WHERE i.symbol = 'ETHUSDT' AND p.environment = 'paper' AND p.started_at <= i.created_at
               AND (p.ended_at IS NULL OR p.ended_at > i.created_at)),
            CASE WHEN i.symbol = 'ETHUSDT' AND EXISTS (
                SELECT 1 FROM crypto_strategy_period p WHERE p.environment = 'paper' AND p.started_at > i.created_at
            ) THEN 'ema_cross' END,
            cfg.config ->> 'strategy_type',
            'ema_cross'
          ) IN {RETIRED}
    """)
    # A user-confirmed close belongs to the account even when the closed position
    # belonged to a retired strategy. Keep its request ID and reconciliation state.
    op.execute("""
        UPDATE paper_intent SET strategy = NULL
        WHERE id IN (SELECT id FROM retired_paper_intents)
          AND action = 'CLOSE' AND (payload ->> 'expected_quantity') IS NOT NULL
    """)
    # A request may already be at Binance even if no order row exists yet. Keep
    # its stable ID in the reconciliation queue, without executable strategy data.
    json_object = "json_build_object" if op.get_context().dialect.name == "postgresql" else "json_object"
    op.execute(f"""
        UPDATE paper_intent SET action = 'RECONCILE', strategy = NULL, bar_time = NULL, reason = NULL,
            payload = CASE WHEN action = 'CANCEL'
                THEN {json_object}('algo', payload -> 'algo', 'exchange_id', payload ->> 'exchange_id')
                ELSE {json_object}('algo', payload -> 'algo') END
        WHERE strategy IS NOT NULL AND id IN (SELECT id FROM retired_paper_intents)
          AND status IN ('SUBMITTING', 'UNKNOWN', 'SUBMITTED', 'PARTIALLY_FILLED')
    """)
    op.execute("DELETE FROM paper_intent WHERE strategy IS NOT NULL AND id IN (SELECT id FROM retired_paper_intents)")
    op.execute("DROP TABLE retired_paper_intents")
    retired_config = f"COALESCE(config ->> 'strategy_type', 'ema_cross') IN {RETIRED}"
    # The last account view can still mark a retired position as strategy-owned.
    # Preserve balances and the history watermark, and require a new reconciliation
    # before a switch or a manual close can use that view.
    if op.get_context().dialect.name == "postgresql":
        incomplete = "CAST(jsonb_set(CAST(payload AS jsonb), '{complete}', 'false') AS json)"
    else:
        incomplete = "json_set(payload, '$.complete', json('false'))"
    op.execute(f"""
        UPDATE paper_account_snapshot SET payload = {incomplete}
        WHERE id = (SELECT MAX(id) FROM paper_account_snapshot)
          AND EXISTS (SELECT 1 FROM paper_strategy WHERE {retired_config})
    """)
    op.execute(f"DELETE FROM paper_strategy WHERE {retired_config}")
    # Old versions included unused EMA/Drive defaults even in the surviving FA presets.
    cleaned = without_fields("config", OBSOLETE_FIELDS)
    op.execute(f"UPDATE paper_strategy SET config = {cleaned} WHERE (config ->> 'strategy_type') IN "
               "('fa_core_elite_1x', 'fa_core_growth_155x', 'fa_strict_trigger_1h')")
    snapshot = without_fields("payload", ("demo_coin_symbols",))
    op.execute(f"UPDATE paper_account_snapshot SET payload = {snapshot} "
               "WHERE (payload ->> 'demo_coin_symbols') IS NOT NULL")
    for table in ("crypto_simulation_trade", "crypto_simulation_account", "crypto_strategy_period"):
        op.execute(f"DELETE FROM {table} WHERE strategy IN {RETIRED}")


def downgrade():
    raise RuntimeError("Retired contract strategy history cannot be restored by a downgrade")
