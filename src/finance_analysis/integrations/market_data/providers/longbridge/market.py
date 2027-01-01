# -*- coding: utf-8 -*-
"""
===================================
LongbridgeProvider - 长桥市场数据能力
===================================

数据来源：长桥 OpenAPI (https://open.longbridge.com)
特点：覆盖美股 + 港股 + A 股已知标的，可计算量比/换手率/PE 等 yfinance 缺失字段
定位：美股/港股兜底数据源；A 股日内任务可用它补充单标的 quote / minute bars

关键策略：
1. 组合 quote + static_info 接口计算 turnover_rate / pe_ratio / total_mv
2. 通过 history_candlesticks 计算 volume_ratio（近5日均量比）
3. 懒加载 QuoteContext，首次调用时才建立连接
4. static_info 进程内短缓存，减少重复请求（默认 24h，可调；见 LONGBRIDGE_STATIC_INFO_TTL_SECONDS）

凭证：`LONGBRIDGE_APP_KEY` / `LONGBRIDGE_APP_SECRET` / `LONGBRIDGE_ACCESS_TOKEN`。
可选：`LONGBRIDGE_STATIC_INFO_TTL_SECONDS`；SDK `language` 取自 `REPORT_LANGUAGE`；SDK 文件日志默认关闭；
`LONGBRIDGE_HTTP_URL` / `LONGBRIDGE_QUOTE_WS_URL` / `LONGBRIDGE_TRADE_WS_URL` / `LONGBRIDGE_REGION` （见官方文档默认值）。
"""

import logging
import os
import time
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional, Dict, Any, List
from zoneinfo import ZoneInfo

import pandas as pd

from finance_analysis.core.retry import retry_call

from finance_analysis.integrations.market_data.codes import is_bse_code, normalize_stock_code  # pragma: allowlist secret
from finance_analysis.integrations.market_data.models import (  # pragma: allowlist secret
    Adjustment,
    BatchBarResult,
    BatchInstrumentResult,
    BatchQuoteResult,
    DailyBarsRequest,
    InstrumentInfo,
    InstrumentRequest,
    Market,
    MarketIndex,
    MinuteBarsRequest,
    QuoteRequest,
)
from finance_analysis.integrations.market_data.normalizer import (  # pragma: allowlist secret
    STANDARD_COLUMNS,
    bars_from_frame,
    canonical_symbol,
    currency_for_market,
    infer_market,
    quote_from_value,
)
from finance_analysis.integrations.market_data.realtime_types import UnifiedRealtimeQuote, RealtimeSource, safe_float  # pragma: allowlist secret
from finance_analysis.integrations.market_data.providers.longbridge.normalizer import (  # pragma: allowlist secret
    longbridge_datetime_to_utc,
    longbridge_market_from_symbol,
    normalize_longbridge_volume,
    try_parse_longbridge_datetime,
)
from finance_analysis.integrations.market_data.providers.us_index_mapping import is_us_stock_code, is_us_index_code  # pragma: allowlist secret
from finance_analysis.core.logging import log_external_call_exception  # pragma: allowlist secret

logger = logging.getLogger(__name__)

_DEFAULT_STATIC_INFO_TTL = 86400  # 24h
_DEFAULT_CONNECTION_COOLDOWN_SECONDS = 15


def _static_info_ttl_seconds() -> int:
    """TTL for static_info cache; 0 disables caching (always fetch)."""
    raw = os.getenv("LONGBRIDGE_STATIC_INFO_TTL_SECONDS", "").strip()
    if raw == "":
        return _DEFAULT_STATIC_INFO_TTL
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_STATIC_INFO_TTL


def _connection_cooldown_seconds() -> int:
    """Cooldown after connection-close errors to avoid reconnect thrashing."""
    raw = os.getenv("LONGBRIDGE_CONNECTION_COOLDOWN_SECONDS", "").strip()
    if raw == "":
        return _DEFAULT_CONNECTION_COOLDOWN_SECONDS
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_CONNECTION_COOLDOWN_SECONDS


_REGION_URL_MAP: Dict[str, Dict[str, str]] = {
    "cn": {
        "http_url": "https://openapi.longbridge.cn",
        "quote_ws_url": "wss://openapi-quote.longbridge.cn/v2",
        "trade_ws_url": "wss://openapi-trade.longbridge.cn/v2",
    },
    "hk": {
        "http_url": "https://openapi.longbridge.com",
        "quote_ws_url": "wss://openapi-quote.longbridge.com/v2",
        "trade_ws_url": "wss://openapi-trade.longbridge.com/v2",
    },
}


def _sanitize_longbridge_env() -> None:
    """Remove empty-string LONGBRIDGE_*_URL env vars.

    GitHub Actions sets ``LONGBRIDGE_HTTP_URL: ${{ vars.X || secrets.X }}``
    which resolves to an empty string ``""`` when neither var nor secret is
    configured.  The Rust SDK's ``Config.from_apikey()`` auto-reads these
    env vars, and an empty string is *not* the same as "unset" — it causes
    the SDK to use a blank URL, which breaks the WebSocket handshake and
    results in "context dropped" / "Client is closed" within milliseconds.

    Also mirrors ``LONGBRIDGE_REGION`` → ``LONGPORT_REGION`` because the
    Rust SDK's internal ``is_cn()`` function only checks ``LONGPORT_REGION``
    (not ``LONGBRIDGE_REGION``) when deciding which default endpoints to use.
    """
    for key in (
        "LONGBRIDGE_HTTP_URL",
        "LONGBRIDGE_QUOTE_WS_URL",
        "LONGBRIDGE_TRADE_WS_URL",
        "LONGBRIDGE_ENABLE_OVERNIGHT",
        "LONGBRIDGE_PUSH_CANDLESTICK_MODE",
        "LONGBRIDGE_PRINT_QUOTE_PACKAGES",
        "LONGBRIDGE_REGION",
        "LONGBRIDGE_STATIC_INFO_TTL_SECONDS",
        "LONGBRIDGE_LOG_PATH",
    ):
        val = os.environ.get(key)
        if val is not None and val.strip() == "":
            del os.environ[key]
            logger.debug("[Longbridge] 删除空环境变量 %s", key)

    os.environ.setdefault("LONGBRIDGE_ENABLE_OVERNIGHT", "true")

    # App default: quiet (false). Matches README / docs/full-guide / .env.example; SDK alone may default verbose.
    if "LONGBRIDGE_PRINT_QUOTE_PACKAGES" not in os.environ:
        os.environ["LONGBRIDGE_PRINT_QUOTE_PACKAGES"] = "false"

    # Do not set LONGBRIDGE_LOG_PATH automatically. The SDK writes every
    # real-time quote/candlestick push at INFO and does not enforce retention,
    # which can consume several GiB per trading day. Operators may still set
    # the environment variable explicitly for short-lived diagnostics.

    region = (os.getenv("LONGBRIDGE_REGION") or "").strip().lower()
    if region:
        if not os.environ.get("LONGPORT_REGION"):
            os.environ["LONGPORT_REGION"] = region
            logger.debug("[Longbridge] 同步 LONGPORT_REGION=%s", region)

        urls = _REGION_URL_MAP.get(region, {})
        for env_name, default_url in (
            ("LONGBRIDGE_HTTP_URL", urls.get("http_url")),
            ("LONGBRIDGE_QUOTE_WS_URL", urls.get("quote_ws_url")),
            ("LONGBRIDGE_TRADE_WS_URL", urls.get("trade_ws_url")),
        ):
            if default_url and not os.environ.get(env_name):
                os.environ[env_name] = default_url
                logger.debug("[Longbridge] 根据 REGION=%s 设置 %s=%s", region, env_name, default_url)


