"""Add the US stocks and ETFs from the 2026-12-11 Binance USDT perpetual market expansion."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

revision = "0116_us_contract_pool"
down_revision = "0115_retire_fa_presets"
branch_labels = None
depends_on = None

# Frozen additions only. The other 11 US contracts were already in the 0096 seed.
STOCKS = """
AAOI AAPL ABBV ACN ADBE AGPU AKAM ALAB AMAT AMC AMD AMGN AMZN ANET APLD APP ARM ASML ASTS AVGO AXTI
BABA BAC BBX BE BMNR BNC BOT BRKB BSP BX CAT CBRS CCJ CEG CIEN COHR COIN COST CRCL CRDO CRM CRML
CRWD CRWV CSCO CVNA CYPH DDOG DELL DIS DJT DKNG EBAY EQT ETN FLEX FLNC FRHC FWDI GEV GLW GME GOOGL
GPRO GS GTLB HD HIMS HOOD HPE HUT IBKR IBM INTC IONQ IREN JNJ JPM KLAC KO LITE LLY LRCX MARA MCD MDB
MDT MELI META MP MRK MRNA MRVL MSFT MSTR NBIS NET NFLX NIO NKE NOK NOW NU NVO OKLO ONDS ORCL OXY
PANW PATH PAYP PDD PENG PFE PLTR PYPL QCOM QNTX RDDT RDW RIVN RKLB RUM SECZ SHAZ SHOP SMCI SMR SNOW
SNPS SOFI SONY STM STRC STXX TEAM TEM TER TSLA TSM TTWO TWST TXN UBER UNH USAR USDEX V VKTX VRT VST
WDC WEN WMT XOM ZM ZS
""".split()
ETFS = """
AMDL ANDD ANUU ARTY BITO BWET DAMD DRAM EIDO EWJ EWT EWY EWZ EWZS GDX IBIT IGV INTW IWM KSTR LYTE
MSTU MUU MVLL NVD NVDL RAM SKDD SKUU SMH SOXX SPY SQQQ TBT TMF TQQQ TSLL TZA URNM UVXY XBI XLE ZCSH
""".split()

# Binance contract base -> US cash ticker at the time of this migration.
ALIASES = {"BBX": "BB", "BRKB": "BRK.B", "QNTX": "QNT", "STXX": "STX", "USDEX": "USDE"}


def seed(connection):
    contracts = sa.table(
        "futures_contract",
        sa.column("symbol", sa.String), sa.column("category", sa.String),
        sa.column("underlying_symbol", sa.String), sa.column("created_at", sa.DateTime(timezone=True)),
    )
    rows = [
        {"symbol": f"{base}USDT", "category": category, "underlying_symbol": f"{ALIASES.get(base, base)}.US",
         "created_at": sa.func.now()}
        for category, bases in (("美股", STOCKS), ("ETF", ETFS)) for base in bases
    ]
    connection.execute(insert(contracts).values(rows).on_conflict_do_nothing(index_elements=["symbol"]))


def upgrade():
    seed(op.get_bind())


def downgrade():
    # Catalog entries may predate the upgrade or now own user data and candle history.
    pass
