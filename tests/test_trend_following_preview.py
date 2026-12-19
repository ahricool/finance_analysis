from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi import HTTPException

from finance_analysis.trend_following.risk import calculate_risk_sizing
from finance_analysis.integrations.market_data.models import Adjustment, Market, MarketBar, MarketQuote  # pragma: allowlist secret
from finance_analysis.integrations.market_data.preview import (  # pragma: allowlist secret
    PreviewQuoteError,
    collect_preview_daily_bars,
    daily_bar_from_quote,
)
from finance_analysis.integrations.market_data.providers.easyquotation import (  # pragma: allowlist secret
    EasyQuotationProvider,
    canonical_to_tencent_code,
    tencent_code_to_canonical,
)
from finance_analysis.integrations.market_data.providers.yfinance import YFinanceProvider  # pragma: allowlist secret
from finance_analysis.tasks.lifecycle import TaskSkipped  # pragma: allowlist secret
from finance_analysis.trend_following.config import DEFAULT_CONFIG  # pragma: allowlist secret
from finance_analysis.trend_following.models import DailyBar, UniverseMember  # pragma: allowlist secret
from finance_analysis.trend_following.preview_cache import json_ready, load_preview, save_preview  # pragma: allowlist secret
from finance_analysis.trend_following.service import TrendFollowingService  # pragma: allowlist secret
from finance_analysis.market_review.trading_calendar import get_trading_days_between

TRADE_DATE = date(2026, 8, 24)


def _overlay_bar(close: float) -> DailyBar:
    return DailyBar(TRADE_DATE, close - 0.5, close + 1, close - 1, close, 10_000.0, None)


class PreviewRepository:
    def health_history(self, trade_date, codes):
        return {}

    market = "US"

    def __init__(self):
        self.previous_calls = []
        self.replace_calls = []
        self.upserted_dates = []
        self.states = {}

    def daily_codes_on_date(self, codes, trade_date):
        return set(codes)

    def iter_daily_history(self, codes, trade_date, *, calendar_lookback_days):
        result = []
        specs = (("AAA.US", 1.2), ("BBB.US", 0.5), ("SPY.US", 0.7))
        selected = set(codes)
        sessions = get_trading_days_between("us", trade_date - timedelta(days=calendar_lookback_days), trade_date)
        for code, step in specs:
            if code not in selected:
                continue
            for index, history_date in enumerate(sessions[-80:]):
                close = 100 + index * step
                result.append(
                    {
                        "instrument_id": 1,
                        "code": code,
                        "name": code,
                        "trade_date": history_date,
                        "open": close - 0.5,
                        "high": close + 1,
                        "low": close - 1,
                        "close": close,
                        "volume": 1_000 + index * 100,
                        "amount": None,
                    }
                )
        return result

    def previous_snapshots(self, trade_date, codes):
        self.previous_calls.append((trade_date, set(codes)))
        return {code: payload for code, payload in self.states.items() if payload["trade_date"] < trade_date}

    def latest_snapshot_date(self):
        return None

    def replace_day(self, trade_date, snapshots, summary):
        self.replace_calls.append(trade_date)
        self.upserted_dates.append(trade_date)
        for item in snapshots:
            self.states[item["code"]] = item
        return len(snapshots)

    def invalidate_from(self, trade_date):
        raise AssertionError(f"preview must not invalidate official state: {trade_date}")


def _history_rows(code, trade_date, step):
    rows = []
    sessions = get_trading_days_between("cn", trade_date - timedelta(days=180), trade_date)
    for index, day in enumerate(sessions[-80:]):
        close = 100 + index * step
        rows.append(
            {
                "instrument_id": 1,
                "code": code,
                "name": code,
                "trade_date": day,
                "open": close - 0.5,
                "high": close + 1,
                "low": close - 1,
                "close": close,
                "volume": 1_000 + index * 100,
                "amount": None,
            }
        )
    return rows


