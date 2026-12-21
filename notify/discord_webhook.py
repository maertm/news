"""Discord delivery through a channel webhook.

Milestone 1 only checks that the webhook exists (a GET request, which posts
nothing). Posting reports is added in Milestone 3.

The webhook URL contains its own secret token, so it is treated like a
password: it lives in DISCORD_WEBHOOK_URL and never appears in output or logs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

ENV_VAR = "DISCORD_WEBHOOK_URL"

SETUP_HINT = (
    "Create one in Discord: Server Settings > Integrations > Webhooks > New Webhook, "
    "pick the channel, then Copy Webhook URL. Add it as the GitHub Actions secret "
    f"{ENV_VAR} (and to .env for local runs)."
)

_WEBHOOK_URL = re.compile(
    r"^https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?$"
)


class DiscordError(RuntimeError):
    """The Discord webhook is missing, malformed or rejected."""


@dataclass(frozen=True)
class WebhookInfo:
    name: str
    channel_id: str


def check_webhook(
    url: str,
    *,
    timeout_seconds: float = 15,
    transport: httpx.BaseTransport | None = None,
) -> WebhookInfo:
    """Confirm the webhook exists without posting to it."""
    if not _WEBHOOK_URL.match(url.strip()):
        raise DiscordError(f"{ENV_VAR} does not look like a Discord webhook URL. {SETUP_HINT}")
    try:
        with httpx.Client(timeout=timeout_seconds, transport=transport) as client:
            response = client.get(url.strip())
    except httpx.HTTPError as exc:
        raise DiscordError(f"Could not reach Discord: {type(exc).__name__}") from exc
    if response.status_code in (401, 403, 404):
        raise DiscordError(
            f"Discord rejected the webhook (HTTP {response.status_code}): it was deleted or the URL is wrong. "
            + SETUP_HINT
        )
    if response.status_code != 200:
        raise DiscordError(f"Discord returned HTTP {response.status_code} for the webhook")
    data = response.json()
    return WebhookInfo(name=str(data.get("name", "")), channel_id=str(data.get("channel_id", "")))
