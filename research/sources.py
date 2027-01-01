"""Candidate sources and the code-only filter that runs before Claude."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from research.search import SearchResult
from utils.config import Topic
from utils.helpers import domain_matches, domain_of, normalise_url, parse_date

log = logging.getLogger(__name__)

# full / agent-reach: article text; summary: the publisher's own summary
# (paywalled or unreadable pages); snippet: only the search snippet.
Extraction = Literal["full", "agent-reach", "summary", "snippet"]
FREE_TEXT = ("full", "agent-reach")
LinkStatus = Literal["ok", "blocked", "broken", "unchecked"]


@dataclass
class Source:
    id: str                      # S1, S2, ... shown to Claude
    url: str
    normalised_url: str
    title: str
    domain: str
    snippet: str
    published: datetime | None
    search_score: float
    text: str = ""
    extraction: Extraction = "snippet"
    link_status: LinkStatus = "unchecked"
    image_url: str = ""          # the page's preview image (og:image), if any
    paywalled: bool = False      # page marked isAccessibleForFree=false

    @property
    def best_text(self) -> str:
        return self.text or self.snippet


def interleave(result_lists: list[list[SearchResult]]) -> list[SearchResult]:
    """Take results from each search in turn (1st of each, then 2nd of each...),
    so one search can't fill every slot."""
    merged: list[SearchResult] = []
    for i in range(max((len(r) for r in result_lists), default=0)):
        merged.extend(r[i] for r in result_lists if i < len(r))
    return merged


def _plain(text: str) -> str:
    """Lower case, with hyphens, underscores and slashes as spaces, so
    "St Albans Park" also matches .../st-albans-park-crash/."""
    return " ".join(re.sub(r"[-_/+]", " ", text.lower()).split())


def select_candidates(
    results: list[SearchResult],
    topic: Topic,
    *,
    already_reported: set[str],
    limit: int,
    oldest: datetime | None = None,
) -> list[Source]:
    """Drop repeats, blocked sites and clearly irrelevant items; keep the first `limit`.
    With `oldest`, also drop anything published before it or with no date.
    Input order is preserved: pass results already in priority order (see `interleave`)."""
    seen: set[str] = set()
    kept: list[SearchResult] = []
    dropped = {"duplicate": 0, "reported": 0, "blocked": 0, "excluded": 0, "off-topic": 0, "empty": 0,
               "too old": 0, "undated": 0}
    exclusions = [e.lower() for e in topic.exclusions]
    required = [_plain(t) for t in topic.require_any]

    for r in results:
        norm = normalise_url(r.url)
        published = parse_date(r.published_date)
        text = f"{r.title} {r.content}".lower()
        if not r.title.strip() and not r.content.strip():
            dropped["empty"] += 1
        elif norm in seen:
            dropped["duplicate"] += 1
        elif norm in already_reported:
            dropped["reported"] += 1
        elif domain_matches(domain_of(r.url), topic.blocked_domains):
            dropped["blocked"] += 1
        elif any(e in text for e in exclusions):
            dropped["excluded"] += 1
        elif required and not any(t in _plain(f"{text} {r.url}") for t in required):
            dropped["off-topic"] += 1
        elif oldest and published is None:
            dropped["undated"] += 1
        elif oldest and published < oldest:
            dropped["too old"] += 1
        else:
            kept.append(r)
        seen.add(norm)

    log.info("Candidates for %s: kept %d of %d, dropped %s", topic.slug, min(len(kept), limit), len(results), dropped)
    return [
        Source(
            id=f"S{i}",
            url=r.url,
            normalised_url=normalise_url(r.url),
            title=r.title.strip(),
            domain=domain_of(r.url),
            snippet=r.content.strip(),
            published=parse_date(r.published_date),
            search_score=r.score or 0.0,
        )
        for i, r in enumerate(kept[:limit], start=1)
    ]
