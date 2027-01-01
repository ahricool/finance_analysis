"""Deterministic capability routing with ordered fallback."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime
from time import monotonic
from typing import Callable, Iterable, TypeVar

from .config import provider_order
from .models import (
    BatchBarResult,
    BatchInstrumentResult,
    BatchQuoteResult,
    DailyBarsRequest,
    InstrumentRequest,
    Market,
    MarketBar,
    MarketIndex,
    MarketStats,
    MinuteBarsRequest,
    QuoteRequest,
    SectorRankings,
)
from .normalizer import infer_market
from .registry import (
    BUSINESS_PROFILE,
    CAPABILITY_METHODS,
    DAILY_BARS,
    INSTRUMENT_INFO,
    LATEST_MARKET_SNAPSHOT,
    MARKET_INDICES,
    MARKET_STATS,
    MINUTE_BARS,
    REALTIME_QUOTES,
    SECTOR_RANKINGS,
    ProviderConfigurationError,
    ProviderRegistration,
    ProviderRegistry,
)
from .validator import MarketDataValidationError, validate_bars, validate_quote

logger = logging.getLogger(__name__)
T = TypeVar("T")


class MarketDataRouter:
    def route_business_profile(self, symbol: str) -> tuple[str, str] | None:
        for source in self._providers(market=infer_market(symbol), capability=BUSINESS_PROFILE, providers=None):
            try:
                raw = source.provider.fetch_business_profile(symbol)
                if not isinstance(raw, str):
                    continue
                text = " ".join(raw.split())
                if text.lower() in {"", "-", "--", "暂无", "暂无数据", "nan", "none", "null", "n/a"}:
                    continue
                # Keep abbreviations such as "Apple Inc." intact.
                if source.name in {"longbridge", "yfinance"}:
                    text = re.split(r"(?<=。)|(?<=\.)\s+(?=(?:The|It|Its|In addition|Additionally)\b)", text)[0]
                if not text.strip("。"):
                    continue
                limit = 130 if re.search(r"[\u3400-\u9fff]", text) else 280
                return (text if len(text) <= limit else text[:limit].rstrip() + "…", source.name)
            except Exception as exc:
                logger.debug("Business profile unavailable provider=%s error=%s", source.name, type(exc).__name__)
        return None

    def route_market_pool(self, market, capability, *args):
        if str(getattr(market, "value", market)).upper() != "CN":
            raise ValueError("Market sentiment supports CN only")
        registrations = self._providers(market=Market.CN, capability=capability, providers=None)
        return getattr(registrations[0].provider, CAPABILITY_METHODS[capability])(*args)

    def route_index_reference(self, market, capability, *args):
        # These index capabilities have no stock adjustment semantics or implicit DB writes.
        if str(getattr(market, "value", market)).upper() != "CN":
            raise ValueError("Index reference capabilities support A shares only")
        registrations = self._providers(market=Market.CN, capability=capability, providers=None)
        return getattr(registrations[0].provider, CAPABILITY_METHODS[capability])(*args)

    def __init__(self, registry: ProviderRegistry):
        self.registry = registry

    def _providers(
        self,
        *,
        market: Market,
        capability: str,
        providers: Iterable[str] | None,
    ) -> tuple[ProviderRegistration, ...]:
        if providers is not None:
            requested = tuple(providers)
            if not requested:
                raise ProviderConfigurationError("providers override must not be empty")
            return self.registry.resolve(requested, capability)
        available = set(self.registry.names(include_internal=True))
        registrations = []
        for name in provider_order(market, capability):
            if name in available and capability in self.registry.capabilities(name):
                registrations.append(self.registry.get(name))
        if not registrations:
            raise ProviderConfigurationError(
                f"no registered provider supports market={market.value}, capability={capability}"
            )
        return tuple(registrations)

    @staticmethod
    def _market_for_symbols(symbols: tuple[str, ...]) -> Market:
        markets = {infer_market(symbol) for symbol in symbols}
        if len(markets) != 1:
            raise ProviderConfigurationError("one request cannot mix symbols from different markets")
        return markets.pop()

    def route_daily(
        self, request: DailyBarsRequest, providers: Iterable[str] | None = None, *, complete_fallback: bool = False,
    ) -> BatchBarResult:
        return self._route_bars(request, DAILY_BARS, "fetch_daily_bars", providers, complete_fallback=complete_fallback)

    def route_minute(
        self,
        request: MinuteBarsRequest,
        providers: Iterable[str] | None = None,
        *,
        recover_partial_minutes: bool = False,
    ) -> BatchBarResult:
        return self._route_bars(
            request, MINUTE_BARS, "fetch_minute_bars", providers,
            complete_fallback=request.minimum_latest_bar_time is not None or bool(request.required_bar_starts),
            recover_partial_minutes=recover_partial_minutes,
        )

    def _route_bars(
        self, request, capability: str, method_name: str, providers, *,
        complete_fallback=False, recover_partial_minutes=False,
    ) -> BatchBarResult:
        market = self._market_for_symbols(request.symbols)
        registrations = self._providers(market=market, capability=capability, providers=providers)
        pending = list(request.symbols)
        result = BatchBarResult()
        errors: dict[str, list[str]] = {symbol: [] for symbol in request.symbols}
        required_minutes = set(request.required_bar_starts) if recover_partial_minutes else set()
        partial_minutes: dict[str, dict[datetime, MarketBar]] = {}
        for registration in registrations:
            if not pending:
                break
            provider_request = replace(request, symbols=tuple(pending))
            started = monotonic()
            try:
                provider_result = getattr(registration.provider, method_name)(provider_request)
            except Exception as exc:
                logger.warning("provider=%s capability=%s failed: %s", registration.name, capability, exc)
                for symbol in pending:
                    errors[symbol].append(f"{registration.name}: {exc}")
                    result.request_errors[symbol] = f"{registration.name}: {exc}"
                    if complete_fallback:
                        result.fallback_reasons.setdefault(symbol, []).append(f"{registration.name}: {exc}")
                continue
            next_pending: list[str] = []
            for symbol in pending:
                failure = provider_result.request_errors.get(symbol) or provider_result.failed_symbols.get(symbol)
                if failure:
                    result.request_errors[symbol] = f"{registration.name}: {failure}"
                raw_bars = provider_result.data.get(symbol, [])
                try:
                    bars = validate_bars(raw_bars)
                    if capability == MINUTE_BARS and request.required_bar_starts:
                        observed = {bar.bar_start for bar in bars if bar.bar_end is not None and bar.bar_end <= request.end_time}
                        if set(request.required_bar_starts) - observed:
                            raise ValueError("minute history has gaps in required session window")
                    if capability == MINUTE_BARS and request.minimum_latest_bar_time is not None:
                        closed = [bar for bar in bars if bar.bar_end is not None and bar.bar_end <= request.end_time]
                        latest = max((bar.bar_start or bar.bar_time for bar in closed), default=None)
                        if latest is None or latest < request.minimum_latest_bar_time:
                            raise ValueError("minute history is stale or has no closed bars")
                    if capability == DAILY_BARS and any(bar.adjustment is not request.adjustment for bar in bars):
                        raise ValueError(
                            f"provider returned {bars[0].adjustment.value} bars for "
                            f"requested adjustment={request.adjustment.value}"
                        )
                    if capability == DAILY_BARS and request.required_dates:
                        missing_dates = set(request.required_dates).difference(bar.trade_date for bar in bars)
                        if missing_dates:
                            missing = ",".join(str(day) for day in sorted(missing_dates))
                            raise ValueError(f"missing required daily bars: {missing}")
                        if failure:
                            raise ValueError(failure)
                except Exception as exc:
                    errors[symbol].append(f"{registration.name}: {exc}")
                    if complete_fallback:
                        result.fallback_reasons.setdefault(symbol, []).append(f"{registration.name}: {exc}")
                    if required_minutes:
                        recovered = partial_minutes.setdefault(symbol, {})
                        for bar in raw_bars:
                            if (
                                (not request.include_extended and bar.bar_start not in required_minutes)
                                or bar.bar_start is None or bar.bar_end is None
                                or bar.bar_end > request.end_time
                                or bar.bar_start < request.start_time
                            ):
                                continue
                            try:
                                validate_bars((bar,))
                            except MarketDataValidationError:
                                continue
                            recovered.setdefault(bar.bar_start, bar)
                    next_pending.append(symbol)
                    continue
                if bars:
                    if capability == MINUTE_BARS and request.include_extended and symbol in partial_minutes:
                        # Keep extra-session minutes from the primary when a fallback repairs regular history.
                        combined = {bar.bar_start: bar for bar in bars}
                        combined.update({stamp: bar for stamp, bar in partial_minutes[symbol].items()
                                         if stamp not in required_minutes or stamp not in combined})
                        bars = [combined[stamp] for stamp in sorted(combined)]
                    result.data[symbol] = bars
                    result.providers_used[symbol] = registration.name
                    if capability == DAILY_BARS and request.required_dates and not failure:
                        result.request_errors.pop(symbol, None)
                    if complete_fallback and not failure:
                        # A fresh full-window response replaces a failed primary, not a partial-page merge.
                        result.request_errors.pop(symbol, None)
                        if result.fallback_reasons.get(symbol):
                            result.fallback_symbols.append(symbol)
                else:
                    reason = provider_result.failed_symbols.get(symbol)
                    if reason:
                        errors[symbol].append(f"{registration.name}: {reason}")
                    next_pending.append(symbol)
                if complete_fallback and not bars:
                    reason = failure or "empty_response"
                    result.fallback_reasons.setdefault(symbol, []).append(f"{registration.name}: {reason}")
                    logger.warning("provider=%s symbol=%s fallback_reason=%s", registration.name, symbol, reason)
            if complete_fallback:
                logger.info(
                    "provider=%s market=%s symbol_count=%s success_count=%s failed_count=%s "
                    "fallback_pending_count=%s elapsed_seconds=%.3f",
                    registration.name, market.value, len(pending), len(pending) - len(next_pending),
                    len(next_pending), len(next_pending), monotonic() - started,
                )
            pending = next_pending
        for symbol in pending:
            recovered = partial_minutes.get(symbol)
            if recovered:
                # Prefer a complete single-provider window. With none available, expose each
                # usable minute in provider order and let the caller see any remaining gaps.
                bars = [recovered[minute] for minute in sorted(recovered)]
                result.data[symbol] = bars
                sources = {bar.provider for bar in bars}
                result.providers_used[symbol] = sources.pop() if len(sources) == 1 else "mixed"
                if required_minutes <= recovered.keys():
                    result.request_errors.pop(symbol, None)
                    result.fallback_symbols.append(symbol)
                    continue
            if errors[symbol]:
                result.failed_symbols[symbol] = "; ".join(errors[symbol])
            else:
                result.missing_symbols.append(symbol)
        if complete_fallback:
            result.fallback_symbols.sort()
            logger.info(
                "market=%s fallback_count=%s fallback_symbols=%s",
                market.value, result.fallback_count, result.fallback_symbols,
            )
        return result

    def route_quotes(self, request: QuoteRequest, providers: Iterable[str] | None = None) -> BatchQuoteResult:
        market = self._market_for_symbols(request.symbols)
        registrations = self._providers(market=market, capability=REALTIME_QUOTES, providers=providers)
        pending = list(request.symbols)
        result = BatchQuoteResult()
        errors: dict[str, list[str]] = {symbol: [] for symbol in request.symbols}
        for registration in registrations:
            if not pending:
                break
            try:
                provider_result = registration.provider.fetch_quotes(QuoteRequest(tuple(pending)))
            except Exception as exc:
                logger.warning("provider=%s capability=%s failed: %s", registration.name, REALTIME_QUOTES, exc)
                for symbol in pending:
                    errors[symbol].append(f"{registration.name}: {exc}")
                continue
            next_pending = []
            for symbol in pending:
                quote = provider_result.data.get(symbol)
                if quote is not None:
                    try:
                        result.data[symbol] = validate_quote(quote)
                        result.providers_used[symbol] = registration.name
                    except Exception as exc:
                        errors[symbol].append(f"{registration.name}: {exc}")
                        next_pending.append(symbol)
                else:
                    reason = provider_result.failed_symbols.get(symbol)
                    if reason:
                        errors[symbol].append(f"{registration.name}: {reason}")
                    next_pending.append(symbol)
            pending = next_pending
        for symbol in pending:
            if errors[symbol]:
                result.failed_symbols[symbol] = "; ".join(errors[symbol])
            else:
                result.missing_symbols.append(symbol)
        return result

    def route_market_snapshot(self, market: Market, providers: Iterable[str] | None = None,
                              *, include_names=True, min_market_cap=None) -> BatchQuoteResult:
        registrations = self._providers(market=market, capability=LATEST_MARKET_SNAPSHOT, providers=providers)
        errors = []
        for registration in registrations:
            try:
                kwargs = {} if include_names else {"include_names": False}
                if min_market_cap is not None and registration.name == "yfinance":
                    kwargs["min_market_cap"] = min_market_cap
                result = registration.provider.fetch_market_snapshot(market, **kwargs)
                if market.value in result.failed_symbols:
                    errors.append(f"{registration.name}: {result.failed_symbols[market.value]}")
                    logger.warning("market=%s snapshot failed: %s", market.value, errors[-1])
                    continue
                if result.data:
                    validated = {}
                    for symbol, quote in result.data.items():
                        try:
                            validated[symbol] = validate_quote(quote)
                        except Exception as exc:
                            result.failed_symbols[symbol] = str(exc)
                    result.data = validated
                    if result.data:
                        if errors:
                            logger.info("market=%s snapshot fallback provider=%s", market.value, registration.name)
                        return result
                errors.append(f"{registration.name}: empty snapshot")
                logger.warning("market=%s snapshot failed: %s", market.value, errors[-1])
            except Exception as exc:
                errors.append(f"{registration.name}: {exc}")
                logger.warning("market=%s snapshot failed: %s", market.value, errors[-1])
        return BatchQuoteResult(failed_symbols={market.value: "; ".join(errors)})

    def route_indices(self, market: Market, providers: Iterable[str] | None = None) -> list[MarketIndex]:
        return self._route_overview(market, MARKET_INDICES, "get_indices", providers)

    def route_market_stats(self, market: Market, providers: Iterable[str] | None = None) -> MarketStats | None:
        return self._route_overview(market, MARKET_STATS, "get_market_stats", providers)

    def route_sector_rankings(self, market: Market, providers: Iterable[str] | None = None) -> SectorRankings | None:
        return self._route_overview(market, SECTOR_RANKINGS, "get_sector_rankings", providers)

    def _route_overview(self, market: Market, capability: str, method_name: str, providers):
        registrations = self._providers(market=market, capability=capability, providers=providers)
        for registration in registrations:
            try:
                value = getattr(registration.provider, method_name)(market)
                if value:
                    return value
            except Exception as exc:
                logger.warning("provider=%s capability=%s failed: %s", registration.name, capability, exc)
        return [] if capability == MARKET_INDICES else None

    def route_instruments(
        self, request: InstrumentRequest, providers: Iterable[str] | None = None
    ) -> BatchInstrumentResult:
        market = self._market_for_symbols(request.symbols)
        registrations = self._providers(market=market, capability=INSTRUMENT_INFO, providers=providers)
        pending = list(request.symbols)
        result = BatchInstrumentResult()
        errors: dict[str, list[str]] = {symbol: [] for symbol in request.symbols}
        for registration in registrations:
            if not pending:
                break
            try:
                provider_result = registration.provider.get_instrument_info(InstrumentRequest(tuple(pending)))
            except Exception as exc:
                for symbol in pending:
                    errors[symbol].append(f"{registration.name}: {exc}")
                continue
            next_pending = []
            for symbol in pending:
                info = provider_result.data.get(symbol)
                if info is not None and info.name.strip():
                    result.data[symbol] = info
                    result.providers_used[symbol] = registration.name
                else:
                    reason = provider_result.failed_symbols.get(symbol)
                    if reason:
                        errors[symbol].append(f"{registration.name}: {reason}")
                    next_pending.append(symbol)
            pending = next_pending
        for symbol in pending:
            if errors[symbol]:
                result.failed_symbols[symbol] = "; ".join(errors[symbol])
            else:
                result.missing_symbols.append(symbol)
        return result
