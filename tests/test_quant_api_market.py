from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from finance_analysis.interfaces.api.deps import require_admin, require_current_user
from finance_analysis.interfaces.api.v1.endpoints import quant as quant_endpoint
from finance_analysis.interfaces.api.v1.schemas.quant import ModelRunCreateRequest
from finance_analysis.market_review.trading_calendar import get_trading_days_between
from finance_analysis.quant.markets import get_universe_codes, validate_universe_for_market


class FakeQuantRepository:
    def __init__(self):
        self.calls = []
        self.created_model_run = None
        self.model_run_updates = []
        self.signal_rows = []
        self.market_regime_rows = []
        self.artifact_deletions = []
        self.instrument_names = {"AAPL.US": "Apple"}

    def load_return_daily_rows(self, codes, signal_date):
        self.calls.append(("load_return_daily_rows", codes, signal_date))
        return []

    def names_by_codes(self, codes):
        self.calls.append(("names_by_codes", tuple(codes)))
        return {code: self.instrument_names[code] for code in codes if code in self.instrument_names}

    def get_universe(self, key):
        self.calls.append(("get_universe", key))
        if key == 99:
            return SimpleNamespace(
                id=99,
                key="us_ai_semiconductor",
                market="US",
                enabled=False,
            )
        market = "CN" if key == "cn_quant" else "US"
        return SimpleNamespace(id=2 if market == "CN" else 1, key=key, market=market, enabled=True)

    def supported_universe(self, market, key=None):
        return self.get_universe(validate_universe_for_market(market, key))

    def get_model_run(self, run_id):
        return SimpleNamespace(id=run_id, market="US", universe_id=99)

    def list_model_definitions(self):
        common = {
            "model_type": "cross_section",
            "task_type": "regression",
            "frequency": "day",
            "supported_markets": ["US", "CN"],
        }
        return [
            SimpleNamespace(id=1, key="cross_section_lgbm", name="Cross section", enabled=True, **common),
            SimpleNamespace(id=2, key="time_series_lgbm", name="Time series", enabled=True, **common),
            SimpleNamespace(id=3, key="cross_section_ridge", name="Ridge", enabled=True, **common),
            SimpleNamespace(id=4, key="disabled_lgbm", name="Disabled", enabled=False, **common),
        ]

    def get_model_definition(self, key):
        return next((item for item in self.list_model_definitions() if item.key == key), None)

    def get_dataset(self, snapshot_id):
        return SimpleNamespace(
            id=snapshot_id,
            market="US",
            universe_id=1,
            status="ready",
            artifact_uri="quant://datasets/us-ready",
            date_from=date(2020, 1, 1),
            date_to=date(2025, 12, 31),
            symbol_count=2,
            validation_result={"training_eligible_v1": ["AAPL.US", "NVDA.US"]},
        )

    def create_model_run(self, values):
        self.created_model_run = values
        return SimpleNamespace(id=77)

    def update_model_run(self, run_id, **values):
        self.model_run_updates.append((run_id, values))

    def delete_dataset(self, snapshot_id, market, universe_id):
        self.calls.append(("delete_dataset", snapshot_id, market, universe_id))
        return {"id": snapshot_id, "artifact_uri": f"quant://datasets/{snapshot_id}"}

    def delete_model_run(self, run_id, market, universe_id):
        self.calls.append(("delete_model_run", run_id, market, universe_id))
        return {"id": run_id, "artifact_uri": f"quant://models/{run_id}"}

    def latest_signals(self, market, universe_id=None, code=None, model_version=None, trade_date=None):
        self.calls.append(("latest_signals", market, universe_id, code, model_version))
        return self.signal_rows

    def signal_rank_totals(self, rows):
        return {(row.market, row.universe_id, row.trade_date, row.model_version): 100 for row in rows}

    def market_regimes(self, *args, **kwargs):
        return self.market_regime_rows

    def list_model_runs(self, market=None, universe_id=None):
        self.calls.append(("list_model_runs", market, universe_id))
        return []

    def list_datasets(self, market=None, universe_id=None):
        self.calls.append(("list_datasets", market, universe_id))
        return []

    def latest_portfolios(self, market, universe_id=None, limit=50, model_version=None):
        self.calls.append(("latest_portfolios", market, universe_id, limit, model_version))
        return []

    def portfolio(self, recommendation_id, market=None, universe_id=None):
        self.calls.append(("portfolio", recommendation_id, market, universe_id))
        return SimpleNamespace(id=recommendation_id, market=market, universe_id=universe_id), []

    def signal_history(self, market, code, universe_id=None, model_version=None):
        self.calls.append(("signal_history", market, code, universe_id, model_version))
        return []

