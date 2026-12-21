"""Discord delivery through a channel webhook.

`check_webhook` confirms the webhook exists with a GET request (posts nothing).
`build_report` / `post_message` post reports, split to Discord's limits, with
mentions disabled and retries for rate limits and server errors.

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


# ------------------------------------------------------------------ reports
#
# Discord limits: 10 embeds and 6,000 embed characters per message; embed
# title 256, description 4,096, 25 fields, field value 1,024.

MAX_EMBEDS_PER_MESSAGE = 10
MAX_EMBED_CHARS_PER_MESSAGE = 5800   # 6,000 with headroom
NO_MENTIONS = {"parse": []}          # never ping @everyone, roles or users

_COLOURS = {"header": 0x5865F2, "High": 0xE67E22, "Medium": 0x3498DB, "Low": 0x95A5A6}
_CATEGORY_LABELS = {"recent": "Recent", "upcoming": "Upcoming", "trending": "Trending"}


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _confidence_label(finding) -> str:
    label = finding.confidence.capitalize()
    if finding.single_source:
        label += " · single source"
    return label


def finding_embed(finding, image_style: str = "thumbnail") -> dict:
    d = finding.draft
    description = f"{d.summary.strip()}\n\n**Why it matters:** {d.why_it_matters.strip()}"
    if finding.notes:
        description += f"\n\n_Note: {', '.join(finding.notes)}._"
    sources = "\n".join(f"[{s.domain}]({s.url})" for s in finding.sources[:6])
    fields = [
        {"name": "Category", "value": _CATEGORY_LABELS.get(d.category, d.category), "inline": True},
        {"name": "Score", "value": f"{finding.total:.0f}/100 · {finding.importance}", "inline": True},
        {"name": "Confidence", "value": _confidence_label(finding), "inline": True},
        {"name": "Published", "value": d.published_date or "unknown", "inline": True},
    ]
    if d.event_date:
        fields.append({"name": "Event date", "value": d.event_date, "inline": True})
    fields.append({"name": "Sources", "value": _clip(sources, 1024), "inline": False})
    embed = {
        "title": _clip(f"{finding.rank}. {d.headline}", 256),
        "url": finding.primary_url,
        "description": _clip(description, 1500),
        "color": _COLOURS[finding.importance],
        "fields": fields,
    }
    image = getattr(finding, "image_url", "")
    if image and image_style == "thumbnail":
        embed["thumbnail"] = {"url": image}
    elif image and image_style == "large":
        embed["image"] = {"url": image}
    return embed


def header_embed(topic_name: str, mode_label: str, report_date: str, count: int) -> dict:
    return {
        "title": _clip(f"{topic_name} · {mode_label} research report", 256),
        "description": f"{report_date} · {count} finding{'s' if count != 1 else ''}, "
                       "ranked by relevance, significance, recency and trending evidence",
        "color": _COLOURS["header"],
    }


def embed_chars(embed: dict) -> int:
    total = len(embed.get("title", "")) + len(embed.get("description", ""))
    total += sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields", []))
    total += len((embed.get("footer") or {}).get("text", ""))
    return total


def pack_messages(embeds: list[dict], username: str) -> list[dict]:
    """Split embeds into webhook payloads that respect Discord's per-message limits."""
    messages: list[list[dict]] = [[]]
    chars = 0
    for embed in embeds:
        size = embed_chars(embed)
        current = messages[-1]
        if current and (len(current) >= MAX_EMBEDS_PER_MESSAGE or chars + size > MAX_EMBED_CHARS_PER_MESSAGE):
            messages.append([])
            chars = 0
        messages[-1].append(embed)
        chars += size
    return [{"username": username, "embeds": m, "allowed_mentions": NO_MENTIONS} for m in messages if m]


def build_report(
    topic_name: str, mode_label: str, report_date: str, findings: list, username: str,
    image_style: str = "thumbnail",
) -> list[dict]:
    embeds = [header_embed(topic_name, mode_label, report_date, len(findings))]
    embeds += [finding_embed(f, image_style) for f in findings]
    return pack_messages(embeds, username)


def render_markdown(topic_name: str, mode_label: str, report_date: str, findings: list) -> str:
    """The same report as plain Markdown, for dry runs and the GitHub run summary."""
    lines = [f"## {topic_name} · {mode_label} research report ({report_date})", ""]
    if not findings:
        lines.append("_No new findings met the minimum score._")
    for f in findings:
        d = f.draft
        image = getattr(f, "image_url", "")
        lines += [
            f"### {f.rank}. {d.headline}",
            *([f'<img src="{image}" width="160" alt="">', ""] if image else []),
            f"**{_CATEGORY_LABELS.get(d.category, d.category)}** · score {f.total:.0f} ({f.importance}) · "
            f"confidence {_confidence_label(f)} · published {d.published_date or 'unknown'}"
            + (f" · event {d.event_date}" if d.event_date else ""),
            "",
            d.summary.strip(),
            "",
            f"**Why it matters:** {d.why_it_matters.strip()}",
            "",
            "Sources: " + ", ".join(f"[{s.domain}]({s.url})" for s in f.sources),
            f"<sub>components: {f.components}{' · ' + ', '.join(f.notes) if f.notes else ''}</sub>",
            "",
        ]
    return "\n".join(lines)


def post_message(
    url: str,
    payload: dict,
    *,
    max_retries: int = 3,
    transport: httpx.BaseTransport | None = None,
    sleep=None,
) -> str:
    """POST one message and return its Discord message id. Retries rate limits and server errors."""
    import time

    sleep = sleep or time.sleep
    if not _WEBHOOK_URL.match(url.strip()):
        raise DiscordError(f"{ENV_VAR} does not look like a Discord webhook URL. {SETUP_HINT}")
    with httpx.Client(timeout=30, transport=transport) as client:
        for attempt in range(max_retries + 1):
            try:
                response = client.post(url.strip(), params={"wait": "true"}, json=payload)
            except httpx.HTTPError as exc:
                if attempt == max_retries:
                    raise DiscordError(f"Could not reach Discord: {type(exc).__name__}") from exc
                sleep(2 ** attempt)
                continue
            if response.status_code in (200, 204):
                return str(response.json().get("id", "")) if response.status_code == 200 else ""
            if response.status_code == 429 and attempt < max_retries:
                retry_after = float((response.json() or {}).get("retry_after", 2))
                sleep(min(retry_after, 30))
                continue
            if response.status_code >= 500 and attempt < max_retries:
                sleep(2 ** attempt)
                continue
            raise DiscordError(f"Discord rejected the message (HTTP {response.status_code}): {response.text[:200]}")
    raise DiscordError("Discord post failed after retries")


def post_notice(url: str, text: str, username: str, **kwargs) -> str:
    payload = {"username": username, "content": _clip(text, 1900), "allowed_mentions": NO_MENTIONS}
    return post_message(url, payload, **kwargs)
