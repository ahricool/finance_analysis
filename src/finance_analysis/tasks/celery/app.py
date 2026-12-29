# -*- coding: utf-8 -*-
"""Celery application factory and shared instance."""

from __future__ import annotations

import logging
import uuid
from contextlib import AbstractContextManager
from typing import Any, Dict, Optional

from celery import Celery, states
from celery.signals import (
    beat_init,
    before_task_publish,
    setup_logging as celery_setup_logging,
    task_failure,
    task_postrun,
    task_prerun,
    task_revoked,
    worker_process_init,
)

from finance_analysis.config import load_env
from finance_analysis.database.config import get_database_config
from finance_analysis.core.logging import ensure_backend_logging, task_logging_context
from finance_analysis.core.paths import ensure_data_directories
from finance_analysis.tasks.celery.jobs import TASK_MODULES
from finance_analysis.tasks.celery.metadata import get_on_demand_task_metadata
from finance_analysis.tasks.celery.schedule import (
    QUEUE_DEFAULT,
    build_beat_schedule,
    build_task_routes,
    get_definition_by_task_name,
)
from finance_analysis.tasks.lifecycle import TaskLifecycleMetadata, get_task_lifecycle_service, is_tracked_callable

CELERY_APP_NAME = "finance_analysis"
logger = logging.getLogger(__name__)
_TASK_LOG_CONTEXTS: Dict[str, AbstractContextManager[logging.Logger]] = {}


def configure_celery_logging() -> None:
    """Configure Celery process logging without relying on the CLI --loglevel flag."""
    ensure_data_directories()
    ensure_backend_logging(service="celery", log_prefix="celery")


@celery_setup_logging.connect
def _on_celery_setup_logging(**_: Any) -> None:
    configure_celery_logging()


@worker_process_init.connect
def _on_worker_process_init(**_: Any) -> None:
    configure_celery_logging()


def _resolve_celery_task_id(task_id: Optional[str], task: Any = None) -> str:
    if task_id:
        return str(task_id)
    request = getattr(task, "request", None)
    request_id = getattr(request, "id", None)
    if request_id:
        return str(request_id)
    return uuid.uuid4().hex


@task_prerun.connect
def _start_task_file_logging(task_id: str, task: Any, **_: Any) -> None:
    if is_tracked_callable(task):
        return
    task_name = getattr(task, "name", None) or "celery_task"
    resolved_task_id = _resolve_celery_task_id(task_id, task)
    context = task_logging_context(task_name, task_id=resolved_task_id, celery=True)
    context.__enter__()
    _TASK_LOG_CONTEXTS[resolved_task_id] = context
    logger.info("Celery task started: task_id=%s task_name=%s", resolved_task_id, task_name)


@task_postrun.connect
def _stop_task_file_logging(task_id: str, task: Any, state: str, **_: Any) -> None:
    if is_tracked_callable(task):
        # Task.retry raises Reject on publish failure, bypassing Celery's task_failure signal.
        if state == states.REJECTED and (retry := getattr(task.request, "_finance_retry", None)):
            get_task_lifecycle_service().mark_retry_rejected(task_id, *retry)
        return
    task_name = getattr(task, "name", None) or "celery_task"
    resolved_task_id = _resolve_celery_task_id(task_id, task)
    logger.info("Celery task finished: task_id=%s task_name=%s state=%s", resolved_task_id, task_name, state)
    context = _TASK_LOG_CONTEXTS.pop(resolved_task_id, None)
    if context is not None:
        context.__exit__(None, None, None)


@task_failure.connect
def _log_task_failure(task_id: str, exception: BaseException, sender: Any, **_: Any) -> None:
    task_name = getattr(sender, "name", None) or "celery_task"
    resolved_task_id = _resolve_celery_task_id(task_id, sender)
    logger.exception(
        "Celery task failed: task_id=%s task_name=%s exception=%r",
        resolved_task_id,
        task_name,
        exception,
        exc_info=(type(exception), exception, exception.__traceback__),
    )


