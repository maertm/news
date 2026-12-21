"""Fetch article pages and extract their text.

Order: Trafilatura on the fetched page, then Agent-Reach (Jina Reader) if the
page couldn't be fetched or yielded too little text, then the publisher's own
summary (og:description), else the search snippet. Summaries and snippets
lower confidence later.

Paywalls are respected: a page marked isAccessibleForFree=false gets only
the publisher's summary, and is never sent to Agent-Reach.

Safety: only public http(s) addresses are fetched (checked again after each
redirect), with a time limit and a size limit. Page content is never run or
followed; it is only text for Claude to read.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from research.agent_reach import AgentReachClient, AgentReachError
from research.sources import Source

log = logging.getLogger(__name__)

MIN_TEXT_CHARS = 400
MAX_REDIRECTS = 5
USER_AGENT = "Mozilla/5.0 (compatible; personal-research-agent/0.1)"


class UnsafeAddress(ValueError):
    pass


def check_public_url(url: str) -> None:
    """Raise UnsafeAddress unless `url` is http(s) and its host resolves only to public IPs."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeAddress(f"not a web address: {url!r}")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise UnsafeAddress(f"cannot resolve {parts.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise UnsafeAddress(f"{parts.hostname} resolves to a non-public address")


def fetch_html(url: str, client: httpx.Client, max_bytes: int) -> tuple[int, str]:
    """GET a public page, following redirects by hand so each hop is checked."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public_url(url)
        with client.stream("GET", url) as response:
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            if response.status_code != 200:
                return response.status_code, ""
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    break
            return 200, body[:max_bytes].decode(response.encoding or "utf-8", errors="replace")
    return 310, ""  # too many redirects


@dataclass(frozen=True)
class PageMeta:
    image: str = ""          # og:image, https only
    description: str = ""    # og:description / meta description: the publisher's own summary


# Publishers mark paywalled articles with schema.org isAccessibleForFree=false
# (Google requires it for paywalled content).
_PAYWALL_MARKER = re.compile(r'"isAccessibleForFree"\s*:\s*"?(false|False|FALSE)"?')


def is_paywalled(html: str) -> bool:
    return bool(_PAYWALL_MARKER.search(html))


def page_metadata(html: str, page_url: str) -> PageMeta:
    """The preview image and summary a publisher shares for link previews.

    For the image only the link is kept: Discord fetches and shows the picture,
    the same way it shows link previews. Only plain https links are accepted."""
    try:
        metadata = trafilatura.extract_metadata(html, default_url=page_url)
    except Exception:  # metadata parsing must never break extraction
        return PageMeta()
    description = " ".join((getattr(metadata, "description", None) or "").split())
    image = (getattr(metadata, "image", None) or "").strip()
    if image:
        image = urljoin(page_url, image)
        parsed = urlparse(image)
        if parsed.scheme != "https" or not parsed.hostname or len(image) > 2000:
            image = ""
    return PageMeta(image=image, description=description)


def preview_image(html: str, page_url: str) -> str:
    return page_metadata(html, page_url).image


def _summary_text(source: Source, description: str, max_chars: int) -> str:
    """Publisher summary plus the search snippet, without repeating one inside the other."""
    snippet = source.snippet.strip()
    if not description or not snippet:
        text = description or snippet
    elif snippet in description or description in snippet:
        text = max(description, snippet, key=len)
    else:
        text = f"{description}\n\n{snippet}"
    return text[:max_chars]


def _extract_one(
    source: Source,
    client: httpx.Client,
    agent_reach: AgentReachClient | None,
    *,
    max_bytes: int,
    max_chars: int,
) -> Source:
    status = 0
    description = ""
    try:
        status, html = fetch_html(source.url, client, max_bytes)
        if status == 200:
            source.link_status = "ok"
            meta = page_metadata(html, source.url)
            source.image_url, description = meta.image, meta.description
            if is_paywalled(html):
                # Don't treat the free teaser as the article, and don't try to
                # read around the paywall: use the publisher's own summary.
                source.paywalled = True
                if description or source.snippet:
                    source.text, source.extraction = _summary_text(source, description, max_chars), "summary"
                log.info("Paywalled: %s (using the publisher's summary)", source.domain)
                return source
            text = trafilatura.extract(html, url=source.url, include_comments=False,
                                       include_tables=False, favor_precision=True) or ""
            if len(text) >= MIN_TEXT_CHARS:
                source.text, source.extraction = text[:max_chars], "full"
                return source
        elif status in (404, 410):
            source.link_status = "broken"
            return source
        else:
            source.link_status = "blocked"   # 401/403/429/5xx: the page exists but refused us
    except UnsafeAddress as exc:
        log.warning("Skipping %s: %s", source.domain, exc)
        source.link_status = "broken"
        return source
    except httpx.HTTPError as exc:
        log.info("Fetch failed for %s: %s", source.domain, type(exc).__name__)
        source.link_status = "blocked"

    if agent_reach is not None:
        try:
            text = agent_reach.read(source.url)
            if len(text) >= MIN_TEXT_CHARS:
                source.text, source.extraction = text[:max_chars], "agent-reach"
                if source.link_status != "ok":
                    source.link_status = "ok"
        except AgentReachError as exc:
            log.info("Agent-Reach read failed for %s: %s", source.domain, exc)
    if source.extraction == "snippet" and description:
        source.text, source.extraction = _summary_text(source, description, max_chars), "summary"
    log.info("Extracted %s via %s (HTTP %s)", source.domain, source.extraction, status or "-")
    return source


def extract_sources(
    sources: list[Source],
    agent_reach: AgentReachClient | None,
    *,
    timeout_seconds: float,
    max_bytes: int,
    max_chars: int,
    workers: int = 6,
) -> list[Source]:
    """Fill in page text. Sources whose link is broken are dropped."""
    with httpx.Client(timeout=timeout_seconds, headers={"User-Agent": USER_AGENT}, follow_redirects=False) as client:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            done = list(pool.map(
                lambda s: _extract_one(s, client, agent_reach, max_bytes=max_bytes, max_chars=max_chars),
                sources,
            ))
    kept = [s for s in done if s.link_status != "broken"]
    counts = {kind: sum(s.extraction == kind for s in kept) for kind in ("full", "agent-reach", "summary", "snippet")}
    log.info("Extraction: %s; dropped %d broken link(s)", counts, len(done) - len(kept))
    return kept
