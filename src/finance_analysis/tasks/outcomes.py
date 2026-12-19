"""Business outcomes for explicitly opted-in batch/report task adapters."""

from collections import Counter
from typing import Any

from finance_analysis.tasks.lifecycle import TaskExecutionStatus, TaskOutcome


def summarize_earnings_result(result: dict[str, Any]) -> dict[str, Any]:
    # Keep counters ahead of details, including the top-level item limit.
    counts = Counter(item["status"] for item in result["results"])
    aggregates = {
        "total_count": len(result["results"]),
        "failed_count": counts["failed"],
        "status_counts": dict(counts),
    }
    return aggregates | result | aggregates


def earnings_batch_outcome(result: dict[str, Any]) -> TaskOutcome | None:
    failed = result["failed_count"]
    if not failed:
        return None
    status = TaskExecutionStatus.FAILED if failed == result["total_count"] else TaskExecutionStatus.PARTIAL
    return TaskOutcome(status, f"财报处理失败 {failed}/{result['total_count']}；详见事件状态和任务日志")


def earnings_review_outcome(result: dict[str, Any]) -> TaskOutcome | None:
    failed = earnings_batch_outcome(result)
    if failed:
        return failed
    pending = result["status_counts"].get("pending", 0)
    if pending:
        return TaskOutcome(TaskExecutionStatus.PARTIAL, f"首日股价待更新 {pending} 项；等待收盘或数据库日线")
    return None


def market_sync_outcome(result: dict[str, Any]) -> TaskOutcome | None:
    if result["sync_status"] != "partial":
        return None
    if result.get("kronos_forecast_dispatch_failed"):
        return TaskOutcome(TaskExecutionStatus.PARTIAL, "日线同步已结束，Kronos 日 K 预测入队失败")
    return TaskOutcome(TaskExecutionStatus.PARTIAL,
                       f"日线同步部分失败：partial={result['partial_symbols']}, failed={result['failed_symbols']}")


def backfill_outcome(result: dict[str, Any]) -> TaskOutcome | None:
    if result.get("status") != "partial":
        return None
    counts = Counter(day["status"] for day in result["days"])
    return TaskOutcome(
        TaskExecutionStatus.PARTIAL,
        f"补数共 {len(result['days'])} 个交易日，其中 {counts['failed']} 日失败，{counts['partial']} 日部分完成",
    )


def reference_sync_outcome(result: dict[str, Any]) -> TaskOutcome | None:
    if result.get("sync_status") != "partial":
        return None
    return TaskOutcome(
        TaskExecutionStatus.PARTIAL,
        f"主数据同步部分失败，涉及 {len(result['failed_markets'])} 个市场、"
        f"{len(result['failed_universes'])} 个证券池" + ("及美股分类" if result.get("classification_error") else ""),
    )