def _client(monkeypatch):
    repository = FakeQuantRepository()
    monkeypatch.setattr(quant_endpoint, "QuantRepository", lambda: repository)
    monkeypatch.setattr(quant_endpoint, "get_universe_codes", lambda market: {"AAPL.US", "NVDA.US"})
    root = MagicMock()
    root.__truediv__.return_value.read_text.return_value = "\n".join(
        map(str, get_trading_days_between("us", date(2020, 1, 1), date(2025, 12, 31)))
    )
    monkeypatch.setattr(quant_endpoint, "ArtifactStore", lambda: SimpleNamespace(
        delete_uri=lambda uri: repository.artifact_deletions.append(uri) or True,
        resolve_uri=lambda uri: root))
    app = FastAPI()
    app.include_router(quant_endpoint.router, prefix="/quant")
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=1)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(id=1)
    return TestClient(app), repository


def test_signal_ranking_uses_cn_default_universe_and_market_filter(monkeypatch):
    client, repository = _client(monkeypatch)

    response = client.get("/quant/signals/ranking?market=CN")

    assert response.status_code == 200
    assert response.json()["market"] == "CN"
    assert response.json()["universe"] == "cn_quant"
    assert ("latest_signals", "CN", 2, None, None) in repository.calls


def test_market_regime_api_exposes_breakdown_and_keeps_legacy_snapshots(monkeypatch):
    client, repository = _client(monkeypatch)
    repository.market_regime_rows = [
        SimpleNamespace(
            id=5,
            market="CN",
            trade_date=date(2026, 8, 5),
            model_version="regime-rules-v2",
            regime="neutral",
            market_score=0.5,
            max_equity_exposure=0.4,
            features={
                "score_breakdown": {
                    "version": "regime-rules-v2",
                    "score": 0.5,
                    "weight_total": 1.0,
                    "groups": [],
                }
            },
            reasons=[],
        )
    ]

    latest = client.get("/quant/market-regime/latest?market=CN")
    history = client.get("/quant/market-regime/history?market=CN")

    assert latest.status_code == 200
    assert latest.json()["score_breakdown"]["score"] == pytest.approx(0.5)
    assert history.json()[0]["score_breakdown"]["version"] == "regime-rules-v2"

    repository.market_regime_rows[0].features = {"primary_ret_20d": -0.03}
    legacy = client.get("/quant/market-regime/latest?market=CN")
    assert legacy.status_code == 200
    assert legacy.json()["features"]["primary_ret_20d"] == pytest.approx(-0.03)
    assert legacy.json()["score_breakdown"] is None


def test_quant_api_rejects_unsupported_market_and_scopes_signal_history(monkeypatch):
    client, repository = _client(monkeypatch)

    assert client.get("/quant/signals/ranking?market=HK").status_code == 422
    response = client.get("/quant/signals/600519.SH/history?market=CN")

    assert response.status_code == 200
    assert ("signal_history", "CN", "600519.SH", 2, None) in repository.calls