def _forward_market_data(bars_by_code):
    calls = []

    class MarketData:
        def get_daily_bars(self, codes, start, end, **options):
            calls.append((list(codes), start, end, options))
            assert options == {"adjustment": "forward", "source_policy": "db_fresh"}
            return SimpleNamespace(
                data={code: [SimpleNamespace(**row) for row in bars_by_code[code]] for code in codes}
            )

    return MarketData(), calls


def test_tencent_prefixed_codes_keep_exchange_and_do_not_collide_indexes():
    assert tencent_code_to_canonical("sz000001") == "000001.SZ"
    assert tencent_code_to_canonical("sh000001") == "000001.SH"
    assert tencent_code_to_canonical("sh600519") == "600519.SH"
    assert tencent_code_to_canonical("sh510300") == "510300.SH"
    assert canonical_to_tencent_code("000001.SZ") == "sz000001"
    assert canonical_to_tencent_code("510300.SH") == "sh510300"


def test_easyquotation_snapshot_maps_tencent_fields():
    payload = {
        "sz000001": {
            "name": "平安银行",
            "now": 11.2,
            "close": 11.0,
            "open": 11.05,
            "high": 11.3,
            "low": 10.9,
            "volume": 22545000,
            "成交额(万)": 202704887.74,
            "datetime": datetime(2026, 9, 10, 14, 30, 0),
        },
        "sh600519": {
            "name": "贵州茅台",
            "now": 1800.0,
            "close": 1780.0,
            "open": 1785.0,
            "high": 1810.0,
            "low": 1770.0,
            "volume": 12300,
            "成交额(万)": 2.2e9,
            "datetime": datetime(2026, 9, 10, 14, 30, 0),
        },
    }
    provider = EasyQuotationProvider(client_factory=lambda: SimpleNamespace(market_snapshot=lambda prefix: payload))
    result = provider.fetch_market_snapshot(Market.CN)
    assert set(result.data) == {"000001.SZ", "600519.SH"}
    maotai = result.data["600519.SH"]
    assert maotai.price == 1800.0
    assert maotai.open_price == 1785.0
    assert maotai.high == 1810.0
    assert maotai.low == 1770.0
    assert maotai.pre_close == 1780.0
    assert maotai.volume == 12300
    assert maotai.amount == 2.2e9
    bar = daily_bar_from_quote(maotai, date(2026, 9, 10))
    assert bar is not None
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (1785.0, 1810.0, 1770.0, 1800.0, 12300)



def _quote_row(name, now, close, open_, high, low, volume, amount, quoted_at=None):
    return {
        "name": name,
        "now": now,
        "close": close,
        "open": open_,
        "high": high,
        "low": low,
        "volume": volume,
        "成交额(万)": amount,
        "datetime": quoted_at if quoted_at is not None else datetime(2026, 9, 10, 14, 30, 0),
    }



def test_easyquotation_keeps_sz_and_sh_000001_separate():
    payload = {
        "sz000001": _quote_row("平安银行", 11.2, 11.0, 11.05, 11.3, 10.9, 22545000, 2.0e8),
        "sh000001": _quote_row("上证指数", 3200.0, 3180.0, 3190.0, 3210.0, 3170.0, 1, 1.0),
        "sh600519": _quote_row("贵州茅台", 1800.0, 1780.0, 1785.0, 1810.0, 1770.0, 12300, 2.2e9),
    }
    provider = EasyQuotationProvider(client_factory=lambda: SimpleNamespace(market_snapshot=lambda prefix: payload))
    result = provider.fetch_market_snapshot(Market.CN)
    assert result.data["000001.SZ"].name == "平安银行"
    assert result.data["000001.SZ"].price == 11.2
    assert result.data["000001.SH"].name == "上证指数"
    assert result.data["000001.SH"].price == 3200.0
    assert result.data["600519.SH"].name == "贵州茅台"


