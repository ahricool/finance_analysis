from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from celery.app.task import Context
from celery.signals import task_revoked
from sqlalchemy.orm import sessionmaker

from finance_analysis.core.time import utc_now
from finance_analysis.database.models.task import TaskRecord
from finance_analysis.database.repositories.task_record import TaskRecordRepository
from finance_analysis.tasks.celery.app import celery_app
from finance_analysis.tasks.celery.schedule import get_scheduled_task_definition
from finance_analysis.tasks.lifecycle import TaskLifecycleService
from finance_analysis.tasks.service import (
    ManualRunParameterError,
    ScheduledTaskService,
    ScheduledTaskNotFoundError,
    SchedulerUnavailableError,
    TaskQueryService,
    _default_task_submitter,
)


class _RecordingSubmitter:
    """Capture manual Celery submissions instead of touching a broker."""

    def __init__(self, *, fail: bool = False):
        self.calls = []
        self.fail = fail

    def __call__(self, definition, *, task_id, triggered_by_uid, task_kwargs=None):
        self.calls.append(
            {
                "definition": definition,
                "task_id": task_id,
                "triggered_by_uid": triggered_by_uid,
                "task_kwargs": task_kwargs or {},
            }
        )
        if self.fail:
            raise RuntimeError("broker unavailable")


class _FakeTaskRepo:
    ACTIVE_STATUSES = ("pending", "processing", "retrying")

    def __init__(self, records=None):
        self.records = list(records or [])
        self.updated = []

    def get_latest_by_scheduler_job_ids(self, job_ids):
        result = {}
        for job_id in job_ids:
            matching = [record for record in self.records if record.scheduler_job_id == job_id]
            if matching:
                result[job_id] = sorted(matching, key=lambda record: record.created_at, reverse=True)[0]
        return result

    def ensure_record(self, **kwargs):
        record = SimpleNamespace(
            id=len(self.records) + 1,
            result=None,
            error=None,
            task_log=None,
            parent_task_id=None,
            retry_count=0,
            created_at=utc_now(),
            started_at=None,
            finished_at=None,
            updated_at=utc_now(),
            **kwargs,
        )
        self.records.append(record)
        return record

    def update_status(self, **kwargs):
        self.updated.append(kwargs)

    def list_tasks(self, *, limit=20, offset=0, statuses=None, uid=None, **filters):
        rows = self._filtered(statuses=statuses, uid=uid, **filters)
        return rows[offset : offset + limit]

    def count_tasks(self, *, statuses=None, uid=None, **filters):
        return len(self._filtered(statuses=statuses, uid=uid, **filters))

    def count_by_status(self, *, uid=None, **filters):
        counts = {}
        for record in self._filtered(uid=uid, **filters):
            counts[record.status] = counts.get(record.status, 0) + 1
        return counts

    def get_by_task_id(self, task_id):
        for record in self.records:
            if record.task_id == task_id:
                return record
        return None

    def _filtered(self, *, statuses=None, uid=None, **_):
        rows = list(self.records)
        if statuses:
            status_set = set(statuses)
            rows = [record for record in rows if record.status in status_set]
        if uid is not None:
            rows = [record for record in rows if record.uid == uid]
        return sorted(rows, key=lambda record: record.created_at, reverse=True)


def _record(task_id, *, uid, status="completed", scheduler_job_id=None, payload=None, error=None):
    return SimpleNamespace(
        id=1,
        task_id=task_id,
        task_type="unit",
        task_name="Unit Task",
        uid=uid,
        source="celery" if scheduler_job_id else "celery_manual",
        trigger_source="scheduler" if scheduler_job_id else "api",
        triggered_by_uid=None,
        status=status,
        progress=100,
        message="done",
        payload=payload,
        result='{"ok": true}',
        error=error,
        task_log="internal/task.log",
        parent_task_id=None,
        retry_count=0,
        scheduler_job_id=scheduler_job_id,
        created_at=utc_now(),
        started_at=utc_now(),
        finished_at=utc_now(),
        updated_at=utc_now(),
    )


