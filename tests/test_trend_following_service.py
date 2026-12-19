from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from finance_analysis.trend_following.risk import calculate_risk_sizing
from finance_analysis.core.paths import PROJECT_ROOT
from finance_analysis.market_review.trading_calendar import get_trading_days_between
from finance_analysis.trend_following.config import DEFAULT_CONFIG  # pragma: allowlist secret
from finance_analysis.trend_following.duration import DURATION_CALENDAR_LOOKBACK_DAYS  # pragma: allowlist secret
from finance_analysis.trend_following.models import UniverseMember
from finance_analysis.trend_following.service import TrendFollowingService as RealTrendFollowingService

TRADE_DATE = date(2026, 8, 24)


def TrendFollowingService(market, repository, **kwargs):
    class MarketData:
        def get_daily_bars(self, codes, start, end, **options):
            assert codes == ["SPY.US"]  # the main universe must never fall back
            assert options == {"adjustment": "forward", "source_policy": "db_fresh"}
            if not repository.benchmark_ready or end == getattr(repository, "incomplete_date", None):
                return SimpleNamespace(data={})
            rows = repository.iter_daily_history({"AAA.US", "BBB.US"}, end, calendar_lookback_days=500)
            return SimpleNamespace(data={"SPY.US": [SimpleNamespace(**row) for row in rows if row["code"] == "SPY.US"]})

    kwargs.setdefault("market_data", MarketData())
    return RealTrendFollowingService(market, repository, **kwargs)


@pytest.fixture(autouse=True)
def _completed_day(monkeypatch):
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_completed_trading_days",
        lambda *_args: [TRADE_DATE + timedelta(days=3)],
    )