def test_quant_api_rejects_unsupported_and_cross_market_universes(monkeypatch):
    client, _ = _client(monkeypatch)

    unsupported = client.get("/quant/signals/ranking?market=US&universe=us_ai_semiconductor")
    cross_market = client.get("/quant/signals/ranking?market=CN&universe=us_quant")

    assert unsupported.status_code == 409
    assert "only supported universe is us_quant" in unsupported.json()["detail"]
    assert cross_market.status_code == 409
    assert "cn_quant" in cross_market.json()["detail"]


def test_universe_list_exposes_only_the_market_supported_universe(monkeypatch):
    client, _ = _client(monkeypatch)

    us = client.get("/quant/universes?market=US")
    cn = client.get("/quant/universes?market=CN")

    assert us.status_code == 200
    assert [item["key"] for item in us.json()] == ["us_quant"]
    assert cn.status_code == 200
    assert [item["key"] for item in cn.json()] == ["cn_quant"]


def test_normal_model_dataset_and_portfolio_lists_filter_the_supported_universe(monkeypatch):
    client, repository = _client(monkeypatch)

    assert client.get("/quant/models?market=CN").status_code == 200
    assert client.get("/quant/datasets?market=CN").status_code == 200
    assert client.get("/quant/portfolios?market=CN").status_code == 200

    assert ("list_model_runs", "CN", 2) in repository.calls
    assert ("list_datasets", "CN", 2) in repository.calls
    assert ("latest_portfolios", "CN", 2, 50, None) in repository.calls


def test_dataset_contract_exposes_coverage_and_trainability(monkeypatch):
    client, _ = _client(monkeypatch)

    response = client.get("/quant/datasets/5?market=US")

    assert response.status_code == 200
    payload = response.json()
    assert payload["universe_member_count"] == 2
    assert payload["universe_coverage_ratio"] == 1
    assert payload["minimum_universe_coverage"] == pytest.approx(0.9)
    assert payload["trainable"] is True


def test_nominal_symbol_count_does_not_override_mature_coverage(monkeypatch):
    client, repository = _client(monkeypatch)
    dataset = repository.get_dataset(5)
    dataset.validation_result["training_eligible_v1"] = ["AAPL.US", "REMOVED.US"]
    repository.get_dataset = lambda _: dataset
    payload = client.get("/quant/datasets/5?market=US").json()
    assert payload["trainable"] is False
    assert payload["symbol_count"] == 2 and payload["training_eligible_count"] == 1
    assert payload["universe_coverage_ratio"] == 0.5
    assert "训练有效标签覆盖不足：1/2" in payload["training_unavailable_reason"]
    response = client.post("/quant/model-runs", json={
        "market": "US", "model_key": "cross_section_lgbm", "model_version": "sparse", "dataset_snapshot_id": 5,
    })
    assert response.status_code == 409 and "1/2" in response.json()["detail"]
    assert repository.created_model_run is None


def test_calendar_gap_only_disables_affected_dataset_and_blocks_model_creation(monkeypatch):
    client, repository = _client(monkeypatch)
    good = repository.get_dataset(5)
    bad = repository.get_dataset(6)
    bad.artifact_uri = "quant://datasets/legacy-gap"
    repository.list_datasets = lambda **kwargs: [bad, good]
    repository.get_dataset = lambda _: bad
    days = get_trading_days_between("us", good.date_from, good.date_to)
    roots = {row.artifact_uri: MagicMock() for row in (good, bad)}
    for row, sessions in [(good, days), (bad, days[:50] + days[51:])]:
        roots[row.artifact_uri].__truediv__.return_value.read_text.return_value = "\n".join(map(str, sessions))
    monkeypatch.setattr(quant_endpoint, "ArtifactStore", lambda: SimpleNamespace(resolve_uri=roots.__getitem__))
    payload = client.get("/quant/datasets?market=US").json()
    assert [item["trainable"] for item in payload] == [False, True]
    assert payload[0]["universe_coverage_ratio"] is None and payload[0]["training_eligible_count"] is None
    assert days[50].isoformat() in payload[0]["training_unavailable_reason"]
    for root in roots.values():
        root.__truediv__.return_value.read_text.assert_called_once()
    response = client.post("/quant/model-runs", json={
        "market": "US", "model_key": "cross_section_lgbm", "model_version": "gap", "dataset_snapshot_id": 6,
    })
    assert response.status_code == 409 and days[50].isoformat() in response.json()["detail"]
    assert repository.created_model_run is None