@pytest.fixture
def task_repository():
    engine = sa.create_engine("sqlite://")
    try:
        TaskRecord.__table__.create(engine)
        sessions = sessionmaker(engine)
        yield TaskRecordRepository(SimpleNamespace(get_session=sessions, session_scope=sessions.begin))
    finally:
        engine.dispose()


def test_latest_scheduled_tasks_load_only_the_newest_row_per_job(task_repository):
    now = utc_now()
    with task_repository.db.session_scope() as session:
        for task_id, job_id, stamp in (
            ("first", "a", now), ("second", "a", now), ("old", "a", now - timedelta(days=1)),
            ("other", "b", now), ("unrelated", "c", now),
        ):
            session.add(TaskRecord(task_id=task_id, scheduler_job_id=job_id, created_at=stamp,
                                   task_type="unit", source="celery", status="completed"))
    loaded = []
    sa.event.listen(task_repository.db.get_session, "loaded_as_persistent", lambda _, row: loaded.append(row.task_id))
    latest = task_repository.get_latest_by_scheduler_job_ids(iter(["a", "b", "missing"]))
    assert sorted(loaded) == ["other", "second"]
    assert {key: row.task_id for key, row in latest.items()} == {"a": "second", "b": "other"}


def test_expired_celery_delivery_cancels_only_an_unstarted_pending_task(task_repository):
    for task_id, status in (
        ("expired", "pending"), ("manual", "pending"), ("parent", "pending"),
        ("processing", "processing"), ("done", "completed"), ("retry", "pending"),
    ):
        task_repository.ensure_record(task_id=task_id, source="celery", task_type="unit", status=status)

    lifecycle = TaskLifecycleService(task_repository)
    with patch("finance_analysis.tasks.celery.app.get_task_lifecycle_service", return_value=lifecycle):
        def revoke(task_id, *, expired=True, **context):
            task_revoked.send(sender=celery_app, request=Context(id=task_id, **context), expired=expired)

        revoke("expired")
        finished_at = task_repository.get_by_task_id("expired").finished_at
        revoke("expired")
        revoke("manual", expired=False)
        revoke("processing")
        revoke("done")
        revoke("retry", retries=1)
        revoke("parent", headers={"_skip_task_record": True})
        revoke("parent", kwargs={"_skip_task_record": True})
        revoke("missing", parent_id="parent")

    row = task_repository.get_by_task_id("expired")
    assert row.status == "cancelled" and row.progress == 100 and "过期" in row.message
    assert row.started_at is None and row.finished_at == finished_at and finished_at is not None
    assert task_repository.get_by_task_id("missing") is None
    assert task_repository.get_by_task_id("processing").status == "processing"
    assert task_repository.get_by_task_id("done").status == "completed"
    for task_id in ("manual", "parent", "retry"):
        assert task_repository.get_by_task_id(task_id).status == "pending"


@pytest.mark.parametrize(
    ("failures", "exc_type", "expected_calls", "terminal"),
    [(1, TimeoutError, 2, "completed"), (4, TimeoutError, 4, "failed"), (1, ValueError, 1, "failed")],
)
def test_celery_auto_retry_only_notifies_after_final_failure(task_repository, failures, exc_type, expected_calls, terminal):
    from finance_analysis.tasks.celery.jobs.market_sentiment.tasks import run_market_sentiment_cn

    attempts = []
    task_id = "test-auto-retry"

    def run(*args):
        row = task_repository.get_by_task_id(task_id)
        attempts.append((row.status, row.retry_count, row.finished_at, row.error))
        if len(attempts) <= failures:
            raise exc_type("no data")
        return {"status": "completed"}

    service = TaskLifecycleService(task_repository)
    with (
        patch("finance_analysis.tasks.lifecycle.get_task_lifecycle_service", return_value=service),
        patch("finance_analysis.tasks.lifecycle.PostgreSQLAdvisoryLock"),
        patch("finance_analysis.tasks.lifecycle._send_task_failure_notification") as notify,
        patch("finance_analysis.tasks.celery.jobs.market_sentiment.tasks.MarketSentimentService") as market,
    ):
        market.return_value.run.side_effect = run
        result = run_market_sentiment_cn.apply(
            kwargs={"trade_date": "2026-09-18"}, task_id=task_id, throw=False, ignore_result=True
        )
    assert result.successful() is (terminal == "completed")
    assert attempts == [("processing", attempt, None, None) for attempt in range(expected_calls)]
    final = task_repository.get_by_task_id(task_id)
    assert final.status == terminal and final.finished_at is not None
    assert bool(final.error) == (terminal == "failed")
    assert notify.call_count == int(terminal == "failed")


