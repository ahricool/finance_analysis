"""Independent, per-market closing tasks and user-requested replays."""

from datetime import date

from celery import current_task

from finance_analysis.market_review.trading_calendar import get_market_now
from finance_analysis.style_ratios.service import publish, target
from finance_analysis.tasks.advisory_lock import TaskAdvisoryLockId
from finance_analysis.tasks.celery.app import celery_app
from finance_analysis.tasks.celery.schedule import require_scheduled_task_definition
from finance_analysis.tasks.lifecycle import (
    TaskExecutionStatus,
    TaskOutcome,
    TaskSkipped,
    get_current_task_id,
    get_task_lifecycle_service,
    track_task,
)


class WaitingForClose(RuntimeError):
    """A daily ingestion job may still be finishing."""


RETRY = {
    "autoretry_for": (WaitingForClose, TimeoutError),
    "retry_kwargs": {"max_retries": 2},
    "default_retry_delay": 300,
}


def _progress(index, total):
    if task_id := get_current_task_id():
        get_task_lifecycle_service().mark_progress(
            task_id=task_id, progress=10 + 85 * index // total, message=f"风格比值回放 {index + 1}/{total}"
        )


def _outcome(result):
    if result["failed"]:
        return TaskOutcome(TaskExecutionStatus.PARTIAL, f"风格比值 {result['failed']} 组暂不可用")


def _run(market, key=None, start=None, end=None, private=False, _trigger_source=None, **kwargs):
    scheduled = _trigger_source == "scheduler"
    if scheduled and target(market) != get_market_now(market.lower()).date():
        raise TaskSkipped("非收盘交易日")
    result = publish(
        market,
        key,
        manual=not scheduled,
        private=private,
        progress=_progress,
        start=date.fromisoformat(start) if start else None,
        until=date.fromisoformat(end) if end else None,
    )
    if (
        scheduled
        and result["failed"]
        and current_task
        and current_task.request.retries < RETRY["retry_kwargs"]["max_retries"]
    ):
        raise WaitingForClose("部分组合缺少正式收盘数据，等待日线维护")
    return result


CN = require_scheduled_task_definition("style_ratios_cn")


@celery_app.task(name=CN.celery_task_name, **RETRY)
@track_task(
    task_type=CN.task_type,
    task_name=CN.name,
    source="celery",
    trigger_source="scheduler",
    scheduler_job_id=CN.job_id,
    advisory_lock_id=TaskAdvisoryLockId.STYLE_RATIOS_CN,
    advisory_lock_blocking=True,
    outcome_getter=_outcome,
    notify_on_failure=False,
)
def run_cn(**kwargs):
    return _run("CN", **kwargs)


US = require_scheduled_task_definition("style_ratios_us")


@celery_app.task(name=US.celery_task_name, **RETRY)
@track_task(
    task_type=US.task_type,
    task_name=US.name,
    source="celery",
    trigger_source="scheduler",
    scheduler_job_id=US.job_id,
    advisory_lock_id=TaskAdvisoryLockId.STYLE_RATIOS_US,
    advisory_lock_blocking=True,
    outcome_getter=_outcome,
    notify_on_failure=False,
)
def run_us(**kwargs):
    return _run("US", **kwargs)
