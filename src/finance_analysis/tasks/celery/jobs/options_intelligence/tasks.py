"""Tracked tasks sharing a single options mutex; holiday/early-close checks happen at execution."""

from finance_analysis.core.time import utc_now
from finance_analysis.options_intelligence.config import get_options_config
from finance_analysis.options_intelligence.service import (  # pragma: allowlist secret
    OptionsIntelligenceService,
    session_context,
    OFFICIAL_BUDGET_SECONDS,
    OFFICIAL_HARD_LIMIT_SECONDS,
)
from finance_analysis.tasks.celery.app import celery_app
from finance_analysis.tasks.celery.schedule import require_scheduled_task_definition
from finance_analysis.tasks.lifecycle import track_task, TaskSkipped, TaskOutcome, TaskExecutionStatus
from finance_analysis.tasks.advisory_lock import TaskAdvisoryLockId

DAILY = require_scheduled_task_definition("options_intelligence_daily")


def scan_outcome(result):
    if not isinstance(result, dict) or "failed_count" not in result:
        return None
    failed, unfinished = result["failed_count"], result["unfinished_count"]
    if failed or unfinished:
        status = TaskExecutionStatus.FAILED if failed == result["total_count"] else TaskExecutionStatus.PARTIAL
        return TaskOutcome(status, f"采集失败 {failed}，未完成 {unfinished}")
    return None


@celery_app.task(
    name=DAILY.celery_task_name, soft_time_limit=OFFICIAL_BUDGET_SECONDS, time_limit=OFFICIAL_HARD_LIMIT_SECONDS
)
@track_task(
    task_type=DAILY.task_type,
    task_name=DAILY.name,
    source="celery",
    trigger_source="scheduler",
    scheduler_job_id=DAILY.job_id,
    advisory_lock_id=TaskAdvisoryLockId.OPTIONS_INTELLIGENCE,
    record_result=True,
    outcome_getter=scan_outcome,
    strip_lifecycle_kwargs=True,
)
def scan_options_daily(**kwargs):
    config = get_options_config()
    if not config.enabled:
        raise TaskSkipped("期权分析已关闭")
    now = utc_now()
    day, current, _, close = session_context(now)
    from finance_analysis.market_review.trading_calendar import get_market_now

    if day != get_market_now("us", now).date() or current != "daily":
        raise TaskSkipped("非对应美股交易时段")
    if (now - close).total_seconds() < 1800:
        raise TaskSkipped("等待盘后数据")
    return OptionsIntelligenceService(config=config).scan(view="official")


@celery_app.task(name="options.request")
@track_task(
    task_type="options_intelligence",
    task_name="期权分析",
    source="celery_manual",
    advisory_lock_id=TaskAdvisoryLockId.OPTIONS_INTELLIGENCE,
    record_result=True,
    outcome_getter=scan_outcome,
    strip_lifecycle_kwargs=True,
)
def options_request(symbol=None, explain=False, view=None, trade_date=None, **kwargs):
    config = get_options_config()
    if not config.enabled:
        raise TaskSkipped("期权分析已关闭")
    if not symbol and not explain and view == "preview" and session_context(utc_now())[1] != "intraday":
        raise TaskSkipped("非对应美股交易时段")
    service = OptionsIntelligenceService(config=config)
    if explain:
        from datetime import date

        return service.explain(symbol, date.fromisoformat(trade_date) if trade_date else None)
    return service.scan([symbol] if symbol else None, view=view)
