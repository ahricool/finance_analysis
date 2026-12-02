"""Deliver private reviews only to their owner's configured recipients."""

from finance_analysis.database.repositories.user import UserRepository
from finance_analysis.notification.private import push_private
from finance_analysis.notification.service import NotificationService


def push_review(uid, notification_id, market, day, markdown, *, users=None, factory=NotificationService):
    user = (users or UserRepository()).get_by_uid(uid)
    if user is None:
        return
    push_private(user, notification_id, markdown, route="report",
                 key=f"holdings-review:{uid}:{market}:{day}", factory=factory)