def test_cn_preview_fills_missing_etf_via_same_provider_real_batch():
    snapshot_payload = {
        "sz000001": _quote_row("平安银行", 11.2, 11.0, 11.05, 11.3, 10.9, 22545000, 2.0e8),
        "sh000001": _quote_row("上证指数", 3200.0, 3180.0, 3190.0, 3210.0, 3170.0, 1, 1.0),
        "sh600519": _quote_row("贵州茅台", 1800.0, 1780.0, 1785.0, 1810.0, 1770.0, 12300, 2.2e9),
    }
    real_payload = {
        "sh510300": _quote_row("沪深300ETF", 4.12, 4.10, 4.11, 4.15, 4.08, 1_000_000, 4.1e8),
    }
    real_calls = []

    class Client:
        def market_snapshot(self, prefix=True):
            return snapshot_payload

        def real(self, stock_codes, prefix=True):
            real_calls.append((list(stock_codes), prefix))
            return real_payload

    provider = EasyQuotationProvider(client_factory=lambda: Client())
    market_data = SimpleNamespace(
        get_market_snapshot=lambda market, providers=None: provider.fetch_market_snapshot(market),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(provider=provider)),
    )
    bars, label, quote_count, data_as_of = collect_preview_daily_bars(
        market_data,
        "CN",
        ["000001.SZ", "600519.SH", "510300.SH"],
        date(2026, 9, 10),
    )
    assert label == "easyquotation_tencent"
    assert quote_count == 3
    assert bars["000001.SZ"].close == 11.2
    assert bars["600519.SH"].close == 1800.0
    assert bars["510300.SH"].close == 4.12
    assert bars["510300.SH"].open == 4.11
    assert bars["510300.SH"].high == 4.15
    assert bars["510300.SH"].low == 4.08
    assert bars["510300.SH"].volume == 1_000_000
    assert "000001.SH" not in bars
    assert real_calls == [(["sh510300"], True)]
    assert data_as_of == datetime(2026, 9, 10, 6, 30, tzinfo=timezone.utc)


def test_cn_preview_retries_stale_snapshot_and_rejects_next_day_fill():
    real_calls = []

    class Client:
        def market_snapshot(self, prefix=True):
            old = _quote_row("A", 10, 10, 10, 11, 9, 1000, 10000, quoted_at=datetime(2026, 9, 9, 15))
            return {"sz000001": old, "sh510300": old}

        def real(self, stock_codes, prefix=True):
            real_calls.append(list(stock_codes))
            return {
                "sz000001": _quote_row("A", 11, 10, 10, 11, 9, 1000, 10000),
                "sh510300": _quote_row("B", 12, 10, 10, 12, 9, 1000, 10000, quoted_at=datetime(2026, 9, 11, 10)),
            }

    provider = EasyQuotationProvider(client_factory=lambda: Client())
    market_data = SimpleNamespace(
        get_market_snapshot=lambda market, providers=None: provider.fetch_market_snapshot(market),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(provider=provider)),
    )
    bars, _, _, data_as_of = collect_preview_daily_bars(
        market_data, "CN", ["000001.SZ", "510300.SH"], date(2026, 9, 10)
    )
    assert real_calls == [["sz000001", "sh510300"]]
    assert set(bars) == {"000001.SZ"} and bars["000001.SZ"].close == 11
    assert data_as_of == datetime(2026, 9, 10, 6, 30, tzinfo=timezone.utc)


def test_cn_preview_does_not_call_real_when_snapshot_covers_universe():
    snapshot_payload = {
        "sz000001": _quote_row("平安银行", 11.2, 11.0, 11.05, 11.3, 10.9, 22545000, 2.0e8),
        "sh510300": _quote_row("沪深300ETF", 4.12, 4.10, 4.11, 4.15, 4.08, 1_000_000, 4.1e8),
    }
    real_calls = []

    class Client:
        def market_snapshot(self, prefix=True):
            return snapshot_payload

        def real(self, stock_codes, prefix=True):
            real_calls.append(stock_codes)
            return {}

    provider = EasyQuotationProvider(client_factory=lambda: Client())
    market_data = SimpleNamespace(
        get_market_snapshot=lambda market, providers=None: provider.fetch_market_snapshot(market),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(provider=provider)),
    )
    bars, _, _, data_as_of = collect_preview_daily_bars(
        market_data,
        "CN",
        ["000001.SZ", "510300.SH"],
        date(2026, 9, 10),
    )
    assert set(bars) == {"000001.SZ", "510300.SH"}
    assert real_calls == []
    assert data_as_of == datetime(2026, 9, 10, 6, 30, tzinfo=timezone.utc)


