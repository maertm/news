"""Turn a topic into the searches for one run.

Milestone 2 plans recent-news searches only. Upcoming events and trend
searches are added in Milestone 5.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.config import Topic

# Search window in days, and how fast recency scores fade (half-life in hours).
WINDOW_DAYS = {"day": 1, "week": 7, "month": 30}
RECENCY_HALF_LIFE_HOURS = {"day": 24.0, "week": 72.0, "month": 240.0}


@dataclass(frozen=True)
class PlannedSearch:
    query: str
    topic: str = "news"          # Tavily index: news or general
    time_range: str = "week"


def plan_recent_searches(topic: Topic, max_searches: int) -> list[PlannedSearch]:
    queries = topic.search_queries or [f"{topic.name} news", *topic.keywords]
    unique = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
    return [
        PlannedSearch(query=q, topic=topic.search_topic, time_range=topic.time_range)
        for q in unique[:max_searches]
    ]
