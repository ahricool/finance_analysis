# -*- coding: utf-8 -*-
"""Tests for notification route channel parsing."""

from finance_analysis.notification.routing import ROUTABLE_NOTIFICATION_CHANNELS, split_notification_route_channels


def test_telegram_is_routable_notification_channel() -> None:
    valid, invalid = split_notification_route_channels(["telegram", "not-a-channel"])

    assert "telegram" in ROUTABLE_NOTIFICATION_CHANNELS
    assert valid == ["telegram"]
    assert invalid == ["not-a-channel"]


def test_removed_channels_are_not_routable() -> None:
    valid, invalid = split_notification_route_channels(["wechat", "feishu", "discord"])

    assert valid == []
    assert set(invalid) == {"wechat", "feishu", "discord"}


def test_runtime_rejects_legacy_group(monkeypatch):
    from finance_analysis.notification.config import FA_TELEGRAM_GROUP, get_notification_config

    try:
        for configured, expected in [("old-chat", None), (FA_TELEGRAM_GROUP, FA_TELEGRAM_GROUP)]:
            monkeypatch.setenv("TELEGRAM_CHAT_ID", configured)
            get_notification_config.cache_clear()
            assert get_notification_config().telegram_chat_id == expected
    finally:
        get_notification_config.cache_clear()
