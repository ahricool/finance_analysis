from __future__ import annotations

import os
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from celery.utils.functional import arity_greater

from finance_analysis.database.repositories.quant import QuantRepository
from finance_analysis.database.seed import seed_quant_reference_data
from finance_analysis.database.session import DatabaseManager
from finance_analysis.quant.exceptions import ModelNotPublishedError
from finance_analysis.quant.markets import (
    DEFAULT_QUANT_UNIVERSES,
    default_universe_for_market,
    get_universe_codes,
    get_quant_market_config,
    validate_universe_for_market,
)
from finance_analysis.quant.pipeline.service import QuantDailyPipeline
from finance_analysis.tasks.celery.jobs.quant_daily import tasks as quant_daily_tasks

TRADE_DATE = date(2026, 7, 17)


@pytest.fixture(autouse=True)
def _db_universe(monkeypatch):
    monkeypatch.setattr(
        "finance_analysis.quant.pipeline.service.get_universe_codes",
        lambda market: {"600519.SH"} if str(market).upper() == "CN" else {"AAPL.US"},
    )


def test_quant_market_configuration_selects_cn_close_and_defaults():
    us = get_quant_market_config("US")
    cn = get_quant_market_config("cn")

    assert us.default_universe == "us_quant"
    assert cn.default_universe == "cn_quant"
    assert cn.timezone == "Asia/Shanghai"
    assert cn.market_close_time == time(15, 0)
    assert default_universe_for_market("CN") == "cn_quant"
    assert cn.benchmark_dependencies == {"510300.SH", "159915.SZ"}
    assert cn.label_benchmark == "510300.SH"
    assert cn.regime_benchmarks == ("510300.SH", "510300.SH")
    assert cn.primary_benchmark == "510300.SH"
    assert cn.style_benchmark == "159915.SZ"
    assert us.label_benchmark == "SPY.US"
    assert us.regime_benchmarks == ("QQQ.US", "SPY.US")
    assert us.style_benchmark == "QQQ.US"
    assert not hasattr(cn, "risk_benchmark")
    assert DEFAULT_QUANT_UNIVERSES == {
        "US": "us_quant",
        "CN": "cn_quant",
    }


def test_market_universe_validation_accepts_only_fixed_market_keys():
    assert validate_universe_for_market("US", None) == "us_quant"
    assert validate_universe_for_market("US", "us_quant") == "us_quant"
    assert validate_universe_for_market("CN", None) == "cn_quant"
    assert validate_universe_for_market("CN", "cn_quant") == "cn_quant"
    for market, key in (
        ("US", "us_ai_semiconductor"),
        ("US", "us_quant_watchlist"),
        ("CN", "cn_quant_watchlist"),
        ("US", "custom_pool"),
        ("CN", "us_quant"),
    ):
        with pytest.raises(ValueError, match=r"only supported universe"):
            validate_universe_for_market(market, key)


def test_unsupported_universe_is_absent_from_seed_frontend_and_current_documentation():
    project_root = Path(__file__).resolve().parents[1]
    checked_paths = [
        project_root / "src" / "finance_analysis" / "database" / "seed.py",
        project_root / "docs" / "quant-research.md",
        *(project_root / "web" / "src").rglob("*.ts"),
        *(project_root / "web" / "src").rglob("*.vue"),
    ]

    assert all("us_ai_semiconductor" not in path.read_text(encoding="utf-8") for path in checked_paths)


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="PostgreSQL required")
def test_quant_seed_initializes_unified_universe_definitions():
    database = DatabaseManager.get_instance()

    first = seed_quant_reference_data(database)
    second = seed_quant_reference_data(database)

    assert first == second
    assert set(first["universes"]) == {
        "cn_all_a",
        "cn_csi300",
        "cn_csi500",
        "cn_csi1000",
        "cn_csi2000",
        "us_sp500",
        "us_sp400",
        "us_nasdaq100",
        "cn_daily_sync",
        "us_daily_sync",
        "us_macro",
        "cn_trend",
        "us_trend",
        "us_market_structure",
        "cn_market_structure",
        "cn_index_etf",
        "us_index_etf",
        "cn_quant",
        "us_quant",
    }
    repository = QuantRepository(database)
    for market, key in DEFAULT_QUANT_UNIVERSES.items():
        universe = repository.get_universe(key)
        assert universe is not None
        assert universe.market == market
        assert universe.enabled is True
        assert universe.universe_type == "STRATEGY"
    unsupported = repository.get_universe("us_ai_semiconductor")
    if unsupported is not None:
        assert unsupported.enabled is False
        with pytest.raises(ValueError, match=r"only supported universe"):
            repository.create_dataset({"market": "US", "universe_id": unsupported.id})
        with pytest.raises(ValueError, match=r"only supported universe"):
            repository.create_model_run({"market": "US", "universe_id": unsupported.id})


