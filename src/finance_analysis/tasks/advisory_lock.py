"""PostgreSQL advisory locks for the small set of mutex-protected Celery jobs."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from sqlalchemy import text

from finance_analysis.database.session import DatabaseManager

logger = logging.getLogger(__name__)

# Fixed two-key namespace. The first key groups finance-analysis task mutexes;
# the second key is a readable, stable enum value. Never derive these with
# Python hash(), whose output changes between interpreter processes.
TASK_MUTEX_NAMESPACE = 20_260_831


class TaskAdvisoryLockId(IntEnum):
    CN_DAILY_MARKET_DATA_SYNC = 1
    US_DAILY_MARKET_DATA_SYNC = 2
    # Value 5 belonged to retired stock analysis; do not reuse.
    REFERENCE_DATA_SYNC = 6
    CN_INDUSTRY_STRENGTH = 7
    CN_MARKET_SENTIMENT = 8
    CN_INDUSTRY_STRENGTH_PREVIEW = 9
    CN_DRAGON_TIGER_FLOW = 10
    # Values 11/12 belonged to the retired Trade Engine; do not reuse.
    OPTIONS_INTELLIGENCE = 13
    INDUSTRY_REFERENCE_SYNC = 14
    STOCK_STRATEGIES_CN = 15
    STOCK_STRATEGIES_US = 16
    MARKET_HEATMAP_CN = 17
    MARKET_HEATMAP_US = 18
    # Values 19 and 20 belonged to the per-market Kronos locks.
    CONTRACT_DAILY_SYNC = 21
    DAILY_KRONOS_MPS = 22
    STYLE_RATIOS_CN = 23
    STYLE_RATIOS_US = 24
    BUSINESS_PROFILE_SYNC = 25


@dataclass
class PostgreSQLAdvisoryLock:
    """A session-level advisory lock held by one connection without an open transaction."""

    lock_id: TaskAdvisoryLockId | int
    db_manager: DatabaseManager | None = None
    blocking: bool = False
    connection: Any = None
    acquired: bool = False
    namespace: int = TASK_MUTEX_NAMESPACE

    def acquire(self) -> bool:
        if self.connection is not None:
            raise RuntimeError("Advisory lock instance cannot be acquired twice")
        db = self.db_manager or DatabaseManager.get_instance()
        self.connection = db.connect()
        try:
            function_name = "pg_advisory_lock" if self.blocking else "pg_try_advisory_lock"
            result = self.connection.execute(
                text(f"SELECT {function_name}(:namespace, :lock_id)"),
                {"namespace": self.namespace, "lock_id": int(self.lock_id)},
            )
            value = result.scalar_one()
            self.acquired = True if self.blocking else bool(value)
            # SQLAlchemy autobegins for SELECT. Commit immediately so the
            # session lock remains held without leaving the worker idle in a
            # transaction during the business task.
            self.connection.commit()
            if not self.acquired:
                self.connection.close()
                self.connection = None
            return self.acquired
        except Exception:
            self._invalidate_and_close(self.connection)
            self.connection = None
            raise

    def release(self) -> None:
        connection = self.connection
        self.connection = None
        if connection is None:
            return
        try:
            if self.acquired:
                unlocked = bool(
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:namespace, :lock_id)"),
                        {"namespace": self.namespace, "lock_id": int(self.lock_id)},
                    ).scalar_one()
                )
                connection.commit()
                if not unlocked:
                    logger.warning("PostgreSQL advisory lock was not held at release: lock_id=%s", self.lock_id)
        except Exception:
            self._invalidate_and_close(connection)
            raise
        finally:
            self.acquired = False
            if not connection.closed:
                connection.close()

    @staticmethod
    def _invalidate_and_close(connection: Any) -> None:
        try:
            connection.invalidate()
        except Exception:
            logger.exception("Failed to invalidate advisory-lock connection")
        try:
            connection.close()
        except Exception:
            logger.exception("Failed to close invalidated advisory-lock connection")

    def __enter__(self) -> "PostgreSQLAdvisoryLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        del exc_type, exc, traceback
        self.release()
