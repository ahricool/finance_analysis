"""Business failures close lifecycle without retrying completed side effects."""

import json
from unittest.mock import Mock, patch

import pytest

from finance_analysis.tasks.lifecycle import TaskExecutionStatus, TaskLifecycleMetadata, TaskLifecycleService, track_task
from finance_analysis.tasks.outcomes import (
    earnings_batch_outcome, market_sync_outcome,
    summarize_earnings_result,
)
from finance_analysis.database.repositories.task_record import TaskRecordRepository


@pytest.mark.parametrize("success,failed,status", [(0, 15, "failed"), (13, 2, "partial"), (15, 0, "completed")])
def test_batch_return_is_preserved_without_retry_or_second_notification(tmp_path, monkeypatch, success, failed, status):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    service = Mock()
    business = Mock(return_value={"total_count": 15, "success_count": success, "failed_count": failed})
    run = track_task(task_type="test", task_name="batch", source="celery",
                     outcome_getter=earnings_batch_outcome)(business)
    with patch("finance_analysis.tasks.lifecycle.get_task_lifecycle_service", return_value=service), \
            patch("finance_analysis.tasks.lifecycle._send_task_failure_notification") as notify:
        assert run() == business.return_value
    business.assert_called_once()
    notify.assert_not_called()
    if status == "completed":
        service.mark_completed.assert_called_once()
        service.mark_outcome.assert_not_called()
    else:
        service.mark_completed.assert_not_called()
        assert service.mark_outcome.call_args.kwargs["outcome"].status.value == status
        assert service.mark_outcome.call_args.kwargs["result"] is business.return_value


def test_earnings_full_counts_survive_detail_truncation():
    results = [{"status": "success", "event_id": i} for i in range(45)]
    results += [{"status": "failed", "event_id": i} for i in range(45, 50)]
    result = summarize_earnings_result({"stage": "daily", "results": results})
    outcome = earnings_batch_outcome(result)
    repository = Mock()
    service = TaskLifecycleService(repository=repository)
    service.mark_outcome(task_id="full-batch", metadata=TaskLifecycleMetadata("earnings", "earnings", "celery"),
                         outcome=outcome, result=result)
    stored = repository.update_status.call_args.kwargs
    summary = json.loads(stored["result"])
    assert summary["total_count"] == 50
    assert summary["failed_count"] == 5
    assert summary["status_counts"] == {"success": 45, "failed": 5}
    assert stored["status"] == "partial"
    assert stored["finished_at"] is not None
    assert stored["progress"] == 100
    assert not TaskRecordRepository._can_apply_status("partial", "pending")
    assert not TaskRecordRepository._can_apply_status("partial", "processing")


def test_expected_earnings_skips_and_market_fallbacks_are_not_failures():
    result = summarize_earnings_result({"results": [{"status": s} for s in ["frozen", "ineligible", "deferred"]]})
    assert earnings_batch_outcome(result) is None
    assert market_sync_outcome({"sync_status": "success", "fallback_reasons": ["provider unavailable"]}) is None
    outcome = market_sync_outcome({"sync_status": "partial", "partial_symbols": 5, "failed_symbols": 0})
    assert outcome.status == TaskExecutionStatus.PARTIAL


def test_final_earnings_nontrading_day_is_an_expected_skip(monkeypatch):
    from finance_analysis.tasks.celery.jobs.earnings_outlook import tasks
    from finance_analysis.tasks.lifecycle import TaskSkipped
    monkeypatch.setattr(tasks, "EarningsOutlookService", lambda: Mock(
        run=Mock(return_value={"status": "skipped", "reason": "非美股交易日"})))
    with pytest.raises(TaskSkipped, match="非美股交易日"):
        tasks._run_outlook("final")


