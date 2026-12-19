"""Offline API/SSH boundaries, one retry budget and credential-safe auditing."""

import json
import shlex
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import paramiko
import pytest

from finance_analysis.llm import LLMClient, LLMError, LLMRequest, LLMResult
from finance_analysis.llm import api, remote_cli
from finance_analysis.llm.config import LLMConfig, get_llm_config
from finance_analysis.llm.failures import ProviderFailure


@pytest.fixture
def config(tmp_path, monkeypatch):
    from finance_analysis.database import DatabaseManager

    db = Mock()
    monkeypatch.setattr(DatabaseManager, "get_instance", lambda: db)
    return LLMConfig(model="openai/test", api_key="private-api-secret", log_dir=tmp_path)


def test_api_conversion_and_sdk_retries_disabled(config, monkeypatch):
    import litellm

    call = Mock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="response"))],
            usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3, total_tokens=5),
        )
    )
    monkeypatch.setattr(litellm, "completion", call)
    result = api.complete(config, LLMRequest("user", system_prompt="system"))
    assert result.usage == dict(input_tokens=2, output_tokens=3, total_tokens=5)
    assert result.text == "response" and result.model == config.model
    assert call.call_args.kwargs["num_retries"] == 0
    assert call.call_args.kwargs["messages"] == [
        dict(role="system", content="system"),
        dict(role="user", content="user"),
    ]
    call.return_value = {"choices": [{"message": {"content": [{"text": "part"}]}}]}
    assert api.complete(config, LLMRequest("user")).text == "part"
    call.return_value = {"choices": []}
    with pytest.raises(ProviderFailure, match="empty_response"):
        api.complete(config, LLMRequest("user"))


def test_json_validation_consumes_same_retry_budget(config, monkeypatch):
    call = Mock(side_effect=[LLMResult("invalid", "api"), LLMResult("{}", "api")])
    monkeypatch.setattr(api, "complete", call)
    assert LLMClient(config).complete_text(LLMRequest("json"), validator=json.loads).text == "{}"
    assert call.call_count == 2
    rows = [
        json.loads(line)
        for line in next(config.log_dir.glob("*.log")).read_text().splitlines()
        if json.loads(line)["status"] != "skipped"
    ]
    assert rows[0]["status"] == "failed" and rows[0]["response"] == "invalid"


def test_api_effort_from_env_reaches_openai_without_temperature(monkeypatch):
    import litellm

    monkeypatch.setenv("LLM_MODEL", "openai/gpt-6.1-sol")
    monkeypatch.setenv("LLM_API_EFFORT", "medium")
    monkeypatch.setenv("LLM_CODEX_SERVICE_TIER", "fast")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    get_llm_config.cache_clear()
    try:
        config = get_llm_config()
        call = Mock(return_value={"choices": [{"message": {"content": "OK"}}]})
        monkeypatch.setattr(litellm, "completion", call)
        api.complete(config, LLMRequest("Reply OK"))
        kwargs = call.call_args.kwargs
        assert kwargs["reasoning_effort"] == "medium"
        assert kwargs["allowed_openai_params"] == ["reasoning_effort"]
        assert kwargs["api_base"] == "https://api.openai.com/v1"
        assert "service_tier" not in kwargs
        assert "temperature" not in kwargs
    finally:
        get_llm_config.cache_clear()


def test_api_effort_invalid():
    with pytest.raises(ValueError, match="LLM_API_EFFORT"):
        LLMConfig(api_effort="invalid")


def test_codex_service_tier_invalid():
    with pytest.raises(ValueError, match="LLM_CODEX_SERVICE_TIER"):
        LLMConfig(codex_service_tier="invalid")


@pytest.mark.parametrize("tier", [None, "", " fast "])
def test_codex_service_tier_from_env(monkeypatch, tier):
    if tier is None:
        monkeypatch.delenv("LLM_CODEX_SERVICE_TIER", raising=False)
    else:
        monkeypatch.setenv("LLM_CODEX_SERVICE_TIER", tier)
    monkeypatch.setenv("LLM_CODEX_MODEL", "gpt-6.2-sol")
    monkeypatch.setenv("LLM_CODEX_EFFORT", "high")
    get_llm_config.cache_clear()
    try:
        cfg = get_llm_config()
        codex, _ = cfg.providers()
        assert codex.codex_service_tier == (tier or "").strip()
        argv = shlex.split(remote_cli.build_command(codex, 180))
        assert argv[argv.index("--model") + 1] == "gpt-6.2-sol"
        assert 'model_reasoning_effort="high"' in argv
        assert "--ignore-user-config" in argv
        assert "--ignore-rules" in argv
        assert ('service_tier="fast"' in argv) == bool(tier)
        if tier:
            assert argv[argv.index('service_tier="fast"') - 1] == "-c"
        else:
            assert not any(arg.startswith("service_tier=") for arg in argv)
        supervised = shlex.split(remote_cli.supervised_command(codex, 180))
        assert json.loads(supervised[-1])[0] == argv
    finally:
        get_llm_config.cache_clear()