def test_easyquotation_empty_snapshot_fails_without_fallback():
    provider = EasyQuotationProvider(client_factory=lambda: SimpleNamespace(market_snapshot=lambda prefix: {}))
    with pytest.raises(RuntimeError, match="empty snapshot"):
        provider.fetch_market_snapshot(Market.CN)


def test_yfinance_preview_aggregates_5m_batch(monkeypatch):
    captured = {}

    def download(**kwargs):
        captured.update(kwargs)
        index = pd.DatetimeIndex(
            ["2026-09-10 09:30:00-04:00", "2026-09-10 09:35:00-04:00", "2026-09-10 09:40:00-04:00"],
            name="Datetime",
        )
        frames = {}
        samples = (("AAPL", [100.0, 101.0, 102.0]), ("NVDA", [200.0, 198.0, 199.0]), ("MSFT", [50.0, 51.0, 49.5]))
        for ticker, closes in samples:
            frames[ticker] = pd.DataFrame(
                {
                    "Open": [closes[0], closes[1], closes[1]],
                    "High": [closes[0] + 1, closes[1] + 2, closes[2] + 1],
                    "Low": [closes[0] - 1, closes[1] - 2, closes[2] - 1],
                    "Close": closes,
                    "Volume": [10, 20, 30],
                },
                index=index,
            )
        return pd.concat(frames, axis=1)

    monkeypatch.setattr("yfinance.download", download)
    result = YFinanceProvider(batch_size=10, max_workers=1, max_retries=0).fetch_intraday_preview_daily_bars(
        ["AAPL.US", "NVDA.US", "MSFT.US"],
        date(2026, 9, 10),
    )
    assert captured["interval"] == "5m"
    assert captured["period"] == "1d"
    assert captured["auto_adjust"] is False
    apple = result.data["AAPL.US"][0]
    assert apple.open == 100.0
    assert apple.close == 102.0
    assert apple.high == 103.0
    assert apple.low == 99.0
    assert apple.volume == 60
    assert apple.amount is None
    assert apple.adjustment is Adjustment.RAW
    assert apple.bar_time == datetime(2026, 9, 10, 13, 40, tzinfo=timezone.utc)


def test_cn_preview_data_as_of_ignores_quotes_that_do_not_become_bars():
    snapshot_payload = {
        "sz000001": _quote_row(
            "平安银行", 11.2, 11.0, 11.05, 11.3, 10.9, 22545000, 2.0e8,
            quoted_at=datetime(2026, 9, 10, 11, 5, 0),
        ),
        "sh600519": _quote_row(
            "贵州茅台", 1800.0, 1780.0, 1785.0, 1770.0, 1810.0, 12300, 2.2e9,
            quoted_at=datetime(2026, 9, 10, 15, 0, 0),
        ),
        "sh510300": _quote_row(
            "沪深300ETF", 4.12, 4.10, 4.11, 4.15, 4.08, 1_000_000, 4.1e8,
            quoted_at=datetime(2026, 9, 10, 14, 34, 57),
        ),
    }

    class Client:
        def market_snapshot(self, prefix=True):
            return snapshot_payload

        def real(self, stock_codes, prefix=True):
            return {}

    provider = EasyQuotationProvider(client_factory=lambda: Client())
    market_data = SimpleNamespace(
        get_market_snapshot=lambda market, providers=None: provider.fetch_market_snapshot(market),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(provider=provider)),
    )
    bars, _, _, data_as_of = collect_preview_daily_bars(
        market_data,
        "CN",
        ["000001.SZ", "600519.SH", "510300.SH"],
        date(2026, 9, 10),
    )
    assert "600519.SH" not in bars
    assert set(bars) == {"000001.SZ", "510300.SH"}
    assert data_as_of == datetime(2026, 9, 10, 6, 34, 57, tzinfo=timezone.utc)