def test_cn_pipeline_queries_only_cn_production_models(monkeypatch):
    repository = MagicMock()
    repository.get_universe.return_value = SimpleNamespace(id=9, key="cn_quant", market="CN", enabled=True)
    repository.daily_bar_codes.return_value = {"600519.SH"}
    repository.active_release.return_value = SimpleNamespace(id=1, cross_section_id=11, time_series_id=12)
    repository.get_model_run.side_effect = [
        SimpleNamespace(
            id=11,
            model_key="cross_section_lgbm",
            model_version="cn-v1",
            artifact_uri="quant://cn/cs",
            feature_config={"base": "Alpha158"},
            target_config={
                "prediction_horizon": 5,
                "entry_price": "open",
                "exit_price": "close",
                "benchmark": "market",
                "excess_return": True,
            },
        ),
        SimpleNamespace(
            id=12,
            model_key="time_series_lgbm",
            model_version="cn-v1",
            artifact_uri="quant://cn/ts",
            feature_config={"base": "Alpha158"},
            target_config={
                "prediction_horizon": 5,
                "entry_price": "open",
                "exit_price": "close",
                "benchmark": "none",
                "excess_return": False,
            },
        ),
    ]
    exporter = MagicMock()
    exporter.export.return_value = SimpleNamespace(artifact_uri="quant://cn/dataset")
    monkeypatch.setattr(
        "finance_analysis.quant.pipeline.service.DailyResearchService",
        lambda _repository, **_kwargs: SimpleNamespace(
            run=lambda *_args: {
                "eligible_codes": ["600519.SH"],
                "runtime_context": {
                    "600519.SH": {
                        "has_sufficient_data": True,
                        "liquidity": 2_000_000,
                        "risk_penalty": 0.02,
                        "close": 100,
                    }
                },
                "market_regime": {"regime": "neutral", "market_score": 0.5, "max_equity_exposure": 0.4},
                "loaded": SimpleNamespace(source_revision="revision"),
                "symbols_by_code": {"600519.SH": SimpleNamespace(id=1)},
                "warnings": [],
                "coverage": {"rankable_members": 1},
            }
        ),
    )
    monkeypatch.setattr("finance_analysis.quant.pipeline.service.PredictionInputs", lambda *_: SimpleNamespace(build=lambda *args: "quant://temporary/test"))
    payload, context = QuantDailyPipeline(
        repository=repository,
        exporter=exporter,
        symbol_repository=MagicMock(),
        artifact_store=MagicMock(),
    ).prepare("CN", trade_date=TRADE_DATE)

    assert repository.get_model_run.call_args_list[0].args == (11,)
    assert repository.get_model_run.call_args_list[1].args == (12,)
    assert context["market"] == "CN"
    assert context["universe_key"] == "cn_quant"
    assert payload["cross_section"]["artifact_uri"] == "quant://cn/cs"
    assert payload["time_series"]["artifact_uri"] == "quant://cn/ts"
    exporter.export.assert_not_called()


