# -*- coding: utf-8 -*-
"""Notification-owned configuration and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import logging
from typing import List, Optional

from finance_analysis.notification.noise_control import (
    NOTIFICATION_SEVERITIES,
    is_supported_notification_severity,
    parse_notification_quiet_hours,
    validate_notification_timezone,
)
from finance_analysis.config.env_parsing import env_str


FA_TELEGRAM_GROUP = "-1005667306135"


@dataclass
class NotificationConfig:
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    notification_report_channels: List[str] = field(default_factory=list)
    notification_alert_channels: List[str] = field(default_factory=list)
    notification_system_error_channels: List[str] = field(default_factory=list)
    notification_dedup_ttl_seconds: int = 0
    notification_cooldown_seconds: int = 0
    notification_quiet_hours: str = ""
    notification_timezone: str = ""
    notification_min_severity: str = ""
    notification_daily_digest_enabled: bool = False

    def validate(self) -> list[str]:
        issues: list[str] = []
        if self.notification_quiet_hours:
            try:
                parse_notification_quiet_hours(self.notification_quiet_hours)
            except ValueError as exc:
                issues.append(f"通知静默时段配置无效：{exc}")
        if self.notification_timezone:
            try:
                validate_notification_timezone(self.notification_timezone)
            except ValueError as exc:
                issues.append(f"通知时区配置无效：{exc}")
        if self.notification_min_severity and not is_supported_notification_severity(self.notification_min_severity):
            issues.append(f"通知最低级别配置无效，允许值：{', '.join(NOTIFICATION_SEVERITIES)}")
        return issues


@lru_cache(maxsize=1)
def get_notification_config() -> NotificationConfig:
    chat_id = env_str("TELEGRAM_CHAT_ID")
    if chat_id and chat_id != FA_TELEGRAM_GROUP:
        logging.getLogger(__name__).error("TELEGRAM_CHAT_ID 与 FA 通知群不符，已停用外推")
        chat_id = None
    return NotificationConfig(
        telegram_bot_token=env_str("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=chat_id,
    )
