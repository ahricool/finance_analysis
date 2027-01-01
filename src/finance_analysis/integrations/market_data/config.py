"""Static provider ordering and operational settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from finance_analysis.config.env_parsing import env_int, env_str  # pragma: allowlist secret

from .models import Market, market_from_value
from .registry import (
    BUSINESS_PROFILE,
    DRAGON_TIGER_BOARD,
    LIMIT_UP_POOL,
    LIMIT_DOWN_POOL,
    LIMIT_BREAK_POOL,
    LIMIT_UP_LADDER,
    INDUSTRY_CATALOG,
    STOCK_CLASSIFICATIONS,
    INDEX_QUOTES,
    INDEX_HISTORY,
    INDEX_CONSTITUENTS,
    DAILY_BARS,
    INSTRUMENT_INFO,
    LATEST_MARKET_SNAPSHOT,
    MARKET_INDICES,
    MARKET_STATS,
    MINUTE_BARS,
    REALTIME_QUOTES,
    SECTOR_RANKINGS,
)

FIVE_YEAR_HISTORY_DAYS = 5 * 365

# Maintenance-only ordering; interactive/history/preview reads keep their existing routing.
US_DAILY_SYNC_PROVIDERS = ("alpaca", "yfinance")
CN_STREAM_MINUTE_PROVIDERS = ("sina_intraday", "tencent_intraday")

DEFAULT_PROVIDER_ORDER: dict[tuple[Market, str], tuple[str, ...]] = {
    (Market.CN, BUSINESS_PROFILE): ("akshare_ths", "akshare_cninfo"),
    (Market.US, BUSINESS_PROFILE): ("longbridge", "yfinance"),
    (Market.HK, BUSINESS_PROFILE): ("longbridge", "yfinance"),
    (Market.CN, DRAGON_TIGER_BOARD): ("fuyao",),
    (Market.CN, LIMIT_UP_POOL): ("fuyao",),
    (Market.CN, LIMIT_DOWN_POOL): ("fuyao",),
    (Market.CN, LIMIT_BREAK_POOL): ("fuyao",),
    (Market.CN, LIMIT_UP_LADDER): ("fuyao",),
    (Market.CN, INDUSTRY_CATALOG): ("fuyao",),
    (Market.CN, INDEX_QUOTES): ("fuyao",),
    (Market.CN, INDEX_HISTORY): ("fuyao",),
    (Market.CN, INDEX_CONSTITUENTS): ("fuyao",),
    (Market.CN, DAILY_BARS): ("tickflow", "fuyao", "yfinance"),
    (Market.US, DAILY_BARS): ("yfinance", "tickflow"),
    (Market.HK, DAILY_BARS): ("longbridge", "yfinance"),
    (Market.CN, MINUTE_BARS): ("streaming", *CN_STREAM_MINUTE_PROVIDERS),
    (Market.US, MINUTE_BARS): ("streaming", "longbridge", "yfinance"),
    (Market.HK, MINUTE_BARS): ("streaming", "longbridge"),
    (Market.CN, REALTIME_QUOTES): ("fuyao", "streaming", "longbridge"),
    (Market.US, REALTIME_QUOTES): ("longbridge", "streaming", "yfinance"),
    (Market.HK, REALTIME_QUOTES): ("streaming", "longbridge", "yfinance"),
    (Market.CN, LATEST_MARKET_SNAPSHOT): ("fuyao", "easyquotation"),
    (Market.US, LATEST_MARKET_SNAPSHOT): ("yfinance",),
    (Market.US, STOCK_CLASSIFICATIONS): ("yfinance",),
    (Market.CN, MARKET_INDICES): ("fuyao",),
    (Market.US, MARKET_INDICES): ("longbridge", "yfinance"),
    (Market.HK, MARKET_INDICES): ("longbridge", "yfinance"),
    (Market.CN, MARKET_STATS): ("fuyao",),
    (Market.CN, SECTOR_RANKINGS): ("fuyao",),
    (Market.CN, INSTRUMENT_INFO): ("database", "tickflow", "longbridge", "fuyao", "yfinance"),
    (Market.US, INSTRUMENT_INFO): ("database", "tickflow", "longbridge", "yfinance"),
    (Market.HK, INSTRUMENT_INFO): ("database", "tickflow", "longbridge", "yfinance"),
}


PORTFOLIO_RISK_MINUTE_PROVIDERS: dict[Market, tuple[str, ...]] = {
    Market.CN: ("sina_minute",),
    Market.US: ("yfinance",),
}


def portfolio_risk_minute_providers(market: Market | str) -> tuple[str, ...]:
    key = market_from_value(market)
    try:
        return PORTFOLIO_RISK_MINUTE_PROVIDERS[key]
    except KeyError as exc:
        raise ValueError(f"portfolio_risk has no 5m provider for market={key.value}") from exc


def provider_order(market: Market | str, capability: str) -> tuple[str, ...]:
    order_key = (market_from_value(market), str(capability).strip().lower())
    try:
        return DEFAULT_PROVIDER_ORDER[order_key]
    except KeyError as exc:
        raise ValueError(
            f"No provider order configured for market={order_key[0].value}, capability={order_key[1]}"
        ) from exc


@dataclass(frozen=True, slots=True)
class DataProviderConfig:
    alpaca_api_key: str | None = field(default=None, repr=False)
    alpaca_secret_key: str | None = field(default=None, repr=False)
    fuyao_api_key: str | None = field(default=None, repr=False)
    fuyao_timeout_seconds: float = 10.0
    longbridge_app_key: str | None = None
    longbridge_app_secret: str | None = None
    longbridge_access_token: str | None = None
    prefetch_realtime_quotes: bool = True
    enable_fundamental_pipeline: bool = True
    fundamental_stage_timeout_seconds: float = 1.5
    fundamental_fetch_timeout_seconds: float = 0.8
    fundamental_retry_max: int = 1
    fundamental_cache_ttl_seconds: int = 120
    fundamental_cache_max_entries: int = 256
    market_data_initial_daily_days: int = FIVE_YEAR_HISTORY_DAYS
    market_data_refresh_daily_days: int = 60
    market_data_retention_daily_days: int = FIVE_YEAR_HISTORY_DAYS
    market_data_tickflow_batch_size: int = 100
    market_data_tickflow_max_concurrency: int = 5
    market_data_longbridge_max_concurrency: int = 5
    market_data_longbridge_max_retries: int = 3
    market_data_yfinance_batch_size: int = 100
    market_data_yfinance_max_concurrency: int = 3
    market_data_yfinance_max_retries: int = 3

    @property
    def longbridge_configured(self) -> bool:
        return all((self.longbridge_app_key, self.longbridge_app_secret, self.longbridge_access_token))


@lru_cache(maxsize=1)
def get_data_provider_config() -> DataProviderConfig:
    return DataProviderConfig(
        alpaca_api_key=env_str("ALPACA_API_KEY") or None,
        alpaca_secret_key=env_str("ALPACA_SECRET_KEY") or None,
        fuyao_api_key=env_str("FUYAO_API_KEY") or None,
        fuyao_timeout_seconds=env_int("FUYAO_TIMEOUT_SECONDS", 10, minimum=1),
        longbridge_app_key=env_str("LONGBRIDGE_APP_KEY") or None,
        longbridge_app_secret=env_str("LONGBRIDGE_APP_SECRET") or None,
        longbridge_access_token=env_str("LONGBRIDGE_ACCESS_TOKEN") or None,
        market_data_initial_daily_days=env_int("MARKET_DATA_INITIAL_DAILY_DAYS", FIVE_YEAR_HISTORY_DAYS, minimum=1),
        market_data_refresh_daily_days=env_int("MARKET_DATA_REFRESH_DAILY_DAYS", 60, minimum=1),
        market_data_retention_daily_days=env_int("MARKET_DATA_RETENTION_DAILY_DAYS", FIVE_YEAR_HISTORY_DAYS, minimum=1),
        market_data_tickflow_batch_size=env_int("MARKET_DATA_TICKFLOW_BATCH_SIZE", 100, minimum=1, maximum=100),
        market_data_tickflow_max_concurrency=env_int("MARKET_DATA_TICKFLOW_MAX_CONCURRENCY", 5, minimum=1),
        market_data_longbridge_max_concurrency=env_int(
            "MARKET_DATA_LONGBRIDGE_MAX_CONCURRENCY", 5, minimum=1, maximum=5
        ),
        market_data_longbridge_max_retries=env_int("MARKET_DATA_LONGBRIDGE_MAX_RETRIES", 3, minimum=0),
        market_data_yfinance_batch_size=env_int(
            "MARKET_DATA_YFINANCE_BATCH_SIZE", 100, minimum=1, maximum=200
        ),
        market_data_yfinance_max_concurrency=env_int("MARKET_DATA_YFINANCE_MAX_CONCURRENCY", 3, minimum=1),
        market_data_yfinance_max_retries=min(3, env_int("MARKET_DATA_YFINANCE_MAX_RETRIES", 3, minimum=0)),
    )