@pytest.mark.parametrize(
    ("market", "universe"),
    (("US", "us_quant"), ("CN", "cn_quant")),
)
@pytest.mark.parametrize("cleanup_error", (False, True))
def test_scheduled_daily_pipeline_dispatches_the_fixed_market_universe(monkeypatch, market, universe, cleanup_error):
    captured = {}
    def startup_cleanup(**_):
        captured['cleanup'] = True
        if cleanup_error:
            raise OSError('old input cannot be deleted yet')

    monkeypatch.setattr(quant_daily_tasks, "cleanup_inputs", startup_cleanup)
    monkeypatch.setattr("finance_analysis.market_review.trading_calendar.is_market_session_closed", lambda *a, **k: True)

    class Pipeline:
        @staticmethod
        def prepare(market, task_id=None):
            assert captured.get("cleanup") is True
            return (
                {
                    "schema_version": 1,
                    "dataset_uri": "quant://dataset",
                    "trade_date": str(TRADE_DATE),
                    "cross_section": {"model_run_id": 11, "model_key": "cross_section_lgbm", "artifact_uri": "quant://cs"},
                    "time_series": {"model_run_id": 12, "model_key": "time_series_lgbm", "artifact_uri": "quant://ts"},
                },
                {
                    "trade_date": str(TRADE_DATE),
                    "market": market,
                    "universe_key": validate_universe_for_market(market),
                },
            )

    def capture_send_task(name, **kwargs):
        captured["name"] = name
        captured.update(kwargs)
        return SimpleNamespace(id="qlib-daily-id")

    monkeypatch.setattr(quant_daily_tasks, "QuantDailyPipeline", Pipeline)
    monkeypatch.setattr(quant_daily_tasks.celery_app, "send_task", capture_send_task)
    monkeypatch.setattr(quant_daily_tasks, "get_current_task_id", lambda: "parent-task-id")

    result = quant_daily_tasks._dispatch(market)

    assert result["market"] == market
    assert result["universe"] == universe
    assert captured["name"] == "qlib.daily.predict"
    assert captured["queue"] == "qlib"
    assert captured["kwargs"]["cross_section"]["model_key"] == "cross_section_lgbm"
    assert captured["link"].task == "quant.daily.finalize"
    assert captured["link"].kwargs["context"]["lifecycle_task_id"] == "parent-task-id"
    assert captured["link"].kwargs["_skip_task_record"] is True
    assert captured["headers"] == {"_skip_task_record": True}
    assert "_skip_task_record" not in captured["kwargs"]
    assert captured["link"].options["queue"] == "analysis"
    errbacks = captured["link_error"]
    assert errbacks.task == "quant.daily.failed" or (
        isinstance(errbacks, (list, tuple)) and errbacks[0].task == "quant.daily.failed"
    )


def test_quant_errbacks_use_celery_legacy_task_id_signature() -> None:
    """Celery schedules one-argument errbacks with the failed task id.

    Two or more positional parameters make Celery invoke an errback inline as
    ``(request, exc, traceback)``, which conflicts with our pre-bound context.
    """
    from finance_analysis.tasks.celery.jobs.quant_training.tasks import fail_quant_model

    assert not arity_greater(quant_daily_tasks.fail_quant_daily.__header__, 1)
    assert not arity_greater(fail_quant_model.__header__, 1)


def test_quant_daily_final_status_records_partial_coverage(monkeypatch) -> None:
    from finance_analysis.tasks import quant_lifecycle

    lifecycle = MagicMock()
    monkeypatch.setattr(quant_lifecycle, "get_task_lifecycle_service", lambda: lifecycle)
    context = {"market": "CN", "lifecycle_task_id": "parent-task-id"}
    result = {
        "status": "ready",
        "warnings": ["行情覆盖 234/302"],
        "coverage": {"skipped_members": 68},
    }

    quant_lifecycle.mark_final_status(context, result=result)

    lifecycle.mark_completed.assert_called_once()
    call = lifecycle.mark_completed.call_args.kwargs
    assert call["task_id"] == "parent-task-id"
    assert call["metadata"].task_type == "scheduled_quant_daily_cn"
    assert call["result"] == result
    assert "已跳过部分缺失行情标的" in call["message"]


def test_cn_missing_production_model_never_falls_back_to_us():
    repository = MagicMock()
    repository.production_model.return_value = None
    pipeline = QuantDailyPipeline(
        repository=repository,
        exporter=MagicMock(),
        symbol_repository=MagicMock(),
    )

    with pytest.raises(ModelNotPublishedError, match="CN cross_section_lgbm"):
        pipeline._production_model("CN", "cross_section_lgbm")

    repository.production_model.assert_called_once_with("CN", "cross_section_lgbm")