def test_dataset_and_model_run_delete_are_market_scoped_and_remove_artifacts(monkeypatch):
    client, repository = _client(monkeypatch)

    dataset = client.delete("/quant/datasets/5?market=CN")
    model_run = client.delete("/quant/model-runs/9?market=US")

    assert dataset.status_code == 200
    assert dataset.json() == {"id": 5, "deleted": True, "artifact_deleted": True}
    assert model_run.status_code == 200
    assert model_run.json() == {"id": 9, "deleted": True, "artifact_deleted": True}
    assert ("delete_dataset", 5, "CN", 2) in repository.calls
    assert ("delete_model_run", 9, "US", 1) in repository.calls
    assert repository.artifact_deletions == ["quant://datasets/5", "quant://models/9"]


def test_quant_delete_conflict_keeps_artifact(monkeypatch):
    client, repository = _client(monkeypatch)
    repository.delete_dataset = MagicMock(side_effect=ValueError("Dataset is referenced"))

    response = client.delete("/quant/datasets/5?market=US")

    assert response.status_code == 409
    assert response.json()["detail"] == "Dataset is referenced"
    assert repository.artifact_deletions == []


def test_model_definitions_expose_only_worker_trainable_models(monkeypatch):
    client, _ = _client(monkeypatch)

    response = client.get("/quant/models/definitions?market=CN")

    assert response.status_code == 200
    assert {item["key"] for item in response.json()} == {
        "cross_section_lgbm",
        "time_series_lgbm",
    }


def test_model_run_defaults_match_worker_contract_and_dispatch_explicit_run(monkeypatch):
    client, repository = _client(monkeypatch)
    from finance_analysis.tasks.celery.jobs.quant_training import tasks as training_tasks  # pragma: allowlist secret

    apply_async = MagicMock(return_value=SimpleNamespace(id="training-task-1"))
    monkeypatch.setattr(training_tasks.train_quant_model, "apply_async", apply_async)

    response = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "model_key": "cross_section_lgbm",
            "model_version": "us-cross-section-20260721",
            "dataset_snapshot_id": 5,
        },
    )

    assert response.status_code == 202
    assert response.json()["model_run_id"] == 77
    assert response.json()["status"] == "pending"
    assert repository.created_model_run["target_config"] == {
        "prediction_horizon": 5,
        "entry_price": "open",
        "exit_price": "close",
        "benchmark": "market",
        "excess_return": True,
    }
    assert repository.created_model_run["split_config"]["prediction_horizon"] == 5
    assert repository.created_model_run["run_type"] == "walk_forward"
    assert "run_type" not in ModelRunCreateRequest(model_version="v1", dataset_snapshot_id=5).model_dump()
    assert "prediction_horizon" not in ModelRunCreateRequest(
        model_version="v1", dataset_snapshot_id=5
    ).split_config.model_dump()
    assert "train_start" not in repository.created_model_run
    apply_async.assert_called_once_with(
        kwargs={"model_run_id": 77, "owner_uid": 1},
        queue="analysis",
    )
    assert repository.model_run_updates[-1] == (77, {"task_id": "training-task-1"})