def test_preview_reuses_previous_official_snapshot_and_does_not_persist(monkeypatch):
    repository = PreviewRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    overlay = {
        "AAA.US": _overlay_bar(200.0),
        "BBB.US": _overlay_bar(140.0),
        "SPY.US": _overlay_bar(160.0),
    }
    bars = {
        code: MarketBar(
            symbol=code,
            market=Market.US,
            interval="1d",
            trade_date=TRADE_DATE,
            bar_time=None,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=int(bar.volume),
            amount=bar.amount,
            currency="USD",
            adjustment=Adjustment.RAW,
            provider="yfinance",
        )
        for code, bar in overlay.items()
    }
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        lambda *args, **kwargs: (bars, "yfinance", 3, None),
    )
    monkeypatch.setattr("finance_analysis.trend_following.service.save_preview", lambda *args, **kwargs: None)  # pragma: allowlist secret
    spy_rows = repository.iter_daily_history({"SPY.US"}, TRADE_DATE, calendar_lookback_days=500)
    market_data, _ = _forward_market_data({"SPY.US": spy_rows})
    service = TrendFollowingService("US", repository, market_data=market_data)
    first = service.run_preview(TRADE_DATE)
    second = service.run_preview(TRADE_DATE)
    assert first["status"] == "completed"
    assert second["status"] == "completed"
    assert repository.replace_calls == []
    assert [item[0] for item in repository.previous_calls] == [TRADE_DATE, TRADE_DATE]
    assert first["provider"] == "yfinance"
    assert "snapshots" in first
    for row in first["snapshots"]:
        from finance_analysis.trend_following.entry import calculate_entry
        assert row["features"]["trend_quality"] == row["features"]["weighted_r2"] * 100
        assert row["features"]["volume_provisional"] is True
        assert row["features"]["projected_volume_ratio"] is None
        assert row["score_breakdown"]["setup"]["volume_quality"] == 50
        expected_entry = calculate_entry({**row["features"], **row})
        assert row["entry_score"] == expected_entry["entry_score"]
        assert row["entry_type"] == expected_entry["entry_type"]
        assert row["features"]["risk_sizing"] == calculate_risk_sizing(
            row["reference_price"], row["atr"], row["features"]["previous_low_10"],
        )
        assert row["features"]["risk_sizing"] is not None
        assert row["features"]["mr_state"] in {"MR_NONE", "MR_OVERSOLD", "MR_REBOUND"}
        assert "rsi14" in row["features"]
        assert "box_state" in row["features"]
        assert "box_high" in row["features"]
        assert row["features"]["alpha_version"] == 3
        assert row["features"]["setup_score"] == row["breakout_score"]
        assert row["features"]["path_score"] >= 0
        assert row["score_breakdown"]["alpha"]["version"] == 3
        json.dumps(row["score_breakdown"], allow_nan=False)
        assert row["trend_lifecycle"] is not None
        assert "fragility_score" in row
        assert "acceleration_decay" in row["fragility_breakdown"]
    assert first["snapshots"] == second["snapshots"]