@pytest.mark.parametrize("model", ["openai/gpt-6.1-sol", "openai/kimi-k2.6", "openai/test"])
@pytest.mark.parametrize("search", [False, True])
def test_api_uses_provider_sampling_and_output_defaults(config, monkeypatch, model, search):
    import litellm

    monkeypatch.setenv("LLM_TEMPERATURE", "0.7")
    monkeypatch.setenv("LLM_MAX_TOKENS", "2000")
    get_llm_config.cache_clear()
    try:
        assert not hasattr(get_llm_config(), "temperature")
        call = Mock(return_value={"choices": [{"message": {"content": "OK"}}]})
        monkeypatch.setattr(litellm, "completion", call)
        api.complete(replace(config, model=model), LLMRequest("OK", web_search=search))
        assert not {"temperature", "max_tokens", "max_completion_tokens", "max_output_tokens"} & call.call_args.kwargs.keys()
    finally:
        get_llm_config.cache_clear()


def test_no_retry_after_deadline(config, monkeypatch):
    now = [0.0]
    monkeypatch.setattr("finance_analysis.llm.client.time.monotonic", lambda: now[0])

    def timeout(*_):
        now[0] = 181
        raise TimeoutError()

    call = Mock(side_effect=timeout)
    monkeypatch.setattr(api, "complete", call)
    with pytest.raises(LLMError):
        LLMClient(config).complete_text(LLMRequest("prompt"))
    assert call.call_count == 1


@pytest.mark.parametrize(
    "kwargs",
    [{"backend": "other"}, {"cli_engine": "other"}, {"max_retries": 4}, {"attempt_timeout": 0}],
)
def test_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        LLMConfig(**kwargs)


CODEX = "\n".join(
    json.dumps(e)
    for e in [
        dict(type="item.completed", item=dict(type="agent_message", text="answer")),
        dict(type="turn.completed", usage=dict(input_tokens=4, output_tokens=5)),
    ]
)


def test_codex_jsonl():
    events = [
        dict(type="thread.started"),
        dict(type="item.completed", item=dict(type="agent_message", text="earlier")),
        dict(type="item.completed", item=dict(type="agent_message", text="final")),
        dict(
            type="turn.completed",
            usage=dict(input_tokens=10, cached_input_tokens=8, output_tokens=2),
        ),
    ]
    result = remote_cli.parse_codex("\n".join(map(json.dumps, events)))
    assert result.text == "final" and result.usage["total_tokens"] == 12


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        "{}",
        '{"type":"error"}',
        '{"type":"turn.failed"}',
        '{"type":"item.completed"}',
        '{"type":"turn.started"}',
    ],
)
def test_codex_failure(text):
    with pytest.raises(ValueError):
        remote_cli.parse_codex(text)


class Channel:
    def __init__(self, output=CODEX, status=0, hanging=False):
        self.output = output.encode()
        self.status = status
        self.hanging = hanging
        self.input = bytearray()
        self.command = ""
        self.eof = self.closed = False
        self.err = (remote_cli.RECEIPT + json.dumps(dict(code=None, cleaned=True, model=None)) + "\n").encode()

    def settimeout(self, timeout):
        pass

    def exec_command(self, command):
        self.command = command

    def send_ready(self):
        return True

    def send(self, data):
        self.input.extend(data[:37])
        return len(data[:37])

    def shutdown_write(self):
        self.eof = True

    def recv_ready(self):
        return self.eof and bool(self.output)

    def recv(self, size):
        result, self.output = self.output[:size], self.output[size:]
        return result

    def recv_stderr_ready(self):
        return bool(self.err)

    def recv_stderr(self, size):
        result, self.err = self.err, b""
        return result

    def exit_status_ready(self):
        return self.eof and not self.hanging

    def recv_exit_status(self):
        return self.status

    def close(self):
        self.closed = True


def ssh_client(monkeypatch, channel, error=None):
    client = Mock()
    client.get_transport.return_value.open_session.return_value = channel
    client.connect.side_effect = error
    monkeypatch.setattr(paramiko, "SSHClient", lambda: client)
    return client