def _longbridge_config_kwargs() -> Dict[str, Any]:
    """Optional kwargs for ``Config.from_apikey`` (Longbridge OpenAPI SDK)."""
    try:
        import inspect
        from longbridge.openapi import Config, Language, PushCandlestickMode
    except Exception:
        return {}

    try:
        params = inspect.signature(Config.from_apikey).parameters
    except Exception:
        return {}

    kw: Dict[str, Any] = {}

    if "enable_print_quote_packages" in params:
        # Unset / empty → False (quiet); SDK default would be verbose — we opt in explicitly.
        raw = os.getenv("LONGBRIDGE_PRINT_QUOTE_PACKAGES")
        if raw is None or not str(raw).strip():
            kw["enable_print_quote_packages"] = False
        else:
            raw_norm = str(raw).strip().lower()
            kw["enable_print_quote_packages"] = raw_norm not in ("0", "false", "no")

    for pname, envname in (
        ("http_url", "LONGBRIDGE_HTTP_URL"),
        ("quote_ws_url", "LONGBRIDGE_QUOTE_WS_URL"),
        ("trade_ws_url", "LONGBRIDGE_TRADE_WS_URL"),
    ):
        if pname in params:
            v = os.getenv(envname, "").strip()
            if v:
                kw[pname] = v

    if "language" in params:
        try:
            from finance_analysis.reporting.localization import normalize_report_language  # pragma: allowlist secret

            rl = normalize_report_language(os.getenv("REPORT_LANGUAGE"), default="zh")
            if rl == "zh":
                kw["language"] = Language.ZH_CN
            elif rl == "en":
                kw["language"] = Language.EN
        except Exception as e:
            logger.debug("Longbridge language from REPORT_LANGUAGE skipped: %s", e)

    if "enable_overnight" in params:
        o = os.getenv("LONGBRIDGE_ENABLE_OVERNIGHT", "").strip().lower()
        if o:
            kw["enable_overnight"] = o in ("1", "true", "yes")

    if "push_candlestick_mode" in params:
        cm = os.getenv("LONGBRIDGE_PUSH_CANDLESTICK_MODE", "").strip().lower()
        if cm == "realtime":
            kw["push_candlestick_mode"] = PushCandlestickMode.Realtime
        elif cm == "confirmed":
            kw["push_candlestick_mode"] = PushCandlestickMode.Confirmed
        elif cm:
            logger.warning("Unknown LONGBRIDGE_PUSH_CANDLESTICK_MODE=%r; use realtime or confirmed", cm)

    return kw


def build_longbridge_config(*, language=None) -> Any:
    """Build the shared SDK Config used by synchronous and streaming clients."""
    from longbridge.openapi import Config

    _sanitize_longbridge_env()
    try:
        from finance_analysis.integrations.market_data.config import get_data_provider_config  # pragma: allowlist secret

        app_config = get_data_provider_config()
        app_key = app_config.longbridge_app_key
        app_secret = app_config.longbridge_app_secret
        access_token = app_config.longbridge_access_token
    except Exception:
        app_key = os.getenv("LONGBRIDGE_APP_KEY")
        app_secret = os.getenv("LONGBRIDGE_APP_SECRET")
        access_token = os.getenv("LONGBRIDGE_ACCESS_TOKEN")

    if not (app_key and app_secret and access_token):
        raise RuntimeError("Longbridge credentials are not configured")

    for key, value in {
        "LONGBRIDGE_APP_KEY": app_key,
        "LONGBRIDGE_APP_SECRET": app_secret,
        "LONGBRIDGE_ACCESS_TOKEN": access_token,
    }.items():
        if value and not os.environ.get(key):
            os.environ[key] = value

    if language is not None:
        options = _longbridge_config_kwargs()
        options["language"] = language
        return Config.from_apikey(app_key, app_secret, access_token, **options)

    config = None
    for factory_name in ("from_apikey_env", "from_env"):
        factory = getattr(Config, factory_name, None)
        if factory is None:
            continue
        try:
            config = factory()
            logger.info("[Longbridge] Config.%s() 成功", factory_name)
            break
        except Exception as exc:
            logger.debug("[Longbridge] Config.%s() 失败: %s", factory_name, exc)

    if config is None:
        config = Config.from_apikey(app_key, app_secret, access_token, **_longbridge_config_kwargs())
        logger.info("[Longbridge] Config.from_apikey() 创建成功")

    region = os.getenv("LONGBRIDGE_REGION") or os.getenv("LONGPORT_REGION") or "(auto)"
    logger.info(
        "[Longbridge] 配置: region=%s, http=%s, quote_ws=%s",
        region,
        os.getenv("LONGBRIDGE_HTTP_URL", "(default)"),
        os.getenv("LONGBRIDGE_QUOTE_WS_URL", "(default)"),
    )
    return config


