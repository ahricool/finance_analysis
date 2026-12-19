from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from qlib_worker.artifacts.store import ArtifactStore
from qlib_worker.models.registry import get_runner
from qlib_worker.models.splits import WalkForwardConfig, walk_forward_splits
from qlib_worker.models.targets import TargetConfig, build_target, production_target_config
from qlib_worker.protocol import DailyPredictPayload, PredictPayload, TrainPayload


def train_payload(**overrides):
    payload = {
        "schema_version": 1,
        "model_run_id": 42,
        "dataset_uri": "quant://datasets/example",
        "model_key": "cross_section_lgbm",
        "model_version": "v1",
        "parameters": {},
        "feature_config": {},
        "target_config": {},
        "split_config": {},
    }
    payload.update(overrides)
    return payload


def test_task_protocol_accepts_json_payload_and_rejects_unknown_version() -> None:
    parsed = TrainPayload.parse(train_payload())
    assert parsed.model_run_id == 42
    assert parsed.training_symbols is None
    for invalid in (None, [], "A.US", [None], [""], ["A.US", "A.US"]):
        with pytest.raises(ValueError, match="training_symbols"):
            TrainPayload.parse(train_payload(training_symbols=invalid))
    with pytest.raises(ValueError, match="schema_version"):
        TrainPayload.parse(train_payload(schema_version=2))
    with pytest.raises(ValueError, match="schema_version"):
        PredictPayload.parse({"schema_version": 999, "model_run_id": 1})


def test_model_registry_is_closed_and_runners_are_distinct() -> None:
    cross_section = get_runner("cross_section_lgbm")
    time_series = get_runner("time_series_lgbm")
    assert cross_section.name != time_series.name
    assert cross_section.model_class is not time_series.model_class
    with pytest.raises(ValueError, match="Unknown model_key"):
        get_runner("arbitrary.module.callable")
    with pytest.raises(ValueError, match="Unsupported"):
        cross_section.validate_parameters({"arbitrary_parameter": True})


def test_walk_forward_uses_session_purge_and_embargo() -> None:
    dates = pd.bdate_range("2020-01-01", "2023-12-31")
    config = WalkForwardConfig(
        train_years=1,
        valid_months=2,
        test_months=2,
        retrain_frequency_months=3,
        prediction_horizon=5,
        embargo_days=3,
    )
    folds = walk_forward_splits(dates, config)
    assert len(folds) > 1
    for fold in folds:
        train_end = dates.get_loc(fold["train"][1])
        valid_start = dates.get_loc(fold["valid"][0])
        valid_end = dates.get_loc(fold["valid"][1])
        test_start = dates.get_loc(fold["test"][0])
        assert valid_start - train_end - 1 == 8
        assert test_start - valid_end - 1 == 8
        assert fold["train"][1] < fold["valid"][0] < fold["test"][0]


