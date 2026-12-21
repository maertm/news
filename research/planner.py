"""Turn a topic into the searches for one run.

Milestone 2 plans recent-news searches only. Upcoming events and trend
searches are added in Milestone 5.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.config import Topic


@dataclass(frozen=True)
class PlannedSearch:
    query: str
    topic: str = "news"          # Tavily topic
    time_range: str = "week"     # recent news: last 7 days; recency scoring favours the last 72 hours


def plan_recent_searches(topic: Topic, max_searches: int) -> list[PlannedSearch]:
    queries = topic.search_queries or [f"{topic.name} news", *topic.keywords]
    unique = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
    return [PlannedSearch(query=q) for q in unique[:max_searches]]
