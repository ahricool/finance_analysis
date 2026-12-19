"""Shanghai sessions from pandas-market-calendars, using the shared exchange session API."""

from functools import cache

import pandas as pd
import pandas_market_calendars as pmc
from exchange_calendars.precomputed_exchange_calendar import PrecomputedExchangeCalendar

# "XSHG" in PMC mirrors exchange-calendars. Only "SSE" has PMC's own holiday table.
_sse = pmc.get_calendar("SSE")


class ShanghaiCalendar(PrecomputedExchangeCalendar):
    """Limit coverage to years with explicit holidays, excluding PMC's extrapolated rules."""

    name = "SSE"
    tz = _sse.tz
    open_times = _sse.regular_market_times["market_open"]
    close_times = _sse.regular_market_times["market_close"]
    break_start_times = _sse.regular_market_times["break_start"]
    break_end_times = _sse.regular_market_times["break_end"]

    @classmethod
    def precomputed_holidays(cls):
        return pd.DatetimeIndex(_sse.adhoc_holidays)


@cache
def shanghai_calendar() -> ShanghaiCalendar:
    return ShanghaiCalendar(start=ShanghaiCalendar.bound_min(), end=ShanghaiCalendar.bound_max())
