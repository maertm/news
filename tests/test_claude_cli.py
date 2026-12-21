import json
import subprocess

import pytest

from ai import claude_cli
from ai.claude_cli import (
    ClaudeAuthError,
    ClaudeCallBudgetError,
    ClaudeCLI,
    ClaudeOutputError,
    ClaudeUsageLimitError,
)
from ai.schemas import ConnectionCheck

GOOD = {"items": [{"source_id": "S1", "headline": "H", "summary": "S"}]}


def result_json(structured=GOOD, *, is_error=False, result="", usage=None):
    payload = {
        "type": "result",
        "subtype": "success",
        "is_error": is_error,
        "result": result,
        "usage": usage or {"input_tokens": 10, "output_tokens": 5},
        "total_cost_usd": 0.001,
    }
    if structured is not None:
        payload["structured_output"] = structured
    return json.dumps(payload)


class FakeRun:
    """Stands in for subprocess.run and records each call."""

    def __init__(self, *outputs, returncode=0):
        self.outputs = list(outputs)
        self.returncode = returncode
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, self.returncode, stdout=self.outputs.pop(0), stderr="")


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    return ClaudeCLI("claude", max_calls=5)


def call(cli):
    return cli.call(prompt="p", output_model=ConnectionCheck, model="m", input_text="article text")


def test_valid_output_is_parsed(cli, monkeypatch):
    fake = FakeRun(result_json())
    monkeypatch.setattr(claude_cli.subprocess, "run", fake)
    result = call(cli)
    assert result.data.items[0].source_id == "S1"
    assert result.stats.attempts == 1
    assert result.stats.input_tokens == 10


def test_command_is_isolated_and_never_bare(cli, monkeypatch):
    fake = FakeRun(result_json())
    monkeypatch.setattr(claude_cli.subprocess, "run", fake)
    call(cli)
    cmd, kwargs = fake.calls[0]
    assert "--bare" not in cmd
    assert cmd[1:3] == ["-p", "p"]
    assert cmd[cmd.index("--tools") + 1] == ""
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1])["title"] == "ConnectionCheck"
    # Article text goes through stdin, not argv.
    assert kwargs["input"] == "article text"
    assert all("article text" not in part for part in cmd)


def test_api_key_is_removed_from_environment(cli, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    env = cli.subprocess_env()
    assert "ANTHROPIC_API_KEY" not in env
    assert "CLAUDE_CODE_USE_BEDROCK" not in env


def test_token_runs_use_empty_config_dir(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-1234567890")
    env = ClaudeCLI("claude").subprocess_env()
    assert "CLAUDE_CONFIG_DIR" in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok-1234567890"


def test_empty_token_is_dropped(cli, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cli.subprocess_env()


def test_invalid_output_is_retried_once(cli, monkeypatch):
    fake = FakeRun(result_json({"items": [{"source_id": "S1"}]}), result_json())
    monkeypatch.setattr(claude_cli.subprocess, "run", fake)
    result = call(cli)
    assert result.stats.attempts == 2
    assert result.stats.input_tokens == 20  # both attempts counted
    assert len(fake.calls) == 2


def test_invalid_output_twice_raises(cli, monkeypatch):
    monkeypatch.setattr(claude_cli.subprocess, "run", FakeRun(result_json(None), result_json(None)))
    with pytest.raises(ClaudeOutputError):
        call(cli)


def test_usage_limit_is_recognised(cli, monkeypatch):
    out = result_json(None, is_error=True, result="You've hit your session limit · resets 5pm")
    monkeypatch.setattr(claude_cli.subprocess, "run", FakeRun(out, returncode=1))
    with pytest.raises(ClaudeUsageLimitError):
        call(cli)


def test_call_budget_is_enforced(monkeypatch):
    monkeypatch.setattr(claude_cli.shutil, "which", lambda name: f"/bin/{name}")
    cli = ClaudeCLI("claude", max_calls=1)
    monkeypatch.setattr(claude_cli.subprocess, "run", FakeRun(result_json(None), result_json()))
    with pytest.raises(ClaudeCallBudgetError):
        call(cli)  # first attempt invalid, retry would be call #2


@pytest.mark.parametrize("method", ["api_key", "api_key_helper", "third_party", "none"])
def test_require_subscription_rejects_other_auth(cli, monkeypatch, method):
    monkeypatch.setattr(claude_cli.subprocess, "run", FakeRun(json.dumps({"authMethod": method})))
    with pytest.raises(ClaudeAuthError):
        cli.require_subscription()


@pytest.mark.parametrize("method", ["claude.ai", "oauth_token"])
def test_require_subscription_accepts_subscription(cli, monkeypatch, method):
    monkeypatch.setattr(claude_cli.subprocess, "run", FakeRun(json.dumps({"authMethod": method})))
    assert cli.require_subscription() == method


def test_parse_result_handles_verbose_array():
    stdout = json.dumps([{"type": "system"}, {"type": "result", "structured_output": GOOD}])
    assert claude_cli._parse_result(stdout)["structured_output"] == GOOD
