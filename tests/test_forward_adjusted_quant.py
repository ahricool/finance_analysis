from __future__ import annotations

import inspect
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import pytest

from finance_analysis.market_review.trading_calendar import get_trading_days_between
from finance_analysis.quant.data import DailyBarLoader
from finance_analysis.quant.datasets.artifact_store import ArtifactStore
from finance_analysis.quant.datasets.exporter import QlibDatasetExporter
from finance_analysis.quant.datasets.transient import PredictionInputs
from finance_analysis.quant.datasets.validator import validate_market_calendar
from finance_analysis.quant.exceptions import QuantDatasetValidationError
from finance_analysis.quant.markets import get_quant_market_config
from finance_analysis.quant.training import training_preflight, validate_training_artifact
from finance_analysis.tasks.celery.jobs.quant_dataset import tasks as dataset_tasks
from finance_analysis.tasks.celery.jobs.quant_training import tasks as training_tasks
from qlib_worker.price_modes import require_forward_adjusted_manifest


def _row(code: str, day: date, close: float, *, open_price: float | None = None) -> dict:
    open_price = close if open_price is None else open_price
    return {
        "instrument": code,
        "datetime": day,
        "open": open_price,
        "high": max(open_price, close) + 1.0,
        "low": min(open_price, close) - 1.0,
        "close": close,
        "volume": 100.0,
        "amount": 9_800.0,
        "daily_data_source": "fixture",
    }


class BarRepository:
    def __init__(self, rows: list[dict]):
        self.rows = rows

    def load_daily_bar_rows(self, market, codes, start, end):
        return [row for row in self.rows if row["instrument"] in codes and start <= row["datetime"] <= end]


def test_loader_returns_stored_forward_adjusted_prices_without_second_adjustment() -> None:
    day = date(2026, 7, 17)
    result = DailyBarLoader(BarRepository([_row("AAPL.US", day, 50.0)])).load("US", {"AAPL.US"}, day, day)

    assert result.frame.iloc[0][["open", "high", "low", "close", "vwap"]].to_dict() == {
        "open": 50.0,
        "high": 51.0,
        "low": 49.0,
        "close": 50.0,
        "vwap": 50.0,
    }
    assert result.frame.iloc[0]["volume"] == 100.0
    assert "forward_adjustment_factor" not in result.frame.columns


def test_source_revision_matches_stable_csv_hash() -> None:
    import hashlib

    day = date(2026, 7, 17)
    result = DailyBarLoader(BarRepository([_row("AAPL.US", day, 50.0)])).load("US", {"AAPL.US"}, day, day)
    stable = result.frame.reindex(
        columns=[
            "instrument",
            "datetime",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "amount",
            "vwap",
            "daily_data_source",
        ]
    ).assign(datetime=pd.to_datetime(result.frame["datetime"]).dt.strftime("%Y-%m-%d"))
    payload = stable.to_csv(index=False, lineterminator="\n", na_rep="<null>", float_format="%.17g")
    assert result.source_revision == hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ExportRepository(BarRepository):
    def __init__(self, rows: list[dict]):
        super().__init__(rows)
        self.snapshots: dict[int, SimpleNamespace] = {}
        self.next_id = 1

    def get_universe(self, _key):
        return SimpleNamespace(id=1, key="us_quant", market="US", enabled=True, benchmark_code="QQQ.US")

    def create_dataset(self, values):
        snapshot = SimpleNamespace(id=self.next_id, **values, artifact_uri=None, row_count=0, symbol_count=0)
        self.snapshots[self.next_id] = snapshot
        self.next_id += 1
        return snapshot

    def update_dataset(self, snapshot_id, **values):
        for key, value in values.items():
            setattr(self.snapshots[snapshot_id], key, value)

    def get_dataset(self, snapshot_id):
        return self.snapshots[snapshot_id]

    def get_dataset_by_key(self, dataset_key):
        return next((item for item in self.snapshots.values() if item.dataset_key == dataset_key), None)


