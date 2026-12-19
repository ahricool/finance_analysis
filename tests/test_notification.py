"""Notification routing and persistence with an offline Telegram transport."""

from unittest.mock import Mock

import pytest
import requests

from finance_analysis.notification.config import NotificationConfig
from finance_analysis.notification.noise_control import reset_notification_noise_state
from finance_analysis.notification.service import NotificationChannel, NotificationService


@pytest.fixture
def delivery(monkeypatch):
    reset_notification_noise_state()
    persist = Mock(return_value=17)
    post = Mock(spec=requests.post)
    monkeypatch.setattr(NotificationService, "persist", persist)
    monkeypatch.setattr(requests, "post", post)
    yield persist, post
    reset_notification_noise_state()


@pytest.mark.parametrize("config", [
    NotificationConfig(),
    NotificationConfig(telegram_chat_id="123"),
    NotificationConfig(telegram_bot_token="TOKEN"),
])
def test_incomplete_channel_still_persists_without_pushing(config, delivery):
    persist, post = delivery
    service = NotificationService(config=config)
    assert not service.is_available()
    result = service.send("test content", message_type="research")
    persist.assert_called_once()
    post.assert_not_called()
    assert result.notification_id == 17
    assert not result.push_attempted and not result.push_sent


@pytest.mark.parametrize("ok", [True, False])
def test_telegram_persists_first_and_checks_body_even_on_http_success(delivery, ok):
    persist, post = delivery
    service = NotificationService(config=NotificationConfig(telegram_bot_token="TOKEN", telegram_chat_id="123"))
    assert service.get_available_channels() == [NotificationChannel.TELEGRAM]

    def send(*args, **kwargs):
        persist.assert_called_once()
        response = requests.Response()
        response.status_code = 200
        response.json = Mock(return_value={"ok": ok})
        return response

    post.side_effect = send
    result = service.send("hello telegram", message_type="research")
    assert result.notification_id == 17 and result.push_attempted
    assert result.push_sent is ok
    assert result.channel_results == {"telegram": ok}
    post.assert_called_once()