@before_task_publish.connect
def _create_pending_task_record(
    sender: Optional[str] = None,
    headers: Optional[Dict[str, Any]] = None,
    body: Any = None,
    **_: Any,
) -> None:
    headers = headers or {}
    task_id = str(headers.get("id") or uuid.uuid4().hex)
    task_name = str(sender or headers.get("task") or "celery_task")
    payload = _extract_publish_payload(body)
    kwargs = payload.get("kwargs") if isinstance(payload, dict) else {}
    if not isinstance(kwargs, dict):
        kwargs = {}
    if headers.get("_skip_task_record") or kwargs.get("_skip_task_record"):
        return

    definition = get_definition_by_task_name(task_name)
    if definition is not None:
        # Beat (or a manual submission) is publishing a registered periodic task;
        # seed the pending TaskRecord with the stable job_id and scheduler metadata
        # so the single record matches what the worker's ``track_task`` writes.
        get_task_lifecycle_service().create_pending(
            task_id=task_id,
            metadata=TaskLifecycleMetadata(
                task_type=definition.task_type,
                task_name=definition.name,
                uid=_safe_int(kwargs.get("owner_uid")),
                source="celery",
                trigger_source=str(kwargs.get("_trigger_source") or "scheduler"),
                triggered_by_uid=_safe_int(kwargs.get("_triggered_by_uid")),
                scheduler_job_id=str(kwargs.get("scheduler_job_id") or definition.job_id),
            ),
            payload=payload,
            message="任务已加入队列",
            retry_count=_safe_int(headers.get("retries")) or 0,
        )
        return

    task_metadata = get_on_demand_task_metadata(task_name)
    inferred_task_type = task_metadata.task_type if task_metadata is not None else task_name
    inferred_task_name = task_metadata.display_name if task_metadata is not None else task_name
    inferred_source = task_metadata.source if task_metadata is not None else "celery"
    get_task_lifecycle_service().create_pending(
        task_id=task_id,
        metadata=TaskLifecycleMetadata(
            task_type=str(kwargs.get("task_type") or inferred_task_type),
            task_name=inferred_task_name,
            source=str(kwargs.get("source") or inferred_source),
            uid=_safe_int(kwargs.get("owner_uid")),
        ),
        payload=payload,
        message="任务已加入队列",
        retry_count=_safe_int(headers.get("retries")) or 0,
    )


@task_revoked.connect
def _cancel_expired_task_record(request: Any = None, expired: bool = False, **_: Any) -> None:
    # This signal runs in the worker parent before the task wrapper is entered.
    # Use only the delivery's own ID, never a linked callback's parent/root ID.
    if not expired or not getattr(request, "id", None):
        return
    headers = getattr(request, "headers", None) or {}
    kwargs = getattr(request, "kwargs", None) or {}
    if headers.get("_skip_task_record") or kwargs.get("_skip_task_record"):
        return
    get_task_lifecycle_service().mark_expired(
        task_id=str(request.id), retry_count=_safe_int(getattr(request, "retries", 0)) or 0
    )


@beat_init.connect
def _on_beat_init(**_: Any) -> None:
    """Start the Redis heartbeat writer when the Beat process boots."""
    from finance_analysis.tasks.celery.schedule.heartbeat import start_beat_heartbeat

    configure_celery_logging()
    start_beat_heartbeat()


def _extract_publish_payload(body: Any) -> Dict[str, Any]:
    if isinstance(body, (list, tuple)) and len(body) >= 2:
        return {"args": body[0], "kwargs": body[1]}
    if isinstance(body, dict):
        return body
    return {"body": repr(body)}


def _safe_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def create_celery_app() -> Celery:
    """Build a Celery app using the project Redis URL as broker and result backend."""
    load_env()
    config = get_database_config()
    app = Celery(
        CELERY_APP_NAME,
        broker=config.redis_url,
        backend=config.redis_url,
        include=list(TASK_MODULES),
    )
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="Asia/Shanghai",
        enable_utc=True,
        task_track_started=True,
        # Truly disable broker prefetch (Celery 5.5+): the worker reserves at most
        # one message at a time and never hoards future-scheduled deliveries.
        worker_disable_prefetch=True,
        # Queue topology — a single worker still consumes all of these.
        task_default_queue=QUEUE_DEFAULT,
        task_routes=build_task_routes(),
        # Beat schedule and per-task timezones come straight from the registry.
        beat_schedule=build_beat_schedule(),
    )
    return app


celery_app = create_celery_app()