def test_dataset_export_uses_stored_prices_and_neutral_qlib_factor(tmp_path: Path) -> None:
    day = date(2026, 7, 17)
    codes = ("AAPL.US", "QQQ.US", "SPY.US", "SOXX.US")
    repository = ExportRepository([_row(code, day, 50.0) for code in codes])
    with patch("finance_analysis.quant.datasets.exporter.get_universe_codes", return_value=set(codes)):
        snapshot = QlibDatasetExporter(repository, ArtifactStore(tmp_path)).export(
            "US", "us_quant", day, day, candidate_codes={"AAPL.US"}
        )
    root = tmp_path / snapshot.artifact_uri.removeprefix("quant://")
    manifest = json.loads((root / "manifest.json").read_text())
    assert not (root / "source" / "daily.csv").exists()
    close_bin = np.fromfile(root / "features" / "aapl.us" / "close.day.bin", dtype="<f4")
    factor_bin = np.fromfile(root / "features" / "aapl.us" / "factor.day.bin", dtype="<f4")

    assert manifest["daily_price_semantics"] == "forward_adjusted"
    assert manifest["price_mode"] == "forward_adjusted"
    assert require_forward_adjusted_manifest(manifest) == "forward_adjusted"
    assert "adjustment_coverage" not in manifest
    assert close_bin.tolist() == [0.0, 50.0]
    assert factor_bin.tolist() == [0.0, 1.0]


def test_dataset_export_reuses_ready_snapshot_for_same_source_revision(tmp_path: Path) -> None:
    day = date(2026, 7, 17)
    codes = ("AAPL.US", "NVDA.US", "QQQ.US", "SPY.US")
    repository = ExportRepository([_row(code, day, 50.0) for code in codes])
    exporter = QlibDatasetExporter(repository, ArtifactStore(tmp_path))
    with (
        patch("finance_analysis.quant.datasets.exporter.get_universe_codes", return_value=set(codes)),
        patch.object(DailyBarLoader, "_source_revision", return_value="fixed-revision"),
    ):
        first = exporter.export("US", "us_quant", day, day, candidate_codes={"AAPL.US"})
        second = exporter.export("US", "us_quant", day, day, candidate_codes={"AAPL.US"})
        changed = exporter.export("US", "us_quant", day, day, candidate_codes={"NVDA.US"})

    assert first.id == second.id
    assert changed.source_revision == first.source_revision
    assert changed.dataset_key != first.dataset_key
    assert repository.next_id == 3


@pytest.mark.parametrize("dates, reason", [
    (["2026-07-17", "", "2026-07-20"], "无效日期"),
    (["2026-07-17", "2026-07-18", "2026-07-20"], "非交易日"),
    (["2026-07-17", "2026-07-17", "2026-07-20"], "重复"),
    (["2026-07-20", "2026-07-17"], "顺序错误"),
])
def test_market_calendar_rejects_malformed_or_disordered_sessions(dates, reason):
    with pytest.raises(ValueError, match=reason):
        validate_market_calendar("US", date(2026, 7, 17), date(2026, 7, 20), dates)


@pytest.mark.parametrize("missing", [0, 3, 6])
def test_export_and_inference_reject_missing_market_sessions(tmp_path, missing):
    start, end = date(2026, 8, 24), date(2026, 9, 1)
    days = get_trading_days_between("us", start, end)
    codes = {"AAPL.US", "SPY.US", "QQQ.US"}
    repository = ExportRepository([
        _row(code, day, 100) for code in codes for day in days if day != days[missing]
    ])
    store = ArtifactStore(tmp_path)
    with patch("finance_analysis.quant.datasets.exporter.get_universe_codes", return_value={"AAPL.US"}):
        with pytest.raises(QuantDatasetValidationError, match=days[missing].isoformat()):
            QlibDatasetExporter(repository, store).export("US", "us_quant", start, end)
    loaded = DailyBarLoader(repository).load("US", codes, start, end)
    with pytest.raises(ValueError, match=days[missing].isoformat()):
        PredictionInputs(store).build("gap", "US", "us_quant", loaded, {"AAPL.US"}, start, end)
    assert not (tmp_path / "temporary/gap").exists()


