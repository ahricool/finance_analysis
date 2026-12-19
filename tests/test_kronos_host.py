"""Exercise LaunchAgent transitions without starting host services or loading a model."""

import importlib.util
import plistlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

SPEC = importlib.util.spec_from_file_location("kronos_host", Path(__file__).parents[1] / "scripts/kronos_host.py")
host = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host)

DOMAIN = "gui/501"
TARGET = f"{DOMAIN}/{host.LABEL}"


@pytest.fixture
def launch_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(host.os, "getuid", lambda: 501)
    monkeypatch.setattr(host.Path, "home", lambda: tmp_path)
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    path = tmp_path / "Library/LaunchAgents" / f"{host.LABEL}.plist"
    path.parent.mkdir(parents=True)
    original = plistlib.dumps({"Label": host.LABEL, "ProgramArguments": ["old-server"]})
    path.write_bytes(original)
    actions = Mock()
    monkeypatch.setattr(host, "run", actions.run)
    monkeypatch.setattr(host, "service_loaded", actions.loaded)
    return actions, path, original


def test_retire_agent_waits_for_unload_then_removes_plist(launch_agent):
    actions, path, _ = launch_agent
    actions.loaded.side_effect = [True, True, False, False]
    host.retire_agent()
    assert not path.exists()
    host.retire_agent()
    actions.run.assert_called_once_with("launchctl", "bootout", TARGET)


def test_unload_timeout_keeps_configuration(launch_agent):
    actions, path, original = launch_agent
    actions.loaded.return_value = True
    with pytest.raises(ValueError, match="超时"):
        host.retire_agent()
    assert path.read_bytes() == original


def test_service_probe_distinguishes_an_absent_service_from_other_errors(monkeypatch):
    command = ("launchctl", "print", TARGET)
    responses = [
        subprocess.CompletedProcess(command, 113, "", f'Could not find service "{host.LABEL}"'),
        subprocess.CompletedProcess(command, 1, "", "Operation not permitted"),
    ]
    monkeypatch.setattr(host.subprocess, "run", Mock(side_effect=responses))
    assert host.service_loaded(TARGET) is False
    with pytest.raises(subprocess.CalledProcessError):
        host.service_loaded(TARGET)
