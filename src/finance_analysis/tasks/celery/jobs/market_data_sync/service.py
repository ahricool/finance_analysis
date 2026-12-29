"""Unified market-scoped forward-adjusted daily OHLCV synchronization."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import median
from time import monotonic, sleep
from typing import Any

from finance_analysis.database.repositories.stock import StockRepository
from finance_analysis.database.repositories.universe import UniverseResolver, resolve_daily_sync_scope
from finance_analysis.integrations.market_data.batch_pacing import daily_batch_scope, reset_daily_batch_sequence
from finance_analysis.integrations.market_data.config import (
    DataProviderConfig,
    get_data_provider_config,
)
from finance_analysis.integrations.market_data.models import BatchBarResult
from finance_analysis.integrations.market_data.service import MarketDataService
from finance_analysis.market_review.trading_calendar import get_completed_trading_days, get_trading_days_between
from finance_analysis.style_ratios.catalog import HISTORY_START, LONG_HISTORY
from finance_analysis.tasks.lifecycle import _redact_error_text

from .models import DailyResult, SymbolResult, normalize_sync_mode

logger = logging.getLogger(__name__)
MAX_RESULT_ITEMS = 20
DELAYED_MISSING_RETRY_SECONDS = 300
DELAYED_MISSING_BATCH_SIZE = 10
ADJUSTMENT_SCALE_MIN_DATES = 3
ADJUSTMENT_SCALE_MIN_CHANGE = 0.003
ADJUSTMENT_SCALE_MAX_DRIFT = 0.005


class MarketDataSyncError(RuntimeError):
    pass


class MarketDataSyncService:
    def __init__(
        self,
        market: str,
        *,
        stock_repository: StockRepository | None = None,
        universe_resolver: UniverseResolver | None = None,
        market_data_service: MarketDataService | None = None,
        config: DataProviderConfig | None = None,
        now: datetime | None = None,
        sync_mode: str = "incremental",
    ):
        self.market = str(market).strip().upper()
        if self.market not in {"CN", "US"}:
            raise ValueError(f"Unsupported market={market}; market_data_sync currently supports CN or US")
        self.config = config or get_data_provider_config()
        self.stock_repository = stock_repository or StockRepository()
        self.universe_resolver = universe_resolver or UniverseResolver()
        self.market_data = market_data_service or MarketDataService(config=self.config, daily_sync=True)
        self.now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.sync_mode = normalize_sync_mode(sync_mode)

    @daily_batch_scope()
    def run(self) -> dict[str, Any]:
        started = monotonic()
        symbols = self.load_scope()
        if not symbols:
            raise MarketDataSyncError(f"No enabled daily symbols in the {self.market} synchronization scope")
        full_days = self._refresh_days(self.config.market_data_initial_daily_days)
        daily_days_by_code: dict[str, list[date]] = {}
        for symbol in symbols:
            has_history = self.stock_repository.has_daily_data(symbol.id) if self.sync_mode == "incremental" else False
            natural_days = (
                self.config.market_data_refresh_daily_days
                if self.sync_mode == "incremental" and has_history
                else self.config.market_data_initial_daily_days
            )
            daily_days_by_code[symbol.code] = self._refresh_days(natural_days)
        logger.info(
            "market=%s job=market_data_sync sync_mode=%s symbol_count=%s initial_days=%s refresh_days=%s "
            "adjustment=forward",
            self.market,
            self.sync_mode,
            len(symbols),
            self.config.market_data_initial_daily_days,
            self.config.market_data_refresh_daily_days,
        )
        daily_results = self._sync_daily_batch_groups(
            symbols,
            daily_days_by_code,
            full_days=full_days,
            max_batch_size=min(
                getattr(self.config, "market_data_tickflow_batch_size", 100),
                getattr(self.config, "market_data_yfinance_batch_size", 100),
            ),
        )
        target_date = max(full_days)
        coverage = self._retry_missing_daily(symbols, target_date, daily_days_by_code, full_days, daily_results)
        results = [
            SymbolResult(
                symbol.code,
                daily_results.get(symbol.code, DailyResult("failed", reason="daily result missing")),
            )
            for symbol in symbols
        ]
        summary = self._summarize(
            results,
            len(symbols),
        )
        summary.update(coverage)
        if coverage["remaining_missing_count"]:
            summary["sync_status"] = "partial"
        summary["elapsed_seconds"] = round(monotonic() - started, 3)
        logger.info(
            "market=%s job=market_data_sync providers=%s symbol_count=%s success_count=%s "
            "partial_count=%s failed_count=%s fallback_count=%s fallback_symbols=%s elapsed_seconds=%s",
            self.market, summary["provider_counts"], len(symbols), summary["success_symbols"],
            summary["partial_symbols"], summary["failed_symbols"], summary["fallback_count"],
            summary["fallback_symbols"], summary["elapsed_seconds"],
        )
        if summary["success_symbols"] + summary["partial_symbols"] == 0:
            raise MarketDataSyncError(f"All {len(symbols)} {self.market} symbols failed; see task log")
        return summary

    def _missing_symbols(self, symbols: list[Any], trade_date: date) -> list[Any]:
        ready = self.stock_repository.daily_ids_on_date([symbol.id for symbol in symbols], trade_date)
        return [symbol for symbol in symbols if symbol.id not in ready]

    def _retry_missing_daily(
        self,
        symbols: list[Any],
        trade_date: date,
        days_by_code: dict[str, list[date]],
        full_days: list[date],
        results: dict[str, DailyResult],
    ) -> dict[str, Any]:
        missing = self._missing_symbols(symbols, trade_date)
        initial_missing = len(missing)
        logger.info(
            "market=%s trade_date=%s requested_count=%s success_count=%s missing_count=%s coverage=%.6f "
            "missing_symbols=%s",
            self.market,
            trade_date,
            len(symbols),
            len(symbols) - initial_missing,
            initial_missing,
            1 - initial_missing / len(symbols),
            [symbol.code for symbol in missing],
        )
        if missing:
            for symbol in missing:
                result = results.get(symbol.code)
                logger.warning(
                    "market=%s trade_date=%s code=%s reason=requested_date_missing detail=%s",
                    self.market,
                    trade_date,
                    symbol.code,
                    _redact_error_text(result.reason if result else "daily result missing"),
                )
            logger.warning(
                "market=%s trade_date=%s delayed retry scheduled sleep_seconds=300 missing_count=%s missing_symbols=%s",
                self.market,
                trade_date,
                len(missing),
                [symbol.code for symbol in missing],
            )
            sleep(DELAYED_MISSING_RETRY_SECONDS)
            reset_daily_batch_sequence()
            # Recheck after waiting: another sync may have filled some of the holes.
            missing = self._missing_symbols(missing, trade_date)
            # A failed scale-change refresh must not fall back to appending an incremental window.
            groups = defaultdict(list)
            for symbol in missing:
                initial = results.get(symbol.code)
                replace = self.sync_mode == "full" or bool(initial and initial.automatic_full_refresh)
                groups[replace].append(symbol)
            retry_results = {}
            for replace, members in groups.items():
                retry_results.update(self._sync_daily_batch_groups(
                    members,
                    {s.code: full_days if replace else days_by_code[s.code] for s in members},
                    full_days=full_days,
                    max_batch_size=DELAYED_MISSING_BATCH_SIZE,
                    replace_history=replace,
                ))
            for code, retried in retry_results.items():
                initial = results.get(code)
                if initial is not None:
                    retried.inserted_rows += initial.inserted_rows
                    retried.updated_rows += initial.updated_rows
                    retried.deleted_rows += initial.deleted_rows
                    retried.automatic_full_refresh |= initial.automatic_full_refresh
                    retried.providers = list(dict.fromkeys([*initial.providers, *retried.providers]))
                    retried.fallback_reasons = list(
                        dict.fromkeys([*initial.fallback_reasons, *retried.fallback_reasons])
                    )
                results[code] = retried
        remaining = self._missing_symbols(symbols, trade_date)
        remaining_codes = {symbol.code for symbol in remaining}
        final_coverage = 1 - len(remaining) / len(symbols)
        logger.info(
            "market=%s trade_date=%s retry_requested_count=%s retry_success_count=%s remaining_missing_count=%s "
            "remaining_missing_symbols=%s final_coverage=%.6f",
            self.market,
            trade_date,
            len(missing),
            sum(s.code not in remaining_codes for s in missing),
            len(remaining),
            sorted(remaining_codes),
            final_coverage,
        )
        for symbol in remaining:
            result = results[symbol.code]
            if result.status == "success":
                result.status = "partial"
            result.reason = "; ".join(filter(None, [result.reason, f"requested_date_missing={trade_date}"]))
        return {
            "trade_date": trade_date.isoformat(),
            "requested_count": len(symbols),
            "initial_missing_count": initial_missing,
            "retry_requested_count": len(missing),
            "retry_success_count": sum(s.code not in remaining_codes for s in missing),
            "remaining_missing_count": len(remaining),
            "remaining_missing_symbols": sorted(remaining_codes),
            "final_coverage": final_coverage,
        }

    def load_scope(self) -> list[Any]:
        return resolve_daily_sync_scope(self.market, self.universe_resolver)

    def _refresh_days(self, natural_days: int) -> list[date]:
        end = get_completed_trading_days(self.market.lower(), 1, self.now)[-1]
        start = end - timedelta(days=natural_days - 1)
        return get_trading_days_between(self.market.lower(), start, end)

    def _extended_days(self, symbols):
        end = get_completed_trading_days(self.market.lower(), 1, self.now)[0]
        start = min(HISTORY_START, end - timedelta(days=self.config.market_data_initial_daily_days - 1))
        earliest = self.stock_repository.earliest_daily_date(s.id for s in symbols if s.code in LONG_HISTORY)
        return get_trading_days_between(self.market.lower(), min(start, earliest or start), end)

    @daily_batch_scope()
    def maintain_history(self, codes: set[str]) -> dict[str, DailyResult]:
        """Explicit full maintenance for preset legs only, including all adjustment anchors."""
        symbols = [s for s in self.load_scope() if s.code in codes & LONG_HISTORY]
        days = self._refresh_days(self.config.market_data_initial_daily_days)
        return self._sync_daily_batch_groups(
            symbols, {s.code: days for s in symbols}, replace_history=True, max_batch_size=20,
        )

    def _sync_daily(self, symbol: Any, requested_days: list[date]) -> DailyResult:
        try:
            routed = self.market_data.get_daily_bars(
                [symbol.code],
                min(requested_days),
                max(requested_days),
                adjustment="forward",
                source_policy="remote_only",
            )
        except Exception as exc:
            logger.exception("market=%s code=%s daily fetch failed", self.market, symbol.code)
            return DailyResult("failed", reason=str(exc))
        return self._persist_daily_result(
            symbol, requested_days, routed, replace_history=getattr(self, "sync_mode", "incremental") == "full"
        )

    def _sync_daily_batch_groups(
        self,
        symbols: list[Any],
        daily_days_by_code: dict[str, list[date]],
        *,
        full_days: list[date] | None = None,
        max_batch_size: int | None = None,
        replace_history: bool | None = None,
    ) -> dict[str, DailyResult]:
        groups: dict[tuple[date, date], list[Any]] = defaultdict(list)
        replace = getattr(self, "sync_mode", "incremental") == "full" if replace_history is None else replace_history
        if replace and any(s.code in LONG_HISTORY for s in symbols):
            extended = self._extended_days(symbols)
            daily_days_by_code = {
                code: extended if code in LONG_HISTORY and min(days) > extended[0] else days
                for code, days in daily_days_by_code.items()
            }
        for symbol in symbols:
            requested_days = daily_days_by_code[symbol.code]
            groups[(min(requested_days), max(requested_days))].append(symbol)
        logger.info(
            "market=%s data_type=daily symbol_count=%s batch_group_count=%s",
            self.market,
            len(symbols),
            len(groups),
        )

        results: dict[str, DailyResult] = {}
        automatic_full_symbols: list[Any] = []
        batches = [
            (window, members[offset : offset + (max_batch_size or len(members))])
            for window, members in groups.items()
            for offset in range(0, len(members), max_batch_size or len(members))
        ]
        for (start_date, end_date), grouped_symbols in batches:
            codes = [symbol.code for symbol in grouped_symbols]
            logger.info(
                "market=%s data_type=daily action=batch_fetch symbol_count=%s start_date=%s end_date=%s sample=%s",
                self.market,
                len(codes),
                start_date,
                end_date,
                codes[:5],
            )
            try:
                routed = self.market_data.get_daily_bars(
                    codes,
                    start_date,
                    end_date,
                    adjustment="forward",
                    source_policy="remote_only",
                )
            except Exception as exc:
                logger.exception(
                    "market=%s data_type=daily batch fetch failed symbol_count=%s start_date=%s end_date=%s",
                    self.market,
                    len(codes),
                    start_date,
                    end_date,
                )
                routed = BatchBarResult(failed_symbols={code: str(exc) or type(exc).__name__ for code in codes})
            if self.market == "US" and not replace:
                routed = self._recover_us_daily_gaps(
                    routed,
                    {symbol.code: daily_days_by_code[symbol.code] for symbol in grouped_symbols},
                )
            for symbol in grouped_symbols:
                bars = routed.data.get(symbol.code, [])
                requested_days = daily_days_by_code[symbol.code]
                is_incremental_window = bool(
                    full_days
                    and not replace
                    and self.sync_mode == "incremental"
                    and (min(requested_days), max(requested_days)) != (min(full_days), max(full_days))
                )
                if is_incremental_window and bars and self._has_adjustment_scale_change(symbol, bars):
                    automatic_full_symbols.append(symbol)
                    logger.warning(
                        "market=%s code=%s daily adjustment scale changed; upgrading to full refresh",
                        self.market,
                        symbol.code,
                    )
                    continue
                results[symbol.code] = self._persist_daily_result(
                    symbol,
                    requested_days,
                    routed,
                    replace_history=replace,
                )

        if automatic_full_symbols and full_days:
            refreshed = self._sync_daily_batch_groups(
                automatic_full_symbols, {s.code: full_days for s in automatic_full_symbols},
                max_batch_size=max_batch_size, replace_history=True,
            )
            for result in refreshed.values():
                result.automatic_full_refresh = True
            results.update(refreshed)
        return results

    @staticmethod
    def _missing_daily_dates(
        routed: BatchBarResult,
        requested_days_by_code: dict[str, list[date]],
        observed_dates: set[date],
    ) -> dict[str, set[date]]:
        missing_by_code: dict[str, set[date]] = {}
        for code, requested_days in requested_days_by_code.items():
            bars = routed.data.get(code, [])
            if not bars:
                continue
            returned_dates = {bar.trade_date for bar in bars}
            first_returned = min(returned_dates)
            expected_dates = {day for day in requested_days if day in observed_dates and day >= first_returned}
            missing = expected_dates.difference(returned_dates)
            if missing:
                missing_by_code[code] = missing
        return missing_by_code

    @staticmethod
    def _merge_daily_gap_patch(
        routed: BatchBarResult,
        patch: BatchBarResult,
        missing_by_code: dict[str, set[date]],
    ) -> int:
        added = 0
        routed.request_errors.update(patch.request_errors)
        routed.request_errors.update(patch.failed_symbols)
        for code, reasons in patch.fallback_reasons.items():
            routed.fallback_reasons.setdefault(code, []).extend(reasons)
        for code, missing_dates in missing_by_code.items():
            existing = {bar.trade_date: bar for bar in routed.data.get(code, [])}
            for bar in patch.data.get(code, []):
                if bar.trade_date in missing_dates and bar.trade_date not in existing:
                    existing[bar.trade_date] = bar
                    added += 1
            if not existing:
                continue
            routed.data[code] = [existing[trade_date] for trade_date in sorted(existing)]
            providers = list(dict.fromkeys(bar.provider for bar in routed.data[code]))
            routed.providers_used[code] = "+".join(providers)
            routed.failed_symbols.pop(code, None)
            if code in routed.missing_symbols:
                routed.missing_symbols.remove(code)
        return added

    def _recover_us_daily_gaps(
        self,
        routed: BatchBarResult,
        requested_days_by_code: dict[str, list[date]],
    ) -> BatchBarResult:
        """Retry observable US gaps with yfinance, without mixing Alpaca adjustment scales."""
        observed_dates = {bar.trade_date for code in requested_days_by_code for bar in routed.data.get(code, [])}
        if not observed_dates:
            return routed
        max_retries = int(getattr(getattr(self, "config", None), "market_data_yfinance_max_retries", 2))
        missing_by_code = self._missing_daily_dates(routed, requested_days_by_code, observed_dates)
        for attempt in range(1, max_retries + 1):
            if not missing_by_code:
                break
            missing_dates = set().union(*missing_by_code.values())
            logger.warning(
                "market=US data_type=daily action=retry_gaps provider=yfinance attempt=%s symbol_count=%s "
                "missing_date_count=%s",
                attempt,
                len(missing_by_code),
                len(missing_dates),
            )
            try:
                patch = self.market_data.get_daily_bars(
                    sorted(missing_by_code),
                    min(missing_dates),
                    max(missing_dates),
                    adjustment="forward",
                    providers=("yfinance",),
                    source_policy="remote_only",
                )
            except Exception:
                logger.exception(
                    "market=US data_type=daily action=retry_gaps provider=yfinance attempt=%s failed",
                    attempt,
                )
                continue
            self._merge_daily_gap_patch(routed, patch, missing_by_code)
            missing_by_code = self._missing_daily_dates(routed, requested_days_by_code, observed_dates)
        return routed

    def _has_adjustment_scale_change(self, symbol: Any, bars: list[Any]) -> bool:
        """Detect a coherent historical price-scale shift in the incremental overlap."""
        load_closes = getattr(self.stock_repository, "daily_closes", None)
        if not callable(load_closes) or len(bars) < ADJUSTMENT_SCALE_MIN_DATES:
            return False
        dates = [bar.trade_date for bar in bars]
        stored = load_closes(symbol.id, min(dates), max(dates))
        ratios: list[float] = []
        for bar in sorted(bars, key=lambda item: item.trade_date):
            old_close = stored.get(bar.trade_date)
            if old_close is None or old_close <= 0 or bar.close <= 0:
                continue
            ratio = float(bar.close) / float(old_close)
            # Reinvested ETF dividends may shift the entire history by less than 30 bp.
            threshold = 1e-6 if symbol.code in LONG_HISTORY else ADJUSTMENT_SCALE_MIN_CHANGE
            if abs(ratio - 1.0) < threshold:
                break
            if ratios and abs(ratio / median(ratios) - 1.0) > ADJUSTMENT_SCALE_MAX_DRIFT:
                break
            ratios.append(ratio)
        return len(ratios) >= ADJUSTMENT_SCALE_MIN_DATES

    def _persist_daily_result(
        self,
        symbol: Any,
        requested_days: list[date],
        routed: BatchBarResult,
        *,
        replace_history: bool = False,
    ) -> DailyResult:
        try:
            fallback_reasons = list(routed.fallback_reasons.get(symbol.code, []))
            for reason in fallback_reasons:
                logger.warning("market=%s code=%s reason=provider_fallback detail=%s", self.market, symbol.code, reason)
            failure = routed.request_errors.get(symbol.code) or routed.failed_symbols.get(symbol.code)
            if failure:
                logger.warning(
                    "market=%s code=%s reason=provider_error detail=%s",
                    self.market,
                    symbol.code,
                    _redact_error_text(failure),
                )
            if replace_history and failure:
                return DailyResult("failed", reason=f"full_fetch_failed: {failure}", fallback_reasons=[failure])
            bars = routed.data.get(symbol.code, [])
            if not bars:
                # Incremental sync only replaces history after a detected adjustment change, including retries.
                if replace_history and self.sync_mode == "incremental":
                    return DailyResult(
                        "failed",
                        reason="full_fetch_failed: empty_response after adjustment change",
                        fallback_reasons=fallback_reasons,
                    )
                failure = routed.failed_symbols.get(symbol.code)
                return DailyResult(
                    "failed" if failure else "success",
                    reason=f"provider_error: {_redact_error_text(failure)}" if failure else "empty_response; unchanged",
                    fallback_reasons=[failure] if failure else [],
                )
            provider = routed.providers_used.get(symbol.code)
            if not provider:
                raise ValueError("daily provider attribution missing")
            providers = list(dict.fromkeys(bar.provider for bar in bars))
            source = providers[0] if len(providers) == 1 else "mixed"
            returned_dates = {bar.trade_date for bar in bars}
            missing = sorted(set(requested_days).difference(returned_dates))
            rows = []
            for bar in bars:
                rows.append(
                    {
                        "date": bar.trade_date,
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "volume": bar.volume,
                        "amount": bar.amount,
                        "data_source": bar.provider,
                    }
                )
            if replace_history:
                # Never expire older stored prices during a scoped research refresh.
                window_start = date.min if symbol.code in LONG_HISTORY else min(requested_days)
                stats = self.stock_repository.replace_daily_history(symbol.id, rows, source, window_start=window_start)
            else:
                stats = self.stock_repository.upsert_daily(symbol.id, rows, source)
            return DailyResult(
                status="partial" if missing and not replace_history else "success",
                inserted_rows=stats.inserted_rows,
                updated_rows=stats.updated_rows,
                deleted_rows=getattr(stats, "deleted_rows", 0),
                providers=providers,
                missing_amount=any(bar.amount is None for bar in bars),
                reason=(
                    f"requested_date_missing: missing_trading_days={len(missing)}"
                    if missing and not replace_history
                    else ""
                ),
                fallback_reasons=fallback_reasons + (
                    [routed.failed_symbols[symbol.code]] if symbol.code in routed.failed_symbols else []
                ),
                fallback_succeeded=symbol.code in routed.fallback_symbols and not failure,
            )
        except Exception as exc:
            logger.exception("market=%s code=%s daily persistence failed", self.market, symbol.code)
            return DailyResult("failed", reason=str(exc))

    def _summarize(
        self,
        results: list[SymbolResult],
        symbol_count: int,
    ) -> dict[str, Any]:
        statuses = {result.code: result.daily.status for result in results}
        fallback_reasons = [
            {"code": result.code, "reason": reason} for result in results for reason in result.daily.fallback_reasons
        ]
        failures = [
            {
                "code": result.code,
                "daily_reason": result.daily.reason,
            }
            for result in results
            if statuses[result.code] != "success"
        ]
        provider_counts = Counter(provider for result in results for provider in result.daily.providers)
        fallback_symbols = sorted({
            result.code for result in results if result.daily.fallback_succeeded and result.daily.status == "success"
        })
        return {
            "sync_status": "partial" if failures else "success",
            "sync_mode": self.sync_mode,
            "market": self.market,
            "symbol_count": symbol_count,
            "success_symbols": sum(status == "success" for status in statuses.values()),
            "partial_symbols": sum(status == "partial" for status in statuses.values()),
            "failed_symbols": sum(status == "failed" for status in statuses.values()),
            "inserted_rows": sum(result.daily.inserted_rows for result in results),
            "updated_rows": sum(result.daily.updated_rows for result in results),
            "provider_counts": dict(provider_counts),
            "fallback_count": len(fallback_symbols),
            "fallback_symbols": fallback_symbols,
            "missing_amount_symbols": sorted(result.code for result in results if result.daily.missing_amount),
            "fallback_reasons": fallback_reasons[:MAX_RESULT_ITEMS],
            "fallback_reasons_truncated": len(fallback_reasons) > MAX_RESULT_ITEMS,
            "automatic_full_refresh_symbols": sorted(
                result.code for result in results if result.daily.automatic_full_refresh
            ),
            "deleted_daily_rows": sum(result.daily.deleted_rows for result in results),
            "failure_count": len(failures),
            "failures": failures[:MAX_RESULT_ITEMS],
            "failures_truncated": len(failures) > MAX_RESULT_ITEMS,
        }


__all__ = [
    "MarketDataSyncError",
    "MarketDataSyncService",
]