@pytest.mark.parametrize("market, symbol, sessions", [
    ("US", "AAPL.US", ["2026-11-25", "2026-11-27", "2026-11-30"]),
    ("CN", "600519.SH", ["2026-09-30", "2026-10-08", "2026-10-09"]),
])
def test_exchange_holidays_and_single_symbol_gaps_preserve_market_calendar(tmp_path, market, symbol, sessions):
    days = [date.fromisoformat(day) for day in sessions]
    config = get_quant_market_config(market)
    codes = {symbol} | config.benchmark_dependencies
    repository = BarRepository([
        _row(code, day, 100) for code in codes for day in days if code != symbol or day != days[1]
    ])
    loaded = DailyBarLoader(repository).load(market, codes, days[0], days[-1])
    store = ArtifactStore(tmp_path)
    uri = PredictionInputs(store).build("ok", market, config.default_universe, loaded, {symbol}, days[0], days[-1])
    root = store.resolve_uri(uri)
    assert (root / "calendars/day.txt").read_text().splitlines() == sessions
    closes = np.fromfile(root / "features" / symbol.lower() / "close.day.bin", dtype="<f4")
    assert np.isnan(closes[2])


@pytest.mark.parametrize("gap_code", [None, "SPY.US", "QQQ.US"])
def test_preflight_rejects_market_and_required_benchmark_gaps(monkeypatch, gap_code):
    days = get_trading_days_between("us", date(2020, 1, 1), date(2025, 12, 31))
    missing = days[90]
    repository = BarRepository([
        _row(code, day, 100) for code in ("AAPL.US", "SPY.US", "QQQ.US") for day in days
        if day != missing or (gap_code and code != gap_code)
    ])
    monkeypatch.setattr("finance_analysis.quant.training.get_universe_codes", lambda _: {"AAPL.US"})
    with pytest.raises(ValueError, match=missing.isoformat()):
        training_preflight(repository, "US", days[0], days[-1])


def test_preflight_requires_stock_bar_on_signal_day_as_well_as_entry_and_exit(monkeypatch):
    days = get_trading_days_between("us", date(2020, 1, 1), date(2025, 12, 31))
    # Each suspension affects three distinct signal dates. Ignoring missing T0
    # closes would admit this stock with 92% coverage instead of about 88%.
    suspended = set(days[70:-5:25])
    repository = BarRepository([
        _row(code, day, 100) for code in ("AAPL.US", "SPY.US", "QQQ.US") for day in days
        if code != "AAPL.US" or day not in suspended
    ])
    monkeypatch.setattr("finance_analysis.quant.training.get_universe_codes", lambda _: {"AAPL.US"})
    with pytest.raises(ValueError, match="训练有效标签覆盖不足：0/1"):
        training_preflight(repository, "US", days[0], days[-1])