@pytest.mark.parametrize("delivery", ["before", "published", "started", "completed"])
def test_rejected_autoretry_only_finishes_its_own_attempt(task_repository, delivery):
    from celery.exceptions import Reject

    from finance_analysis.tasks.celery.app import _create_pending_task_record
    from finance_analysis.tasks.celery.jobs.market_sentiment.tasks import run_market_sentiment_cn

    task_id = "rejected-retry"
    service = TaskLifecycleService(task_repository)

    def rejected(**kwargs):
        if delivery != "before":
            _create_pending_task_record(sender=run_market_sentiment_cn.name, headers={"id": task_id, "retries": 1})
        if delivery in ("started", "completed"):
            task_repository.update_status(task_id=task_id, status="processing" if delivery == "started" else "completed",
                                          task_type="unit", source="celery", retry_count=1)
        raise Reject("internal transport error", requeue=False)

    with (
        patch("finance_analysis.tasks.lifecycle.get_task_lifecycle_service", return_value=service),
        patch("finance_analysis.tasks.celery.app.get_task_lifecycle_service", return_value=service),
        patch("finance_analysis.tasks.lifecycle.PostgreSQLAdvisoryLock"),
        patch("finance_analysis.tasks.lifecycle._send_task_failure_notification") as notify,
        patch("finance_analysis.tasks.celery.jobs.market_sentiment.tasks.MarketSentimentService") as market,
        patch.object(run_market_sentiment_cn, "retry", side_effect=rejected),
    ):
        market.return_value.run.side_effect = TimeoutError("no data")
        run_market_sentiment_cn.apply(kwargs={"trade_date": "2026-09-18"}, task_id=task_id,
                                      throw=False, ignore_result=True)
    row = task_repository.get_by_task_id(task_id)
    if delivery in ("before", "published"):
        assert row.status == "failed" and row.finished_at
        assert "未能确认投递" in row.error and "internal transport" not in row.error
        notify.assert_called_once()
        # If only the acknowledgement was lost, the matching later attempt can finish normally.
        resumed = task_repository.update_status(task_id=task_id, status="processing", retry_count=1)
        assert resumed.status == "processing" and not (resumed.finished_at or resumed.result or resumed.error)
        done = task_repository.update_status(task_id=task_id, status="completed", finished_at=utc_now())
        assert done.status == "completed" and done.finished_at and done.error is None
    else:
        assert row.status == ("processing" if delivery == "started" else "completed")
        notify.assert_not_called()


def test_expiry_only_closes_the_matching_waiting_retry(task_repository):
    from finance_analysis.tasks.celery.app import _create_pending_task_record

    service = TaskLifecycleService(task_repository)
    task_id = "test-expired-retry"
    task_repository.update_status(task_id=task_id, status="processing", source="celery", task_type="unit",
                                  started_at=utc_now())
    with patch("finance_analysis.tasks.celery.app.get_task_lifecycle_service", return_value=service):
        _create_pending_task_record(sender="scheduled.market_sentiment_cn", headers={"id": task_id, "retries": 2})
        for count in (0, 1):
            task_revoked.send(sender=celery_app, request=Context(id=task_id, retries=count), expired=True)
        assert task_repository.get_by_task_id(task_id).status == "retrying"
        task_revoked.send(sender=celery_app, request=Context(id=task_id, retries=2), expired=True)
    row = task_repository.get_by_task_id(task_id)
    assert row.status == "cancelled" and row.retry_count == 2 and row.finished_at is not None


