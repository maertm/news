"""Discord delivery through a channel webhook.

`check_webhook` confirms the webhook exists with a GET request (posts nothing).
`build_report` / `post_message` post reports, split to Discord's limits, with
mentions disabled and retries for rate limits and server errors.

A webhook URL contains its own secret token, so it is treated like a
password: it lives in DISCORD_WEBHOOK_URL (the main channel) or in the secret
a topic names in topics.yaml, and never appears in output or logs.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date

import httpx

from research.exchange import ExchangeRate
from research.snow import RESORTS_URL, STATIONS_URL, ResortSnow, SnowReport

ENV_VAR = "DISCORD_WEBHOOK_URL"

SETUP_HINT = (
    "Create one in Discord: Server Settings > Integrations > Webhooks > New Webhook, "
    "pick the channel, then Copy Webhook URL. Add it as a GitHub Actions secret (and to .env for "
    f"local runs): {ENV_VAR} for the main channel, or the topic's own secret name for that topic only."
)

_WEBHOOK_URL = re.compile(
    r"^https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?$"
)


class DiscordError(RuntimeError):
    """The Discord webhook is missing, malformed or rejected."""


def webhook_for(topic) -> tuple[str, str]:
    """The secret this topic posts through, and the URL in it: the topic's own
    webhook if that is set, otherwise the main channel. The URL is empty if neither is."""
    for name in (topic.webhook, ENV_VAR):
        url = os.environ.get(name, "").strip() if name else ""
        if url:
            return name, url
    return topic.webhook or ENV_VAR, ""


def is_webhook_url(url: str) -> bool:
    return bool(_WEBHOOK_URL.match(url.strip()))


@dataclass(frozen=True)
class WebhookInfo:
    name: str
    channel_id: str


def check_webhook(
    url: str,
    *,
    name: str = ENV_VAR,
    timeout_seconds: float = 15,
    transport: httpx.BaseTransport | None = None,
) -> WebhookInfo:
    """Confirm the webhook exists without posting to it. `name` is the secret it came from."""
    if not is_webhook_url(url):
        raise DiscordError(f"{name} does not look like a Discord webhook URL. {SETUP_HINT}")
    try:
        with httpx.Client(timeout=timeout_seconds, transport=transport) as client:
            response = client.get(url.strip())
    except httpx.HTTPError as exc:
        raise DiscordError(f"Could not reach Discord: {type(exc).__name__}") from exc
    if response.status_code in (401, 403, 404):
        raise DiscordError(
            f"Discord rejected the webhook in {name} (HTTP {response.status_code}): it was deleted or the URL is wrong. "
            + SETUP_HINT
        )
    if response.status_code != 200:
        raise DiscordError(f"Discord returned HTTP {response.status_code} for the webhook in {name}")
    data = response.json()
    return WebhookInfo(name=str(data.get("name", "")), channel_id=str(data.get("channel_id", "")))


# ------------------------------------------------------------------ reports
#
# A report is one card (a Components V2 container) listing every finding, each
# with its own picture. Discord allows 4,000 characters of text and 40
# components per message, so a long report carries on in a second message.
# https://discord.com/developers/docs/components/reference

MAX_TEXT_PER_MESSAGE = 3900          # 4,000 with headroom
MAX_COMPONENTS_PER_MESSAGE = 40
MAX_LINK_URL = 1000                  # longer URLs would crowd out the text
MAX_SOURCES_SHOWN = 6
NO_MENTIONS = {"parse": []}          # never ping @everyone, roles or users

_IS_COMPONENTS_V2 = 1 << 15
_SECTION, _TEXT, _THUMBNAIL, _GALLERY, _SEPARATOR, _CONTAINER = 9, 10, 11, 12, 14, 17
_ACCENT = 0x5865F2
_CATEGORY_LABELS = {"recent": "Recent", "upcoming": "Upcoming", "trending": "Trending"}


@dataclass(frozen=True)
class ReportMessage:
    payload: dict
    finding_count: int               # findings shown in this message, in report order


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _confidence_label(finding) -> str:
    label = finding.confidence.capitalize()
    if finding.single_source:
        label += " · single source"
    return label


def _link(text: str, url: str) -> str:
    """A Markdown link; brackets that would end it early are replaced."""
    text = text.replace("[", "(").replace("]", ")")
    if len(url) > MAX_LINK_URL:
        return text
    return f"[{text}]({url.replace('(', '%28').replace(')', '%29')})"


def _source_line(sources, linked: int, limit: int = 700) -> str:
    """The sources by name. The headline already links to the first one, so only
    the next `linked` get links of their own, and only while the line stays short."""
    line = sources[0].domain
    for i, s in enumerate(sources[1:MAX_SOURCES_SHOWN], start=1):
        link = _link(s.domain, s.url)
        line += ", " + (link if i <= linked and len(line) + len(link) <= limit else s.domain)
    return line


def finding_text(finding, linked_sources: int = MAX_SOURCES_SHOWN) -> str:
    d = finding.draft
    body = _clip(f"{d.summary.strip()}\n**Why it matters:** {d.why_it_matters.strip()}", 1500)
    details = [f"Published {d.published_date or 'unknown'}"]
    if d.event_date:
        details.append(f"Event {d.event_date}")
    details += finding.notes
    details.append(_source_line(finding.sources, linked_sources))
    return f"### {finding.rank}. {_link(_clip(d.headline, 256), finding.primary_url)}\n{body}\n-# {' · '.join(details)}"


def finding_components(
    finding, image_style: str = "thumbnail", linked_sources: int = MAX_SOURCES_SHOWN,
) -> list[dict]:
    text = {"type": _TEXT, "content": finding_text(finding, linked_sources)}
    image = {"media": {"url": finding.image_url}}
    if finding.image_url and image_style == "thumbnail":
        return [{"type": _SECTION, "components": [text], "accessory": {"type": _THUMBNAIL, **image}}]
    if finding.image_url and image_style == "large":
        return [text, {"type": _GALLERY, "items": [image]}]
    return [text]


def header_component(
    topic_name: str, mode_label: str, report_date: str, count: int, snow: SnowReport | None = None,
) -> dict:
    title = _clip(f"{topic_name} · {mode_label} research report", 256)
    counted = f" · {count} finding{'s' if count != 1 else ''}" if count or not snow else ""
    return {"type": _TEXT, "content": f"## {title}\n{report_date}{counted}"}


def _day(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def _snow_table(sections: list[tuple[str, list[tuple]]]) -> str:
    """Rows of (name, new, depth, season) in cm under each section's heading.

    Discord has no table formatting, so this is a fixed-width block. Lines are 28
    characters, because phones wrap them at a little over 30."""
    def row(name: str, *cells: str) -> str:
        return f"{name:<11}{cells[0]:>4}{cells[1]:>6}{cells[2]:>7}"

    lines = [row("cm", "New", "Depth", "Season")]
    for heading, rows in sections:
        if rows:
            lines += ["", heading]
            lines += [row(name, *("-" if n is None else f"{n:g}" for n in numbers)) for name, *numbers in rows]
    return "\n".join(["```", *lines, "```"])


def snow_text(report: SnowReport, small: str = "-# ") -> str:
    """Yesterday's snowfall. `small` starts the notes under the table: Discord's small-text mark by default."""
    if not report.has_figures:
        return (f"### Snowfall for {_day(report.day)}\n"
                f"{small}The figures couldn't be read from the weather agency or the resorts")
    running, waiting, unknown = ([r for r in report.resorts if r.is_open is state] for state in (True, False, None))
    lines = [f"### Snowfall for {_day(report.day)}"]
    # Resorts that aren't running may not keep their figures up to date, so the
    # headline range comes from the open ones when there are any.
    new = [r.new_cm for r in running or report.resorts if r.new_cm is not None]
    if new:
        spread = f"{max(new):g} cm" if min(new) == max(new) else f"{min(new):g} to {max(new):g} cm"
        where = "at the open resorts" if running else "at the resorts" if unknown else "at the resorts, none of them open"
        lines.append(f"**On the mountain: {spread} new** {where}")

    def rows(resorts: list[ResortSnow]) -> list[tuple]:
        return [(r.name, r.new_cm, r.depth_cm, r.season_cm) for r in resorts]

    lines.append(_snow_table([
        ("Villages", [(s.name, s.snowfall_cm, s.depth_cm, None) for s in report.stations]),
        ("Open resorts", rows(running)),
        ("Resorts, not open", rows(waiting)),
        ("Resorts, status unknown", rows(unknown)),
    ]))

    notes = []
    surfaces: dict[str, list[str]] = {}
    for r in running:
        if r.surface:
            surfaces.setdefault(r.surface.lower(), []).append(r.name)
    if surfaces:
        notes.append("Snow surface: " + "; ".join(f"{s} at {', '.join(names)}" for s, names in surfaces.items()))
    if not report.stations:
        notes.append("The village weather stations couldn't be read")
    if not report.resorts:
        notes.append("No resort has posted a current report")
    elif report.no_report:
        notes.append(f"No current report: {', '.join(report.no_report)}")
    sources = []
    if report.stations:
        sources.append(f"villages from the {_link('Japan Meteorological Agency', STATIONS_URL)}, midnight to midnight")
    if report.resorts:
        first, last = (f"{f(r.updated for r in report.resorts):%a %H:%M}" for f in (min, max))
        posted = first if first == last else f"{first} to {last}"
        sources.append(f"resorts from their own reports on {_link('Hakuba Valley', RESORTS_URL)}, posted {posted} Japan time")
    notes.append(f"Sources: {'; '.join(sources)}")
    return "\n".join([*lines, *(small + note for note in notes)])


def rate_text(rate: ExchangeRate, small: str = "-# ") -> str:
    if rate.rate is None:
        return f"{small}The {rate.base} to {rate.quote} exchange rate couldn't be read"
    return (f"**1 {rate.base} = {rate.rate:g} {rate.quote}**\n"
            f"{small}European Central Bank rate for {_day(rate.day)}")


def _walk(components: list[dict]):
    for c in components:
        yield c
        yield from _walk(c.get("components", []))
        if "accessory" in c:
            yield c["accessory"]


def text_length(components: list[dict]) -> int:
    return sum(len(c.get("content", "")) for c in _walk(components))


def component_count(components: list[dict]) -> int:
    return sum(1 for _ in _walk(components))


def _message(components: list[dict], finding_count: int, username: str) -> ReportMessage:
    return ReportMessage(
        payload={
            "username": username,
            "flags": _IS_COMPONENTS_V2,
            "components": [{"type": _CONTAINER, "accent_color": _ACCENT, "components": components}],
            "allowed_mentions": NO_MENTIONS,
        },
        finding_count=finding_count,
    )


def _pack(top: list[dict], blocks: list[list[dict]], username: str) -> list[ReportMessage]:
    """One card if everything fits, otherwise as few as Discord's limits allow."""
    messages: list[ReportMessage] = []
    card, count = top, 0
    for block in blocks:
        longer = [*card, {"type": _SEPARATOR}, *block]
        if (text_length(longer) > MAX_TEXT_PER_MESSAGE
                or component_count(longer) + 1 > MAX_COMPONENTS_PER_MESSAGE):   # + 1 for the container
            messages.append(_message(card, count, username))
            card, count = block, 1
        else:
            card, count = longer, count + 1
    messages.append(_message(card, count, username))
    return messages


