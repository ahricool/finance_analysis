"""Provider calls belong exclusively to maintenance. Readers share one batch per market."""

from datetime import date

from finance_analysis.database.repositories import style_ratios as repo
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.database.session import get_db
from finance_analysis.integrations.market_data.research import valid_close
from finance_analysis.integrations.market_data.service import MarketDataService
from finance_analysis.market_review import trading_calendar as calendar

from .catalog import HISTORY_START, LONG_HISTORY, NAMES

LISTED = {
    "562310.SH": date(2022, 9, 9),
    "560330.SH": date(2023, 5, 23),
    "515080.SH": date(2019, 12, 27),
    "588000.SH": date(2020, 11, 16),
    "588300.SH": date(2021, 7, 5),
}


def target(market, as_of=None):
    latest = calendar.get_completed_trading_days(market.lower(), 1)[0]
    return (
        calendar.get_exchange_calendar(market)
        .date_to_session(min(as_of or latest, latest), direction="previous")
        .date()
    )


def maintain(market, codes, end, full=False, start=None, until=None):
    errors = []
    needed = codes & LONG_HISTORY
    if until:
        needed = {c for c in needed if LISTED.get(c, HISTORY_START) <= until}
    if not full:
        with get_db().get_session() as s:
            for code, _, first, last in repo.etf_sources(s, needed, date.min, end):
                if first <= max(HISTORY_START, LISTED.get(code, date.min)):
                    needed.discard(code)
    if needed:
        from finance_analysis.tasks.advisory_lock import (
            PostgreSQLAdvisoryLock,
            TaskAdvisoryLockId,
        )
        from finance_analysis.tasks.celery.jobs.market_data_sync.service import (
            MarketDataSyncService,
        )

        # Let the ordinary daily task finish before replacing a shared forward-adjustment window.
        with PostgreSQLAdvisoryLock(TaskAdvisoryLockId[f"{market}_DAILY_MARKET_DATA_SYNC"], blocking=True):
            pass  # Only wait for an in-flight sync. Never hold its lock across provider calls.
        results = MarketDataSyncService(market, sync_mode="full").maintain_history(needed)
        errors.extend(
            sorted(
                c for c in needed if c not in results or results[c].status == "failed" or not results[c].inserted_rows
            )
        )
    return errors


def coverage_report(batch, requested, start, until):
    sessions, _, values, _ = batch
    return [
        dict(
            code=c,
            missing=[
                str(d)
                for d in sessions
                if max(start, LISTED.get(c, HISTORY_START)) <= d <= until and d not in values[c]
            ],
        )
        for c in sorted(requested)
    ]


def load(session, market, codes, end):
    start = HISTORY_START
    sessions = calendar.get_trading_days_between(market.lower(), start, end)
    upcoming = calendar.get_upcoming_trading_days(market.lower(), end, 1)
    values = {code: {} for code in codes}
    sources = {code: set() for code in codes}
    if codes:
        data = (
            MarketDataService()
            .get_daily_bars(sorted(codes), start, end, adjustment="forward", source_policy="db_only")
            .data
        )
        for code, rows in data.items():
            values[code] = {b.trade_date: b.close for b in rows if valid_close(dict(close=b.close, volume=b.volume))}
        for code, src, _, _ in repo.etf_sources(session, codes, start, end):
            sources[code].add(src)
    legs = {}
    names = InstrumentRepository.names_in_session(session, codes)
    for code, prices in values.items():
        days = sorted(set(prices).intersection(sessions))
        first, last = (days[0], days[-1]) if days else (None, None)
        name, native = names.get(code) or NAMES.get(code, "名称暂缺"), code
        legs[code] = dict(
            code=code,
            name=name,
            native=native,
            source="/".join(sorted(sources[code])),
            first=str(first) if first else None,
            last=str(last) if last else None,
            gaps=sum(d not in prices for d in sessions if first and d >= first),
        )
    return sessions, str(upcoming[0]) if upcoming else None, values, legs