def test_official_run_after_preview_still_inherits_previous_official_state(monkeypatch):
    repository = PreviewRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    overlay = {
        "AAA.US": _overlay_bar(200.0),
        "BBB.US": _overlay_bar(140.0),
        "SPY.US": _overlay_bar(160.0),
    }
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        lambda *args, **kwargs: (overlay, "yfinance", 3, None),
    )
    monkeypatch.setattr("finance_analysis.trend_following.service.save_preview", lambda *args, **kwargs: None)  # pragma: allowlist secret

    class MarketData:
        def get_daily_bars(self, codes, start, end, **options):
            rows = repository.iter_daily_history({"AAA.US", "BBB.US", "SPY.US"}, end, calendar_lookback_days=500)
            spy = [SimpleNamespace(**row) for row in rows if row["code"] == "SPY.US"]
            spy[-1] = SimpleNamespace(trade_date=end, open=160, high=161, low=159, close=160, volume=1000, amount=None)
            return SimpleNamespace(data={"SPY.US": spy})

    service = TrendFollowingService("US", repository, market_data=MarketData())
    service.run_preview(TRADE_DATE)
    official = service.run(TRADE_DATE)
    assert official["status"] == "completed"
    assert repository.replace_calls == [TRADE_DATE]
    assert repository.previous_calls[0][0] == TRADE_DATE
    assert repository.previous_calls[-1][0] == TRADE_DATE




def test_cn_preview_completes_with_csi2000_db_history(monkeypatch):
    codes = ("600001.SH", "600002.SH", "600003.SH")
    csi2000 = {"600002.SH", "600003.SH"}
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: tuple(UniverseMember("CN", code, code) for code in codes),
    )
    overlay = {code: _overlay_bar(200.0 + index) for index, code in enumerate(codes)}
    overlay["510300.SH"] = _overlay_bar(160.0)
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        lambda *args, **kwargs: (overlay, "easyquotation_tencent", 4, None),
    )
    saved = []
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.save_preview",  # pragma: allowlist secret
        lambda market, payload: saved.append(payload),
    )

    class Repository(PreviewRepository):
        market = "CN"

        def iter_daily_history(self, requested, trade_date, *, calendar_lookback_days):
            assert set(requested) == set(codes)
            return [row for code in requested for row in _history_rows(code, trade_date, 1.2)]

    repository = Repository()
    bars_by_code = {
        "510300.SH": _history_rows("510300.SH", TRADE_DATE, 0.7),
    }
    market_data, calls = _forward_market_data(bars_by_code)
    service = TrendFollowingService("CN", repository, market_data=market_data)
    result = service.run_preview(TRADE_DATE)
    assert DEFAULT_CONFIG.minimum_data_coverage == 0.90
    assert result["status"] == "completed"
    assert result["data_coverage"] == 1.0
    assert result["rankable_count"] == 3
    snapshot_codes = {item["code"] for item in result["snapshots"]}
    assert snapshot_codes >= set(codes)
    assert {item["code"] for item in saved[0]["snapshots"]} >= csi2000
    assert repository.replace_calls == []
    assert repository.previous_calls == [(TRADE_DATE, set(codes))]
    assert len(calls) == 1
    assert calls[0][0] == ["510300.SH"]
    assert all(call[3] == {"adjustment": "forward", "source_policy": "db_fresh"} for call in calls)
    csi_row = next(item for item in result["snapshots"] if item["code"] == "600002.SH")
    assert csi_row["reference_price"] == overlay["600002.SH"].close


def test_preview_task_result_omits_snapshots(monkeypatch):
    from finance_analysis.tasks.celery.jobs.trend_following import tasks  # pragma: allowlist secret

    monkeypatch.setattr(tasks, "is_market_open", lambda market, day: True)

    class Service:
        def __init__(self, market, **kwargs):
            self.market = market

        def run_preview(self, requested):
            return {
                "status": "completed",
                "market": "CN",
                "trade_date": requested.isoformat(),
                "preview_time": "2026-09-10T03:00:00+00:00",
                "provider": "easyquotation_tencent",
                "quote_count": 10,
                "universe_size": 3,
                "data_coverage": 1.0,
                "rankable_count": 3,
                "snapshot_count": 3,
                "candidate_count": 1,
                "elapsed_seconds": 1.2,
                "warnings": [],
                "snapshots": [{"code": "600001.SH"}, {"code": "600002.SH"}],
                "features": {"ignored": True},
            }

    monkeypatch.setattr(tasks, "TrendFollowingService", Service)
    result = tasks._run_preview("CN", "2026-09-10")
    assert "snapshots" not in result
    assert "features" not in result
    assert result["status"] == "completed"
    assert result["snapshot_count"] == 3
    assert result["provider"] == "easyquotation_tencent"


