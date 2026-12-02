from types import SimpleNamespace
from unittest.mock import Mock

from finance_analysis.holdings_review.notification import push_review


def test_owner_review_uses_group_research_topic():
    notifier = Mock()
    users = SimpleNamespace(get_by_uid=lambda uid: SimpleNamespace(extra={"notification": {"telegram": [
        {"chat_id": "old-private-chat"}
    ]}}))
    push_review(7, 11, "CN", "2026-10-30", "review", users=users, factory=lambda: notifier)
    notifier.push_existing.assert_called_once_with("review", notification_id=11, topic=15, route_type="report",
                                                  dedup_key="holdings-review:7:CN:2026-10-30")
