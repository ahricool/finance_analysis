"""One SSH command per market task. Only framed daily batches travel on stdin."""

import base64
import json
import shlex
from collections.abc import Sequence
from contextlib import contextmanager
from threading import Timer
from time import monotonic, sleep

import paramiko

from finance_analysis.config import env_str, load_env
from finance_analysis.daily_forecast.models import PROTOCOL, ForecastWindow, Identity, InferenceResult, ObservedBar
from finance_analysis.llm.config import get_llm_config

MAX_FRAME = 1_048_576


def forecast_cli() -> str:
    load_env()
    return (env_str("KRONOS_CLI_PATH") or "").strip()


def forecast_model() -> str:
    return env_str("KRONOS_MODEL") or "small"


def _receive(channel, *, finishing=False) -> bytes:
    deadline = monotonic() + (30 if finishing else 120)
    data = bytearray()
    while monotonic() < deadline:
        # Discard model diagnostics without letting stderr exhaust the SSH window.
        if channel.recv_stderr_ready():
            channel.recv_stderr(65536)
        if channel.recv_ready():
            data.extend(channel.recv(65536))
            if finishing or len(data) > MAX_FRAME:
                raise ValueError("Unexpected or oversized Kronos output")
            if data.endswith(b"\n"):
                return bytes(data)
        elif channel.exit_status_ready() and not channel.recv_stderr_ready():
            status = channel.recv_exit_status()
            if finishing and status == 0:
                return b""
            raise RuntimeError(f"Kronos SSH command exited unexpectedly (status {status})")
        else:
            sleep(0.01)
    raise TimeoutError("Kronos SSH response timed out")


@contextmanager
def inference_session(cli: str, model: str):
    config = get_llm_config()
    if not cli.startswith("/") or not config.cli_ssh_username or not config.cli_ssh_password:
        raise ValueError("Kronos requires an absolute CLI path and LLM_CLI_SSH credentials")
    host, port = config.cli_ssh_host, config.cli_ssh_port
    key = env_str("KRONOS_SSH_HOST_KEY")
    if not key:
        raise ValueError("Missing KRONOS_SSH_HOST_KEY")
    host_key = paramiko.Ed25519Key(data=base64.b64decode(key, validate=True))
    with paramiko.SSHClient() as client:
        client.get_host_keys().add(host if port == 22 else f"[{host}]:{port}", host_key.get_name(), host_key)
        client.connect(
            hostname=host, port=port, username=config.cli_ssh_username, password=config.cli_ssh_password,
            timeout=15, auth_timeout=15, banner_timeout=15, look_for_keys=False, allow_agent=False,
        )
        with client.get_transport().open_session(timeout=15) as channel:
            channel.settimeout(30)
            # Channel.settimeout covers reads/writes, not the exec acknowledgement.
            watchdog = Timer(30, client.close)
            watchdog.start()
            try:
                channel.exec_command("exec " + shlex.quote(cli))
            finally:
                watchdog.cancel()
            identity = Identity.model_validate_json(_receive(channel))
            if identity.model != model:
                raise ValueError("Kronos model mismatch")

            def infer(batch: Sequence[ForecastWindow]) -> InferenceResult:
                payload = {"protocol": PROTOCOL, "interval": "1d", "windows": [w.model_dump() for w in batch]}
                data = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode() + b"\n"
                if len(data) > MAX_FRAME:
                    raise ValueError("Kronos daily batch too large")
                channel.sendall(data)
                result = InferenceResult.model_validate_json(_receive(channel))
                if any(getattr(result, field) != value for field, value in identity):
                    raise ValueError("Kronos identity changed during daily inference")
                return result

            yield infer
            channel.shutdown_write()
            _receive(channel, finishing=True)


def probe() -> Identity:
    """Exercise MPS on a synthetic daily window without touching business data."""
    day_ms = 86_400_000
    bars = [
        ObservedBar(timestamp=(20_000 + i) * day_ms, open=100, high=102, low=99, close=100 + i / 10, volume=100 + i)
        for i in range(15)
    ]
    window = ForecastWindow(symbol="PROBE", timezone="UTC", bars=bars, targets=[bars[-1].timestamp + day_ms])
    with inference_session(forecast_cli(), forecast_model()) as infer:
        result = infer([window])
    prediction, = result.predictions
    if prediction.symbol != window.symbol or [bar.timestamp for bar in prediction.bars] != window.targets:
        raise ValueError("Unexpected Kronos probe response")
    return Identity.model_validate(result.model_dump())


if __name__ == "__main__":
    print(probe().model_dump_json())