def test_cn_snapshot_failure_raises_and_does_not_write_snapshots(monkeypatch):
    repository = PreviewRepository()
    repository.market = "CN"
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("CN", "600519.SH", "茅台"),),
    )
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        lambda *args, **kwargs: (_ for _ in ()).throw(PreviewQuoteError("easyquotation tencent snapshot failed")),
    )
    saved = []
    monkeypatch.setattr("finance_analysis.trend_following.service.save_preview", lambda market, payload: saved.append(payload))  # pragma: allowlist secret
    service = TrendFollowingService("CN", repository, market_data=SimpleNamespace())
    with pytest.raises(PreviewQuoteError, match="easyquotation tencent snapshot failed"):
        service.run_preview(TRADE_DATE)
    assert repository.replace_calls == []
    assert saved[0]["status"] == "failed"
    assert saved[0]["data_as_of"] is None


def test_preview_time_is_recorded_after_quotes_and_strategy(monkeypatch):
    repository = PreviewRepository()
    repository.market = "CN"
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("CN", "600519.SH", "茅台"),),
    )
    order = []
    data_as_of = datetime(2026, 9, 10, 6, 34, 57, tzinfo=timezone.utc)

    def collect(*args, **kwargs):
        order.append("collect")
        return {}, "easyquotation_tencent", 1, data_as_of

    def run_single(*args, **kwargs):
        order.append("strategy")
        return {
            "status": "completed",
            "snapshots": [],
            "universe_size": 1,
            "data_coverage": 1,
            "rankable_count": 0,
            "snapshot_count": 0,
            "candidate_count": 0,
        }

    def now():
        order.append("now")
        return datetime(2026, 9, 10, 6, 35, 11, tzinfo=timezone.utc)

    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        collect,
    )
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.TrendFollowingService._run_single_date",  # pragma: allowlist secret
        run_single,
    )
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.utc_now",  # pragma: allowlist secret
        now,
    )
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.save_preview",  # pragma: allowlist secret
        lambda *args, **kwargs: None,
    )
    service = TrendFollowingService("CN", repository, market_data=SimpleNamespace())
    result = service.run_preview(TRADE_DATE)
    assert order == ["now", "collect", "strategy", "now"]
    assert result["preview_time"] == "2026-09-10T06:35:11.000Z"
    assert result["data_as_of"] == "2026-09-10T06:34:57.000Z"

    order.clear()
    overridden = service.run_preview(
        TRADE_DATE,
        preview_time=datetime(2026, 9, 10, 6, 40, 0, tzinfo=timezone.utc),
    )
    assert order == ["now", "collect", "strategy"]
    assert overridden["preview_time"] == "2026-09-10T06:40:00.000Z"


def test_failed_preview_time_is_recorded_after_quote_error(monkeypatch):
    repository = PreviewRepository()
    repository.market = "CN"
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("CN", "600519.SH", "茅台"),),
    )
    order = []

    def collect(*args, **kwargs):
        order.append("collect")
        raise PreviewQuoteError("easyquotation tencent snapshot failed")

    def now():
        order.append("now")
        return datetime(2026, 9, 10, 6, 35, 11, tzinfo=timezone.utc)

    monkeypatch.setattr(
        "finance_analysis.trend_following.service.collect_preview_daily_bars",  # pragma: allowlist secret
        collect,
    )
    monkeypatch.setattr("finance_analysis.trend_following.service.utc_now", now)  # pragma: allowlist secret
    saved = []
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.save_preview",  # pragma: allowlist secret
        lambda market, payload: saved.append(payload),
    )
    service = TrendFollowingService("CN", repository, market_data=SimpleNamespace())
    with pytest.raises(PreviewQuoteError, match="easyquotation tencent snapshot failed"):
        service.run_preview(TRADE_DATE)
    assert order == ["now", "collect", "now"]
    assert saved[0]["preview_time"] == "2026-09-10T06:35:11.000Z"
    assert saved[0]["data_as_of"] is None