def _is_us_code(stock_code: str) -> bool:
    normalized = stock_code.strip().upper()
    return is_us_stock_code(normalized) or is_us_index_code(normalized)


def _is_hk_code(stock_code: str) -> bool:
    normalized = (stock_code or "").strip().upper()
    if normalized.startswith("HK"):
        digits = normalized[2:]
        return digits.isdigit() and 1 <= len(digits) <= 5
    if normalized.endswith(".HK"):
        return True
    if normalized.isdigit() and len(normalized) == 5:
        return True
    return False


def _to_longbridge_symbol(stock_code: str) -> Optional[str]:
    """Convert internal stock code to Longbridge symbol format.

    Examples:
        AAPL      -> AAPL.US
        HK00700   -> 0700.HK
        00700     -> 0700.HK (5-digit pure number treated as HK)
        600519    -> 600519.SH
        000568    -> 000568.SZ
    """
    code = stock_code.strip()
    upper = code.upper()

    if upper.endswith(".US"):
        return upper
    if upper.endswith(".HK"):
        return upper
    if upper.endswith(".SH") or upper.endswith(".SZ"):
        return upper
    if upper.endswith(".SS"):
        base = upper[:-3]
        if base.isdigit() and len(base) == 6:
            return f"{base}.SH"

    if _is_us_code(code):
        return f"{upper}.US"

    if _is_hk_code(code):
        upper = code.upper()
        if upper.startswith("HK"):
            digits = upper[2:]
        else:
            digits = upper
        digits = digits.lstrip("0") or "0"
        return f"{digits.zfill(4)}.HK"

    normalized = normalize_stock_code(code)
    if normalized.isdigit() and len(normalized) == 6 and not is_bse_code(normalized):
        if normalized.startswith(("6", "5", "9")):
            return f"{normalized}.SH"
        return f"{normalized}.SZ"

    return None


def to_longbridge_symbol(code: str) -> str:
    """Longbridge already uses the application's canonical symbol format."""
    from finance_analysis.database.models.stock import validate_instrument_code  # pragma: allowlist secret

    canonical = str(code or "").strip().upper()
    if canonical.endswith(".US"):
        market = "US"
    elif canonical.endswith(".HK"):
        market = "HK"
    elif canonical.endswith((".SH", ".SZ")):
        market = "CN"
    else:
        raise ValueError(f"Canonical market suffix required for Longbridge: {code}")
    return validate_instrument_code(market, canonical)


