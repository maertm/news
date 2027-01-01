"""Ask Claude to turn a topic's sources into findings."""

from __future__ import annotations

import json
from datetime import datetime

from ai.claude_cli import CallStats, ClaudeCLI
from ai.schemas import FindingDraft, TopicAnalysis
from research.sources import Source
from utils.config import ModelChoice, Topic

SYSTEM_PROMPT = """You are a research analyst preparing a short, factual news digest.

Rules:
- Use only facts stated in the sources. You may use general knowledge only to explain why something matters.
- Cite each finding's sources by their id (such as S3). Never invent ids, links or facts.
- One finding per distinct development. Group every source about the same development, including syndicated or copied articles, into one finding.
- Skip sources that are off-topic, older than the time window, or not about a concrete development.
- category: "recent" for something that has happened; "upcoming" only when a source confirms a scheduled future date (put it in event_date); "trending" when many publishers cover it or a source shows fast-growing attention.
- Mark rumours, predictions and unconfirmed claims speculative, and say so in the summary.
- Mark findings that rest mainly on opinion or analysis pieces as opinion.
- confidence: high = clear reporting, ideally from a primary or established source; medium = credible but limited detail; low = thin, snippet-only or unclear. A "publisher summary only" source is the publisher's own blurb for a paywalled or unreadable article: trust it as far as it goes, but don't infer details it doesn't state.
- Score each factor from 0 to 100 independently. Judge significance against the topic's own scope: national topics against national news, local topics by how much they affect local residents. Be strict: routine items score below 50 for significance.
- Dates as YYYY-MM-DD, or null if unknown.
- Write in Australian English. Be concise and neutral."""


TEXT_TYPES = {
    "full": "full article",
    "agent-reach": "full article",
    "summary": "publisher summary only (article likely paywalled)",
    "snippet": "search snippet only",
}


def analyse_topic(
    claude: ClaudeCLI,
    topic: Topic,
    sources: list[Source],
    *,
    choice: ModelChoice,
    now: datetime,
    window_days: int,
) -> tuple[list[FindingDraft], CallStats]:
    payload = [
        {
            "id": s.id,
            "title": s.title,
            "publisher": s.domain,
            "published": s.published.date().isoformat() if s.published else None,
            "text_type": TEXT_TYPES[s.extraction],
            "text": s.best_text,
        }
        for s in sources
    ]
    if topic.max_article_age_hours:
        window = (f"published in the last {topic.max_article_age_hours} hours, favouring the most recent. "
                  "Leave out developments first reported before then, even if a newer article repeats them.")
    else:
        window = f"published in the last {window_days} day(s), favouring the most recent."
    prompt = (
        f"Topic: {topic.name}\n"
        f"What counts: {topic.description.strip()}\n"
        f"Today (UTC): {now.date().isoformat()}\n"
        f"Time window: {window}\n"
        f"Identify up to {topic.max_findings + 3} distinct developments from the sources on standard input, "
        "most important first."
    )
    result = claude.call(
        prompt=prompt,
        system=SYSTEM_PROMPT,
        input_text=json.dumps(payload, ensure_ascii=False, indent=1),
        output_model=TopicAnalysis,
        model=choice.model,
        effort=choice.effort,
    )
    return result.data.findings, result.stats
