"""Rank Claude's findings in code.

Claude scores relevance, significance and trending evidence. Code works out
recency (or closeness of an upcoming event), the publisher count, the
weighted total, confidence adjustments, and repeats. Every component is
kept so weights can be tuned per topic later (Milestone 4).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from ai.schemas import FindingDraft
from research.planner import RECENCY_HALF_LIFE_HOURS
from research.sources import FREE_TEXT, Source
from utils.config import Topic
from utils.helpers import headline_similarity, parse_date

log = logging.getLogger(__name__)

WEIGHTS: dict[str, dict[str, float]] = {
    "recent":   {"relevance": 0.35, "significance": 0.35, "recency": 0.20, "trending": 0.10},
    "trending": {"relevance": 0.30, "significance": 0.25, "recency": 0.15, "trending": 0.30},
    "upcoming": {"relevance": 0.35, "significance": 0.35, "recency": 0.20, "trending": 0.10},
}

_DOWNGRADE = {"high": "medium", "medium": "low", "low": "low"}
_ACCESS_RANK = {"full": 0, "agent-reach": 0, "summary": 1, "snippet": 2}


@dataclass
class RankedFinding:
    draft: FindingDraft
    sources: list[Source]
    components: dict[str, float]
    total: float
    confidence: str
    single_source: bool
    rank: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def primary_url(self) -> str:
        return self.sources[0].url

    @property
    def image_url(self) -> str:
        """The first preview image among the finding's sources, primary source first."""
        return next((s.image_url for s in self.sources if s.image_url), "")

    @property
    def importance(self) -> str:
        return "High" if self.total >= 80 else "Medium" if self.total >= 65 else "Low"


def recency_score(
    category: str, published: datetime | None, event: datetime | None, now: datetime,
    half_life_hours: float = 72.0,
) -> float:
    """Gradual decay: full marks for 24 hours, then halving every `half_life_hours`
    (72 for weekly topics, longer for monthly ones).
    For upcoming events: full marks within 7 days, then halving every 30 days."""
    if category == "upcoming":
        if event is None:
            return 30.0
        days_until = (event - now).total_seconds() / 86400
        if days_until < -1:
            return 0.0
        return 100.0 if days_until <= 7 else 100.0 * 0.5 ** ((days_until - 7) / 30)
    if published is None:
        return 40.0
    age_hours = max(0.0, (now - published).total_seconds() / 3600)
    return 100.0 if age_hours <= 24 else 100.0 * 0.5 ** ((age_hours - 24) / half_life_hours)


def publisher_score(publishers: int) -> float:
    return min(100.0, (publishers - 1) * 25.0)


def rank_findings(
    drafts: list[FindingDraft],
    sources: list[Source],
    topic: Topic,
    now: datetime,
    *,
    reported_headlines: list[str],
    repeat_similarity: float,
) -> list[RankedFinding]:
    by_id = {s.id: s for s in sources}
    oldest = topic.oldest_article(now)
    ranked: list[RankedFinding] = []

    for draft in drafts:
        cited = [by_id[i] for i in dict.fromkeys(draft.source_ids) if i in by_id]
        unknown = [i for i in draft.source_ids if i not in by_id]
        if unknown:
            log.warning("Finding %r cited unknown source ids %s", draft.headline, unknown)
        if not cited:
            log.warning("Dropping finding with no valid sources: %r", draft.headline)
            continue
        if any(headline_similarity(draft.headline, h) >= repeat_similarity for h in reported_headlines):
            log.info("Dropping repeat of an earlier report: %r", draft.headline)
            continue

        # The articles are recent enough, but one may be retelling an older story.
        # Claude gives only a date, so whole days are compared.
        first_reported = parse_date(draft.published_date)
        if oldest and first_reported and first_reported.date() < oldest.date():
            log.info("Dropping older story, first reported %s: %r", draft.published_date, draft.headline)
            continue

        # Primary URL: a free, fully readable source first (so the main link
        # isn't paywalled when a free one covers the story), then search order.
        cited.sort(key=lambda s: (_ACCESS_RANK.get(s.extraction, 2), s.paywalled, s.id))
        publishers = len({s.domain for s in cited})
        dates = [s.published for s in cited if s.published]
        published = first_reported or (min(dates) if dates else None)
        event = parse_date(draft.event_date)

        components = {
            "relevance": float(draft.scores.relevance),
            "significance": float(draft.scores.significance),
            "recency": round(recency_score(draft.category, published, event, now,
                                           RECENCY_HALF_LIFE_HOURS[topic.time_range]), 1),
            "trending": round(0.6 * publisher_score(publishers) + 0.4 * draft.scores.trending_evidence, 1),
        }
        weights = WEIGHTS[draft.category]
        total = round(sum(weights[k] * components[k] for k in weights), 1)

        confidence, notes = draft.confidence, []
        if all(s.extraction not in FREE_TEXT for s in cited):
            confidence = _DOWNGRADE[confidence]
            if any(s.extraction == "summary" for s in cited):
                notes.append("based on publisher summaries only")
            else:
                notes.append("based on search snippets only")
        if all(s.paywalled for s in cited):
            notes.append("paywalled")
        if draft.speculative:
            notes.append("speculative")
        if draft.opinion:
            notes.append("opinion/analysis")

        ranked.append(RankedFinding(
            draft=draft, sources=cited, components=components, total=total,
            confidence=confidence, single_source=publishers == 1, notes=notes,
        ))

    qualified = [f for f in ranked if f.total >= topic.min_score]
    qualified.sort(key=lambda f: f.total, reverse=True)
    chosen = qualified[: topic.max_findings]
    for i, finding in enumerate(chosen, start=1):
        finding.rank = i
    log.info(
        "Ranking %s: %d drafts, %d valid, %d above min score %d, %d chosen",
        topic.slug, len(drafts), len(ranked), len(qualified), topic.min_score, len(chosen),
    )
    return chosen
