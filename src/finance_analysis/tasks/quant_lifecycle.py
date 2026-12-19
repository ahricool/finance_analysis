"""Finalize Qlib parent tasks and report abandoned executions without loading Celery jobs."""
from __future__ import annotations

from typing import Any

from finance_analysis.quant.datasets.cleanup import reclaim_inputs
from finance_analysis.tasks.celery.schedule.constants import (
    JOB_QUANT_DAILY_PIPELINE_CN,
    JOB_QUANT_DAILY_PIPELINE_US,
)
from finance_analysis.tasks.lifecycle import TaskLifecycleMetadata, get_task_lifecycle_service


def _lifecycle_metadata(context: dict[str, Any]) -> TaskLifecycleMetadata:
    market = str(context.get("market") or "").upper()
    is_cn = market == "CN"
    return TaskLifecycleMetadata(
        task_type="scheduled_quant_daily_cn" if is_cn else "scheduled_quant_daily_us",
        task_name="A股量化日频流水线" if is_cn else "美股量化日频流水线",
        source="celery_schedule",
        scheduler_job_id=JOB_QUANT_DAILY_PIPELINE_CN if is_cn else JOB_QUANT_DAILY_PIPELINE_US,
    )


def mark_final_status(
    context: dict[str, Any],
    result: dict[str, Any] | None = None,
    error: Exception | None = None,
) -> None:
    task_id = context.get("lifecycle_task_id")
    if not task_id:
        return
    service = get_task_lifecycle_service()
    metadata = _lifecycle_metadata(context)
    if error is not None:
        service.mark_failed(
            task_id=str(task_id),
            metadata=metadata,
            error=error,
            message=str(error)[:200],
        )
        return
    skipped_members = int(((result or {}).get("coverage") or {}).get("skipped_members") or 0)
    service.mark_completed(
        task_id=str(task_id),
        metadata=metadata,
        result=result,
        message="任务完成，已跳过部分缺失行情标的" if skipped_members else "任务执行完成",
    )


def cleanup_inputs(repository=None, inputs=None, *, dry_run=True):
    def abandoned(context):
        mark_final_status(context, error=RuntimeError("任务超过24小时无心跳，已终止"))

    return reclaim_inputs(repository, inputs, dry_run=dry_run, on_abandoned=abandoned)