def test_ssh_stdin_and_command(config, monkeypatch):
    channel = Channel()
    client = ssh_client(monkeypatch, channel)
    prompt = '中文 "quotes" \' $() `touch /tmp/never`\n{}'
    config = replace(config, backend="cli", cli_ssh_username="user", cli_ssh_password="password")
    result = remote_cli.complete(config, LLMRequest(prompt, system_prompt="system"))
    assert result.text == "answer"
    assert bytes(channel.input).decode() == "system\n\n---\n\n" + prompt
    assert prompt not in channel.command
    assert '"exec", "--json"' in channel.command and "--sandbox" in channel.command
    assert "/tmp/finance-analysis-llm" in channel.command
    assert channel.closed
    client.close.assert_called_once()
    assert client.connect.call_args.kwargs["allow_agent"] is False
    assert isinstance(client.set_missing_host_key_policy.call_args.args[0], paramiko.AutoAddPolicy)


@pytest.mark.parametrize("error", [paramiko.AuthenticationException(), paramiko.SSHException(), OSError()])
def test_ssh_connection_errors_close(config, monkeypatch, error):
    client = ssh_client(monkeypatch, Channel(), error)
    with pytest.raises(type(error)):
        remote_cli.complete(config, LLMRequest("prompt"))
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "channel,exception",
    [
        (Channel(status=1), RuntimeError),
        (Channel(output=""), ProviderFailure),
        (Channel(hanging=True), ProviderFailure),
    ],
)
def test_ssh_execution_failures(config, monkeypatch, channel, exception):
    client = ssh_client(monkeypatch, channel)
    with pytest.raises(exception):
        remote_cli.complete(config, LLMRequest("prompt", timeout=0.05))
    assert channel.closed
    client.close.assert_called_once()


def test_codex_command(config):
    command = remote_cli.build_command(replace(config, cli_engine="codex", cli_effort="high"), 180)
    assert "codex exec --json" in command and "--sandbox read-only" in command and command.endswith(" -")
    assert "dangerously" not in command


def test_retry_disabled_and_log_secrets_redacted(config, monkeypatch):
    config = replace(config, max_retries=0, cli_ssh_password="ssh-secret")
    call = Mock(side_effect=RuntimeError("Authorization: Bearer private-api-secret"))
    monkeypatch.setattr(api, "complete", call)
    with pytest.raises(LLMError):
        LLMClient(config).complete_text(LLMRequest("private-api-secret\nAuthorization: Bearer token\nssh-secret"))
    assert call.call_count == 1
    raw = next(config.log_dir.glob("*.log")).read_text()
    row = next(json.loads(line) for line in raw.splitlines() if json.loads(line)["status"] != "skipped")
    assert row["status"] == "failed"
    assert all(secret not in raw for secret in ["private-api-secret", "ssh-secret", "Bearer token"])


def test_audit_redacts_nested_evidence_without_mutating_business_result(config, monkeypatch):
    config = replace(config, cli_ssh_password="ssh-secret")
    evidence = {
        "citations": [{"title": config.api_key, "trail": ("Authorization: Bearer token", config.cli_ssh_password)}]
    }
    result = LLMResult("ok", "api", search_evidence=evidence)
    monkeypatch.setattr(api, "complete", Mock(return_value=result))
    response = LLMClient(config).complete_text(LLMRequest("test"))
    raw = next(config.log_dir.glob("*.log")).read_text()
    assert all(secret not in raw for secret in [config.api_key, config.cli_ssh_password, "Bearer token"])
    row = next(json.loads(line) for line in raw.splitlines() if json.loads(line)["status"] == "success")
    assert row["search_evidence"]["citations"] == [{"title": "[REDACTED]", "trail": ["[REDACTED]", "[REDACTED]"]}]
    assert response.search_evidence["citations"][0]["title"] == config.api_key
    assert response.search_evidence["citations"][0]["trail"] == ("Authorization: Bearer token", config.cli_ssh_password)


def test_audit_and_usage_failure_never_retries_success(config, monkeypatch):
    config.log_dir.joinpath("not-directory").write_text("file")
    config = replace(config, log_dir=config.log_dir / "not-directory")
    call = Mock(return_value=LLMResult("ok", "api"))
    monkeypatch.setattr(api, "complete", call)
    from finance_analysis.database import DatabaseManager

    DatabaseManager.get_instance().record_llm_usage.side_effect = RuntimeError("db unavailable")
    assert LLMClient(config).complete_text(LLMRequest("prompt")).text == "ok"
    assert call.call_count == 1


