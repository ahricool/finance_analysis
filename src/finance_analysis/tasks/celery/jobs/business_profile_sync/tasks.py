"""Scheduled and manual business profile refresh."""

from finance_analysis.tasks.advisory_lock import TaskAdvisoryLockId
from finance_analysis.tasks.celery.app import celery_app
from finance_analysis.tasks.celery.schedule import require_scheduled_task_definition
from finance_analysis.tasks.lifecycle import TaskExecutionStatus, TaskOutcome, track_task

from .service import sync_profiles

DEFINITION = require_scheduled_task_definition("business_profile_sync")


def profile_outcome(result):
    missing = result["attempted"] - result["saved"]
    deferred = result["deferred"]
    if missing or deferred:
        status = TaskExecutionStatus.PARTIAL if result["saved"] else TaskExecutionStatus.FAILED
        return TaskOutcome(status, f"主营业务未取得 {missing} 条，超时延后 {deferred} 条，保留已有数据")
    return None


@celery_app.task(name=DEFINITION.celery_task_name)
@track_task(
    task_type=DEFINITION.task_type,
    task_name=DEFINITION.name,
    source="celery",
    trigger_source="scheduler",
    scheduler_job_id=DEFINITION.job_id,
    record_result=True,
    outcome_getter=profile_outcome,
    strip_lifecycle_kwargs=True,
    advisory_lock_id=TaskAdvisoryLockId.BUSINESS_PROFILE_SYNC,
)
def sync_business_profiles(**_):
    return sync_profiles()
