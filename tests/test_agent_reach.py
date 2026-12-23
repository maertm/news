import json
import subprocess

import pytest

from research import agent_reach
from research.agent_reach import AgentReachClient, AgentReachError


class FakeRun:
    def __init__(self, stdout, returncode=0):
        self.stdout = stdout
        self.returncode = returncode
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, self.returncode, stdout=self.stdout, stderr="")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(agent_reach.shutil, "which", lambda name: f"/bin/{name}")
    return AgentReachClient()


def test_read_returns_page_text(client, monkeypatch):
    # The real shape of `agent-reach read` output (v1.6).
    out = {"schema_version": 1, "ok": True, "channel": "web", "action": "read", "backend": "jina",
           "items": [{"title": "A", "url": "https://example.com/a", "author": None,
                      "published_at": None, "text": "Hello page", "raw": None}],
           "meta": {"elapsed_ms": 900, "attempts": []}, "error": None}
    fake = FakeRun("progress...\n" + json.dumps(out))
    monkeypatch.setattr(agent_reach.subprocess, "run", fake)
    assert client.read("https://example.com/a") == "Hello page"
    assert fake.calls[0][0][1:] == ["read", "https://example.com/a"]


def test_secrets_are_not_passed_to_agent_reach(client, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-token-123")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-123")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/x")
    monkeypatch.setenv("DISCORD_WEBHOOK_SNOW", "https://discord.com/api/webhooks/2/y")
    fake = FakeRun(json.dumps({"ok": True, "result": "text"}))
    monkeypatch.setattr(agent_reach.subprocess, "run", fake)
    client.read("https://example.com")
    env = fake.calls[0][1]["env"]
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "TAVILY_API_KEY", "DISCORD_WEBHOOK_URL", "DISCORD_WEBHOOK_SNOW"):
        assert name not in env


def test_read_with_no_text_returns_empty(client, monkeypatch):
    out = {"ok": True, "items": [{"title": "A", "text": None}], "error": None}
    monkeypatch.setattr(agent_reach.subprocess, "run", FakeRun(json.dumps(out)))
    assert client.read("https://example.com/a") == ""


def test_failure_hint_is_reported(client, monkeypatch):
    out = json.dumps({"ok": False, "error": {"hint": "channel web unavailable"}})
    monkeypatch.setattr(agent_reach.subprocess, "run", FakeRun(out, returncode=1))
    with pytest.raises(AgentReachError, match="channel web unavailable"):
        client.read("https://example.com")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com", "not a url"])
def test_non_web_addresses_are_refused(client, monkeypatch, url):
    fake = FakeRun("{}")
    monkeypatch.setattr(agent_reach.subprocess, "run", fake)
    with pytest.raises(AgentReachError):
        client.read(url)
    assert fake.calls == []


def test_missing_binary_explains_install(monkeypatch):
    monkeypatch.setattr(agent_reach.shutil, "which", lambda name: None)
    with pytest.raises(AgentReachError, match="uv tool install"):
        AgentReachClient()