def test_long_unicode_prompt_stays_on_ssh_stdin(config, monkeypatch):
    channel = Channel()

    # Large chunks keep the fake fast while exceeding common OS argument limits.
    def send(data):
        channel.input.extend(data)
        return len(data)

    channel.send = send
    ssh_client(monkeypatch, channel)
    prompt = ('中文\n"quotes" $() `shell` ' * 10000) + "\n\n"
    remote_cli.complete(config, LLMRequest(prompt, timeout=5))
    assert channel.input.decode() == prompt
    assert len(channel.command) < 20000




@pytest.mark.parametrize("engine", ["codex"])
def test_cli_direct_call_uses_remaining_deadline_without_database(config, monkeypatch, engine):
    from finance_analysis.database import DatabaseManager

    database = Mock(side_effect=AssertionError("CLI transport must not access the database"))
    monkeypatch.setattr(DatabaseManager, "get_instance", database)
    monkeypatch.setattr("finance_analysis.llm.client.time.monotonic", lambda: 42)
    call = Mock(return_value=LLMResult("ok", "cli", engine=engine))
    monkeypatch.setattr(remote_cli, "complete", call)
    config = replace(config, backend="cli", cli_engine=engine)
    request = LLMRequest("prompt", timeout=600)
    assert LLMClient(config)._complete_cli(request, 100).engine == engine
    assert call.call_args.args[1].timeout == 58
    assert request.timeout == 600
    with pytest.raises(ProviderFailure, match="timeout"):
        LLMClient(config)._complete_cli(request, 42)
    assert call.call_count == 1
    database.assert_not_called()


def test_cli_attempts_can_execute_concurrently(config, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import monotonic
    from finance_analysis.database import DatabaseManager

    database = Mock(side_effect=AssertionError("CLI transport must not access the database"))
    monkeypatch.setattr(DatabaseManager, "get_instance", database)
    entered = Barrier(2)

    def complete(config, request):
        entered.wait(timeout=3)
        return LLMResult("ok", "cli", engine=config.cli_engine)

    monkeypatch.setattr(remote_cli, "complete", complete)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                LLMClient(replace(config, cli_engine=engine))._complete_cli, LLMRequest("prompt"), monotonic() + 180
            )
            for engine in ("codex", "codex")
        ]
        assert [future.result().engine for future in futures] == ["codex", "codex"]
    database.assert_not_called()


def test_remote_failure_keeps_safe_partial_output_diagnostics(config, monkeypatch):
    channel = Channel(output='{"type":"started"}\n', status=1)
    ssh_client(monkeypatch, channel)
    request = LLMRequest("prompt")
    with pytest.raises(ProviderFailure):
        remote_cli.complete(config, request)
    assert request.diagnostics["stdout_received"] is True
    assert request.diagnostics["stdout_bytes"] > 0
    assert request.diagnostics["ssh_ms"] >= 0
    assert request.diagnostics["cli_execution_ms"] >= 0
    assert "started" not in json.dumps(request.diagnostics)


@pytest.mark.parametrize("backend", ["cli", "api"])
def test_failed_transport_diagnostics_reach_audit(config, monkeypatch, backend):
    config = replace(
        config,
        backend=backend,
        api_key="" if backend == "cli" else config.api_key,
        max_retries=0,
        cli_ssh_username="user" if backend == "cli" else "",
        cli_ssh_password="secret",
    )
    if backend == "cli":
        channel = Channel(output='{"type":"started"}\n', status=1)
        ssh_client(monkeypatch, channel)
    else:
        import litellm

        monkeypatch.setattr(litellm, "completion", Mock(side_effect=TimeoutError("private provider error")))
    with pytest.raises(LLMError):
        LLMClient(config).complete_text(LLMRequest("prompt"))
    content = next(config.log_dir.glob("*.log")).read_text()
    row = next(json.loads(line) for line in content.splitlines() if json.loads(line)["status"] != "skipped")
    assert row["status"] == "failed"
    diagnostics = row["diagnostics"]
    assert "attempt_budget_ms" in diagnostics
    if backend == "cli":
        assert diagnostics["ssh_ms"] >= 0
        assert diagnostics["cli_execution_ms"] >= 0
        assert diagnostics["stdout_received"] is True
        assert diagnostics["stdout_bytes"] > 0
        assert "started" not in content
    else:
        assert diagnostics["api_ms"] >= 0
        assert "private provider error" not in content
