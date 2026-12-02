# -*- coding: utf-8 -*-
"""Tests for read-only notification diagnostics."""

import unittest

from finance_analysis.notification.config import NotificationConfig
from finance_analysis.notification.service import NotificationChannel
from finance_analysis.notification.diagnostics import (
    CHANNEL_SPECS,
    KEY_SPECS,
    NotificationDiagnosticResult,
    P3_ROUTE_ENV_KEYS,
    P4_NOISE_ENV_KEYS,
    format_notification_diagnostics,
    run_notification_diagnostics,
)


def _config(**overrides) -> NotificationConfig:
    return NotificationConfig(**overrides)


class NotificationDiagnosticsTestCase(unittest.TestCase):
    def test_channel_specs_cover_all_non_unknown_enum_channels(self):
        spec_channels = {spec.channel for spec in CHANNEL_SPECS}
        expected = {
            channel.value
            for channel in NotificationChannel
        }

        self.assertTrue(expected.issubset(spec_channels))
        self.assertEqual(spec_channels, {"telegram"})

    def test_key_specs_include_minimal_and_advanced_keys(self):
        key_tiers = {(spec.key, spec.tier) for spec in KEY_SPECS}

        self.assertIn(("TELEGRAM_BOT_TOKEN", "minimal"), key_tiers)
        for key in P3_ROUTE_ENV_KEYS:
            self.assertIn((key, "advanced"), key_tiers)
        for key in P4_NOISE_ENV_KEYS:
            self.assertIn((key, "advanced"), key_tiers)

    def test_empty_config_reports_no_channels_as_error(self):
        result = run_notification_diagnostics(_config())

        self.assertIsInstance(result, NotificationDiagnosticResult)
        self.assertEqual(result.configured_channels, ())
        self.assertFalse(result.ok)
        self.assertIn("no_channels_configured", {item.code for item in result.errors})

        output = format_notification_diagnostics(result)
        self.assertIn("已配置渠道: 0 个", output)
        self.assertIn("0 个通知渠道已配置", output)

    def test_partial_config_reports_missing_pair(self):
        result = run_notification_diagnostics(_config(telegram_bot_token="TOKEN"))

        self.assertFalse(result.ok)
        self.assertIn("TELEGRAM_CHAT_ID", {item.key for item in result.errors})




if __name__ == "__main__":
    unittest.main()
