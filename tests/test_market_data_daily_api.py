"""Daily chart API contract using the real service/router and offline repositories."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from finance_analysis.integrations.market_data.models import Adjustment, BatchBarResult, Market, MarketBar
from finance_analysis.integrations.market_data.registry import DAILY_BARS, ProviderRegistry
from finance_analysis.integrations.market_data.service import MarketDataService
from finance_analysis.integrations.market_data import service as market_service
from finance_analysis.interfaces.api.v1.endpoints import market_data
from finance_analysis.daily_forecast.models import (
    AverageError, DailyForecast, DailyForecastAccuracy, DailyForecastBar, ForecastError, RecentErrors,
)


@pytest.fixture
def setup_api(monkeypatch):
    monkeypatch.setattr(market_service, "utc_now", lambda: datetime(2026, 9, 20, tzinfo=timezone.utc))
    monkeypatch.setattr(market_data, "utc_now", lambda: datetime(2026, 9, 20, tzinfo=timezone.utc))
    instruments = Mock()
    instruments.get_by_code.return_value = SimpleNamespace(id=1)
    stocks = Mock()
    stocks.has_daily_data.return_value = False
    stocks.get_range.return_value = []
    stocks.get_daily_ranges.return_value = {}
    provider = Mock()
    registry = ProviderRegistry()
    registry.register("daily", provider, capabilities={DAILY_BARS})
    service = MarketDataService(registry, instrument_repository=instruments, stock_repository=stocks)
    # Keep the production router, fixing only the offline test registry's provider list.
    route = service.router.route_daily
    service.router.route_daily = lambda request, providers=None: route(request, ["daily"])
    monkeypatch.setattr(market_data, "MarketDataService", lambda: service)
    monkeypatch.setattr(market_data, "DailyForecastRepository", lambda: Mock(latest=Mock(return_value=None)))
    app = FastAPI()
    app.include_router(market_data.router, prefix="/api/v1/market-data")
    return TestClient(app), stocks, provider


def test_minute_forecast_routes_removed(setup_api):
    client, _, _ = setup_api
    base = "/api/v1/market-data/minute-forecast/TEST.US"
    assert client.get(base).status_code == 404
    assert client.get(base + "/preference").status_code == 404
    assert client.put(base + "/preference", json={"enabled": True}).status_code == 404


def test_daily_forecast_is_separate_from_actual_bars_and_requires_visible_anchor(setup_api, monkeypatch):
    client, _, provider = setup_api
    code = "AAPL.US"
    provider.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code)]})
    forecast = DailyForecast(
        symbol=code, anchor_date=date(2026, 9, 18), anchor_close=103, generated_at=market_data.utc_now(),
        model="small", weights_revision="fixed", lookback=240,
        bars=[DailyForecastBar(trade_date=date(2026, 9, 21), open=104, high=110, low=102, close=108)],
        accuracy=DailyForecastAccuracy(
            trading_date=date(2026, 9, 18),
            recent=RecentErrors(issued_at=1789668000000, rows=[
                ForecastError(step=1, close=103, error=1.5, baseline_error=2),
            ]),
            average=[AverageError(step=1, count=2, mae=1.25, baseline_mae=2.5)],
        ),
    )
    repository = Mock(latest=Mock(return_value=forecast))
    monkeypatch.setattr(market_data, "DailyForecastRepository", lambda: repository)
    response = client.get(f"/api/v1/market-data/daily-bars/{code}").json()
    repository.latest.assert_called_once_with("US", code)
    assert [item["trade_date"] for item in response["items"]] == ["2026-09-18"]
    assert response["forecast"]["bars"] == [{"trade_date": "2026-09-21", "open": 104, "high": 110,
                                             "low": 102, "close": 108}]
    assert response["forecast"]["accuracy"]["trading_date"] == "2026-09-18"
    assert response["forecast"]["accuracy"]["average"][0]["mae"] == 1.25
    historical = client.get(f"/api/v1/market-data/daily-bars/{code}?end_date=2026-09-17").json()
    assert historical["forecast"] is None


def bar(code="600519.SH", day=date(2026, 9, 18)):
    return MarketBar(
        code,
        Market.US if code.endswith(".US") else Market.CN,
        "1d",
        day,
        None,
        100,
        105,
        98,
        103,
        123456,
        123456789,
        "CNY",
        Adjustment.FORWARD,
        "daily",
    )


def test_database_data_never_calls_provider(setup_api):
    client, stocks, provider = setup_api
    stocks.has_daily_data.return_value = True
    row = SimpleNamespace(
        instrument=SimpleNamespace(code="600519.SH", market="CN"),
        date=date(2026, 9, 18),
        open=100,
        high=105,
        low=98,
        close=103,
        volume=123456,
        amount=123456789,
    )
    stocks.get_range.return_value = [row]
    stocks.get_daily_ranges.return_value = {"600519.SH": [row]}
    response = client.get("/api/v1/market-data/daily-bars/600519.SH?start_date=2026-09-01&end_date=2026-09-18")
    assert response.status_code == 200
    assert response.json()["source"] == "database"
    assert response.json()["adjustment"] == "forward"
    stocks.get_daily_ranges.assert_called()
    provider.fetch_daily_bars.assert_not_called()
    stocks.upsert_daily.assert_not_called()


@pytest.mark.parametrize("raw,code,market", [("sh600519", "600519.SH", "CN"), ("aapl", "AAPL.US", "US")])
@pytest.mark.parametrize("db_error", [False, True])
def test_empty_or_failed_database_falls_back(setup_api, raw, code, market, db_error, caplog):
    client, stocks, provider = setup_api
    if db_error:
        stocks.get_range.side_effect = RuntimeError("database offline")
        stocks.get_daily_ranges.side_effect = RuntimeError("database offline")
    provider.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code)]})
    response = client.get(f"/api/v1/market-data/daily-bars/{raw}?start_date=2026-09-01&end_date=2026-09-18")
    assert response.status_code == 200
    value = response.json()
    assert (value["symbol"], value["market"], value["source"], value["interval"]) == (code, market, "daily", "1d")
    assert value["items"][0]["trade_date"] == "2026-09-18"
    request = provider.fetch_daily_bars.call_args.args[0]
    assert request.start_date == date(2026, 9, 1)
    assert request.end_date == date(2026, 9, 18)
    assert request.adjustment is Adjustment.FORWARD
    stocks.upsert_daily.assert_not_called()
    if db_error:
        assert "falling back" in caplog.text


@pytest.mark.parametrize("query", ["", "?end_date=2026-09-18"])
def test_unsupported_market_is_rejected_before_loading_daily_data(setup_api, query):
    client, stocks, provider = setup_api
    response = client.get(f"/api/v1/market-data/daily-bars/D05.SG{query}")
    assert response.status_code == 422
    stocks.get_daily_ranges.assert_not_called()
    provider.fetch_daily_bars.assert_not_called()


def test_hong_kong_default_end_uses_local_date_after_midnight(setup_api, monkeypatch):
    client, _, provider = setup_api
    monkeypatch.setattr(market_data, "utc_now", lambda: datetime(2026, 9, 20, 16, 1, tzinfo=timezone.utc))
    provider.fetch_daily_bars.return_value = BatchBarResult()
    response = client.get("/api/v1/market-data/daily-bars/700.HK?start_date=2026-09-21")
    assert response.status_code == 200
    request = provider.fetch_daily_bars.call_args.args[0]
    assert request.start_date == request.end_date == date(2026, 9, 21)


def test_provider_failure_is_503(setup_api):
    client, stocks, provider = setup_api
    stocks.get_range.side_effect = RuntimeError("database offline")
    stocks.get_daily_ranges.side_effect = RuntimeError("database offline")
    provider.fetch_daily_bars.side_effect = RuntimeError("provider offline")
    response = client.get("/api/v1/market-data/daily-bars/AAPL.US")
    assert response.status_code == 503
    assert "provider offline" not in response.text


def test_empty_invalid_dates_and_default_window(setup_api):
    client, _, provider = setup_api
    provider.fetch_daily_bars.return_value = BatchBarResult()
    assert client.get("/api/v1/market-data/daily-bars/AAPL?start_date=bad").status_code == 422
    assert (
        client.get("/api/v1/market-data/daily-bars/AAPL?start_date=2026-09-19&end_date=2026-09-18").status_code == 422
    )
    provider.fetch_daily_bars.assert_not_called()
    response = client.get("/api/v1/market-data/daily-bars/AAPL?end_date=2026-09-18")
    assert response.json()["items"] == []
    request = provider.fetch_daily_bars.call_args.args[0]
    assert (request.end_date - request.start_date).days == 365


def test_recovered_data_ignores_sticky_errors_and_excludes_future(setup_api):
    client, _, provider = setup_api
    provider.fetch_daily_bars.return_value = BatchBarResult(
        data={"600519.SH": [bar(), bar(day=date(2026, 9, 19))]},
        request_errors={"600519.SH": "earlier provider failed"},
    )
    response = client.get("/api/v1/market-data/daily-bars/600519.SH?end_date=2026-09-18")
    assert response.status_code == 200
    assert [row["trade_date"] for row in response.json()["items"]] == ["2026-09-18"]


@pytest.fixture
def realtime_api(setup_api, monkeypatch):
    from finance_analysis.integrations.market_data.models import BatchQuoteResult
    from finance_analysis.integrations.market_data.registry import REALTIME_QUOTES

    client, stocks, daily = setup_api
    service = market_data.MarketDataService()
    service.get_cached_quotes = Mock(side_effect=AssertionError("daily charts must not depend on streamer quotes"))
    providers = {name: Mock() for name in ("fuyao", "yfinance", "longbridge")}
    for name, provider in providers.items():
        provider.fetch_quotes.return_value = BatchQuoteResult()
        service.registry.register(name, provider, capabilities={REALTIME_QUOTES})
    monkeypatch.setattr(
        market_data, "_load_tracked_stocks", Mock(side_effect=AssertionError("not a subscription query"))
    )
    now = datetime(2026, 9, 21, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(market_data, "utc_now", lambda: now)
    monkeypatch.setattr(market_service, "utc_now", lambda: now)
    return client, stocks, daily, providers


def realtime_quote(code, provider="fuyao", **changes):
    from finance_analysis.integrations.market_data.models import BatchQuoteResult, MarketQuote

    fields = dict(
        symbol=code,
        market=Market.US if code.endswith(".US") else Market.CN,
        provider=provider,
        currency="USD" if code.endswith(".US") else "CNY",
        open_price=103,
        high=110,
        low=100,
        price=108,
        volume=123,
        amount=13284,
        quote_time=datetime(2026, 9, 21, 15, tzinfo=timezone.utc),
    )
    fields.update(changes)
    return BatchQuoteResult(data={code: MarketQuote(**fields)})


@pytest.mark.parametrize("code,primary", [("600519.SH", "fuyao"), ("AAPL.US", "yfinance")])
@pytest.mark.parametrize("failure", [None, "exception", "missing", "stale", "invalid", "preopen", "future"])
def test_intraday_overlay_fetches_remote_quote_and_falls_back(realtime_api, code, primary, failure):
    from finance_analysis.integrations.market_data.models import BatchQuoteResult

    client, stocks, daily, providers = realtime_api
    daily.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code)]})
    providers[primary].fetch_quotes.return_value = realtime_quote(code, primary)
    if failure == "exception":
        providers[primary].fetch_quotes.side_effect = RuntimeError("provider unavailable")
    elif failure == "missing":
        providers[primary].fetch_quotes.return_value = BatchQuoteResult()
    elif failure == "stale":
        providers[primary].fetch_quotes.return_value = realtime_quote(
            code, primary, quote_time=datetime(2026, 9, 18, 15, tzinfo=timezone.utc)
        )
    elif failure == "future":
        providers[primary].fetch_quotes.return_value = realtime_quote(
            code, primary, quote_time=datetime(2026, 9, 21, 15, 0, 6, tzinfo=timezone.utc)
        )
    elif failure == "invalid":
        providers[primary].fetch_quotes.return_value = realtime_quote(code, primary, high=101)
    elif failure == "preopen":
        hour = 1 if primary == "fuyao" else 13
        providers[primary].fetch_quotes.return_value = realtime_quote(
            code, primary, quote_time=datetime(2026, 9, 21, hour, 29, 59, tzinfo=timezone.utc)
        )
    providers["longbridge"].fetch_quotes.return_value = realtime_quote(code, "longbridge")
    response = client.get(f"/api/v1/market-data/daily-bars/{code}?end_date=2026-09-21")
    assert response.status_code == 200
    assert [row["trade_date"] for row in response.json()["items"]] == ["2026-09-18", "2026-09-21"]
    assert response.json()["items"][-1] == dict(
        trade_date="2026-09-21", open=103, high=110, low=100, close=108, volume=123, amount=13284
    )
    providers[primary].fetch_quotes.assert_called_once()
    assert providers[primary].fetch_quotes.call_args.args[0].symbols == (code,)
    assert providers["longbridge"].fetch_quotes.call_count == (1 if failure else 0)
    providers["yfinance" if primary == "fuyao" else "fuyao"].fetch_quotes.assert_not_called()
    stocks.upsert_daily.assert_not_called()


@pytest.mark.parametrize("clock_skew,accepted", [(0, True), (5, True), (6, False)])
def test_slow_fallback_checks_quote_against_receipt_time(realtime_api, monkeypatch, clock_skew, accepted):
    client, _, daily, providers = realtime_api
    code = "AAPL.US"
    daily.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code)]})
    clock = Mock(return_value=market_data.utc_now())
    monkeypatch.setattr(market_data, "utc_now", clock)

    def fallback(request):
        clock.return_value += timedelta(seconds=8)
        return realtime_quote(code, "longbridge", quote_time=clock.return_value + timedelta(seconds=clock_skew))

    providers["longbridge"].fetch_quotes.side_effect = fallback
    response = client.get(f"/api/v1/market-data/daily-bars/{code}")
    assert response.status_code == 200
    providers["yfinance"].fetch_quotes.assert_called_once()
    providers["longbridge"].fetch_quotes.assert_called_once()
    expected = ["2026-09-18", "2026-09-21"] if accepted else ["2026-09-18"]
    assert [row["trade_date"] for row in response.json()["items"]] == expected


def test_historical_overlay_with_explicit_now_keeps_quote_cutoff(realtime_api):
    _, _, _, providers = realtime_api
    code = "AAPL.US"
    as_of = datetime(2026, 9, 21, 14, tzinfo=timezone.utc)
    providers["yfinance"].fetch_quotes.return_value = realtime_quote(
        code, "yfinance", quote_time=as_of + timedelta(seconds=6)
    )
    service = market_data.MarketDataService()
    assert service.get_intraday_daily_bar(code, as_of.date(), as_of.date(), now=as_of) is None
    providers["longbridge"].fetch_quotes.assert_called_once()


@pytest.mark.parametrize(
    "changes",
    [
        {"quote_time": datetime(2026, 9, 18, 15, tzinfo=timezone.utc)},
        {"quote_time": datetime(2026, 9, 21, 15, 0, 6, tzinfo=timezone.utc)},
        {"quote_time": None},
        {"quote_time": datetime(2026, 9, 21, 15)},
        {"open_price": None},
        {"price": float("nan")},
        {"high": float("inf")},
        {"low": 109},
        {"open_price": 0},
        {"volume": None},
        {"quote_time": datetime(2026, 9, 21, 1, 29, 59, tzinfo=timezone.utc)},
    ],
)
def test_unusable_quotes_do_not_create_today(realtime_api, changes):
    client, _, daily, providers = realtime_api
    code = "600519.SH"
    daily.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code)]})
    for name in ("fuyao", "longbridge"):
        providers[name].fetch_quotes.return_value = realtime_quote(code, name, **changes)
    response = client.get(f"/api/v1/market-data/daily-bars/{code}?end_date=2026-09-21")
    assert response.status_code == 200
    assert [row["trade_date"] for row in response.json()["items"]] == ["2026-09-18"]


@pytest.mark.parametrize("failure", ["missing", "exception"])
def test_unavailable_quote_providers_preserve_history(realtime_api, failure):
    client, stocks, daily, providers = realtime_api
    daily.fetch_daily_bars.return_value = BatchBarResult(data={"AAPL.US": [bar("AAPL.US")]})
    for name in ("yfinance", "longbridge"):
        if failure == "exception":
            providers[name].fetch_quotes.side_effect = RuntimeError("provider unavailable")
    response = client.get("/api/v1/market-data/daily-bars/AAPL.US?end_date=2026-09-21")
    assert response.status_code == 200 and len(response.json()["items"]) == 1
    providers["yfinance"].fetch_quotes.assert_called_once()
    providers["longbridge"].fetch_quotes.assert_called_once()
    stocks.upsert_daily.assert_not_called()


@pytest.mark.parametrize(
    "code,now,query",
    [
        ("600519.SH", "2026-09-21T03:00:00+00:00", "?end_date=2026-09-18"),
        ("600519.SH", "2026-09-21T03:00:00+00:00", "?start_date=2026-09-22&end_date=2026-09-23"),
        ("600519.SH", "2026-10-01T03:00:00+00:00", ""),
        ("600519.SH", "2026-09-21T01:29:59+00:00", ""),
        ("AAPL.US", "2026-09-07T15:00:00+00:00", ""),
        ("AAPL.US", "2026-09-21T01:00:00+00:00", ""),
        ("00700.HK", "2026-09-21T03:00:00+00:00", ""),
    ],
)
def test_outside_today_or_nontrading_day_skips_quotes(realtime_api, monkeypatch, code, now, query):
    client, _, daily, providers = realtime_api
    monkeypatch.setattr(market_data, "utc_now", lambda: datetime.fromisoformat(now))
    daily.fetch_daily_bars.return_value = BatchBarResult()
    response = client.get(f"/api/v1/market-data/daily-bars/{code}{query}")
    assert response.status_code == 200 and response.json()["items"] == []
    for provider in providers.values():
        provider.fetch_quotes.assert_not_called()


@pytest.mark.parametrize(
    "code,now",
    [
        ("600519.SH", "2026-09-21T01:30:00+00:00"),
        ("600519.SH", "2026-09-21T04:00:00+00:00"),
        ("600519.SH", "2026-09-21T08:00:00+00:00"),
        ("AAPL.US", "2026-09-21T13:30:00+00:00"),
    ],
)
def test_market_date_and_existing_today_replaced_once(realtime_api, monkeypatch, code, now):
    client, stocks, daily, providers = realtime_api
    now = datetime.fromisoformat(now)
    monkeypatch.setattr(market_data, "utc_now", lambda: now)
    daily.fetch_daily_bars.return_value = BatchBarResult(data={code: [bar(code, date(2026, 9, 21)), bar(code)]})
    primary = "yfinance" if code.endswith(".US") else "fuyao"
    providers[primary].fetch_quotes.return_value = realtime_quote(code, primary, quote_time=now)
    response = client.get(f"/api/v1/market-data/daily-bars/{code}")
    assert response.status_code == 200
    rows = response.json()["items"]
    assert [row["trade_date"] for row in rows] == ["2026-09-18", "2026-09-21"]
    assert rows[-1]["close"] == 108
    stocks.upsert_daily.assert_not_called()


def test_today_quote_is_appended_to_stored_history_without_sync_or_streamer(realtime_api):
    client, stocks, daily, providers = realtime_api
    row = SimpleNamespace(
        instrument=SimpleNamespace(code="AAPL.US", market="US"),
        date=date(2026, 9, 18),
        open=100,
        high=105,
        low=98,
        close=103,
        volume=123456,
        amount=None,
    )
    stocks.has_daily_data.return_value = True
    stocks.get_range.return_value = [row]
    stocks.get_daily_ranges.return_value = {"AAPL.US": [row]}
    providers["yfinance"].fetch_quotes.return_value = realtime_quote("AAPL.US", "yfinance")
    response = client.get("/api/v1/market-data/daily-bars/AAPL.US?start_date=2026-09-01")
    assert response.status_code == 200
    value = response.json()
    assert value["source"] == "database"
    assert [item["trade_date"] for item in value["items"]] == ["2026-09-18", "2026-09-21"]
    assert [item["close"] for item in value["items"]] == [103, 108]
    daily.fetch_daily_bars.assert_not_called()
    providers["yfinance"].fetch_quotes.assert_called_once()
    stocks.upsert_daily.assert_not_called()


@pytest.mark.parametrize("remote_failure", [True, False])
def test_stale_database_is_preserved_when_latest_remote_is_unavailable(setup_api, remote_failure):
    client, stocks, provider = setup_api
    row = SimpleNamespace(
        instrument=SimpleNamespace(code="600519.SH", market="CN"),
        date=date(2026, 9, 17),
        open=100,
        high=105,
        low=98,
        close=103,
        volume=100,
        amount=None,
    )
    stocks.get_range.return_value = [row]
    stocks.get_daily_ranges.return_value = {"600519.SH": [row]}
    if remote_failure:
        provider.fetch_daily_bars.side_effect = RuntimeError("offline")
    else:
        provider.fetch_daily_bars.return_value = BatchBarResult()
    response = client.get("/api/v1/market-data/daily-bars/600519.SH?start_date=2026-09-01")
    assert response.status_code == 200 and response.json()["history_fallback"]
    assert response.json()["items"][0]["trade_date"] == "2026-09-17"
    stocks.upsert_daily.assert_not_called()