def test_scheduled_tasks_include_latest_run_and_next_run_time():
    repo = _FakeTaskRepo([_record("task-1", uid=None, scheduler_job_id="market_structure_us")])
    service = ScheduledTaskService(
        repository=repo,
        beat_status_reader=lambda: "active",
    )

    items = service.list_scheduled_tasks()
    scheduled = next(item for item in items if item["job_id"] == "market_structure_us")

    assert scheduled["name"] == "市场结构 US"
    assert scheduled["scheduler_status"] == "active"
    assert scheduled["next_run_time"]
    assert scheduled["latest_run"]["task_id"] == "task-1"


def test_scheduled_tasks_report_unavailable_when_beat_heartbeat_missing():
    repo = _FakeTaskRepo()
    service = ScheduledTaskService(
        repository=repo,
        beat_status_reader=lambda: "unavailable",
    )

    items = service.list_scheduled_tasks()

    assert items
    assert all(item["scheduler_status"] == "unavailable" for item in items)
    # next_run_time is the planned schedule and is shown regardless of Beat health.
    assert all(item["next_run_time"] for item in items)


def test_manual_run_creates_pending_record_and_submits_via_celery():
    repo = _FakeTaskRepo()
    submitter = _RecordingSubmitter()
    service = ScheduledTaskService(repository=repo, task_submitter=submitter)

    result = service.run_scheduled_task_now(job_id="market_structure_us", triggered_by_uid=7)

    assert result["status"] == "pending"
    assert repo.records[0].trigger_source == "manual"
    assert repo.records[0].triggered_by_uid == 7
    assert repo.records[0].scheduler_job_id == "market_structure_us"
    assert repo.records[0].source == "celery"
    assert len(submitter.calls) == 1
    assert submitter.calls[0]["task_id"] == result["task_id"]
    assert submitter.calls[0]["triggered_by_uid"] == 7
    assert submitter.calls[0]["definition"].job_id == "market_structure_us"
    assert submitter.calls[0]["task_kwargs"] == {}


def test_task_center_only_lists_the_daily_options_scan():
    submitter = _RecordingSubmitter()
    service = ScheduledTaskService(
        repository=_FakeTaskRepo(), task_submitter=submitter, beat_status_reader=lambda: "active"
    )
    jobs = [item["job_id"] for item in service.list_scheduled_tasks()]
    assert [job for job in jobs if job.startswith("options_intelligence")] == ["options_intelligence_daily"]
    with pytest.raises(ScheduledTaskNotFoundError):
        service.run_scheduled_task_now(job_id="options_intelligence_intraday", triggered_by_uid=7)
    assert not submitter.calls


def test_manual_market_data_run_passes_full_sync_mode_to_celery_and_payload():
    repo = _FakeTaskRepo()
    submitter = _RecordingSubmitter()
    service = ScheduledTaskService(repository=repo, task_submitter=submitter)

    result = service.run_scheduled_task_now(
        job_id="market_data_sync_us",
        triggered_by_uid=7,
        sync_mode="full",
    )

    assert result["sync_mode"] == "full"
    assert submitter.calls[0]["task_kwargs"] == {"sync_mode": "full"}
    assert '"sync_mode": "full"' in repo.records[0].payload


def test_manual_non_sync_task_rejects_sync_mode():
    service = ScheduledTaskService(repository=_FakeTaskRepo(), task_submitter=_RecordingSubmitter())

    with pytest.raises(ManualRunParameterError, match="不支持同步模式参数"):
        service.run_scheduled_task_now(
            job_id="market_structure_us",
            triggered_by_uid=7,
            sync_mode="full",
        )