def build_report(
    topic_name: str, mode_label: str, report_date: str, findings: list, username: str,
    image_style: str = "thumbnail", snow: SnowReport | None = None, rate: ExchangeRate | None = None,
) -> list[ReportMessage]:
    """The report in one message if possible. Any snowfall and exchange rate come first, in the first message.

    URLs count towards Discord's text limit, so a report that is slightly too
    long first loses the links on its extra sources (their names stay). If that
    isn't enough, it keeps every link and carries on in another message.
    """
    top = [header_component(topic_name, mode_label, report_date, len(findings), snow)]
    if snow:
        top += [{"type": _SEPARATOR}, {"type": _TEXT, "content": snow_text(snow)}]
    if rate:
        top += [{"type": _SEPARATOR}, {"type": _TEXT, "content": rate_text(rate)}]

    def attempt(linked_sources: int) -> list[ReportMessage]:
        return _pack(top, [finding_components(f, image_style, linked_sources) for f in findings], username)

    full = attempt(MAX_SOURCES_SHOWN)
    if len(full) == 1:
        return full
    shorter = (attempt(n) for n in range(MAX_SOURCES_SHOWN - 2, -1, -1))
    return next((messages for messages in shorter if len(messages) == 1), full)


def render_markdown(
    topic_name: str, mode_label: str, report_date: str, findings: list, snow: SnowReport | None = None,
    rate: ExchangeRate | None = None,
) -> str:
    """The report as plain Markdown, for dry runs and the GitHub run summary.

    Unlike the Discord post, it keeps category, score and confidence, which help
    when tuning a topic's `min_score`."""
    lines = [f"## {topic_name} · {mode_label} research report ({report_date})", ""]
    if snow:
        lines += [snow_text(snow, small="\n"), ""]
    if rate:
        lines += [rate_text(rate, small="\n"), ""]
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
    if not is_webhook_url(url):
        raise DiscordError(f"The webhook secret does not look like a Discord webhook URL. {SETUP_HINT}")
    params = {"wait": "true"}
    if "components" in payload:
        params["with_components"] = "true"   # Discord ignores a webhook's components without this
    with httpx.Client(timeout=30, transport=transport) as client:
        for attempt in range(max_retries + 1):
            try:
                response = client.post(url.strip(), params=params, json=payload)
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
