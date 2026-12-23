"""Agent-Reach (github.com/Panniantong/Agent-Reach) as an extra web source.

Agent-Reach is a command-line router over free tools: Jina Reader and Exa for
the web, plus GitHub and YouTube. Each call prints one JSON object:
{"ok": bool, "result": ..., "error": {"hint": ...}}.

Only channels that need no login are used. Channels that need a login (Reddit,
X and others) reuse browser cookies, which don't belong on a CI runner.

The code calls Agent-Reach directly, rather than giving it to Claude as a
skill, so the code still decides what is fetched and Claude keeps no tools.
Its output is untrusted web content.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from typing import Any
from urllib.parse import urlparse

from utils.logger import is_secret

log = logging.getLogger(__name__)

# Our own credentials are none of a third-party tool's business.
_HIDDEN_ENV_VARS = ("ANTHROPIC_AUTH_TOKEN",)   # besides everything `is_secret` covers


class AgentReachError(RuntimeError):
    """Agent-Reach is missing or a call failed."""


class AgentReachClient:
    def __init__(self, binary: str | None = None, *, timeout_seconds: float = 90) -> None:
        name = binary or os.environ.get("AGENT_REACH_BIN") or "agent-reach"
        path = shutil.which(name)
        if not path:
            raise AgentReachError(
                f"Agent-Reach not found ('{name}'). Install it with: uv tool install "
                "https://github.com/Panniantong/Agent-Reach/releases/latest/download/agent-reach.zip"
            )
        self.binary = path
        self.timeout_seconds = timeout_seconds

    def _env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if not is_secret(k) and k not in _HIDDEN_ENV_VARS}

    def run(self, *args: str) -> Any:
        """Run one Agent-Reach command and return its `result`."""
        try:
            proc = subprocess.run(
                [self.binary, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.timeout_seconds,
                env=self._env(),
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise AgentReachError(f"agent-reach {args[0]} timed out after {self.timeout_seconds:.0f}s") from exc

        payload = _last_json_object(proc.stdout)
        if payload is None:
            raise AgentReachError(
                f"agent-reach {' '.join(args[:2])} exited {proc.returncode} without JSON: "
                f"{(proc.stderr or proc.stdout).strip()[-300:]}"
            )
        if not payload.get("ok"):
            error = payload.get("error") or {}
            hint = error.get("hint") or error.get("message") or error
            raise AgentReachError(f"agent-reach {' '.join(args[:2])} failed: {hint}")
        # Channel commands (read, search) put their output in `items`;
        # management commands (version, doctor) in `result`.
        return payload["items"] if "items" in payload else payload.get("result")

    def read(self, url: str) -> str:
        """Return the readable text of a public web page."""
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise AgentReachError(f"Refusing to read a non-web address: {url!r}")
        result = self.run("read", url)
        text = _extract_text(result)
        log.info("Agent-Reach read ok: %d chars from %s", len(text), parsed.hostname)
        return text

    def version(self) -> str:
        proc = subprocess.run(
            [self.binary, "version"], capture_output=True, text=True, encoding="utf-8",
            timeout=30, env=self._env(), stdin=subprocess.DEVNULL,
        )
        payload = _last_json_object(proc.stdout)
        if payload is not None:
            return str(payload.get("result") or payload)
        return proc.stdout.strip() or proc.stderr.strip()


def _last_json_object(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return None


def _extract_text(result: Any) -> str:
    """The shape of `result` differs by channel; find the page text in it."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, list):   # items: [{"title", "url", "text", ...}]
        return "\n\n".join(t for t in (_extract_text(i) for i in result) if t)
    if isinstance(result, dict):
        for key in ("text", "content", "markdown", "body"):
            if isinstance(result.get(key), str):
                return result[key]
        return ""
    return str(result)