def test_manual_run_does_not_use_task_status_as_a_mutex():
    active = _record("active-task", uid=None, status="processing", scheduler_job_id="market_structure_us")
    submitter = _RecordingSubmitter()
    service = ScheduledTaskService(repository=_FakeTaskRepo([active]), task_submitter=submitter)

    result = service.run_scheduled_task_now(job_id="market_structure_us", triggered_by_uid=7)

    assert result["status"] == "pending"
    assert len(submitter.calls) == 1


def test_manual_run_marks_record_cancelled_when_submission_fails():
    repo = _FakeTaskRepo()
    service = ScheduledTaskService(repository=repo, task_submitter=_RecordingSubmitter(fail=True))

    with pytest.raises(SchedulerUnavailableError):
        service.run_scheduled_task_now(job_id="market_structure_us", triggered_by_uid=7)

    assert repo.updated
    assert repo.updated[-1]["status"] == "cancelled"


def test_default_manual_submitter_uses_registered_task_for_definition():
    definition = get_scheduled_task_definition("market_structure_us")
    assert definition is not None
    celery_app.loader.import_default_modules()
    celery_task = celery_app.tasks[definition.celery_task_name]

    with patch.object(celery_task, "apply_async") as submit:
        _default_task_submitter(definition, task_id="task-1", triggered_by_uid=7)

    submit.assert_called_once_with(
        task_id="task-1",
        kwargs={
            "scheduler_job_id": definition.job_id,
            "_trigger_source": "manual",
            "_triggered_by_uid": 7,
        },
        queue=definition.queue,
        expires=definition.expires,
    )


def test_task_run_list_scopes_regular_user_and_keeps_admin_unscoped():
    repo = _FakeTaskRepo(
        [
            _record("user-task", uid=10),
            _record("other-task", uid=11),
            _record("system-task", uid=None, scheduler_job_id="market_structure_us"),
        ]
    )
    service = TaskQueryService(repository=repo, db=SimpleNamespace())
    service._load_users = lambda uids: {}

    user_payload = service.list_runs(is_admin=False, current_uid=10, page=1, page_size=20)
    admin_payload = service.list_runs(is_admin=True, current_uid=1, page=1, page_size=20)

    assert [item["task_id"] for item in user_payload["items"]] == ["user-task"]
    assert admin_payload["total"] == 3
    assert admin_payload["statistics"]["completed"] == 3


def test_manual_trigger_user_is_loaded_in_lists_and_scoped_like_detail():
    system = _record("manual", uid=None, scheduler_job_id="market_structure_us")
    owned = _record("owned", uid=10)
    system.triggered_by_uid = owned.triggered_by_uid = 7
    service = TaskQueryService(repository=_FakeTaskRepo([system, owned]), db=SimpleNamespace())
    service._load_users = lambda uids: {uid: {"uid": uid} for uid in uids if uid is not None}

    admin_rows = service.list_runs(is_admin=True, current_uid=7, page=1, page_size=20)["items"]
    assert all(row["triggered_by_user"] == {"uid": 7} for row in admin_rows)
    user_rows = service.list_runs(is_admin=False, current_uid=10, page=1, page_size=20)["items"]
    detail = service.get_run_detail(task_id="owned", is_admin=False, current_uid=10)
    assert len(user_rows) == 1
    for row in [*user_rows, detail]:
        assert row["user"] == {"uid": 10}
        assert row["triggered_by_user"] is None
        assert row["triggered_by_uid"] is None