@pytest.mark.parametrize("sparse_rows", [0, 10])
def test_experiment_exports_only_admitted_symbols_and_keeps_benchmarks(tmp_path, monkeypatch, sparse_rows):
    days = get_trading_days_between("us", date(2020, 1, 1), date(2025, 12, 31))
    eligible = {f"A{i}.US" for i in range(9)}
    universe = eligible | {"LATE.US"}
    benchmarks = {"SPY.US", "QQQ.US"}
    repository = ExportRepository([
        _row(code, day, 100) for code in eligible | benchmarks for day in days
    ] + [_row("LATE.US", day, 100) for day in days[:sparse_rows]])
    repository.get_model_run = Mock(return_value=SimpleNamespace(
        status="draft", market="US", universe_id=1, train_start=days[0], train_end=days[-1],
    ))
    repository.update_model_run = Mock(return_value=True)
    store = ArtifactStore(tmp_path)
    monkeypatch.setattr("finance_analysis.quant.training.get_universe_codes", lambda _: universe)
    monkeypatch.setattr("finance_analysis.quant.datasets.exporter.get_universe_codes", lambda _: universe)
    monkeypatch.setattr("finance_analysis.quant.datasets.exporter.ArtifactStore", lambda: store)
    monkeypatch.setattr("finance_analysis.database.repositories.quant.QuantRepository", lambda: repository)
    dispatch = Mock()
    monkeypatch.setattr(training_tasks.train_quant_model, "apply_async", dispatch)
    summary = training_preflight(repository, "US", days[0], days[-1])
    assert summary["eligible_count"] == 9 and summary["coverage"] == 0.9
    assert "eligible_codes" not in summary
    result = inspect.unwrap(training_tasks.prepare_quant_experiment.run)([1, 2])
    assert result["status"] == "training_submitted" and dispatch.call_count == 2
    snapshot = repository.get_dataset(1)
    manifest = json.loads((store.resolve_uri(snapshot.artifact_uri) / "manifest.json").read_text())
    assert set(manifest["symbols"]) == eligible
    assert set(manifest["benchmark_codes"]) == benchmarks
    assert snapshot.symbol_count == 9
    assert snapshot.validation_result["training_eligible_v1"] == sorted(eligible)
    assert validate_training_artifact(store.resolve_uri(snapshot.artifact_uri), snapshot, codes=universe)["coverage"] == 0.9


@pytest.mark.parametrize("legacy", [None, "bin", "csv"])
def test_generic_dataset_cannot_train_with_sparse_symbols_or_broken_benchmarks(tmp_path, monkeypatch, legacy):
    days = get_trading_days_between("us", date(2020, 1, 1), date(2025, 12, 31))
    codes = {"AAPL.US", "LATE.US"}
    repository = ExportRepository([
        _row(code, day, 100) for code in ("AAPL.US", "SPY.US", "QQQ.US") for day in days
    ] + [_row("LATE.US", days[-1], 100)])
    store = ArtifactStore(tmp_path)
    monkeypatch.setattr("finance_analysis.quant.datasets.exporter.get_universe_codes", lambda _: codes)
    snapshot = QlibDatasetExporter(repository, store).export("US", "us_quant", days[0], days[-1])
    root = store.resolve_uri(snapshot.artifact_uri)
    assert snapshot.symbol_count == 2
    if legacy:
        snapshot.validation_result = {}
    if legacy == "csv":
        loaded = DailyBarLoader(repository).load("US", codes | {"SPY.US", "QQQ.US"}, days[0], days[-1])
        loaded.frame.to_csv(root / "source/daily.csv", index=False)
    with pytest.raises(ValueError, match="训练有效标签覆盖不足：1/2"):
        validate_training_artifact(root, snapshot, codes=codes)
    assert validate_training_artifact(root, snapshot, codes={"AAPL.US"})["coverage"] == 1
    if legacy == "bin":
        path = root / "features/spy.us/close.day.bin"
        values = np.fromfile(path, dtype="<f4")
        values[200] = np.nan
        values.tofile(path)
    elif legacy == "csv":
        path = root / "source/daily.csv"
        source = pd.read_csv(path)
        source.drop(source.index[source.instrument == "SPY.US"][200]).to_csv(path, index=False)
    if legacy:
        original = path.read_bytes()
        with pytest.raises(ValueError, match="基准 SPY.US"):
            validate_training_artifact(root, snapshot, codes=codes)
        assert path.read_bytes() == original


def test_quant_dataset_task_has_no_price_mode_contract() -> None:
    snapshot = SimpleNamespace(id=7, dataset_key="adjusted-dataset", status="ready", row_count=100, symbol_count=4)
    with patch.object(dataset_tasks, "QlibDatasetExporter") as exporter_class:
        exporter_class.return_value.export.return_value = snapshot
        result = dataset_tasks.build_quant_dataset.run(
            market="US", universe="us_quant", date_from="2025-01-01", date_to="2026-01-01"
        )

    assert "price_mode" not in exporter_class.return_value.export.call_args.kwargs
    assert "price_mode" not in result
