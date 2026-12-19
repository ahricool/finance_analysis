from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from finance_analysis.stocks.history_errors import HistoricalMarketDataMissingError
from finance_analysis.stocks.history import (
    load_history_df,
    market_from_canonical_code,
)


def _bar(day: date, close: float = 10.0, *, volume: float = 100.0, amount: float | None = None):
    payload = {
        "code": "AAPL.US", "market": "US", "date": day,
        "open": close, "high": close + 1, "low": close - 1, "close": close,
        "volume": volume, "amount": amount, "data_source": "test",
    }
    return SimpleNamespace(date=day, to_dict=lambda: payload)


def test_loader_reads_complete_database_window_and_derives_indicators():
    days = [date(2026, 4, 13) + timedelta(days=i) for i in range(5)]
    repo = MagicMock()
    repo.get_range.return_value = [_bar(day, 10 + i) for i, day in enumerate(days)]
    with patch("finance_analysis.database.get_db"), \
         patch("finance_analysis.stocks.history.get_completed_trading_days", return_value=days), \
         patch("finance_analysis.database.repositories.stock.StockRepository", return_value=repo):
        frame, source = load_history_df("AAPL.US", days=5, target_date=days[-1])
    assert source == "database"
    assert len(frame) == 5
    assert frame.iloc[-1]["ma5"] == pytest.approx(12.0)
    assert "pct_chg" in frame
    repo.get_range.assert_called_once_with("AAPL.US", days[0], days[-1])


def test_loader_raises_explicit_missing_error_without_network_fallback():
    days = [date(2026, 4, 13), date(2026, 4, 14)]
    repo = MagicMock()
    repo.get_range.return_value = [_bar(days[0])]
    with patch("finance_analysis.database.get_db"), \
         patch("finance_analysis.stocks.history.get_completed_trading_days", return_value=days), \
         patch("finance_analysis.database.repositories.stock.StockRepository", return_value=repo):
        with pytest.raises(HistoricalMarketDataMissingError) as error:
            load_history_df("AAPL.US", days=2, target_date=days[-1])
    assert error.value.market == "US"
    assert error.value.code == "AAPL.US"
    assert error.value.missing_count == 1
    assert error.value.latest_available == days[0]


@pytest.mark.parametrize("legacy", ["AAPL", "HK00700", "00700", "0700.HK", "SH600519"])
def test_loader_rejects_legacy_symbol_formats(legacy):
    with pytest.raises(ValueError, match="ticker.region"):
        load_history_df(legacy, days=1)


def test_beijing_exchange_uses_cn_calendar():
    assert market_from_canonical_code("920001.BJ") == "CN"


def test_history_preserves_zero_volume_amount_and_flat_price_change():
    from finance_analysis.stocks.service import StockService

    days = [date(2026, 4, 13), date(2026, 4, 14)]
    rows = [_bar(days[0]), _bar(days[1], volume=0.0, amount=0.0)]
    with (
        patch("finance_analysis.database.get_db"),
        patch("finance_analysis.stocks.history.get_completed_trading_days", return_value=days),
        patch("finance_analysis.database.repositories.stock.StockRepository") as stocks,
        patch("finance_analysis.database.repositories.stock.InstrumentRepository"),
        patch("finance_analysis.stocks.service.StockRepository"),
    ):
        stocks.return_value.get_range.return_value = rows
        first, second = StockService().get_history_data("AAPL.US", days=2)["data"]
    assert first["change_percent"] is None
    assert first["amount"] is None
    assert second["volume"] == 0.0
    assert second["amount"] == 0.0
    assert second["change_percent"] == 0.0
