"""Display valuation, daily trade attribution and user isolation."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from finance_analysis.portfolio import valuation
from tests.portfolio.test_service import _service

NOW = datetime(2026, 7, 16, 2, 40, tzinfo=timezone.utc)


def quote(**changes):
    return SimpleNamespace(**dict(price=13, pre_close=10, quote_time=NOW, provider="fuyao") | changes)


def test_summary_batches_quotes_names_and_includes_intraday_buy_sell_pnl(monkeypatch):
    service = _service()
    account = next(a for a in service.ensure_accounts(3) if a["market"] == "CN")
    first = service.buy(
        3, account_id=account["id"], symbol="600519.SH", quantity=100, price=10, executed_at=NOW - timedelta(days=1)
    )
    service.sell(3, position_id=first["id"], quantity=20, price=12, executed_at=NOW - timedelta(minutes=20))
    service.buy(
        3, account_id=account["id"], symbol="600519.SH", quantity=10, price=11, executed_at=NOW - timedelta(minutes=10)
    )
    calls = []

    def quotes(symbols):
        calls.append(symbols)
        return SimpleNamespace(data={"600519.SH": quote()})

    monkeypatch.setattr(valuation, "utc_now", lambda: NOW)
    result = valuation.portfolio_summary(
        3, "CN", service=service, market_data=SimpleNamespace(get_realtime_quotes=quotes)
    )
    row = result["positions"][0]
    assert calls == [["600519.SH"]]
    assert row["name"]
    assert row["current_price"] == "13"
    assert Decimal(row["day_pnl"]) == 300  # 90*(13-10) +20*(12-10) -10*(11-10)
    assert row["change_pct"] == "30.0"
    assert row["quote_status"] == "current"
    assert result["missing_quote_count"] == 0
    other = valuation.portfolio_summary(
        4, "CN", service=service, market_data=SimpleNamespace(get_realtime_quotes=quotes)
    )
    assert other["positions"] == []
    assert len(calls) == 1


@pytest.mark.parametrize(
    "as_of,status",
    [(NOW - timedelta(minutes=15), "delayed"), (None, "unavailable"), (NOW + timedelta(minutes=1), "unavailable")],
)
def test_display_retains_delayed_price_but_never_invents_quote_time(as_of, status):
    item = {"market": "CN", "quantity": Decimal(100), "average_cost": Decimal(10)}
    result = valuation.position_valuation(item, quote(quote_time=as_of), [], now=NOW)
    assert result["quote_status"] == status
    assert (result["current_price"] is not None) == (status == "delayed")
    assert (result["day_pnl"] is not None) == (status == "delayed")


def test_missing_previous_close_only_disables_daily_metrics():
    item = {"market": "CN", "quantity": Decimal(100), "average_cost": Decimal(10)}
    result = valuation.position_valuation(item, quote(pre_close=None), [], now=NOW)
    assert result["day_pnl"] is None
    assert result["change_pct"] is None
    assert Decimal(result["unrealized_pnl"]) == 300
    assert Decimal(result["unrealized_pnl_pct"]) == 30


@pytest.mark.parametrize("trade,quantity", [("open", 100), ("add", 110), ("sell", 90)])
def test_quote_before_latest_trade_day_only_hides_day_pnl(monkeypatch, trade, quantity):
    service = _service()
    account = next(a for a in service.ensure_accounts(3) if a["market"] == "CN")
    first = service.buy(
        3, account_id=account["id"], symbol="600519.SH", quantity=100, price=13,
        executed_at=NOW if trade == "open" else NOW - timedelta(days=2),
    )
    if trade == "add":
        service.buy(3, account_id=account["id"], symbol="600519.SH", quantity=10, price=13, executed_at=NOW)
    elif trade == "sell":
        service.sell(3, position_id=first["id"], quantity=10, price=13, executed_at=NOW)
    monkeypatch.setattr(valuation, "utc_now", lambda: NOW)
    old_quote = quote(quote_time=NOW - timedelta(days=1))
    feed = SimpleNamespace(get_realtime_quotes=lambda symbols: SimpleNamespace(data={"600519.SH": old_quote}))
    row = valuation.portfolio_summary(3, "CN", service=service, market_data=feed)["positions"][0]
    assert row["day_pnl"] is None
    assert row["quote_status"] == "delayed"
    assert Decimal(row["change_amount"]) == 3
    assert Decimal(row["market_value"]) == quantity * 13
    assert Decimal(row["unrealized_pnl"]) == 0


@pytest.mark.parametrize("trade_offset,expected", [(timedelta(days=-1), 30), (timedelta(minutes=15), 10)])
def test_weekend_keeps_friday_pnl_including_same_new_york_day_trade_after_utc_midnight(trade_offset, expected):
    friday = datetime(2026, 1, 16, 23, 50, tzinfo=timezone.utc)
    trade_at = friday + trade_offset
    item = {"market": "US", "quantity": Decimal(10), "average_cost": Decimal(12), "updated_at": trade_at}
    buy = {"side": "BUY", "quantity": Decimal(10), "price": Decimal(12), "executed_at": trade_at}
    result = valuation.position_valuation(item, quote(quote_time=friday), [buy], now=friday + timedelta(days=1))
    assert Decimal(result["day_pnl"]) == expected


def test_backfilled_trade_uses_execution_day_even_when_written_after_quote_day():
    friday = datetime(2026, 1, 16, 20, tzinfo=timezone.utc)
    saturday = friday + timedelta(days=1)
    item = {
        "market": "US", "quantity": Decimal(10), "average_cost": Decimal(12),
        "opened_at": friday - timedelta(hours=1), "updated_at": saturday,
    }
    buy = {"side": "BUY", "quantity": Decimal(10), "price": Decimal(12), "executed_at": item["opened_at"]}
    result = valuation.position_valuation(item, quote(quote_time=friday), [buy], now=saturday)
    assert Decimal(result["day_pnl"]) == 10


def test_mixed_quote_dates_only_hide_pnl_for_the_position_changed_since_its_quote(monkeypatch):
    service = _service()
    account = next(a for a in service.ensure_accounts(3) if a["market"] == "CN")
    monday = datetime(2026, 1, 12, 3, tzinfo=timezone.utc)
    friday = monday - timedelta(days=3)
    for symbol in ("600519.SH", "510300.SH"):
        service.buy(3, account_id=account["id"], symbol=symbol, quantity=10, price=12, executed_at=friday)
        service.buy(3, account_id=account["id"], symbol=symbol, quantity=5, price=11, executed_at=monday)
    quotes = {"600519.SH": quote(quote_time=friday), "510300.SH": quote(quote_time=monday)}
    feed = SimpleNamespace(get_realtime_quotes=lambda symbols: SimpleNamespace(data=quotes))
    monkeypatch.setattr(valuation, "utc_now", lambda: monday)
    rows = valuation.portfolio_summary(3, "CN", service=service, market_data=feed)["positions"]
    pnl = {row["symbol"]: row["day_pnl"] for row in rows}
    assert pnl["600519.SH"] is None
    assert Decimal(pnl["510300.SH"]) == 40


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "unavailable", 0])
def test_nonfinite_price_and_previous_close_are_unavailable_independently(bad):
    item = {"market": "CN", "quantity": Decimal(100), "average_cost": Decimal(10)}
    result = valuation.position_valuation(item, quote(price=bad), [], now=NOW)
    assert result["quote_status"] == "unavailable" and result["market_value"] is None
    result = valuation.position_valuation(item, quote(pre_close=bad), [], now=NOW)
    assert result["day_pnl"] is None and result["change_amount"] is None
    assert Decimal(result["market_value"]) == 1300


def test_live_snapshot_does_not_initialize_accounts_or_call_market_for_empty_portfolio(monkeypatch):
    service = _service()
    monkeypatch.setattr(service, "ensure_accounts", lambda uid: pytest.fail("stream must be read-only"))
    result = valuation.portfolio_summary(
        7,
        "US",
        service=service,
        initialize_accounts=False,
        market_data=SimpleNamespace(get_realtime_quotes=lambda symbols: pytest.fail("empty portfolio")),
    )
    assert result["accounts"] == result["positions"] == []
    assert result["cash"] == "0"


@pytest.mark.parametrize("as_of", [
    datetime(2026, 7, 16, 0, 40, tzinfo=timezone.utc),
    datetime(2026, 1, 16, 1, 40, tzinfo=timezone.utc),
])
def test_evening_us_trade_counts_on_the_quote_day_after_utc_midnight(monkeypatch, as_of):
    service = _service()
    account = next(a for a in service.ensure_accounts(3) if a["market"] == "US")
    service.buy(3, account_id=account["id"], symbol="AAPL.US", quantity=10, price=12,
                executed_at=as_of - timedelta(minutes=10))
    monkeypatch.setattr(valuation, "utc_now", lambda: as_of)
    feed = SimpleNamespace(
        get_realtime_quotes=lambda symbols: SimpleNamespace(data={"AAPL.US": quote(quote_time=as_of)})
    )
    row = valuation.portfolio_summary(3, "US", service=service, market_data=feed)["positions"][0]
    assert Decimal(row["day_pnl"]) == 10


def test_generation_time_is_after_quote_fetch_and_before_slow_snapshot_read(monkeypatch):
    service = _service()
    account = next(a for a in service.ensure_accounts(3) if a["market"] == "CN")
    service.buy(
        3, account_id=account["id"], symbol="600519.SH", quantity=1, price=10, executed_at=NOW - timedelta(days=1)
    )
    clock = NOW - timedelta(seconds=15)
    read_snapshot = service.read_snapshot

    def quotes(symbols):
        nonlocal clock
        clock = NOW
        return SimpleNamespace(data={"600519.SH": quote()})

    def slow_read(*args, **kwargs):
        nonlocal clock
        result = read_snapshot(*args, **kwargs)
        clock += timedelta(seconds=91)
        return result

    monkeypatch.setattr(valuation, "utc_now", lambda: clock)
    monkeypatch.setattr(service, "read_snapshot", slow_read)
    result = valuation.portfolio_summary(
        3,
        "CN",
        service=service,
        market_data=SimpleNamespace(get_realtime_quotes=quotes),
    )
    assert result["generated_at"] == valuation.utc_isoformat(NOW)
    assert result["positions"][0]["quote_status"] == "delayed"
