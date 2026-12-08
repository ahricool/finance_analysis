# -*- coding: utf-8 -*-
"""Tests for the Celery Beat Redis heartbeat health check."""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import patch

from finance_analysis.tasks.celery.schedule import heartbeat


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.last_ttl = None

    def set(self, key, value, ex=None):
        self.store[key] = value
        self.last_ttl = ex

    def get(self, key):
        return self.store.get(key)


def test_write_heartbeat_sets_value_with_ttl():
    client = _FakeRedis()
    assert heartbeat.write_beat_heartbeat(client) is True
    assert heartbeat.HEARTBEAT_KEY in client.store
    assert client.last_ttl == heartbeat.HEARTBEAT_TTL_SECONDS


def test_read_status_active_when_heartbeat_present():
    client = _FakeRedis()
    heartbeat.write_beat_heartbeat(client)
    assert heartbeat.read_beat_status(client) == "active"


def test_read_status_unavailable_when_heartbeat_missing():
    client = _FakeRedis()
    assert heartbeat.read_beat_status(client) == "unavailable"


def test_read_status_unavailable_when_no_client():
    with patch.object(heartbeat, "_redis_client", return_value=None):
        assert heartbeat.read_beat_status() == "unavailable"


def test_fresh_probe_preserves_redis_config_without_loading_database():
    script = """
import sys
from finance_analysis.tasks.celery.schedule.heartbeat import _redis_client
pool = _redis_client().connection_pool
assert pool.connection_kwargs["db"] == 9
assert pool.connection_kwargs["port"] == 6391
assert "pandas" not in sys.modules and "sqlalchemy" not in sys.modules
"""
    env = {**os.environ, "REDIS_URL": "redis://localhost:6391/9"}
    subprocess.run([sys.executable, "-c", script], env=env, check=True)
