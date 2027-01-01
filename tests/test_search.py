import json

import httpx
import pytest

from research.search import TavilyClient, TavilyError

KEY = "tvly-test-key-123"


def client_with(handler):
    return TavilyClient(KEY, transport=httpx.MockTransport(handler))


def test_search_sends_expected_request_and_parses_results():
    seen = {}

    def handler(request: httpx.Request):
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "query": "ai",
                "results": [
                    {"title": "T", "url": "https://a.example/1", "content": "C", "score": 0.9,
                     "published_date": "Mon, 21 Dec 2026 01:00:00 GMT"}
                ],
                "response_time": 0.5,
                "usage": {"credits": 1},
            },
        )

    with client_with(handler) as tavily:
        response = tavily.search("ai", time_range="day", max_results=3, exclude_domains=["spam.example"])

    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["body"]["topic"] == "news"
    assert seen["body"]["time_range"] == "day"
    assert seen["body"]["max_results"] == 3
    assert seen["body"]["exclude_domains"] == ["spam.example"]
    assert "include_domains" not in seen["body"]
    assert response.results[0].url == "https://a.example/1"
    assert response.credits_used == 1
    assert tavily.credits_used == 1


def test_credits_fall_back_to_depth_when_usage_missing():
    def handler(request):
        return httpx.Response(200, json={"query": "q", "results": []})

    with client_with(handler) as tavily:
        assert tavily.search("q", search_depth="advanced").credits_used == 2


def test_start_date_replaces_time_range_and_drops_undated_pages():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"query": "q", "results": []})

    with client_with(handler) as tavily:
        tavily.search("q", topic="general", time_range="day", start_date="2026-12-19")
    assert seen["body"]["start_date"] == "2026-12-19"
    assert seen["body"]["filter_by_published_date"] is True
    assert "time_range" not in seen["body"]


def test_http_error_does_not_leak_key():
    def handler(request):
        return httpx.Response(401, json={"detail": {"error": "Unauthorized"}})

    with client_with(handler) as tavily, pytest.raises(TavilyError) as exc:
        tavily.search("q")
    assert "401" in str(exc.value)
    assert KEY not in str(exc.value)


def test_missing_key_is_rejected():
    with pytest.raises(TavilyError):
        TavilyClient("")


def test_general_index_requests_published_dates():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"query": "q", "results": []})

    with client_with(handler) as tavily:
        tavily.search("q", topic="general", time_range="month")
    assert seen["body"]["include_published_date"] is True
    assert seen["body"]["time_range"] == "month"