def test_preview_task_skips_non_trading_days(monkeypatch):
    from finance_analysis.tasks.celery.jobs.trend_following import tasks  # pragma: allowlist secret

    monkeypatch.setattr(tasks, "is_market_open", lambda market, day: False)
    monkeypatch.setattr(
        tasks,
        "get_market_now",
        lambda market: datetime(2026, 10, 1, 11, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    with pytest.raises(TaskSkipped, match="不是交易日"):
        tasks._run_preview("CN", None)


def test_preview_cache_round_trip():
    from tests.preview_database import preview_repository

    payload = {
        "market": "CN",
        "trade_date": TRADE_DATE,
        "preview_time": datetime(2026, 8, 24, 3, 0, tzinfo=ZoneInfo("UTC")),
        "status": "completed",
        "snapshots": [{"code": "600519.SH", "trade_date": TRADE_DATE}],
    }
    client = preview_repository()
    save_preview("CN", payload, repository=client)
    loaded = load_preview("CN", repository=client)
    assert loaded["market"] == "CN"
    assert loaded["trade_date"] == "2026-08-24"
    assert loaded["snapshots"][0]["code"] == "600519.SH"


def test_preview_api_returns_cached_payload(monkeypatch):
    from finance_analysis.interfaces.api.v1.endpoints import trend_following  # pragma: allowlist secret

    monkeypatch.setattr(
        trend_following,
        "load_preview",
        lambda market, **kwargs: {"market": market, "status": "completed",
                        "snapshots": [{"features": {"box_state": "BOX_READY", "box_quality": 88}}],
                        "trade_date": "2026-09-10"},
    )
    payload = trend_following.preview(SimpleNamespace(id=1), "CN")
    assert payload["status"] == "completed"
    assert payload["market"] == "CN"
    assert payload["snapshots"][0]["features"]["box_state"] == "BOX_READY"


def test_preview_api_404_when_missing(monkeypatch):
    from finance_analysis.interfaces.api.v1.endpoints import trend_following  # pragma: allowlist secret

    monkeypatch.setattr(trend_following, "load_preview", lambda market, **kwargs: None)
    with pytest.raises(HTTPException) as error:
        trend_following.preview(SimpleNamespace(id=1), "US")
    assert error.value.status_code == 404


def test_json_ready_serializes_dates():
    encoded = json.dumps(json_ready({"trade_date": TRADE_DATE, "nested": [DEFAULT_CONFIG.history_bars]}))
    assert "2026-08-24" in encoded


def test_daily_bar_from_quote_rejects_invalid_ohlc():
    quote = MarketQuote(
        symbol="600519.SH",
        market=Market.CN,
        provider="easyquotation",
        currency="CNY",
        price=10.0,
        open_price=11.0,
        high=10.5,
        low=9.0,
        volume=1,
    )
    assert daily_bar_from_quote(quote, TRADE_DATE) is None


def test_periods_share_streamed_history_without_sharing_the_overlay():
    repo = PreviewRepository()
    service = TrendFollowingService("US", repo, input_cache={})
    codes = {"AAA.US"}
    first = service._load_db_histories(codes, TRADE_DATE, drop_today=True)
    original = first["AAA.US"][-1]
    service._apply_overlay_bars(first, {"AAA.US": _overlay_bar(130)}, TRADE_DATE)
    second = service._load_db_histories(codes, TRADE_DATE, drop_today=True)
    assert second["AAA.US"][-1] is original
    assert original.trade_date < TRADE_DATE
    assert first["AAA.US"][-1].close == 130
    official = service._load_db_histories(codes, TRADE_DATE, drop_today=False)
    assert official["AAA.US"][-1].trade_date == TRADE_DATE