def test_signal_ranking_exposes_and_filters_model_version(monkeypatch):
    client, repository = _client(monkeypatch)
    repository.signal_rows = [
        SimpleNamespace(
            id=1,
            market="US",
            trade_date=date(2026, 7, 22),
            code="AAPL.US",
            model_version="model-v2", universe_id=1,
        )
    ]

    response = client.get("/quant/signals/ranking?market=US&model_version=model-v2")

    assert response.status_code == 200
    assert response.json()["model_version"] == "model-v2"
    assert response.json()["items"][0]["name"] == "Apple"
    assert all(response.json()["items"][0][key] is None for key in
               ("return_3d", "return_5d", "return_since", "return_as_of"))
    assert ("load_return_daily_rows", {"AAPL.US"}, date(2026, 7, 22)) in repository.calls
    assert ("latest_signals", "US", 1, None, "model-v2") in repository.calls


def test_model_run_rejects_dataset_below_minimum_universe_coverage(monkeypatch):
    client, repository = _client(monkeypatch)
    original = repository.get_dataset

    def incomplete_dataset(snapshot_id):
        dataset = original(snapshot_id)
        dataset.symbol_count = 1
        return dataset

    repository.get_dataset = incomplete_dataset
    response = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "model_key": "cross_section_lgbm",
            "model_version": "incomplete-dataset-rejected",
            "dataset_snapshot_id": 5,
        },
    )

    assert response.status_code == 409
    assert "coverage" in response.json()["detail"]
    assert repository.created_model_run is None


def test_model_run_does_not_depend_on_removed_price_mode(monkeypatch):
    client, repository = _client(monkeypatch)
    from finance_analysis.tasks.celery.jobs.quant_training import tasks as training_tasks  # pragma: allowlist secret

    monkeypatch.setattr(
        training_tasks.train_quant_model,
        "apply_async",
        MagicMock(return_value=SimpleNamespace(id="training-task-2")),
    )
    original = repository.get_dataset

    def dataset_without_legacy_mode(snapshot_id):
        dataset = original(snapshot_id)
        assert not hasattr(dataset, "price_mode")
        return dataset

    repository.get_dataset = dataset_without_legacy_mode
    response = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "model_key": "cross_section_lgbm",
            "model_version": "legacy-raw-rejected",
            "dataset_snapshot_id": 5,
        },
    )

    assert response.status_code == 202
    assert repository.created_model_run["dataset_snapshot_id"] == 5


def test_model_run_request_rejects_worker_incompatible_configuration():
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ModelRunCreateRequest(
            model_version="legacy-dates",
            dataset_snapshot_id=5,
            train_start="2021-01-01",
        )

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ModelRunCreateRequest(
            model_version="legacy-target",
            dataset_snapshot_id=5,
            target_config={"benchmark": "none", "excess_return": False},
        )

    with pytest.raises(ValidationError, match="String should match pattern"):
        ModelRunCreateRequest(model_version="../escape", dataset_snapshot_id=5)

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ModelRunCreateRequest(
            model_version="legacy-event-features",
            dataset_snapshot_id=5,
            feature_config={"ablation": "base_plus_event"},
        )

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ModelRunCreateRequest(model_version="legacy-run-type", dataset_snapshot_id=5, run_type="backtest")

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ModelRunCreateRequest(
            model_version="legacy-horizon",
            dataset_snapshot_id=5,
            split_config={"prediction_horizon": 10},
        )


def test_time_series_model_run_stores_absolute_return_target(monkeypatch):
    client, repository = _client(monkeypatch)
    from finance_analysis.tasks.celery.jobs.quant_training import tasks as training_tasks  # pragma: allowlist secret

    monkeypatch.setattr(
        training_tasks.train_quant_model,
        "apply_async",
        MagicMock(return_value=SimpleNamespace(id="training-task-ts")),
    )
    response = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "model_key": "time_series_lgbm",
            "model_version": "us-time-series-20260721",
            "dataset_snapshot_id": 5,
        },
    )
    assert response.status_code == 202
    assert repository.created_model_run["target_config"] == {
        "prediction_horizon": 5,
        "entry_price": "open",
        "exit_price": "close",
        "benchmark": "none",
        "excess_return": False,
    }


