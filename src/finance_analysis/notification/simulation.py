"""Persist one public research alert per committed settlement, then deliver outside the trading thread."""

from concurrent.futures import ThreadPoolExecutor
import logging

from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.database.models.notification import Notification
from finance_analysis.notification.service import NotificationService

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="simulation-alert")
logger = logging.getLogger(__name__)


def record(session, title, lines):
    content = "\n".join([title, *lines])
    row = Notification(uid=None, title=title, content=content, message_type="trade",
                       route_type="alert", severity="info")
    session.add(row)
    session.flush()
    return row.id, content, title


def push(message):
    if not message:
        return

    def deliver():
        try:
            ident, content, title = message
            key = f"simulation-fill:{ident}"
            NotificationService().push_existing(content, notification_id=ident, title=title,
                                                topic=TelegramTopic.FILLS,
                                                route_type="alert", dedup_key=key, cooldown_key=key)
        except Exception:
            logger.exception("模拟成交通知外部推送失败")

    try:
        return _pool.submit(deliver)
    except RuntimeError:
        logger.exception("模拟成交通知已写入，进程关闭期间无法提交外部推送")