@pytest.mark.parametrize("failed,error", [
    (39, "e" * 1000),
    (54, "e" * 1000),
    (39, '\"\\\n' * 4000),
    (39, "错误🙂" * 2000),
], ids=["39-long-errors", "54-long-errors", "json-escapes", "unicode"])
def test_long_earnings_errors_keep_full_counts_and_bounded_json(failed, error):
    from finance_analysis.tasks.lifecycle import MAX_RESULT_CHARS
    items = [{"status": "failed", "event_id": i, "error": error, "api_key": "private-value"}
             for i in range(failed)]
    items.append({"status": "success", "event_id": failed})
    result = summarize_earnings_result({"stage": "daily", "results": items})
    repository = Mock()
    service = TaskLifecycleService(repository=repository)
    service.mark_outcome(task_id="long-errors", metadata=TaskLifecycleMetadata("earnings", "earnings", "celery"),
                         outcome=earnings_batch_outcome(result), result=result)
    stored = repository.update_status.call_args.kwargs
    text = stored["result"]
    summary = json.loads(text)
    assert summary["total_count"] == failed + 1
    assert summary["failed_count"] == failed
    assert summary["status_counts"] == {"failed": failed, "success": 1}
    assert summary["stage"] == "daily"
    assert stored["status"] == "partial"
    assert len(text) <= MAX_RESULT_CHARS
    assert "preview" not in summary
    assert "private-value" not in text
    assert summary["results"][-1]["truncated"] is True
    retained = summary["results"][:-1]
    assert len(retained) + summary["results"][-1]["remaining_items"] == failed + 1
    assert all(item["api_key"] == "***" for item in retained)
    assert result["results"] is items and len(items) == failed + 1
    assert items[0]["error"] == error  # Only persisted detail is cropped; the Celery return is untouched.


def test_price_review_pending_is_not_reported_as_all_completed():
    from finance_analysis.tasks.outcomes import earnings_review_outcome

    result = summarize_earnings_result({"results": [{"status": "pending"}, {"status": "completed"}]})
    outcome = earnings_review_outcome(result)
    assert outcome.status == TaskExecutionStatus.PARTIAL
    assert "1" in outcome.message
    assert earnings_review_outcome(summarize_earnings_result({"results": [{"status": "completed"}]})) is None


@pytest.mark.parametrize(
    "job,task_name,service_name",
    [
        ("market_sentiment", "run_market_sentiment_cn", "MarketSentimentService"),
        ("dragon_tiger_flow", "run_dragon_tiger_flow_cn", "DragonTigerFlowService"),
        ("reference_data_sync", "sync_reference_data", "ReferenceDataSyncService"),
    ],
)
@pytest.mark.parametrize("trigger", ["scheduler", "manual"])
@pytest.mark.parametrize("partial", [True, False])
def test_research_task_preserves_business_outcome(tmp_path, monkeypatch, job, task_name, service_name, trigger, partial):
    from importlib import import_module
    from finance_analysis.tasks import lifecycle

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    tasks = import_module(f"finance_analysis.tasks.celery.jobs.{job}.tasks")
    tracking = Mock()
    notify = Mock()
    monkeypatch.setattr(lifecycle, "get_task_lifecycle_service", lambda: tracking)
    monkeypatch.setattr(lifecycle, "_send_task_failure_notification", notify)
    monkeypatch.setattr(lifecycle, "PostgreSQLAdvisoryLock", Mock())
    kwargs = {"scheduler_job_id": tasks.DEFINITION.job_id}
    if trigger == "manual":
        kwargs.update(_trigger_source="manual", _triggered_by_uid=7)
    if job == "reference_data_sync":
        result = {
            "sync_status": "partial" if partial else "success",
            "failed_markets": {"US": "unavailable"} if partial else {},
            "failed_universes": {},
            "classification_error": None,
        }
    else:
        monkeypatch.setattr(tasks, "get_market_now", Mock())
        monkeypatch.setattr(tasks, "is_market_open", lambda *_: True)
        monkeypatch.setattr(tasks, "is_market_session_closed", lambda *_: True)
        result = {"status": "completed"}
        if partial:
            kwargs["backfill_days"] = 2
            failure = "partial" if job == "dragon_tiger_flow" else "failed"
            result = {"status": "partial", "days": [{"status": "existing"}, {"status": failure}]}

    business = Mock()
    business.run.return_value = result
    monkeypatch.setattr(tasks, service_name, lambda: business)
    assert getattr(tasks, task_name).run(**kwargs) is result
    business.run.assert_called_once()
    tracking.mark_failed.assert_not_called()
    notify.assert_not_called()
    if partial:
        tracking.mark_completed.assert_not_called()
        tracking.mark_outcome.assert_called_once()
        recorded = tracking.mark_outcome.call_args.kwargs
        assert recorded["outcome"].status == TaskExecutionStatus.PARTIAL
    else:
        tracking.mark_outcome.assert_not_called()
        tracking.mark_completed.assert_called_once()
        recorded = tracking.mark_completed.call_args.kwargs
    assert recorded["result"] is result
    assert recorded["metadata"].trigger_source == trigger
    assert recorded["metadata"].triggered_by_uid == (7 if trigger == "manual" else None)
