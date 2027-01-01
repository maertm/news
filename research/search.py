"""Tavily web search over its REST API.

Credits: a basic search costs 1 credit, an advanced search 2. The free plan has
1,000 credits a month, and unused credits don't roll over.
"""

from __future__ import annotations

import logging
from typing import Literal

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"

SearchDepth = Literal["basic", "advanced"]
Topic = Literal["general", "news", "finance"]
TimeRange = Literal["day", "week", "month", "year"]

_CREDITS_BY_DEPTH = {"basic": 1, "advanced": 2}


class TavilyError(RuntimeError):
    """A Tavily request failed."""


class SearchResult(BaseModel):
    title: str = ""
    url: str
    content: str = ""
    score: float | None = None
    published_date: str | None = None


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult] = Field(default_factory=list)
    credits_used: int = 0
    response_time: float | None = None


class TavilyClient:
    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float = 30,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise TavilyError("TAVILY_API_KEY is not set")
        self._client = httpx.Client(
            timeout=timeout_seconds,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        self.credits_used = 0

    def __enter__(self) -> TavilyClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def search(
        self,
        query: str,
        *,
        topic: Topic = "news",
        time_range: TimeRange | None = "week",
        start_date: str | None = None,
        max_results: int = 5,
        search_depth: SearchDepth = "basic",
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
        include_domains_mode: Literal["restrict", "prefer"] = "restrict",
        country: str | None = None,
    ) -> SearchResponse:
        body: dict[str, object] = {
            "query": query,
            "topic": topic,
            "search_depth": search_depth,
            "max_results": max_results,
            "include_usage": True,
        }
        if start_date:   # YYYY-MM-DD, used in place of time_range
            body["start_date"] = start_date
            body["filter_by_published_date"] = True   # otherwise undated pages are returned too
        elif time_range:
            body["time_range"] = time_range
        if topic != "news":
            # The news index returns dates automatically; the others only on request.
            body["include_published_date"] = True
        if include_domains:
            body["include_domains"] = include_domains
            body["include_domains_mode"] = include_domains_mode
        if country and topic == "general":   # Tavily accepts country only for general searches
            body["country"] = country
        if exclude_domains:
            body["exclude_domains"] = exclude_domains

        try:
            response = self._client.post(TAVILY_SEARCH_URL, json=body)
        except httpx.HTTPError as exc:
            raise TavilyError(f"Tavily request failed: {type(exc).__name__}") from exc
        if response.status_code != 200:
            # Never include request headers here: they carry the API key.
            raise TavilyError(f"Tavily returned HTTP {response.status_code}: {response.text[:300]}")

        data = response.json()
        credits = (data.get("usage") or {}).get("credits")
        if credits is None:
            credits = _CREDITS_BY_DEPTH[search_depth]
        self.credits_used += int(credits)

        result = SearchResponse(
            query=query,
            results=[SearchResult.model_validate(r) for r in data.get("results", [])],
            credits_used=int(credits),
            response_time=data.get("response_time"),
        )
        log.info("Tavily search ok: %d results, %d credit(s): %r", len(result.results), credits, query)
        return result
