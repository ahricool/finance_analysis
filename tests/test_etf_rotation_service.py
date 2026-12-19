from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from sqlalchemy.dialects import postgresql

from finance_analysis.database.repositories.etf_rotation import ETFRotationRepository
from finance_analysis.etf_rotation.correlation import rolling_correlations
from finance_analysis.etf_rotation.readiness import ETFRotationReadinessError
from finance_analysis.etf_rotation.service import ETFRotationService as RealETFRotationService
from finance_analysis.etf_rotation.config import DEFAULT_CONFIG
from finance_analysis.etf_rotation.universe import ETFUniverseMember
from finance_analysis.market_review.trading_calendar import get_trading_days_between

TRADE_DATE = date(2026, 8, 25)


def ETFRotationService(*args, **kwargs):
    repository = kwargs.get("repository")

    class MarketData:
        def get_daily_bars(self, codes, start, end, **options):
            assert options == {"adjustment": "forward", "source_policy": "db_fresh"}
            ready = repository.daily_codes_on_date(set(codes), end)
            rows = repository.load_daily_history(ready, end)
            return SimpleNamespace(
                data={code: [SimpleNamespace(**row) for row in rows if row["code"] == code] for code in ready}
            )

    kwargs.setdefault("market_data", MarketData())
    return RealETFRotationService(*args, **kwargs)


TEST_ETFS = {
    "CN": tuple(
        ETFUniverseMember(
            f"51{index:04d}.SH",
            f"测试ETF {index}",
            "TEST",
            "TEST",
            "TEST",
            market="CN",
        )
        for index in range(40)
    ),
    "US": tuple(
        ETFUniverseMember(
            f"AAA{index}.US",
            f"Test ETF {index}",
            "TEST",
            "TEST",
            "TEST",
            market="US",
        )
        for index in range(48)
    )
    + (ETFUniverseMember("SPY.US", "S&P 500 ETF", "TEST", "TEST", "TEST", market="US"),),
}


def enabled_etfs(market: str = "CN"):
    return TEST_ETFS[market]


@pytest.fixture(autouse=True)
def _database_universe(monkeypatch):
    monkeypatch.setattr("finance_analysis.etf_rotation.service.enabled_etfs", enabled_etfs)


class FakeRepository:
    def __init__(
        self,
        *,
        market: str = "CN",
        ready_count: int | None = None,
        history_bars: int = 21,
        benchmark_ready: bool = True,
        previous_candidates: set[str] | None = None,
    ):
        self.market = market
        self.codes = [member.code for member in enabled_etfs(market)]
        ready_count = len(self.codes) if ready_count is None else ready_count
        self.ready_count = ready_count
        self.history_bars = history_bars
        self.benchmark_ready = benchmark_ready
        self.previous_candidates = previous_candidates or set()
        self.saved: dict[tuple[str, str], dict] = {}
        self.coverage_codes: set[str] = set()
        self.market_snapshot = None
        self.snapshot_write_calls = 0
        self.market_write_calls = 0

    def latest_daily_dates(self, _codes):
        self.coverage_codes = set(_codes)
        result = {
            code: TRADE_DATE if index < self.ready_count else TRADE_DATE - timedelta(days=1)
            for index, code in enumerate(self.codes)
        }
        if self.benchmark_ready:
            result[DEFAULT_CONFIG.benchmark_codes[self.market]] = TRADE_DATE
        return result

    def daily_codes_on_date(self, _codes, _trade_date):
        if len(set(_codes)) > 1:
            self.coverage_codes = set(_codes)
        selected = set(self.codes[: self.ready_count])
        benchmark = DEFAULT_CONFIG.benchmark_codes[self.market]
        if not self.benchmark_ready:
            selected.discard(benchmark)
        return ({benchmark} if self.benchmark_ready and benchmark in set(_codes) else set()) | (selected & set(_codes))

    def load_daily_history(self, codes, trade_date):
        rows = []
        selected = sorted(codes)
        days = get_trading_days_between(self.market.lower(), trade_date - timedelta(days=120), trade_date)
        for code_index, code in enumerate(selected):
            for index, day in enumerate(days[-self.history_bars:]):
                rows.append(
                    {
                        "instrument_id": code_index + 1,
                        "code": code,
                        "trade_date": day,
                        "close": 100 + index * (1 + code_index / 100),
                        "volume": 1000 + index,
                        "amount": (100_000_000 if self.market == "CN" else 10_000_000) + index,
                    }
                )
        return rows

    def historical_composite_ranks(self, _trade_date, _codes):
        return {}

    def upsert_snapshots(self, snapshots, *, market_snapshot):
        if market_snapshot is not None:
            self.market_write_calls += 1
            self.market_snapshot = dict(market_snapshot)
        self.snapshot_write_calls += 1
        for snapshot in snapshots:
            self.saved[(snapshot["trade_date"].isoformat(), snapshot["code"])] = dict(snapshot)
        return len(snapshots)

    def previous_candidate_codes(self, _trade_date):
        return set(self.previous_candidates)