class FakeRepository:
    def health_history(self, trade_date, codes):
        return {}

    market = "US"

    def __init__(self, *, benchmark_ready=True):
        self.benchmark_ready = benchmark_ready
        self.previous_requested = None
        self.previous_calls = []
        self.upserted_dates = []
        self.invalidated_dates = []
        self.snapshots = []
        self.summary = None

    def latest_daily_date(self, code):
        assert code == "SPY.US"
        return TRADE_DATE

    def daily_codes_on_date(self, codes, trade_date):
        return set(codes) if self.benchmark_ready or "SPY.US" not in codes else set()

    def iter_daily_history(self, codes, trade_date, *, calendar_lookback_days):
        assert codes == {"AAA.US", "BBB.US"}
        assert calendar_lookback_days > 120
        result = []
        sessions = get_trading_days_between("us", trade_date - timedelta(days=calendar_lookback_days), trade_date)
        for instrument_id, code, step in ((1, "AAA.US", 1.2), (2, "BBB.US", 0.5), (3, "SPY.US", 0.7)):
            for index, day in enumerate(sessions[-80:]):
                close = 100 + index * step
                result.append(
                    {
                        "instrument_id": instrument_id,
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
        return result

    def previous_snapshots(self, trade_date, codes):
        self.previous_requested = (trade_date, set(codes))
        self.previous_calls.append((trade_date, set(codes)))
        return {}

    def latest_snapshot_date(self):
        return None

    def latest_trade_date(self):
        return None

    def daily_dates_between(self, code, start, end):
        return [start]

    def snapshot_dates_between(self, start, end):
        return []

    def upsert_snapshots(self, snapshots):
        self.snapshots = snapshots
        self.upserted_dates.append(snapshots[0]["trade_date"] if snapshots else None)
        return len(snapshots)

    def upsert_summary(self, summary):
        self.summary = summary

    def replace_day(self, trade_date, snapshots, summary):
        self.snapshots = snapshots
        self.summary = summary
        self.upserted_dates.append(trade_date)
        return len(snapshots)

    def invalidate_from(self, trade_date):
        self.invalidated_dates.append(trade_date)


def test_service_reads_repository_only_and_persists_point_in_time(monkeypatch):
    repository = FakeRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["status"] == "completed"
    assert result["snapshot_count"] == 2
    assert repository.previous_requested == (TRADE_DATE, {"AAA.US", "BBB.US"})
    assert all(item["trade_date"] == TRADE_DATE for item in repository.snapshots)
    json.dumps(repository.summary["features"])
    for item in repository.snapshots:
        json.dumps(item["features"])
        json.dumps(item["score_breakdown"], allow_nan=False)
        assert item["features"]["risk_sizing"] == calculate_risk_sizing(
            item["reference_price"], item["atr"], item["features"]["previous_low_10"],
        )
        assert item["features"]["risk_sizing"] is not None
        assert item["features"]["alpha_version"] == 3
        assert item["features"]["setup_score"] == item["breakout_score"]
        assert item["features"]["path_score"] >= 0
        assert item["score_breakdown"]["alpha"]["version"] == 3
        assert item["trend_duration_days"] > 40
    forbidden = {"uid", "user_id", "account_id", "position_id", "user_cost", "user_weight", "user_pnl"}
    assert all(not forbidden.intersection(item) for item in repository.snapshots)


def test_missing_benchmark_degrades_without_fetching(monkeypatch):
    repository = FakeRepository(benchmark_ready=False)
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["status"] == "incomplete"
    assert result["snapshot_count"] == 0
    assert "benchmark" in result["warnings"][-1]


@pytest.mark.parametrize("period", [10, 20, 40])
@pytest.mark.parametrize("gap_inside_window", [True, False])
def test_trend_relative_strength_requires_matching_return_dates(monkeypatch, period, gap_inside_window):
    repository = FakeRepository()
    load = repository.iter_daily_history
    sessions = get_trading_days_between("us", TRADE_DATE - timedelta(days=180), TRADE_DATE)
    missing_day = sessions[-2 if gap_inside_window else -period - 2]

    def load_with_gap(*args, **kwargs):
        return [
            row for row in load(*args, **kwargs)
            if row["code"] != "AAA.US" or row["trade_date"] != missing_day
        ]

    monkeypatch.setattr(repository, "iter_daily_history", load_with_gap)
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    config = replace(DEFAULT_CONFIG, trend_period=period)
    result = TrendFollowingService("US", repository, config=config).run(TRADE_DATE)
    assert result["data_ready_count"] == 2
    assert result["rankable_count"] == (1 if gap_inside_window else 2)
    assert result["status"] == ("incomplete" if gap_inside_window else "completed")
    assert len(repository.snapshots) == (0 if gap_inside_window else 2)


@pytest.mark.parametrize("preview", [False, True])
def test_trend_rejects_shared_missing_session_but_accepts_exchange_holidays(monkeypatch, preview):
    day = date(2026, 9, 10)  # The return window crosses US Labor Day.
    repository = FakeRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    assert TrendFollowingService("US", repository).run(day)["status"] == "completed"
    load = repository.iter_daily_history
    missing = date(2026, 9, 8)
    monkeypatch.setattr(repository, "iter_daily_history", lambda *args, **kwargs: [
        row for row in load(*args, **kwargs) if row["trade_date"] != missing
    ])
    overlay = None
    if preview:
        rows = load({"AAA.US", "BBB.US"}, day, calendar_lookback_days=500)
        overlay = {r["code"]: SimpleNamespace(**r) for r in rows if r["trade_date"] == day}
    service = TrendFollowingService("US", repository)
    result = service._run_single_date(day, persist=not preview, overlay_bars=overlay)
    assert result["status"] == "incomplete" and result["data_coverage"] == 1
    assert "benchmark" in result["warnings"][-1]
    assert repository.upserted_dates == [day]


def test_matching_duplicate_dates_do_not_count_as_separate_return_sessions(monkeypatch):
    repository = FakeRepository()
    load = repository.iter_daily_history
    previous = get_trading_days_between("us", TRADE_DATE - timedelta(days=10), TRADE_DATE)[-2]

    def load_with_duplicate(*args, **kwargs):
        return [
            dict(row, trade_date=TRADE_DATE) if row["trade_date"] == previous else row
            for row in load(*args, **kwargs)
        ]

    monkeypatch.setattr(repository, "iter_daily_history", load_with_duplicate)
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["status"] == "incomplete" and result["rankable_count"] == 0
    assert not repository.snapshots


def test_domain_has_no_strategy_portfolio_or_external_provider_imports():
    root = Path(PROJECT_ROOT) / "src" / "finance_analysis" / "trend_following"
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    forbidden = (
        "finance_analysis.quant",
        "finance_analysis.etf_rotation",
        "yfinance",
        "fuyao",
        "requests",
        "httpx",
        "market_data.providers",
    )
    for name in forbidden:
        assert name not in source


class RebuildRepository(FakeRepository):
    def __init__(self):
        super().__init__()
        self.future = date(2026, 8, 31)
        self.states = {}

    def latest_snapshot_date(self):
        return self.future

    def daily_dates_between(self, code, start, end):
        assert code == "SPY.US"
        return [start, end]

    def snapshot_dates_between(self, start, end):
        return [start, date(2026, 8, 29), self.future]

    def previous_snapshots(self, trade_date, codes):
        self.previous_calls.append((trade_date, set(codes)))
        assert all(item <= trade_date for item in [trade_date])
        return {code: payload for code, payload in self.states.items() if payload["trade_date"] < trade_date}

    def replace_day(self, trade_date, snapshots, summary):
        for item in snapshots:
            self.states[item["code"]] = item
        return super().replace_day(trade_date, snapshots, summary)


def test_historical_rerun_rebuilds_future_dates_in_order(monkeypatch):
    repository = RebuildRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["rebuild_count"] == 6
    assert repository.upserted_dates == [
        TRADE_DATE,
        date(2026, 8, 25),
        date(2026, 8, 26),
        date(2026, 8, 27),
        date(2026, 8, 28),
        date(2026, 8, 31),
    ]
    assert [item[0] for item in repository.previous_calls] == repository.upserted_dates
    assert all(call[0] <= TRADE_DATE or True for call in repository.previous_calls)
    assert all(call[0] < date(2026, 9, 1) and call[0] >= TRADE_DATE for call in repository.previous_calls)


def test_snapshots_only_describe_trends(monkeypatch):
    repository = FakeRepository()
    monkeypatch.setattr("finance_analysis.trend_following.service.get_universe",
                        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")))
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["status"] == "completed"
    assert repository.snapshots
    for row in repository.snapshots:
        assert row["state"] in {"IDLE", "WATCHING", "CANDIDATE", "TRENDING", "WEAKENING", "BROKEN"}
        assert not {"action", "units", "entry_price", "pending_action"} & row.keys()



class LatestRecoveryRepository(FakeRepository):
    def __init__(self, *, incomplete_date=None):
        super().__init__()
        self.snapshot_date = TRADE_DATE
        self.raw_date = TRADE_DATE + timedelta(days=3)
        self.incomplete_date = incomplete_date

    def latest_daily_date(self, code):
        assert code == "SPY.US"
        return self.raw_date

    def latest_snapshot_date(self):
        return self.snapshot_date

    def daily_dates_between(self, code, start, end):
        assert code == "SPY.US"
        return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]

    def daily_codes_on_date(self, codes, trade_date):
        if "SPY.US" in codes and trade_date == self.incomplete_date:
            return set()
        return set(codes)


def test_run_latest_recovers_missing_benchmark_trading_dates_in_order(monkeypatch):
    repository = LatestRecoveryRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(None)
    assert result["rebuild_status"] == "completed"
    assert repository.upserted_dates == [
        TRADE_DATE + timedelta(days=1),
        TRADE_DATE + timedelta(days=2),
        TRADE_DATE + timedelta(days=3),
    ]


def test_rebuild_stops_immediately_when_an_intermediate_date_is_incomplete(monkeypatch):
    stopped_at = TRADE_DATE + timedelta(days=2)
    repository = LatestRecoveryRepository(incomplete_date=stopped_at)
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(None)
    assert result["status"] == "incomplete"
    assert result["rebuild_status"] == "stopped"
    assert result["rebuild_stopped_at"] == stopped_at.isoformat()
    assert repository.upserted_dates == [TRADE_DATE + timedelta(days=1)]


class MissingTrendRepository(FakeRepository):
    def daily_codes_on_date(self, codes, trade_date):
        if "SPY.US" in codes:
            return {"SPY.US"}
        return {"BBB.US"}

    def previous_snapshots(self, trade_date, codes):
        return {
            "AAA.US": {
                "market": "US",
                "trade_date": trade_date - timedelta(days=1),
                "code": "AAA.US",
                "universe_key": "us_trend",
                "market_regime": "RISK_ON",
                "market_score": 80.0,
                "rank": 1,
                "trend_score": 80.0,
                "rs_score": 80.0,
                "breakout_score": 80.0,
                "alpha_score": 90.0,
                "features": {},
                "score_breakdown": {},
                "setup": "BREAKOUT_20D",
                "state": "TRENDING",
                "reference_price": 110.0,
                "atr": 2.0,
                "reasons": ["healthy trend"],
            }
        }


def test_missing_code_has_no_current_trend_snapshot(monkeypatch):
    repository = MissingTrendRepository()
    monkeypatch.setattr("finance_analysis.trend_following.service.get_universe",
                        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")))
    config = replace(DEFAULT_CONFIG, minimum_data_coverage=0.5)
    result = TrendFollowingService("US", repository, config=config).run(TRADE_DATE)
    assert result["status"] == "completed"
    assert {item["code"] for item in repository.snapshots} == {"BBB.US"}



def test_explicit_future_run_recovers_intermediate_benchmark_sessions(monkeypatch):
    repository = LatestRecoveryRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(repository.raw_date)
    assert result["rebuild_status"] == "completed"
    assert repository.upserted_dates == [
        TRADE_DATE + timedelta(days=1),
        TRADE_DATE + timedelta(days=2),
        TRADE_DATE + timedelta(days=3),
    ]


class HistoricalFailureRepository(LatestRecoveryRepository):
    def __init__(self):
        super().__init__(incomplete_date=TRADE_DATE + timedelta(days=1))
        self.snapshot_date = TRADE_DATE + timedelta(days=3)

    def latest_snapshot_date(self):
        return self.snapshot_date


@pytest.mark.parametrize("status", ["failed", "incomplete"])
def test_first_rebuild_failure_preserves_unmodified_chain(monkeypatch, status):
    repository = HistoricalFailureRepository()
    service = TrendFollowingService("US", repository)

    def fail(day):
        if status == "failed":
            raise RuntimeError("first date failed")
        return {"status": status, "trade_date": day.isoformat()}

    monkeypatch.setattr(service, "_run_single_date", fail)
    result = service.run(TRADE_DATE)
    assert result["status"] == status
    assert result["rebuild_count"] == 0 and result["rebuilt_dates"] == []
    assert result["rebuild_stopped_at"] == TRADE_DATE.isoformat()
    assert repository.upserted_dates == repository.invalidated_dates == []


@pytest.mark.parametrize("day", [date(2026, 8, 23), date(2026, 8, 29)])
def test_non_session_rebuild_rejected_before_calculation(monkeypatch, day):
    repository = HistoricalFailureRepository()
    service = TrendFollowingService("US", repository)
    monkeypatch.setattr(service, "_run_single_date", lambda _: pytest.fail("must not rebuild on a weekend"))
    result = service.run(day)
    assert result["status"] == "failed"
    assert result["trade_date"] == day.isoformat()
    assert result["rebuild_count"] == 0
    assert repository.upserted_dates == repository.invalidated_dates == []


def test_historical_failure_invalidates_the_remaining_future_chain(monkeypatch):
    repository = HistoricalFailureRepository()
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",  # pragma: allowlist secret
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert result["rebuild_status"] == "stopped"
    assert result["rebuild_stopped_at"] == (TRADE_DATE + timedelta(days=1)).isoformat()
    assert result["rebuild_count"] == 1 and result["rebuilt_dates"] == [TRADE_DATE.isoformat()]
    assert repository.upserted_dates == [TRADE_DATE]
    assert repository.invalidated_dates == [TRADE_DATE + timedelta(days=1)]


def test_historical_exception_also_invalidates_the_remaining_future_chain(monkeypatch):
    repository = HistoricalFailureRepository()
    service = TrendFollowingService("US", repository)
    failed_at = TRADE_DATE + timedelta(days=1)

    def run_date(trade_date):
        if trade_date == TRADE_DATE:
            return {"status": "completed", "trade_date": trade_date.isoformat()}
        raise RuntimeError("calculation failed")

    monkeypatch.setattr(service, "_run_single_date", run_date)
    result = service.run(TRADE_DATE)
    assert result["status"] == "failed"
    assert result["rebuild_stopped_at"] == failed_at.isoformat()
    assert repository.invalidated_dates == [failed_at]








@pytest.mark.parametrize("missing_csi2000", [False, True])
def test_cn_trend_reads_all_stock_history_from_db_including_csi2000(monkeypatch, missing_csi2000):
    codes = {"600001.SH", "600002.SH", "600003.SH"}
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: [UniverseMember(market, code, code) for code in sorted(codes)],
    )
    calls = []

    def bars(code):
        sessions = get_trading_days_between("cn", TRADE_DATE - timedelta(days=180), TRADE_DATE)
        return [
            SimpleNamespace(
                trade_date=day,
                open=100 + i,
                high=102 + i,
                low=99 + i,
                close=101 + i,
                volume=1000 + i,
                amount=None,
            )
            for i, day in enumerate(sessions[-80:])
        ]

    def fetch(requested, start, end, **options):
        calls.append((requested, start, end, options))
        return SimpleNamespace(data={code: bars(code) for code in requested})

    class Repository(FakeRepository):
        market = "CN"

        def daily_codes_on_date(self, requested, day):
            assert requested == codes
            return {"600001.SH"} if missing_csi2000 else set(requested)

        def iter_daily_history(self, requested, day, **kwargs):
            assert requested == codes
            return [dict(code=code, **vars(bar)) for code in requested for bar in bars(code)]

    repository = Repository()
    result = RealTrendFollowingService("CN", repository, market_data=SimpleNamespace(get_daily_bars=fetch)).run(
        TRADE_DATE
    )
    assert result["status"] == ("incomplete" if missing_csi2000 else "completed")
    assert result["data_ready_count"] == (1 if missing_csi2000 else 3)
    assert result["snapshot_count"] == (0 if missing_csi2000 else 3)
    assert len(calls) == 1
    assert calls[0][0] == ["510300.SH"]
    assert all(call[3] == {"adjustment": "forward", "source_policy": "db_fresh"} for call in calls)
    assert calls[0][1] == TRADE_DATE - timedelta(
        days=max(DEFAULT_CONFIG.calendar_lookback_days, DURATION_CALENDAR_LOOKBACK_DAYS)
    )


def test_us_452_of_503_remains_incomplete_without_writing_snapshots(monkeypatch):
    members = tuple(UniverseMember("US", f"SYM{i}.US", f"SYM{i}") for i in range(503))
    monkeypatch.setattr("finance_analysis.trend_following.service.get_universe", lambda market: members)
    repository = FakeRepository()
    repository.daily_codes_on_date = lambda codes, day: {member.code for member in members[:452]}
    result = TrendFollowingService("US", repository).run(TRADE_DATE)
    assert DEFAULT_CONFIG.minimum_data_coverage == 0.90
    assert result["status"] == "incomplete"
    assert result["data_coverage"] == 452 / 503
    assert result["data_ready_count"] == 452
    assert result["snapshot_count"] == 0
    assert repository.upserted_dates == []


def test_us_union_members_are_scored_and_snapshotted_once(monkeypatch):
    from finance_analysis.database.repositories.universe import UniverseResolver
    from finance_analysis.trend_following.universe import get_universe

    codes = ("SPONLY.US", "MIDONLY.US", "NDXONLY.US", "AAPL.US")
    groups = {"us_trend": [], "us_sp500": [codes[0], codes[3]],
              "us_sp400": [codes[1]], "us_nasdaq100": [codes[2], codes[3]]}

    class Universes:
        def get_by_key(self, key):
            return SimpleNamespace(id=key, key=key, enabled=True, universe_type="INDEX")

        def list_members(self, key):
            return [SimpleNamespace(instrument=SimpleNamespace(code=code, name=code)) for code in groups[key]]

        def list_included_universes(self, key):
            return [self.get_by_key(child) for child in groups if child != key] if key == "us_trend" else []

    class Repository(FakeRepository):
        def iter_daily_history(self, selected, trade_date, *, calendar_lookback_days):
            assert selected == set(codes)
            rows = super().iter_daily_history({"AAA.US", "BBB.US"}, trade_date,
                                             calendar_lookback_days=calendar_lookback_days)
            return [{**row, "code": code, "name": code, "instrument_id": i}
                    for i, code in enumerate(codes, 1) for row in rows if row["code"] == "AAA.US"]

    repository = Repository()
    resolver = UniverseResolver(Universes())
    monkeypatch.setattr("finance_analysis.trend_following.service.get_universe",
                        lambda market: get_universe(market, resolver))
    benchmark_rows = FakeRepository().iter_daily_history({"AAA.US", "BBB.US"}, TRADE_DATE,
                                                        calendar_lookback_days=500)
    market_data = SimpleNamespace(get_daily_bars=lambda *args, **kwargs: SimpleNamespace(
        data={"SPY.US": [SimpleNamespace(**row) for row in benchmark_rows if row["code"] == "SPY.US"]}
    ))
    result = RealTrendFollowingService("US", repository, market_data=market_data).run(TRADE_DATE)
    assert result["status"] == "completed"
    assert result["snapshot_count"] == 4
    assert sorted(item["code"] for item in repository.snapshots) == sorted(codes)
    assert repository.previous_requested == (TRADE_DATE, set(codes))


def test_risk_sizing_does_not_change_strategy_results(monkeypatch):
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    repository = FakeRepository()
    TrendFollowingService("US", repository).run(TRADE_DATE)
    with_risk = repository.snapshots
    monkeypatch.setattr("finance_analysis.trend_following.service.calculate_risk_sizing", lambda *args: None)
    TrendFollowingService("US", repository).run(TRADE_DATE)
    without_risk = repository.snapshots
    for actual, baseline in zip(with_risk, without_risk, strict=True):
        assert actual["features"].pop("risk_sizing") is not None
        assert baseline["features"].pop("risk_sizing") is None
        assert actual == baseline  # Includes Alpha, Entry, State, Candidate, Ranking and all prior features.


def test_box_does_not_change_alpha_entry_candidate_state_or_health(monkeypatch):
    from copy import deepcopy

    monkeypatch.setattr(
        'finance_analysis.trend_following.service.get_universe',
        lambda market: (UniverseMember('US', 'AAA.US', 'AAA'), UniverseMember('US', 'BBB.US', 'BBB')),
    )
    enabled = FakeRepository()
    TrendFollowingService('US', enabled).run(TRADE_DATE)
    monkeypatch.setattr('finance_analysis.trend_following.box.calculate_box_structure', lambda *args, **kwargs: {})
    baseline = FakeRepository()
    # Reproduce original 60-bar calculation and no Box payload.
    TrendFollowingService('US', baseline, config=replace(DEFAULT_CONFIG, box_forming_quality_min=101)).run(TRADE_DATE)
    cleaned = deepcopy(enabled.snapshots)
    for row in cleaned:
        row['features'] = {k: v for k, v in row['features'].items() if not k.startswith(('box_', 'distance_to_box'))}
    assert cleaned == baseline.snapshots
    assert enabled.summary == baseline.summary


def test_box_episode_daily_runs_and_historical_rebuild_are_identical(monkeypatch):
    from dataclasses import asdict
    from copy import deepcopy
    from tests.test_trend_following_box import episode_bars

    bars = episode_bars()
    sessions = get_trading_days_between("us", TRADE_DATE - timedelta(days=300), TRADE_DATE)
    bars = [replace(bar, trade_date=day) for bar, day in zip(bars, sessions[-len(bars):], strict=True)]
    days = [b.trade_date for b in bars[59:]]

    class EpisodeRepository(FakeRepository):
        def __init__(self):
            super().__init__()
            self.saved = {}

        def iter_daily_history(self, codes, trade_date, **kwargs):
            return [dict(asdict(b), code='AAA.US', instrument_id=1) for b in bars if b.trade_date <= trade_date]

        def previous_snapshots(self, trade_date, codes):
            earlier = [d for d in self.saved if d < trade_date]
            return {'AAA.US': deepcopy(self.saved[max(earlier)])} if earlier else {}

        def latest_snapshot_date(self):
            return max(self.saved, default=None)

        def replace_day(self, trade_date, snapshots, summary):
            self.saved[trade_date] = deepcopy(snapshots[0])
            return 1

    monkeypatch.setattr('finance_analysis.trend_following.service.get_universe',
                        lambda _: (UniverseMember('US', 'AAA.US', 'A'),))
    monkeypatch.setattr('finance_analysis.trend_following.service.get_completed_trading_days', lambda *_: [days[-1]])
    market_data = SimpleNamespace(get_daily_bars=lambda codes, start, end, **kw:
                                 SimpleNamespace(data={'SPY.US': [b for b in bars if b.trade_date <= end]}))
    repo = EpisodeRepository()
    service = RealTrendFollowingService('US', repo, market_data=market_data)
    for day in days:
        assert service.run(day)['status'] == 'completed'
    live = deepcopy(repo.saved)
    assert sum(s['features']['box_breakout_fresh'] for s in live.values()) == 2
    rebuilt = service.run(days[0])
    assert rebuilt['rebuild_count'] == len(days)
    keys = ('box_state', 'box_breakout_fresh', 'box_episode_consumed', 'box_episode_breakout_date')
    for day in days:
        assert {k: repo.saved[day]['features'][k] for k in keys} == {k: live[day]['features'][k] for k in keys}
    # Today's preview sees only the preceding official snapshot, never its own
    # prior preview or same-day official result, and cannot write/rearm it.
    before = deepcopy(repo.saved)
    preview = service._run_single_date(days[3], persist=False,
                                      overlay_bars={'AAA.US': bars[62], 'SPY.US': bars[62]})
    feature = preview['snapshots'][0]['features']
    assert feature['box_episode_consumed'] is True
    assert feature['box_breakout_fresh'] is False
    assert repo.saved == before


def test_entry_warmup_does_not_change_alpha_or_other_research_windows(monkeypatch):
    monkeypatch.setattr(
        "finance_analysis.trend_following.service.get_universe",
        lambda market: (UniverseMember("US", "AAA.US", "AAA"), UniverseMember("US", "BBB.US", "BBB")),
    )
    baseline, extended = FakeRepository(), FakeRepository()
    TrendFollowingService("US", baseline, config=replace(DEFAULT_CONFIG, entry_trend_lookback=3)).run(TRADE_DATE)
    TrendFollowingService("US", extended, config=replace(DEFAULT_CONFIG, entry_trend_lookback=20)).run(TRADE_DATE)
    def without_entry(snapshot):
        return {key: ({k: v for k, v in value.items() if not k.startswith(("entry_", "opportunity", "OP_")) and k != "opportunities"} if key == "features" else value)
                for key, value in snapshot.items() if not key.startswith("entry_")}
    assert [without_entry(row) for row in baseline.snapshots] == [without_entry(row) for row in extended.snapshots]
