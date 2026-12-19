"""Rename the TradFi preset without resetting accounts, commands or trade history."""

from alembic import op

revision = "0121_tradfi_strategy_key"
down_revision = "0120_retire_minute_forecast"
branch_labels = depends_on = None

OLD = "soxl_us_open_micro_flag_1x"
NEW = "tradfi_trend_recovery_4h_1x"


def _rename(source, target):
    # The trade FK is immediate. Copy the parent first, move references, then
    # remove the old key. A conflicting account or preference aborts the transaction.
    fields = "started, evaluated, decision, signal_state, allocation, quote_time, price, realized, status"
    op.execute(f"""
        INSERT INTO crypto_simulation_account (strategy, {fields})
        SELECT '{target}', {fields} FROM crypto_simulation_account WHERE strategy = '{source}'
    """)
    for table in ("crypto_simulation_trade", "crypto_simulation_funding", "crypto_strategy_period"):
        op.execute(f"UPDATE {table} SET strategy = '{target}' WHERE strategy = '{source}'")
    op.execute(f"DELETE FROM crypto_simulation_account WHERE strategy = '{source}'")

    # Exchange records are raw facts. Their strategy labels come from the
    # command payload on read, including orders awaiting reconciliation.
    if op.get_context().dialect.name == "postgresql":
        payload = f"CAST(jsonb_set(CAST(payload AS jsonb), '{{strategy}}', to_jsonb(CAST('{target}' AS text))) AS json)"
    else:
        payload = f"json_set(payload, '$.strategy', '{target}')"
    op.execute(f"""
        UPDATE contract_execution SET payload = {payload}
        WHERE payload ->> 'strategy' = '{source}'
    """)
    op.execute(f"""
        UPDATE trade_alert_preference SET scope = 'contract:{target}'
        WHERE scope = 'contract:{source}'
    """)
    position = "strpos" if op.get_context().dialect.name == "postgresql" else "instr"
    op.execute(f"""
        UPDATE notification SET title = replace(title, '{source}', '{target}'),
                                content = replace(content, '{source}', '{target}')
        WHERE message_type = 'trade'
          AND ({position}(title, '{source}') > 0 OR {position}(content, '{source}') > 0)
    """)


def upgrade():
    _rename(OLD, NEW)


def downgrade():
    _rename(NEW, OLD)