def test_quant_event_upload_routes_are_removed(monkeypatch):
    client, _ = _client(monkeypatch)

    assert client.get("/quant/events").status_code == 404
    assert client.post("/quant/events", json={}).status_code == 404
    assert client.post("/quant/events/import", json={}).status_code == 404


def test_quant_sector_routes_are_removed(monkeypatch):
    client, _ = _client(monkeypatch)

    assert client.get("/quant/sectors/ranking").status_code == 404
    assert client.get("/quant/sectors/technology").status_code == 404


def test_model_run_dispatch_failure_marks_created_run_failed(monkeypatch):
    client, repository = _client(monkeypatch)
    from finance_analysis.tasks.celery.jobs.quant_training import tasks as training_tasks

    monkeypatch.setattr(
        training_tasks.train_quant_model,
        "apply_async",
        MagicMock(side_effect=RuntimeError("broker unavailable")),
    )

    response = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "model_key": "time_series_lgbm",
            "model_version": "us-time-series-20260721",
            "dataset_snapshot_id": 5,
        },
    )

    assert response.status_code == 503
    assert repository.model_run_updates[-1][0] == 77
    assert repository.model_run_updates[-1][1]["status"] == "failed"
    assert repository.model_run_updates[-1][1]["progress"] == 100


def test_dataset_and_model_write_endpoints_reject_unsupported_universe(monkeypatch):
    client, _ = _client(monkeypatch)

    dataset = client.post(
        "/quant/datasets/build",
        json={
            "market": "US",
            "universe": "us_ai_semiconductor",
            "date_from": "2025-01-01",
            "date_to": "2025-12-31",
        },
    )
    model = client.post(
        "/quant/model-runs",
        json={
            "market": "US",
            "universe": "us_ai_semiconductor",
            "model_version": "unsupported-test",
            "dataset_snapshot_id": 1,
        },
    )
    publication = client.post(
        "/quant/model-runs/9/publish?market=US",
        json={"reason": "verify unsupported universe rejection"},
    )

    assert dataset.status_code == 409
    assert model.status_code == 409
    assert publication.status_code == 409
    assert all("only supported universe" in response.json()["detail"] for response in (dataset, model))


def test_signal_ranking_serializes_request_time_returns(monkeypatch):
    client, repository = _client(monkeypatch)
    repository.signal_rows = [SimpleNamespace(
        id=1, code="AAPL.US", market="US", trade_date=date(2026, 7, 22), model_version="v1", universe_id=1
    )]
    repository.load_return_daily_rows = lambda codes, signal_date: [
        {"code": "AAPL.US", "date": date(2026, 7, day), "close": close,
         "ordinal": ordinal, "latest_valid_date": date(2026, 7, 27)}
        for day, close, ordinal in [(22, 100, 1), (23, 105, 2), (24, 108, 3), (27, 110, 4)]
    ]
    item = client.get("/quant/signals/ranking?market=US&trade_date=2026-07-22").json()["items"][0]
    assert item["return_3d"] == pytest.approx(0.1)
    assert item["return_5d"] is None
    assert item["return_since"] == pytest.approx(0.1)
    assert item["return_as_of"] == "2026-07-27"


def test_quant_available_dates_are_scoped_and_validated(monkeypatch):
    client, repository = _client(monkeypatch)
    repository.available_trade_dates = MagicMock(return_value=[date(2026, 9, 25)])
    response = client.get("/quant/dates?market=CN&scope=signals&code=600519.SH")
    assert response.status_code == 200
    assert response.json() == {"items": ["2026-09-25"]}
    repository.available_trade_dates.assert_called_once_with("CN", 2, "signals", "600519.SH")
    assert client.get("/quant/dates?market=HK").status_code == 422
    assert client.get("/quant/dates?scope=datasets").status_code == 422
