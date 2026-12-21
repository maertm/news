"""Logging that never writes secret values."""

from __future__ import annotations

import logging
import os
import sys

SECRET_ENV_VARS = ("TAVILY_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "DISCORD_WEBHOOK_URL", "ANTHROPIC_API_KEY")


class RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for name in SECRET_ENV_VARS:
            value = os.environ.get(name)
            if value and len(value) >= 8 and value in message:
                message = message.replace(value, f"<{name}>")
        record.msg, record.args = message, None
        return True


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(RedactSecrets())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