def test_service_generates_complete_snapshot_and_same_date_rerun_is_idempotent() -> None:
    repository = FakeRepository()
    service = ETFRotationService(repository=repository)
    first = service.run(TRADE_DATE)
    second = service.run(TRADE_DATE)
    assert first["snapshot_count"] == second["snapshot_count"] == len(enabled_etfs("CN"))
    assert len(repository.saved) == len(enabled_etfs("CN"))
    assert 0 <= first["candidate_count"] <= DEFAULT_CONFIG.max_candidates
    assert all("score_components" in snapshot for snapshot in repository.saved.values())
    assert all("composite_score" in snapshot for snapshot in repository.saved.values())
    assert repository.market_snapshot["benchmark_code"] == "510300.SH"
    assert all(snapshot["reference_price"] > 0 for snapshot in repository.saved.values())
    assert all(0.03 <= snapshot["stop_loss_pct"] <= 0.08 for snapshot in repository.saved.values())
    assert all(
        snapshot["suggested_stop_price"] == pytest.approx(snapshot["reference_price"] * (1 - snapshot["stop_loss_pct"]))
        for snapshot in repository.saved.values()
    )


def test_historical_rerun_aligns_benchmark_and_never_uses_future_bars() -> None:
    repository = FakeRepository()
    ETFRotationService(repository=repository).run(TRADE_DATE)
    assert all(snapshot["trade_date"] == TRADE_DATE for snapshot in repository.saved.values())
    assert repository.market_snapshot["trade_date"] == TRADE_DATE
    assert all(snapshot["relative_strength_ready"] is True for snapshot in repository.saved.values())


@pytest.mark.parametrize("missing_offset", [1, 20, 21])
def test_etf_relative_strength_requires_matching_return_dates(monkeypatch, missing_offset):
    repository = FakeRepository(history_bars=22)
    load = repository.load_daily_history
    symbol = repository.codes[0]
    missing_day = get_trading_days_between("cn", TRADE_DATE - timedelta(days=120), TRADE_DATE)[-1 - missing_offset]

    def load_with_gap(*args):
        return [
            row for row in load(*args)
            if row["code"] != symbol or row["trade_date"] != missing_day
        ]

    monkeypatch.setattr(repository, "load_daily_history", load_with_gap)
    with patch("finance_analysis.etf_rotation.service.rolling_correlations", wraps=rolling_correlations) as correlate:
        result = ETFRotationService(repository=repository).run(TRADE_DATE)
    assert result["status"] == "completed"
    assert result["data_coverage"] == 1
    assert result["rankable_count"] == len(repository.codes) - int(missing_offset <= 20)
    assert ((TRADE_DATE.isoformat(), symbol) in repository.saved) == (missing_offset > 20)
    assert (symbol in correlate.call_args.args[0]) == (missing_offset > 20)


