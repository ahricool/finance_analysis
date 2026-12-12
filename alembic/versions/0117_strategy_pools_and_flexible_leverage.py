"""Register headline crypto contracts and opt existing accounts into fixed leverage."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

revision = "0117_strategy_pools_leverage"
down_revision = "0116_us_contract_pool"
branch_labels = None
depends_on = None


def seed(connection):
    contracts = sa.table("futures_contract", sa.column("symbol", sa.String), sa.column("category", sa.String),
                         sa.column("underlying_symbol", sa.String), sa.column("created_at", sa.DateTime(timezone=True)))
    # Freeze this revision's membership, including any former defaults removed by an administrator.
    seeds = (
        ("BTC", "加密货币", "BTC.CRYPTO"), ("ETH", "加密货币", "ETH.CRYPTO"), ("SOL", "加密货币", "SOL.CRYPTO"),
        ("BNB", "加密货币", "BNB.CRYPTO"), ("XRP", "加密货币", "XRP.CRYPTO"),
        ("XAU", "黄金", "XAU.OTHER"), ("XAG", "白银", "XAG.OTHER"),
        ("CL", "WTI原油", "CL.OTHER"), ("QQQ", "ETF", "QQQ.US"), ("SPY", "ETF", "SPY.US"), ("EWY", "ETF", "EWY.US"),
        ("NVDA", "美股", "NVDA.US"), ("MU", "美股", "MU.US"), ("SNDK", "美股", "SNDK.US"),
        ("SKHYNIX", "韩股", "SKHYNIX.OTHER"),
    )
    rows = [dict(symbol=base + "USDT", category=category, underlying_symbol=underlying, created_at=sa.func.now())
            for base, category, underlying in seeds]
    connection.execute(insert(contracts).values(rows).on_conflict_do_nothing(index_elements=["symbol"]))


def upgrade():
    seed(op.get_bind())
    for table in ("paper_trade_control", "live_trade_control"):
        op.add_column(table, sa.Column("leverage_mode", sa.String(16), nullable=False, server_default="fixed"))


def downgrade():
    for table in ("paper_trade_control", "live_trade_control"):
        op.drop_column(table, "leverage_mode")
    # Registered contracts can own candle history after the upgrade.