def test_task_detail_hides_sensitive_fields_for_regular_user():
    record = _record("user-task", uid=10, payload='{"secret": "***"}', error="Traceback\nValueError: bad token")
    service = TaskQueryService(repository=_FakeTaskRepo([record]), db=SimpleNamespace())
    service._load_users = lambda uids: {}

    user_detail = service.get_run_detail(task_id="user-task", is_admin=False, current_uid=10)
    admin_detail = service.get_run_detail(task_id="user-task", is_admin=True, current_uid=1)

    assert user_detail["payload"] is None
    assert user_detail["task_log"] is None
    assert user_detail["error"] == "ValueError: bad token"
    assert admin_detail["payload"] == {"secret": "***"}
    assert admin_detail["task_log"] == "internal/task.log"


def test_regular_user_cannot_read_other_user_detail():
    service = TaskQueryService(repository=_FakeTaskRepo([_record("other-task", uid=11)]), db=SimpleNamespace())

    assert service.get_run_detail(task_id="other-task", is_admin=False, current_uid=10) is None


@pytest.mark.parametrize("is_admin", [True, False])
def test_long_batch_counts_remain_structured_in_task_detail(is_admin):
    from finance_analysis.tasks.lifecycle import _json_summary, MAX_RESULT_CHARS
    from finance_analysis.tasks.outcomes import summarize_earnings_result
    from finance_analysis.interfaces.api.v1.schemas.tasks import TaskRunDetail

    items = [{"status": "failed", "event_id": i, "error": "e" * 1000} for i in range(39)]
    items.append({"status": "success", "event_id": 39})
    record = _record("long-batch", uid=10, status="partial")
    record.result = _json_summary(summarize_earnings_result({"stage": "daily", "results": items}),
                                  limit=MAX_RESULT_CHARS)
    service = TaskQueryService(repository=_FakeTaskRepo([record]), db=SimpleNamespace())
    service._load_users = lambda uids: {}
    detail = TaskRunDetail.model_validate(service.get_run_detail(
        task_id="long-batch", is_admin=is_admin, current_uid=10))
    assert detail.status == "partial"
    assert detail.result["total_count"] == 40
    assert detail.result["failed_count"] == 39
    assert detail.result["status_counts"] == {"failed": 39, "success": 1}
    assert detail.result["results"][-1]["truncated"] is True
    assert "preview" not in detail.result


def test_retired_scheduled_task_is_hidden_and_cannot_be_submitted():
    from finance_analysis.tasks.service import ScheduledTaskNotFoundError

    record = _record("historical-run", uid=None, scheduler_job_id="analysis_daily")
    repo = _FakeTaskRepo([record])
    submitter = _RecordingSubmitter()
    service = ScheduledTaskService(
        repository=repo, task_submitter=submitter, beat_status_reader=lambda: "active"
    )

    assert all(item["job_id"] != record.scheduler_job_id for item in service.list_scheduled_tasks())
    with pytest.raises(ScheduledTaskNotFoundError, match="analysis_daily"):
        service.run_scheduled_task_now(job_id=record.scheduler_job_id, triggered_by_uid=7)
    assert not submitter.calls
    assert repo.records == [record]
    assert not repo.updated


def test_retired_scheduled_task_history_remains_readable_to_admin():
    record = _record("historical-run", uid=None, scheduler_job_id="analysis_daily")
    record.task_type = "scheduled_daily"
    record.task_name = "每日全量分析"
    service = TaskQueryService(repository=_FakeTaskRepo([record]), db=SimpleNamespace())
    service._load_users = lambda uids: {}

    runs = service.list_runs(is_admin=True, current_uid=1, page=1, page_size=20)
    assert runs["total"] == 1
    assert runs["items"][0]["scheduler_job_id"] == record.scheduler_job_id
    assert runs["items"][0]["task_name"] == record.task_name
    detail = service.get_run_detail(task_id=record.task_id, is_admin=True, current_uid=1)
    assert detail["task_type"] == record.task_type
    assert detail["result"] == {"ok": True}
    assert detail["status"] == "completed"
    assert service.get_run_detail(task_id=record.task_id, is_admin=False, current_uid=1) is None
