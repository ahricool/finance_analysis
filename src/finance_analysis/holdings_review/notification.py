"""Deliver private reviews to the research topic."""

from finance_analysis.database.repositories.user import UserRepository
from finance_analysis.notification.routing import TelegramTopic
from finance_analysis.notification.service import NotificationService


def push_review(uid, notification_id, market, day, markdown, *, users=None, factory=NotificationService):
    user = (users or UserRepository()).get_by_uid(uid)
    if user is None:
        return
    factory().push_existing(markdown, notification_id=notification_id, topic=TelegramTopic.RESEARCH,
                            route_type="report", dedup_key=f"holdings-review:{uid}:{market}:{day}")