@pytest.mark.parametrize("preview", [False, True])
def test_etf_rejects_shared_missing_session_but_accepts_exchange_holidays(monkeypatch, preview):
    day = date(2026, 10, 12)  # The return window crosses the National Day closure.
    repository = FakeRepository(history_bars=22)
    service = ETFRotationService(repository=repository)
    assert service.run(day)["status"] == "completed"
    load = repository.load_daily_history
    missing = get_trading_days_between("cn", day - timedelta(days=120), day)[-3]
    monkeypatch.setattr(repository, "load_daily_history", lambda *args: [
        row for row in load(*args) if row["trade_date"] != missing
    ])
    overlay = None
    if preview:
        codes = set(repository.codes) | {"510300.SH"}
        overlay = {r["code"]: SimpleNamespace(**r) for r in load(codes, day) if r["trade_date"] == day}
    result = service._run_single_date(day, persist=not preview, overlay_bars=overlay)
    assert result["status"] == "incomplete" and result["data_coverage"] == 1
    assert "benchmark" in result["warnings"][-1]
    assert repository.snapshot_write_calls == repository.market_write_calls == 1


def test_etf_optional_benchmark_still_allows_ranking_without_relative_strength():
    repository = FakeRepository(benchmark_ready=False)
    service = ETFRotationService(
        repository=repository, config=replace(DEFAULT_CONFIG, allow_missing_relative_strength=True),
    )
    result = service.run(TRADE_DATE)
    assert result["status"] == "completed"
    assert result["rankable_count"] == len(repository.codes)
    assert all(not row["relative_strength_ready"] and row["rs_5d"] is None for row in repository.saved.values())


@pytest.mark.parametrize("benchmark_ready", [False, True])
def test_etf_optional_benchmark_still_requires_calendar_aligned_stock_returns(monkeypatch, benchmark_ready):
    repository = FakeRepository(history_bars=22, benchmark_ready=benchmark_ready)
    load = repository.load_daily_history
    excluded = repository.codes[0]
    start = get_trading_days_between("cn", TRADE_DATE - timedelta(days=120), TRADE_DATE)[-21]

    def load_with_gap(*args):
        return [
            row for row in load(*args)
            if row["code"] not in {excluded, "510300.SH"} or row["trade_date"] != start
        ]

    monkeypatch.setattr(repository, "load_daily_history", load_with_gap)
    config = replace(DEFAULT_CONFIG, allow_missing_relative_strength=True)
    result = ETFRotationService(repository=repository, config=config).run(TRADE_DATE)
    assert result["status"] == "completed" and result["rankable_count"] == len(repository.codes) - 1
    assert (TRADE_DATE.isoformat(), excluded) not in repository.saved
    assert repository.market_snapshot is None
    assert all(not row["relative_strength_ready"] and row["rs_20d"] is None for row in repository.saved.values())


def test_missing_benchmark_is_explicit_and_does_not_fabricate_relative_strength() -> None:
    repository = FakeRepository(benchmark_ready=False)
    result = ETFRotationService(repository=repository).run(TRADE_DATE)
    assert result["status"] == "incomplete"
    assert result["signal_status"] == "SIGNAL_UNAVAILABLE"
    assert any("benchmark" in warning for warning in result["warnings"])
    assert result["candidate_count"] == 0
    assert repository.market_snapshot is None
    assert repository.saved == {}
    assert repository.snapshot_write_calls == repository.market_write_calls == 0


def test_missing_benchmark_with_previous_candidates_does_not_write_false_exits() -> None:
    repository = FakeRepository(
        benchmark_ready=False,
        previous_candidates={"OLD_A", "OLD_B", "OLD_C"},
    )
    result = ETFRotationService(repository=repository).run(TRADE_DATE)
    assert result["status"] == "incomplete"
    assert result["candidate_count"] == 0
    assert repository.saved == {}
    assert repository.snapshot_write_calls == repository.market_write_calls == 0


