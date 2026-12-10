"""Strictly prior, regular-session SOXL range and close. Keep a small background cache."""
import asyncio
from datetime import timedelta
from functools import lru_cache
import logging

from finance_analysis.crypto_strategy.soxl_micro_flag import Context, SYMBOL, bounds, candle, trading_day
from finance_analysis.integrations.crypto.binance import BinanceClient
from finance_analysis.paper_trade.strategy import MINUTE

logger = logging.getLogger(__name__)


@lru_cache(maxsize=128)
def prior_sessions(day):
    dates = []
    while len(dates) < 15:
        day -= timedelta(days=1)
        if bounds(day):
            dates.append(day)
    return tuple(reversed(dates))


def session_summary(day, rows):
    opening, close = bounds(day)
    minutes = {r["timestamp"]: r for r in rows}
    high = low = last_close = None
    for ts in range(opening, close, MINUTE):
        row = minutes.get(ts)
        if not row or row.get("closed") is not True:
            return None
        bar = candle(row, opening)
        if bar is None:
            return None
        if not bar.volume:
            continue
        last_close = bar.close
        high = bar.high if high is None else max(high, bar.high)
        low = bar.low if low is None else min(low, bar.low)
    return (high, low, last_close) if last_close is not None else None


def prior_context(day, summaries):
    days = prior_sessions(day)
    if not all(summaries.get(d) for d in days):
        return None
    prev = summaries[days[0]][2]
    ranges = []
    for date in days[1:]:
        high, low, close = summaries[date]
        ranges.append(max(high, prev) - min(low, prev))
        prev = close
    return Context(prev, sum(ranges) / 14 / prev)


class HistoryCache:
    def __init__(self):
        self.summaries = {}
        self.day = self.context = self.task = None
        self.retry_at = 0

    def get(self, now):
        day = trading_day(now)
        if self.day == day and self.context:
            return self.context
        if (self.task is None or self.task.done()) and now >= self.retry_at and bounds(day):
            self.retry_at = now + 5 * MINUTE
            self.task = asyncio.create_task(self.refresh(day))
        return None

    async def refresh(self, day):
        client = BinanceClient()
        try:
            days = prior_sessions(day)
            self.summaries = {d: v for d, v in self.summaries.items() if d in days}
            for date in days:
                if date not in self.summaries:
                    start, end = bounds(date)
                    rows = await client.klines(SYMBOL, "1m", start, 499, end=end - 1)
                    summary = session_summary(date, (dict(r, closed=True) for r in rows))
                    if summary:
                        self.summaries[date] = summary
            self.context = prior_context(day, self.summaries)
            self.day = day
        except Exception:
            logger.exception("SOXL regular-session history unavailable")
        finally:
            await client.close()

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
