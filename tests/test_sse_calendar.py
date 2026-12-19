"""Verify explicit SSE coverage across consumers, including weekday closures and makeup weekends."""

from datetime import date, datetime, timedelta, timezone

import pandas_market_calendars as pmc

from finance_analysis.market_review import trading_calendar
from finance_analysis.market_stream.session import session_bounds
from finance_analysis.integrations.market_data.research import following_sessions


def test_sse_holidays_match_native_schedule_and_exclude_makeup_weekends():
    cal = trading_calendar.get_exchange_calendar("cn")
    native = pmc.get_calendar("SSE").schedule("2020-01-01", "2027-12-31")
    actual = cal.schedule.loc["2020":"2027"]
    assert actual.equals(native.rename(columns={"market_open": "open", "market_close": "close"}))
    days = trading_calendar.get_trading_days_between("cn", date(2026, 1, 1), date(2027, 12, 31))
    assert date(2027, 1, 1) not in days
    assert date(2027, 1, 31) not in days
    assert not trading_calendar.is_market_open("cn", date(2027, 2, 12))
    assert trading_calendar.get_upcoming_trading_days("cn", date(2027, 2, 4), 1) == [date(2027, 2, 15)]
    assert session_bounds("CN", date(2027, 2, 14)) is None
    assert session_bounds("CN", date(2027, 2, 15)) == (
        datetime(2027, 2, 15, 1, 30, tzinfo=timezone.utc), datetime(2027, 2, 15, 7, tzinfo=timezone.utc),
    )


def test_sse_calendar_stops_at_explicit_holiday_year_and_does_not_guess():
    cal = trading_calendar.get_exchange_calendar("CN")
    last_year = max(pmc.get_calendar("SSE").adhoc_holidays).year
    assert cal.last_session.year == last_year
    assert not trading_calendar.is_market_open("cn", cal.last_session.date() + timedelta(days=1))
    assert following_sessions("CN", cal.last_session.date(), 20) == []
    assert trading_calendar.get_exchange_calendar("us").name == "XNYS"
    assert trading_calendar.get_exchange_calendar("hk").name == "XHKG"