def test_target_config_changes_horizon_benchmark_and_prices(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset"
    (dataset / "source").mkdir(parents=True)
    dates = pd.bdate_range("2025-01-01", periods=10)
    rows = []
    for code, drift in (("A.US", 2.0), ("QQQ.US", 1.0)):
        for index, day in enumerate(dates):
            rows.append(
                {
                    "instrument": code,
                    "datetime": day,
                    "open": 100 + index * drift,
                    "close": 101 + index * drift,
                }
            )
    pd.DataFrame(rows).to_csv(dataset / "source" / "daily.csv", index=False)
    (dataset / "calendars").mkdir()
    (dataset / "calendars/day.txt").write_text("\n".join(str(day.date()) for day in dates))
    manifest = {
        "benchmark_codes": ["QQQ.US"],
        "market_benchmark": "QQQ.US",
    }
    one_day = TargetConfig.parse(
        {
            "prediction_horizon": 1,
            "benchmark": "market",
            "entry_price": "open",
            "exit_price": "close",
            "excess_return": True,
        },
        1,
    )
    three_day = TargetConfig.parse(
        {
            "prediction_horizon": 3,
            "benchmark": "none",
            "entry_price": "close",
            "exit_price": "open",
            "excess_return": False,
        },
        3,
    )
    first = build_target(dataset, manifest, one_day)
    second = build_target(dataset, manifest, three_day)
    assert len(first) != len(second)
    assert first.iloc[0] != second.iloc[0]


def test_target_uses_forward_adjusted_daily_prices_without_reapplying_factor(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset"
    (dataset / "source").mkdir(parents=True)
    dates = pd.bdate_range("2026-07-15", periods=3)
    # Raw closes would be 100, 100, 50 around a one-for-two split. The exporter
    # has already applied factors 0.5, 0.5, 1.0 before writing daily.csv.
    pd.DataFrame(
        {
            "instrument": "A.US",
            "datetime": dates,
            "open": [50.0, 50.0, 50.0],
            "close": [50.0, 50.0, 50.0],
            "forward_adjustment_factor": [0.5, 0.5, 1.0],
        }
    ).to_csv(dataset / "source" / "daily.csv", index=False)
    (dataset / "calendars").mkdir()
    (dataset / "calendars/day.txt").write_text("\n".join(str(day.date()) for day in dates))
    target = build_target(
        dataset,
        {"benchmark_codes": []},
        TargetConfig(
            prediction_horizon=2,
            benchmark="none",
            entry_price="close",
            exit_price="close",
            excess_return=False,
        ),
    )
    assert target.iloc[0] == pytest.approx(0.0)


def test_target_config_defaults_to_market_and_rejects_sector_benchmarks() -> None:
    default = TargetConfig.parse({}, 5)

    assert default.benchmark == "market"
    for benchmark in ("sector", "sector_or_market", "sector_or_qqq"):
        with pytest.raises(ValueError, match="benchmark must be market or none"):
            TargetConfig.parse({"benchmark": benchmark}, 5)


def test_artifact_store_rejects_traversal_and_commits_atomically(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    with pytest.raises(ValueError, match="traversal"):
        store.path_for_uri("quant://../../escape", must_exist=False)
    uri = store.model_uri("cross_section_lgbm", "v1", 42)
    writes = 0

    def writer(directory: Path):
        nonlocal writes
        writes += 1
        (directory / "model.joblib").write_bytes(b"model")
        (directory / "metadata.json").write_text("{}")
        (directory / "metrics.json").write_text("{}")
        (directory / "test_predictions.parquet").write_bytes(b"predictions")
        return {"schema_version": 1, "model_run_id": 42, "metrics": {}, "feature_importance": {}}

    first = store.commit_model(uri, "request-digest", writer)
    second = store.commit_model(uri, "request-digest", writer)
    assert writes == 1
    assert first == second
    final = store.path_for_uri(uri)
    assert json.loads((final / "artifact_manifest.json").read_text())["digest"] == first["artifact_digest"]
    assert not list(final.parent.glob(".42.*"))


def test_model_type_forces_production_target_semantics() -> None:
    cs = TargetConfig.for_model(
        "cross_section_lgbm",
        {"benchmark": "none", "excess_return": False, "prediction_horizon": 5},
    )
    ts = TargetConfig.for_model(
        "time_series_lgbm",
        {"benchmark": "market", "excess_return": True, "prediction_horizon": 5},
    )
    assert cs.benchmark == "market" and cs.excess_return is True
    assert ts.benchmark == "none" and ts.excess_return is False
    assert cs.prediction_horizon == ts.prediction_horizon == 5
    assert production_target_config("cross_section_lgbm")["prediction_horizon"] == 5


def test_worker_rejects_non_five_session_production_horizon() -> None:
    with pytest.raises(ValueError, match="production prediction_horizon must be 5"):
        TargetConfig.for_model("cross_section_lgbm", {"prediction_horizon": 10})
    with pytest.raises(ValueError, match="production prediction_horizon must be 5"):
        TargetConfig.for_model("time_series_lgbm", {"prediction_horizon": 3})
    with pytest.raises(ValueError, match="production prediction_horizon must be 5"):
        WalkForwardConfig.parse({"prediction_horizon": 10, "train_years": 1, "valid_months": 2, "test_months": 2})
    parsed = WalkForwardConfig.parse({"train_years": 1, "valid_months": 2, "test_months": 2})
    assert parsed.prediction_horizon == 5


def test_daily_predict_payload_requires_both_model_artifacts() -> None:
    payload = DailyPredictPayload.parse(
        {
            "schema_version": 1,
            "dataset_uri": "quant://datasets/example",
            "trade_date": "2026-07-16",
            "cross_section": {
                "model_run_id": 11,
                "model_key": "cross_section_lgbm",
                "artifact_uri": "quant://models/cs",
            },
            "time_series": {
                "model_run_id": 12,
                "model_key": "time_series_lgbm",
                "artifact_uri": "quant://models/ts",
            },
        }
    )
    assert payload.cross_section.model_run_id == 11
    with pytest.raises(ValueError, match="cross_section.model_key"):
        DailyPredictPayload.parse(
            {
                "schema_version": 1,
                "dataset_uri": "quant://datasets/example",
                "trade_date": "2026-07-16",
                "cross_section": {
                    "model_run_id": 11,
                    "model_key": "time_series_lgbm",
                    "artifact_uri": "quant://models/cs",
                },
                "time_series": {
                    "model_run_id": 12,
                    "model_key": "time_series_lgbm",
                    "artifact_uri": "quant://models/ts",
                },
            }
        )


@pytest.mark.parametrize("invalid_price", [float("nan"), 0.0, float("inf")])
def test_targets_use_market_sessions_with_missing_stock_rows(tmp_path, invalid_price):
    from qlib_worker.models.targets import TargetConfig, build_target
    import numpy as np
    dates = pd.bdate_range('2026-01-01', periods=10)
    (tmp_path / 'calendars').mkdir()
    (tmp_path / 'calendars/day.txt').write_text('\n'.join(dates.strftime('%Y-%m-%d')))
    (tmp_path / 'instruments').mkdir()
    (tmp_path / 'instruments/all.txt').write_text('AAPL.US\t2026-01-01\t2026-01-14\n')
    folder = tmp_path / 'features/aapl.us'
    folder.mkdir(parents=True)
    opens = np.full(10, 10., dtype='<f4')
    closes = np.arange(10, 20, dtype='<f4')
    opens[1] = np.nan  # Missing next session must not shift entry to the next observed row.
    opens[3] = closes[3] = invalid_price  # No usable bar on this signal date.
    for field, values in [('open', opens), ('close', closes)]:
        np.concatenate((np.array([0], dtype='<f4'), values)).tofile(folder / f'{field}.day.bin')
    target = build_target(tmp_path, {'benchmark_codes': []}, TargetConfig(excess_return=False, benchmark='none'))
    assert (dates[0], 'AAPL.US') not in target.index
    assert target.loc[(dates[1], 'AAPL.US')] == pytest.approx(60.)
    assert (dates[2], 'AAPL.US') not in target.index
    assert (dates[3], 'AAPL.US') not in target.index
    assert target.loc[(dates[4], 'AAPL.US')] == pytest.approx(90.)