class LongbridgeProvider:
    """
    长桥 OpenAPI 数据源实现

    优先级: 5（最低，作为美股/港股最后兜底）
    数据来源: Longbridge OpenAPI

    通过组合多个 API 计算 yfinance 缺失的指标:
    - turnover_rate = volume / circulating_shares * 100
    - volume_ratio = today_volume / avg_5day_volume
    - pe_ratio = price / eps_ttm
    """

    name = "longbridge"
    _HISTORY_PAGE_SIZE = 1000
    _QUOTE_BATCH_SIZE = 100

    _CONNECTION_ERRORS = ("client is closed", "context closed", "connection closed")

    def __init__(self):
        self._ctx = None
        self._fundamentals = None
        self._next_company_request = 0.0
        self._config = None
        self._ctx_lock = threading.Lock()
        self._available = None
        self._cooldown_until = 0.0
        # {symbol: (StaticInfo, timestamp)}
        self._static_cache: Dict[str, Any] = {}
        self._static_cache_lock = threading.Lock()

    @staticmethod
    def to_longbridge_symbol(code: str) -> str:
        return to_longbridge_symbol(code)

    def fetch_business_profile(self, symbol: str) -> str | None:
        from longbridge.openapi import FundamentalContext, Language

        # Shared across the US and HK portions of a single serial maintenance batch.
        if self._fundamentals is None:
            self._fundamentals = FundamentalContext(build_longbridge_config(language=Language.ZH_CN))
        time.sleep(max(0.0, self._next_company_request - time.monotonic()))
        self._next_company_request = time.monotonic() + 0.65
        return self._fundamentals.company(self.to_longbridge_symbol(symbol)).profile

    def fetch_daily_bars(self, request: DailyBarsRequest) -> BatchBarResult:
        if request.adjustment is not Adjustment.RAW:
            raise ValueError("Longbridge storage reads must use adjustment='raw'")
        result = BatchBarResult()
        for value in request.symbols:
            symbol = canonical_symbol(value)
            market = infer_market(symbol)
            try:
                frame = self._fetch_daily_frame(
                    SimpleNamespace(code=symbol, market=market.value),
                    request.start_date,
                    request.end_date,
                )
                bars = bars_from_frame(
                    frame,
                    symbol=symbol,
                    provider=self.name,
                    interval="1d",
                    adjustment=Adjustment.RAW,
                )
                if bars:
                    result.data[symbol] = bars
                    result.providers_used[symbol] = self.name
                else:
                    result.missing_symbols.append(symbol)
            except Exception as exc:
                result.failed_symbols[symbol] = str(exc)
        return result

    def fetch_minute_bars(self, request: MinuteBarsRequest) -> BatchBarResult:
        if request.interval != "1m":
            raise ValueError("Longbridge history router currently supports interval=1m")
        result = BatchBarResult()
        for value in request.symbols:
            symbol = canonical_symbol(value)
            market = infer_market(symbol)
            try:
                frame = self._fetch_minute_frame(
                    SimpleNamespace(code=symbol, market=market.value),
                    request.start_time,
                    request.end_time,
                    **({"session_type": "all"} if request.include_extended else {}),
                )
                bars = bars_from_frame(frame, symbol=symbol, provider=self.name, interval=request.interval)
                if bars:
                    result.data[symbol] = bars
                    result.providers_used[symbol] = self.name
                else:
                    result.missing_symbols.append(symbol)
            except Exception as exc:
                result.failed_symbols[symbol] = str(exc)
        return result

    def fetch_quotes(self, request: QuoteRequest) -> BatchQuoteResult:
        result = BatchQuoteResult()
        ordered = [canonical_symbol(value) for value in request.symbols]
        if not ordered:
            return result
        if not self.is_available_for_request("realtime_quote"):
            result.missing_symbols.extend(ordered)
            return result
        ctx = self._get_ctx()
        if ctx is None:
            result.missing_symbols.extend(ordered)
            return result
        canonical_by_lb: Dict[str, list[str]] = {}
        lb_symbols: list[str] = []
        for symbol in ordered:
            lb = _to_longbridge_symbol(symbol)
            if lb is None:
                result.missing_symbols.append(symbol)
                continue
            if lb not in canonical_by_lb:
                canonical_by_lb[lb] = []
                lb_symbols.append(lb)
            canonical_by_lb[lb].append(symbol)
        snapshots: Dict[str, Any] = {}
        for offset in range(0, len(lb_symbols), self._QUOTE_BATCH_SIZE):
            batch = lb_symbols[offset : offset + self._QUOTE_BATCH_SIZE]
            api_start = time.time()
            try:
                for raw in retry_call(lambda symbols=batch: ctx.quote(symbols)):
                    snapshots[str(getattr(raw, "symbol", "") or "")] = raw
            except Exception as exc:
                log_external_call_exception(
                    logger,
                    provider="longbridge",
                    operation="quote",
                    exc=exc,
                    symbol=",".join(batch),
                    params={"symbols": batch},
                    elapsed=time.time() - api_start,
                )
                if self._is_connection_error(exc):
                    self._mark_connection_cooldown(exc)
                for lb in batch:
                    for symbol in canonical_by_lb[lb]:
                        result.failed_symbols[symbol] = str(exc)
        self._prefetch_static_info([lb for lb in lb_symbols if lb in snapshots])
        fetched_at = datetime.now(timezone.utc)
        for symbol in ordered:
            if symbol in result.failed_symbols or symbol in result.missing_symbols:
                continue
            lb = _to_longbridge_symbol(symbol)
            try:
                unified = self._unified_from_snapshot(symbol, lb, snapshots.get(lb or ""), fetched_at)
                quote = quote_from_value(
                    unified.to_dict() if unified is not None else None, symbol=symbol, provider=self.name
                )
            except Exception as exc:
                result.failed_symbols[symbol] = str(exc)
                continue
            if quote is None:
                result.missing_symbols.append(symbol)
            else:
                result.data[symbol] = quote
                result.providers_used[symbol] = self.name
        return result

    def get_instrument_info(self, request: InstrumentRequest) -> BatchInstrumentResult:
        result = BatchInstrumentResult()
        for value in request.symbols:
            symbol = canonical_symbol(value)
            market = infer_market(symbol)
            try:
                info = self._get_static_info(self.to_longbridge_symbol(symbol))
                name = (
                    str(
                        getattr(info, "name_cn", "") or getattr(info, "name_zh", "") or getattr(info, "name_en", "")
                    ).strip()
                    if info is not None
                    else ""
                )
                if not name:
                    result.missing_symbols.append(symbol)
                    continue
                currency = str(getattr(info, "currency", "") or currency_for_market(market))
                result.data[symbol] = InstrumentInfo(
                    symbol=symbol,
                    market=market,
                    name=name,
                    provider=self.name,
                    currency=currency,
                    exchange=str(getattr(info, "exchange", "") or "") or None,
                    instrument_type=self._security_type(info),
                )
                result.providers_used[symbol] = self.name
            except Exception as exc:
                result.failed_symbols[symbol] = str(exc)
        return result

    @staticmethod
    def _security_type(info) -> str | None:
        # Do not infer STOCK from a broad equity board: it can also contain ETFs.
        kind = str(getattr(info, "instrument_type", "") or getattr(info, "type", "")).lower()
        if kind in {"stock", "etf", "index"}:
            return kind
        board = getattr(info, "board", None)
        board_name = getattr(board, "__name__", str(board)).rsplit(".", 1)[-1]
        if board_name in {"USDJI", "USNSDQ", "HKHS", "CNIX", "SPXIndex", "VIXIndex"}:
            return "index"
        return None

    def fetch_instruments(self, market: str) -> list[dict[str, Any]]:
        """Security Master fallback only, never scheduled Daily Bar fallback.

        SDK/server versions differ in directory support. Unsupported markets or
        unavailable security types fail closed; never turn untyped ETFs into STOCK.
        Fallback results are never sufficient for mass DELISTED reconciliation.
        """
        from longbridge.openapi import Market as SDKMarket

        normalized = str(getattr(market, "value", market)).upper()
        if normalized not in {"CN", "US", "HK"}:
            raise ValueError(f"Unsupported instrument market: {market}")
        ctx = self._get_ctx()
        if ctx is None:
            raise RuntimeError("Longbridge context unavailable")
        securities = retry_call(lambda: ctx.security_list(getattr(SDKMarket, normalized)))
        if not securities:
            raise ValueError(f"Longbridge returned no {normalized} directory")
        records = []
        for offset in range(0, len(securities), 100):
            batch = securities[offset : offset + 100]
            infos = retry_call(lambda: ctx.static_info([item.symbol for item in batch]))
            for info in infos:
                kind = self._security_type(info)
                if kind is None:
                    raise ValueError(f"Longbridge directory lacks reliable security type for {info.symbol}")
                code = canonical_symbol(info.symbol)
                records.append(
                    {
                        "market": normalized,
                        "code": code,
                        "native_code": code.rsplit(".", 1)[0],
                        "name": info.name_cn or info.name_en,
                        "instrument_type": kind.upper(),
                        "currency": info.currency,
                        "source": "LONGBRIDGE",
                    }
                )
        return records

    def get_indices(self, market: Market) -> list[MarketIndex]:
        symbols = {
            Market.US: (("SPX.US", "标普500指数"), ("DJI.US", "道琼斯工业指数"), ("IXIC.US", "纳斯达克综合指数")),
            Market.HK: (("HSI.HK", "恒生指数"), ("HSCEI.HK", "恒生中国企业指数"), ("HSTECH.HK", "恒生科技指数")),
        }.get(market, ())
        quotes = (
            self.fetch_quotes(QuoteRequest(tuple(symbol for symbol, _ in symbols))) if symbols else BatchQuoteResult()
        )
        result: list[MarketIndex] = []
        for symbol, name in symbols:
            quote = quotes.data.get(symbol)
            if quote is None or quote.price is None:
                continue
            result.append(
                MarketIndex(
                    symbol=symbol,
                    name=name,
                    market=market,
                    provider=self.name,
                    price=quote.price,
                    change=quote.change_amount or 0,
                    change_pct=quote.change_pct or 0,
                    volume=quote.volume,
                    amount=quote.amount,
                )
            )
        return result

    def _fetch_daily_frame(self, symbol, start_date: date, end_date: date) -> pd.DataFrame:
        """Page the SDK history endpoint; never use recent ``candlesticks``."""
        candles = self._fetch_history_pages(
            symbol=symbol,
            period_name="Day",
            start_time=datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc),
            end_time=datetime.combine(end_date + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc),
            data_type="daily",
        )
        rows = [
            self._history_candle_row(
                item,
                minute=False,
                market=symbol.market,
            )
            for item in candles
        ]
        frame = pd.DataFrame(rows)
        if not frame.empty:
            frame = frame[(frame["date"] >= start_date) & (frame["date"] <= end_date)]
            frame = frame.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
        return frame

    def _fetch_minute_frame(
        self,
        symbol,
        start_time: datetime,
        end_time: datetime,
        session_type: str = "regular",
    ) -> pd.DataFrame:
        if session_type not in {"regular", "all"}:
            raise ValueError("Unsupported minute session type")
        candles = self._fetch_history_pages(
            symbol=symbol,
            period_name="Min_1",
            start_time=start_time,
            end_time=end_time,
            data_type="minute",
            include_extended=session_type == "all",
        )
        frame = pd.DataFrame(
            [
                self._history_candle_row(
                    item,
                    minute=True,
                    market=symbol.market,
                )
                for item in candles
            ]
        )
        if not frame.empty:
            times = pd.to_datetime(frame["bar_time"], utc=True)
            frame["bar_time"] = times
            frame = frame[(times >= start_time.astimezone(timezone.utc)) & (times < end_time.astimezone(timezone.utc))]
            frame = frame.drop_duplicates("bar_time", keep="last").sort_values("bar_time").reset_index(drop=True)
        return frame

    def _fetch_history_pages(
        self, *, symbol, period_name: str, start_time: datetime, end_time: datetime, data_type: str,
        include_extended: bool = False,
    ):
        from longbridge.openapi import AdjustType, Period, TradeSessions

        ctx = self._get_ctx()
        if ctx is None:
            raise RuntimeError(
                f"provider={self.name} market={symbol.market} code={symbol.code} data_type={data_type} "
                f"requested_range={start_time.isoformat()}..{end_time.isoformat()} "
                "reason=Longbridge credentials or QuoteContext unavailable"
            )
        provider_symbol = self.to_longbridge_symbol(symbol.code)
        period = getattr(Period, period_name)
        cursor = end_time
        collected: list[Any] = []
        seen_timestamps: set[datetime] = set()
        try:
            while cursor > start_time:
                # SDK 4.3.2 signature is positional-only:
                # (symbol, period, adjust_type, forward, count, time, trade_sessions).
                page = retry_call(lambda: ctx.history_candlesticks_by_offset(
                    provider_symbol,
                    period,
                    AdjustType.NoAdjust,
                    False,
                    self._HISTORY_PAGE_SIZE,
                    cursor,
                    TradeSessions.All if include_extended else TradeSessions.Intraday,
                ))
                if not page:
                    break
                oldest: Optional[datetime] = None
                new_count = 0
                for candle in page:
                    timestamp = longbridge_datetime_to_utc(getattr(candle, "timestamp", None), cursor)
                    if timestamp in seen_timestamps:
                        continue
                    seen_timestamps.add(timestamp)
                    collected.append(candle)
                    new_count += 1
                    oldest = timestamp if oldest is None or timestamp < oldest else oldest
                if oldest is None or new_count == 0 or oldest <= start_time:
                    break
                cursor = oldest - timedelta(microseconds=1)
                if len(page) < self._HISTORY_PAGE_SIZE:
                    break
        except Exception as exc:
            reason = str(exc)
            error_code = getattr(exc, "code", None)
            retryable = (
                error_code in (301602, 301606)
                or self._is_connection_error(exc)
                or any(
                    token in reason.lower() for token in ("timeout", "429", "rate limit", "tempor", "context dropped")
                )
            )
            if error_code in (301600, 301604, 301607):
                retryable = False
            if self._is_connection_error(exc):
                self._mark_connection_cooldown(exc)
            raise RuntimeError(
                f"provider={self.name} market={symbol.market} code={symbol.code} data_type={data_type} "
                f"requested_range={start_time.isoformat()}..{end_time.isoformat()} "
                f"retryable={retryable} reason={reason}"
            ) from exc
        return collected

    @staticmethod
    def _history_candle_row(
        candle: Any,
        *,
        minute: bool,
        market: str,
    ) -> dict[str, Any]:
        raw_timestamp = getattr(candle, "timestamp", None)
        timestamp = longbridge_datetime_to_utc(raw_timestamp, datetime.now(timezone.utc))
        row = {
            "open": getattr(candle, "open", None),
            "high": getattr(candle, "high", None),
            "low": getattr(candle, "low", None),
            "close": getattr(candle, "close", None),
            "volume": normalize_longbridge_volume(
                getattr(candle, "volume", None),
                market=market,
            ),
            "amount": getattr(candle, "turnover", None),
            "vwap": getattr(candle, "vwap", None),
        }
        if minute:
            row["bar_time"] = timestamp
            session = getattr(candle, "trade_session", None)
            row["trade_session"] = (getattr(session, "name", None) or str(session)) if session is not None else None
        elif isinstance(raw_timestamp, datetime):
            # SDK history daily timestamps are calendar labels represented as a
            # local datetime. Converting midnight to UTC before taking .date()
            # can shift HK/CN bars to the previous day.
            row["date"] = raw_timestamp.date()
        else:
            market_timezone = {
                "US": ZoneInfo("America/New_York"),
                "HK": ZoneInfo("Asia/Hong_Kong"),
                "CN": ZoneInfo("Asia/Shanghai"),
            }[market]
            row["date"] = timestamp.astimezone(market_timezone).date()
        return row

    def _is_connection_error(self, exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(s in msg for s in self._CONNECTION_ERRORS)

    def _invalidate_ctx(self):
        """Reset cached context so the next call rebuilds the connection."""
        with self._ctx_lock:
            self._ctx = None
            self._config = None

    def _mark_connection_cooldown(self, exc: Exception) -> None:
        cooldown_seconds = _connection_cooldown_seconds()
        self._invalidate_ctx()
        if cooldown_seconds <= 0:
            return
        self._cooldown_until = time.time() + cooldown_seconds
        logger.warning(
            "[Longbridge] 检测到连接异常，进入 %ss 冷却期以避免频繁重连: %s",
            cooldown_seconds,
            exc,
        )

    def is_available_for_request(self, capability: str = "") -> bool:
        """Report request-time availability including temporary cooldown."""
        if not self._is_available():
            return False
        if self._cooldown_until > time.time():
            logger.debug(
                "[Longbridge] %s 冷却中，暂时跳过请求，剩余 %.1fs",
                capability or "request",
                self._cooldown_until - time.time(),
            )
            return False
        if self._cooldown_until:
            self._cooldown_until = 0.0
        return True

    def _is_available(self) -> bool:
        """Check if Longbridge credentials are configured."""
        if self._available is not None:
            return self._available
        try:
            from finance_analysis.integrations.market_data.config import get_data_provider_config  # pragma: allowlist secret

            config = get_data_provider_config()
            has_creds = bool(
                config.longbridge_app_key and config.longbridge_app_secret and config.longbridge_access_token
            )
        except Exception:
            has_creds = bool(
                os.getenv("LONGBRIDGE_APP_KEY")
                and os.getenv("LONGBRIDGE_APP_SECRET")
                and os.getenv("LONGBRIDGE_ACCESS_TOKEN")
            )
        self._available = has_creds
        return has_creds

    def _get_ctx(self):
        """Lazy-init the QuoteContext (thread-safe)."""
        if self._ctx is not None:
            return self._ctx
        with self._ctx_lock:
            if self._ctx is not None:
                return self._ctx
            if not self._is_available():
                return None
            try:
                from longbridge.openapi import QuoteContext

                self._config = build_longbridge_config()
                self._ctx = retry_call(lambda: QuoteContext(self._config))
                logger.info("[Longbridge] QuoteContext 初始化成功")
                return self._ctx
            except Exception as e:
                log_external_call_exception(
                    logger,
                    provider="longbridge",
                    operation="QuoteContext",
                    exc=e,
                    params={"region": os.getenv("LONGBRIDGE_REGION") or os.getenv("LONGPORT_REGION")},
                )
                self._available = False
                return None

    # ------------------------------------------------------------------
    # static_info with cache
    # ------------------------------------------------------------------

    def _prefetch_static_info(self, lb_symbols: List[str]) -> None:
        """Fill the static-info cache with one request per 100 symbols."""
        if not hasattr(self, "_static_cache"):
            self._static_cache = {}
            self._static_cache_lock = threading.Lock()
        ttl = _static_info_ttl_seconds()
        if ttl <= 0:
            return
        unique = list(dict.fromkeys(symbol for symbol in lb_symbols if symbol))
        if not unique:
            return
        now = time.time()
        missing: list[str] = []
        with self._static_cache_lock:
            for symbol in unique:
                cached = self._static_cache.get(symbol)
                if not cached or (now - cached[1]) >= ttl:
                    missing.append(symbol)
        if not missing:
            return
        ctx = self._get_ctx()
        if ctx is None:
            return
        for offset in range(0, len(missing), self._QUOTE_BATCH_SIZE):
            batch = missing[offset : offset + self._QUOTE_BATCH_SIZE]
            api_start = time.time()
            try:
                infos = retry_call(lambda symbols=batch: ctx.static_info(symbols)) or []
            except Exception as exc:
                log_external_call_exception(
                    logger,
                    provider="longbridge",
                    operation="static_info",
                    exc=exc,
                    symbol=",".join(batch),
                    params={"symbols": batch},
                    elapsed=time.time() - api_start,
                )
                if self._is_connection_error(exc):
                    self._mark_connection_cooldown(exc)
                continue
            with self._static_cache_lock:
                for index, info in enumerate(infos):
                    symbol = str(getattr(info, "symbol", "") or "")
                    if not symbol and index < len(batch):
                        symbol = batch[index]
                    if symbol:
                        self._static_cache[symbol] = (info, now)

    def _get_static_info(self, symbol: str) -> Optional[Any]:
        """Fetch static info (shares, EPS, BPS, name) with optional in-process TTL cache."""
        ttl = _static_info_ttl_seconds()
        now = time.time()
        if ttl > 0:
            with self._static_cache_lock:
                cached = self._static_cache.get(symbol)
                if cached and (now - cached[1]) < ttl:
                    return cached[0]

        ctx = self._get_ctx()
        if ctx is None:
            return None
        api_start = time.time()
        try:
            infos = retry_call(lambda: ctx.static_info([symbol]))
            if infos:
                info = infos[0]
                if ttl > 0:
                    with self._static_cache_lock:
                        self._static_cache[symbol] = (info, now)
                return info
        except Exception as e:
            log_external_call_exception(
                logger,
                provider="longbridge",
                operation="static_info",
                exc=e,
                symbol=symbol,
                params={"symbols": [symbol]},
                elapsed=time.time() - api_start,
            )
            if self._is_connection_error(e):
                self._mark_connection_cooldown(e)
        return None

    # ------------------------------------------------------------------
    # get_stock_name via static_info
    # ------------------------------------------------------------------

    def get_stock_name(self, stock_code: str) -> Optional[str]:
        """Return stock name from Longbridge static_info (name_cn or name_en)."""
        symbol = _to_longbridge_symbol(stock_code)
        if symbol is None:
            return None
        info = self._get_static_info(symbol)
        if info is None:
            return None
        name = getattr(info, "name_cn", "") or getattr(info, "name_en", "") or ""
        return name.strip() or None

    def get_company_quote_context(self, stock_code: str) -> Optional[Dict[str, Any]]:
        """Return lightweight company context for calendar scoring.

        This intentionally uses only quote + static_info. It does not call historical
        candlestick APIs because calendar importance scoring only needs company size
        context, not volume ratios or price history.
        """
        if not self.is_available_for_request("company_quote_context"):
            return None

        symbol = _to_longbridge_symbol(stock_code)
        if symbol is None:
            logger.debug("[Longbridge] 无法转换公司上下文代码: %s", stock_code)
            return None

        ctx = self._get_ctx()
        if ctx is None:
            return None

        price = None
        api_start = time.time()
        try:
            quotes = retry_call(lambda: ctx.quote([symbol]))
            if quotes:
                price = safe_float(getattr(quotes[0], "last_done", None))
        except Exception as e:
            log_external_call_exception(
                logger,
                provider="longbridge",
                operation="quote",
                exc=e,
                symbol=symbol,
                params={"symbols": [symbol], "purpose": "company_quote_context"},
                elapsed=time.time() - api_start,
            )
            if self._is_connection_error(e):
                self._mark_connection_cooldown(e)

        static = self._get_static_info(symbol)
        name = ""
        total_mv = None
        if static is not None:
            name = getattr(static, "name_cn", "") or getattr(static, "name_en", "") or ""
            total_shares = int(getattr(static, "total_shares", 0) or 0)
            if price is not None and price > 0 and total_shares > 0:
                total_mv = round(price * total_shares, 2)

        return {
            "symbol": symbol,
            "name": name.strip() or None,
            "price": price,
            "total_mv": total_mv,
        }

    # ------------------------------------------------------------------
    # volume_ratio from history
    # ------------------------------------------------------------------

    def _ts_sort_key(self, candle: Any) -> float:
        """Monotonic sort key for a candle timestamp (UTC seconds or datetime)."""
        ts = getattr(candle, "timestamp", None)
        if ts is None:
            return 0.0
        if hasattr(ts, "timestamp"):
            return float(ts.timestamp())
        return float(int(ts))

    def _compute_volume_ratio(self, symbol: str, today_volume: int) -> Optional[float]:
        """Compute volume_ratio = today_volume / avg(recent completed daily volumes).

        Uses the most recent daily bar as \"today/incomplete\" reference window: average
        volume of the next 5 older daily bars. Avoids local `date.today()` matching, which
        breaks for US symbols when the shell runs in CN timezone.
        """
        if not today_volume or today_volume <= 0:
            return None
        ctx = self._get_ctx()
        if ctx is None:
            return None
        api_start = time.time()
        try:
            from longbridge.openapi import Period, AdjustType

            candles = retry_call(lambda: ctx.history_candlesticks_by_offset(
                symbol,
                Period.Day,
                AdjustType.NoAdjust,
                False,
                6,
                datetime.now(),
            ))
            if not candles or len(candles) < 2:
                return None

            ordered = sorted(candles, key=self._ts_sort_key, reverse=True)
            past_vols: list = []
            for c in ordered[1:6]:
                vol = (
                    normalize_longbridge_volume(
                        getattr(c, "volume", 0),
                        market=longbridge_market_from_symbol(symbol),
                    )
                    or 0
                )
                if vol > 0:
                    past_vols.append(vol)

            if not past_vols:
                return None

            avg_vol = sum(past_vols) / len(past_vols)
            if avg_vol <= 0:
                return None

            return round(today_volume / avg_vol, 2)
        except Exception as e:
            log_external_call_exception(
                logger,
                provider="longbridge",
                operation="history_candlesticks_by_offset",
                exc=e,
                symbol=symbol,
                params={"period": "Day", "count": 6, "today_volume": today_volume},
                elapsed=time.time() - api_start,
            )
            return None

    # ------------------------------------------------------------------
    # candlesticks
    # ------------------------------------------------------------------

    @staticmethod
    def _candle_to_dict(candle: Any, *, market: str | None = None) -> Dict[str, Any]:
        """Convert a Longbridge Candlestick object into a JSON-serializable bar."""
        timestamp = getattr(candle, "timestamp", None)
        if timestamp is None:
            timestamp_value = ""
        else:
            timestamp_value = longbridge_datetime_to_utc(
                timestamp,
                datetime.fromtimestamp(0, tz=timezone.utc),
            ).isoformat()

        return {
            "timestamp": timestamp_value,
            "open": safe_float(getattr(candle, "open", None)),
            "high": safe_float(getattr(candle, "high", None)),
            "low": safe_float(getattr(candle, "low", None)),
            "close": safe_float(getattr(candle, "close", None)),
            "volume": normalize_longbridge_volume(
                getattr(candle, "volume", 0),
                market=market,
            )
            or 0,
            "turnover": safe_float(getattr(candle, "turnover", None)),
            "trade_session": str(getattr(candle, "trade_session", "") or ""),
        }

    def get_minute_candlesticks(
        self,
        stock_code: str,
        interval: int = 1,
        count: int = 390,  # 9:30->16:00 共 390 分钟，最大为 1000
        include_extended: bool = False,  # True 包含所有交易时段，False 仅日内交易时段
    ) -> List[Dict[str, Any]]:
        """Fetch recent 1/5/15 minute candlesticks from Longbridge.

        Longbridge's Python SDK exposes this through ``QuoteContext.candlesticks``
        with ``Period.Min_1``/``Min_5``/``Min_15`` and a max count of 1000.
        """
        if interval not in (1, 5, 15):
            raise ValueError("Longbridge minute interval must be one of 1, 5, 15")
        if not self.is_available_for_request("minute_candlesticks"):
            return []

        symbol = _to_longbridge_symbol(stock_code)
        if symbol is None:
            logger.debug("[Longbridge] 无法转换分钟K线代码: %s", stock_code)
            return []

        ctx = self._get_ctx()
        if ctx is None:
            return []

        api_start = time.time()
        try:
            from longbridge.openapi import AdjustType, Period, TradeSessions

            period_map = {
                1: Period.Min_1,
                5: Period.Min_5,
                15: Period.Min_15,
            }
            trade_sessions = TradeSessions.All if include_extended else TradeSessions.Intraday
            candles = retry_call(lambda: ctx.candlesticks(
                symbol,
                period_map[interval],
                max(1, min(int(count), 1000)),
                AdjustType.NoAdjust,
                trade_sessions,
            ))
            market = longbridge_market_from_symbol(symbol)
            return [self._candle_to_dict(candle, market=market) for candle in sorted(candles, key=self._ts_sort_key)]
        except Exception as e:
            log_external_call_exception(
                logger,
                provider="longbridge",
                operation="candlesticks",
                exc=e,
                symbol=symbol,
                params={"interval": interval, "count": count, "include_extended": include_extended},
                elapsed=time.time() - api_start,
            )
            if self._is_connection_error(e):
                self._mark_connection_cooldown(e)
            return []

    # ------------------------------------------------------------------
    # get_realtime_quote
    # ------------------------------------------------------------------

    def get_realtime_quote(self, stock_code: str) -> Optional[UnifiedRealtimeQuote]:
        """Fetch realtime quote from Longbridge, computing derived fields."""
        if not self.is_available_for_request("realtime_quote"):
            return None

        symbol = _to_longbridge_symbol(stock_code)
        if symbol is None:
            logger.debug(f"[Longbridge] 无法转换代码: {stock_code}")
            return None

        ctx = self._get_ctx()
        if ctx is None:
            return None

        api_start = time.time()
        try:
            quotes = retry_call(lambda: ctx.quote([symbol]))
            if not quotes:
                return None
            q = quotes[0]
            fetched_at = datetime.now(timezone.utc)
        except Exception as e:
            log_external_call_exception(
                logger,
                provider="longbridge",
                operation="quote",
                exc=e,
                symbol=symbol,
                params={"symbols": [symbol]},
                elapsed=time.time() - api_start,
            )
            if self._is_connection_error(e):
                self._mark_connection_cooldown(e)
            return None

        return self._unified_from_snapshot(stock_code, symbol, q, fetched_at)

    def _unified_from_snapshot(
        self, stock_code: str, symbol: str | None, q: Any, fetched_at: datetime
    ) -> Optional[UnifiedRealtimeQuote]:
        if q is None or not symbol:
            return None
        price = safe_float(getattr(q, "last_done", None))
        if price is None or price <= 0:
            return None

        prev_close = safe_float(getattr(q, "prev_close", None))
        open_price = safe_float(getattr(q, "open", None))
        high = safe_float(getattr(q, "high", None))
        low = safe_float(getattr(q, "low", None))
        turnover = safe_float(getattr(q, "turnover", None))

        change_amount = None
        change_pct = None
        amplitude = None
        if prev_close and prev_close > 0:
            change_amount = round(price - prev_close, 4)
            change_pct = round((price - prev_close) / prev_close * 100, 2)
            if high is not None and low is not None:
                amplitude = round((high - low) / prev_close * 100, 2)

        # Fetch static info for derived fields
        static = self._get_static_info(symbol)
        volume = (
            normalize_longbridge_volume(
                getattr(q, "volume", 0),
                market=longbridge_market_from_symbol(symbol),
            )
            or 0
        )

        turnover_rate = None
        pe_ratio = None
        pb_ratio = None
        total_mv = None
        circ_mv = None
        name = ""

        if static is not None:
            name = getattr(static, "name_cn", "") or getattr(static, "name_en", "") or ""
            circulating = int(getattr(static, "circulating_shares", 0) or 0)
            total_shares = int(getattr(static, "total_shares", 0) or 0)
            eps_ttm = safe_float(getattr(static, "eps_ttm", None))
            eps_plain = safe_float(getattr(static, "eps", None))
            bps = safe_float(getattr(static, "bps", None))

            # US names often report circulating_shares=0 while total_shares is set — use total for turnover.
            shares_for_turnover = circulating if circulating > 0 else total_shares
            if shares_for_turnover > 0 and volume > 0:
                turnover_rate = round(volume / shares_for_turnover * 100, 4)
            elif volume > 0:
                logger.debug(
                    "[Longbridge] %s 无法计算换手率: volume=%s circulating=%s total_shares=%s",
                    symbol,
                    volume,
                    circulating,
                    total_shares,
                )

            eps_for_pe = None
            if eps_ttm is not None and eps_ttm > 0:
                eps_for_pe = eps_ttm
            elif eps_plain is not None and eps_plain > 0:
                eps_for_pe = eps_plain
            if eps_for_pe:
                pe_ratio = round(price / eps_for_pe, 2)

            if bps is not None and bps > 0:
                pb_ratio = round(price / bps, 2)
            if total_shares > 0:
                total_mv = round(price * total_shares, 2)
            if circulating > 0:
                circ_mv = round(price * circulating, 2)

        volume_ratio = self._compute_volume_ratio(symbol, volume)

        quote = UnifiedRealtimeQuote(
            code=stock_code,
            name=name,
            source=RealtimeSource.LONGBRIDGE,
            price=price,
            change_pct=change_pct,
            change_amount=change_amount,
            volume=volume if volume > 0 else None,
            amount=turnover,
            volume_ratio=volume_ratio,
            turnover_rate=turnover_rate,
            amplitude=amplitude,
            open_price=open_price,
            high=high,
            low=low,
            pre_close=prev_close,
            pe_ratio=pe_ratio,
            pb_ratio=pb_ratio,
            total_mv=total_mv,
            circ_mv=circ_mv,
            quote_time=(
                try_parse_longbridge_datetime(getattr(q, "timestamp", None))
                or (fetched_at if symbol.endswith(".HK") else None)
            ),
        )

        logger.info(
            f"[Longbridge] {symbol} 行情获取成功: " f"价格={price}, 量比={volume_ratio}, 换手率={turnover_rate}"
        )
        return quote


__all__ = [
    "LongbridgeProvider",
    "build_longbridge_config",
    "to_longbridge_symbol",
    "_to_longbridge_symbol",
    "_longbridge_config_kwargs",
    "_sanitize_longbridge_env",
]