def test_same_date_rerun_with_missing_benchmark_preserves_complete_snapshots() -> None:
    repository = FakeRepository()
    service = ETFRotationService(repository=repository)
    completed = service.run(TRADE_DATE)
    saved_before = {key: dict(value) for key, value in repository.saved.items()}
    market_before = dict(repository.market_snapshot)
    snapshot_write_calls = repository.snapshot_write_calls
    market_write_calls = repository.market_write_calls

    repository.benchmark_ready = False
    incomplete = service.run(TRADE_DATE)

    assert completed["status"] == "completed"
    assert incomplete["status"] == "incomplete"
    assert repository.saved == saved_before
    assert repository.market_snapshot == market_before
    assert repository.snapshot_write_calls == snapshot_write_calls
    assert repository.market_write_calls == market_write_calls


def test_cn_and_us_services_use_identical_stop_loss_calculation() -> None:
    cn_repository = FakeRepository(market="CN")
    us_repository = FakeRepository(market="US")
    ETFRotationService("CN", repository=cn_repository).run(TRADE_DATE)
    ETFRotationService("US", repository=us_repository).run(TRADE_DATE)
    cn_first = cn_repository.saved[sorted(cn_repository.saved)[0]]
    us_first = us_repository.saved[sorted(us_repository.saved)[0]]
    assert cn_first["reference_price"] == us_first["reference_price"]
    assert cn_first["realized_vol_20d"] == us_first["realized_vol_20d"]
    assert cn_first["stop_loss_pct"] == us_first["stop_loss_pct"]
    assert cn_first["suggested_stop_price"] == us_first["suggested_stop_price"]


def test_service_and_repository_reject_unsupported_markets_early() -> None:
    with pytest.raises(ValueError, match="expected CN or US"):
        ETFRotationService("HK")
    with pytest.raises(ValueError, match="expected CN or US"):
        ETFRotationRepository("HK", MagicMock())


def test_service_refuses_insufficient_daily_coverage_without_writes() -> None:
    repository = FakeRepository(ready_count=35)
    with pytest.raises(ETFRotationReadinessError, match="daily data"):
        ETFRotationService(repository=repository).run(TRADE_DATE)
    assert repository.saved == {}


def test_service_refuses_insufficient_rankable_coverage_without_writes() -> None:
    repository = FakeRepository(history_bars=20)
    with pytest.raises(ETFRotationReadinessError, match="rankable"):
        ETFRotationService(
            repository=repository,
            config=replace(DEFAULT_CONFIG, allow_missing_relative_strength=True),
        ).run(TRADE_DATE)
    assert repository.saved == {}


def test_us_service_uses_us_calendar_and_shared_engine_functions() -> None:
    repository = FakeRepository(market="US")
    now = datetime(2026, 8, 26, 23, 0, tzinfo=timezone.utc)
    with (
        patch(
            "finance_analysis.etf_rotation.service.get_completed_trading_days", return_value=[TRADE_DATE]
        ) as calendar,
        patch(
            "finance_analysis.etf_rotation.service.calculate_features",
            wraps=__import__(
                "finance_analysis.etf_rotation.service", fromlist=["calculate_features"]
            ).calculate_features,
        ) as features,
        patch(
            "finance_analysis.etf_rotation.service.rank_cross_section",
            wraps=__import__(
                "finance_analysis.etf_rotation.service", fromlist=["rank_cross_section"]
            ).rank_cross_section,
        ) as ranking,
        patch(
            "finance_analysis.etf_rotation.service.calculate_factor_scores",
            wraps=__import__(
                "finance_analysis.etf_rotation.service", fromlist=["calculate_factor_scores"]
            ).calculate_factor_scores,
        ) as scoring,
        patch(
            "finance_analysis.etf_rotation.service.classify_state",
            wraps=__import__("finance_analysis.etf_rotation.service", fromlist=["classify_state"]).classify_state,
        ) as classifier,
        patch(
            "finance_analysis.etf_rotation.service.select_candidates",
            wraps=__import__("finance_analysis.etf_rotation.service", fromlist=["select_candidates"]).select_candidates,
        ) as selector,
    ):
        result = ETFRotationService("US", repository=repository, now=now).run()

    calendar.assert_called_once_with("us", 1, now)
    assert result["market"] == "US"
    assert result["universe_size"] == result["snapshot_count"] == 49
    assert features.call_count == 50
    ranking.assert_called_once()
    assert scoring.call_count == classifier.call_count == 49
    selector.assert_called_once()
    assert repository.coverage_codes == {member.code for member in enabled_etfs("US")}
    assert all(code.endswith(".US") for code in repository.coverage_codes)


def test_cn_service_coverage_scope_excludes_us_etfs() -> None:
    repository = FakeRepository(market="CN")
    ETFRotationService(repository=repository).run(TRADE_DATE)
    assert repository.coverage_codes == {member.code for member in enabled_etfs("CN")} | {"510300.SH"}
    assert not any(code.endswith(".US") for code in repository.coverage_codes)


def test_repository_uses_postgresql_conflict_update_for_idempotent_reruns() -> None:
    session = MagicMock()
    session.execute.side_effect = [
        SimpleNamespace(all=lambda: [(member.code, index + 1) for index, member in enumerate(enabled_etfs())]),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    ]

    class FakeDatabase:
        @contextmanager
        def session_scope(self):
            yield session

    fake = FakeRepository()
    ETFRotationService(repository=fake).run(TRADE_DATE)
    snapshots = list(fake.saved.values())
    repo = ETFRotationRepository(FakeDatabase())
    assert repo.upsert_snapshots(snapshots, market_snapshot=fake.market_snapshot) == len(enabled_etfs("CN"))
    upsert_sql = str(session.execute.call_args_list[1].args[0].compile(dialect=postgresql.dialect()))
    upsert_params = session.execute.call_args_list[1].args[0].compile(dialect=postgresql.dialect()).params
    cleanup_sql = str(session.execute.call_args_list[2].args[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT ON CONSTRAINT uix_etf_momentum_snapshot_date_symbol DO UPDATE" in upsert_sql
    assert {value for key, value in upsert_params.items() if key.startswith("market_")} == {"CN"}
    assert "DELETE FROM etf_momentum_snapshot" in cleanup_sql


def test_repository_lists_distinct_trade_dates_newest_first() -> None:
    session = MagicMock()
    session.execute.return_value.scalars.return_value = [date(2026, 8, 25), date(2026, 8, 24)]

    class FakeDatabase:
        @contextmanager
        def get_session(self):
            yield session

    assert ETFRotationRepository(FakeDatabase()).available_trade_dates() == [
        date(2026, 8, 25),
        date(2026, 8, 24),
    ]
    compiled = str(session.execute.call_args.args[0].compile())
    assert "DISTINCT" in compiled
    assert "etf_momentum_snapshot.market" in compiled
    assert "etf_momentum_snapshot.trade_date" in compiled
    assert "ORDER BY etf_momentum_snapshot.trade_date DESC" in compiled


def test_us_repository_forces_snapshot_market_instead_of_trusting_rows() -> None:
    session = MagicMock()
    session.execute.side_effect = [
        SimpleNamespace(all=lambda: [(member.code, index + 1) for index, member in enumerate(enabled_etfs("US"))]),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    ]

    class FakeDatabase:
        @contextmanager
        def session_scope(self):
            yield session

    fake = FakeRepository(market="US")
    ETFRotationService("US", repository=fake).run(TRADE_DATE)
    snapshots = list(fake.saved.values())
    snapshots[0]["market"] = "CN"
    repo = ETFRotationRepository("US", FakeDatabase())
    assert repo.upsert_snapshots(snapshots, market_snapshot=fake.market_snapshot) == 49
    params = session.execute.call_args_list[1].args[0].compile(dialect=postgresql.dialect()).params
    assert {value for key, value in params.items() if key.startswith("market_")} == {"US"}
