from datetime import datetime, timedelta, timezone

import pytest

from ai.schemas import FactorScores, FindingDraft
from research.extractor import UnsafeAddress, check_public_url
from research.planner import plan_recent_searches
from research.search import SearchResult
from research.sources import Source, select_candidates
from scoring.scoring import rank_findings, recency_score
from utils.config import Topic
from utils.helpers import headline_similarity, normalise_url, parse_date

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def topic(**overrides):
    base = dict(slug="ai", name="AI", description="AI news", search_queries=["a", "b", "a", "c"],
                exclusions=["coupon"], blocked_domains=["spam.example"], max_findings=2, min_score=50)
    base.update(overrides)
    return Topic(**base)


def source(sid, url, *, extraction="full", published=NOW, domain=None):
    return Source(id=sid, url=url, normalised_url=normalise_url(url), title=f"T{sid}",
                  domain=domain or url.split("/")[2], snippet="snip", published=published,
                  search_score=0.5, extraction=extraction)


def draft(headline="Big AI news", ids=("S1",), rel=90, sig=90, trend=50, **kw):
    return FindingDraft(
        headline=headline, category=kw.get("category", "recent"), summary="Summary.", why_it_matters="Why.",
        published_date=kw.get("published_date"), event_date=kw.get("event_date"), organisations=[],
        key_facts=[], source_ids=list(ids), confidence=kw.get("confidence", "high"),
        speculative=False, opinion=False,
        scores=FactorScores(relevance=rel, significance=sig, trending_evidence=trend),
    )


# ---------------------------------------------------------------- helpers

def test_normalise_url_strips_tracking_and_www():
    a = normalise_url("https://www.Example.com/story/?utm_source=x&id=5#top")
    b = normalise_url("http://example.com/story?id=5")
    assert a == b == "https://example.com/story?id=5"


def test_parse_date_formats():
    assert parse_date("2026-12-20") == datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert parse_date("Mon, 21 Dec 2026 01:00:00 GMT") == datetime(2026, 12, 21, 1, tzinfo=timezone.utc)
    assert parse_date("2026-12-21T10:00:00Z").hour == 10
    assert parse_date("garbage") is None


def test_headline_similarity():
    assert headline_similarity("OpenAI releases GPT-6", "OpenAI releases GPT-6!") > 0.95
    assert headline_similarity("OpenAI releases GPT-6", "EU passes chip subsidy law") < 0.5


def test_planner_dedupes_and_caps():
    assert [p.query for p in plan_recent_searches(topic(), 2)] == ["a", "b"]


# ---------------------------------------------------------------- filter

def test_select_candidates_filters_in_code():
    results = [
        SearchResult(title="Good", url="https://news.example/1", content="AI thing", score=0.9),
        SearchResult(title="Good dup", url="https://www.news.example/1?utm_source=x", content="AI", score=0.8),
        SearchResult(title="Spam", url="https://sub.spam.example/2", content="AI", score=0.95),
        SearchResult(title="Coupon deal", url="https://deals.example/3", content="AI", score=0.7),
        SearchResult(title="Old", url="https://news.example/old", content="AI", score=0.6),
        SearchResult(title="Fine", url="https://other.example/4", content="AI", score=0.5),
    ]
    kept = select_candidates(results, topic(), already_reported={"https://news.example/old"}, limit=5)
    assert [s.url for s in kept] == ["https://news.example/1", "https://other.example/4"]
    assert [s.id for s in kept] == ["S1", "S2"]


@pytest.mark.parametrize("limit_hours, expected", [(36, ["new", "edge"]), (None, ["new", "edge", "old", "undated"])])
def test_age_limit_drops_old_and_undated_articles(limit_hours, expected):
    ages = {"new": 2, "edge": 35, "old": 37, "undated": None}
    results = [
        SearchResult(title=name, url=f"https://news.example/{name}", content="AI",
                     published_date=None if age is None else (NOW - timedelta(hours=age)).isoformat())
        for name, age in ages.items()
    ]
    limited = topic(max_article_age_hours=limit_hours)
    kept = select_candidates(results, limited, already_reported=set(), limit=5, oldest=limited.oldest_article(NOW))
    assert [s.title for s in kept] == expected


# --------------------------------------------------------------- extractor

@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "http://localhost/x", "http://10.0.0.5/", "file:///etc/passwd"])
def test_private_and_non_web_addresses_are_refused(url):
    with pytest.raises(UnsafeAddress):
        check_public_url(url)


# ----------------------------------------------------------------- scoring

def test_recency_decays_gradually():
    assert recency_score("recent", NOW - timedelta(hours=10), None, NOW) == 100
    assert recency_score("recent", NOW - timedelta(hours=96), None, NOW) == pytest.approx(50, abs=0.5)
    assert recency_score("recent", None, None, NOW) == 40
    assert recency_score("upcoming", None, NOW + timedelta(days=3), NOW) == 100
    assert recency_score("upcoming", None, NOW - timedelta(days=3), NOW) == 0


def test_rank_findings_scores_filters_and_orders():
    sources = [source("S1", "https://a.example/1"), source("S2", "https://b.example/2"),
               source("S3", "https://c.example/3", extraction="snippet")]
    drafts = [
        draft("Minor thing", ids=["S3"], rel=40, sig=20),                       # below min score
        draft("Second story", ids=["S3"], rel=80, sig=70),                      # snippet only
        draft("Top story", ids=["S1", "S2", "S9"], rel=95, sig=90, trend=60),   # S9 unknown: ignored
        draft("No sources", ids=["S9"]),
    ]
    ranked = rank_findings(drafts, sources, topic(), NOW, reported_headlines=[], repeat_similarity=0.85)
    assert [f.draft.headline for f in ranked] == ["Top story", "Second story"]
    top, second = ranked
    assert top.rank == 1 and not top.single_source and len(top.sources) == 2
    assert second.confidence == "medium" and "based on search snippets only" in second.notes
    assert second.single_source
    assert set(top.components) == {"relevance", "significance", "recency", "trending"}


def test_rank_findings_drops_reported_headlines():
    sources = [source("S1", "https://a.example/1")]
    ranked = rank_findings([draft("OpenAI launches new model")], sources, topic(), NOW,
                           reported_headlines=["OpenAI launches a new model"], repeat_similarity=0.85)
    assert ranked == []


def test_interleave_takes_results_from_each_search_in_turn():
    from research.sources import interleave
    a = [SearchResult(title=f"a{i}", url=f"https://a.example/{i}") for i in range(3)]
    b = [SearchResult(title=f"b{i}", url=f"https://b.example/{i}") for i in range(1)]
    assert [r.title for r in interleave([a, b])] == ["a0", "b0", "a1", "a2"]


def test_topic_overrides_are_bounded():
    from pydantic import ValidationError
    assert topic(searches=5, max_sources=16).searches == 5
    with pytest.raises(ValidationError):
        topic(searches=6)   # brief: at most 5 searches per topic per day


# ------------------------------------------------------------------ images

def test_preview_image_reads_og_image_and_resolves_relative_links():
    from research.extractor import preview_image
    html = '<html><head><meta property="og:image" content="/img/lead.jpg"><title>x</title></head><body></body></html>'
    assert preview_image(html, "https://news.example/story") == "https://news.example/img/lead.jpg"


@pytest.mark.parametrize("content", ["http://insecure.example/a.jpg", "data:image/png;base64,AAAA", ""])
def test_preview_image_rejects_non_https(content):
    from research.extractor import preview_image
    html = f'<html><head><meta property="og:image" content="{content}"></head><body></body></html>'
    assert preview_image(html, "https://news.example/story") == ""


# --------------------------------------------------------------- age limit

def test_age_limit_drops_new_articles_about_older_stories():
    sources = [source("S1", "https://a.example/1"), source("S2", "https://b.example/2"), source("S3", "https://c.example/3")]
    drafts = [
        draft("Resort closed last week", ("S1",), published_date="2026-12-17"),
        draft("Lift opens today", ("S2",), published_date="2026-12-20"),
        draft("Storm warning issued", ("S3",)),          # no date from Claude: the article's own date counts
    ]

    def headlines(**overrides):
        chosen = rank_findings(drafts, sources, topic(max_findings=5, **overrides), NOW,
                               reported_headlines=[], repeat_similarity=0.85)
        return {f.draft.headline for f in chosen}

    assert headlines(max_article_age_hours=36) == {"Lift opens today", "Storm warning issued"}
    assert "Resort closed last week" in headlines()


# ------------------------------------------------------------ local topics

def test_planner_uses_topic_window_and_index():
    planned = plan_recent_searches(topic(time_range="month", search_topic="general"), 1)[0]
    assert (planned.topic, planned.time_range) == ("general", "month")


def test_monthly_topics_fade_more_slowly():
    ten_days = NOW - timedelta(days=10)
    weekly = recency_score("recent", ten_days, None, NOW, half_life_hours=72)
    monthly = recency_score("recent", ten_days, None, NOW, half_life_hours=240)
    assert weekly == pytest.approx(12.5, abs=0.1)    # 216 h past the first day = 3 half-lives of 72 h
    assert monthly == pytest.approx(53.6, abs=0.1)   # 216 h = 0.9 of a 240 h half-life


# ------------------------------------------------------------------ paywalls

PAYWALLED_HTML = """<html><head>
<meta property="og:description" content="Council approves the foreshore upgrade after a two-year review.">
<script type="application/ld+json">{"@type": "NewsArticle", "isAccessibleForFree": false}</script>
</head><body><p>Subscribe to read more.</p></body></html>"""


class _Reader:
    """Stand-in for Agent-Reach that records which pages it was asked to read."""
    def __init__(self, text=""):
        self.text, self.urls = text, []

    def read(self, url):
        self.urls.append(url)
        return self.text


def _extract(monkeypatch, html, *, status=200, reader=None, snippet="snip"):
    from research import extractor
    monkeypatch.setattr(extractor, "fetch_html", lambda url, client, max_bytes: (status, html))
    s = Source(id="S1", url="https://paper.example/story", normalised_url="paper.example/story",
               title="t", domain="paper.example", snippet=snippet, published=NOW, search_score=1)
    return extractor._extract_one(s, None, reader, max_bytes=10_000, max_chars=3_500)


def test_paywalled_page_uses_publisher_summary_and_skips_agent_reach(monkeypatch):
    reader = _Reader("x" * 1000)
    s = _extract(monkeypatch, PAYWALLED_HTML, reader=reader)
    assert s.paywalled and s.extraction == "summary"
    assert s.text == "Council approves the foreshore upgrade after a two-year review.\n\nsnip"
    assert reader.urls == []   # never try to read around a paywall


def test_unreadable_page_falls_back_to_publisher_summary(monkeypatch):
    html = '<html><head><meta name="description" content="Short publisher blurb."></head><body></body></html>'
    s = _extract(monkeypatch, html, reader=_Reader(""), snippet="Short publisher blurb.")
    assert not s.paywalled and s.extraction == "summary" and s.text == "Short publisher blurb."


def test_page_without_summary_keeps_snippet(monkeypatch):
    s = _extract(monkeypatch, "<html><body></body></html>", reader=None)
    assert s.extraction == "snippet" and s.text == ""


def test_free_full_text_source_becomes_primary_link():
    paywalled = source("S1", "https://paper.example/1", extraction="summary")
    paywalled.paywalled = True
    free = source("S2", "https://free.example/2", extraction="full")
    ranked = rank_findings([draft("Story", ids=["S1", "S2"], rel=90, sig=80)], [paywalled, free],
                           topic(), NOW, reported_headlines=[], repeat_similarity=0.85)
    assert ranked[0].primary_url == "https://free.example/2"
    assert [s.id for s in ranked[0].sources] == ["S2", "S1"]
    assert ranked[0].notes == []   # a free source carries it: no downgrade


def test_summary_only_finding_is_downgraded_and_marked():
    paywalled = source("S1", "https://paper.example/1", extraction="summary")
    paywalled.paywalled = True
    ranked = rank_findings([draft("Story", ids=["S1"], rel=90, sig=80)], [paywalled],
                           topic(), NOW, reported_headlines=[], repeat_similarity=0.85)
    assert ranked[0].confidence == "medium"
    assert ranked[0].notes == ["based on publisher summaries only", "paywalled"]


# ------------------------------------------------------------- search focus

def test_require_any_drops_results_that_dont_mention_the_area():
    results = [
        SearchResult(title="Roadworks in St Albans, Hertford", url="https://uk.example/a", content="UK"),
        SearchResult(title="Crash closes road", url="https://geelongindy.example/st-albans-park-crash", content="x"),
        SearchResult(title="Council news", url="https://c.example/b", content="City of Greater Geelong rates"),
    ]
    kept = select_candidates(results, topic(require_any=["St Albans Park", "Geelong"]),
                             already_reported=set(), limit=10)
    assert [s.title for s in kept] == ["Crash closes road", "Council news"]


def test_tavily_receives_country_and_preferred_domains():
    import httpx
    from research.search import TavilyClient
    sent = []

    def handler(request):
        sent.append(__import__("json").loads(request.content))
        return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})

    client = TavilyClient("tvly-test")
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    client.search("q", topic="general", include_domains=["a.example"], include_domains_mode="prefer",
                  country="australia")
    client.search("q", topic="news", country="australia")
    assert sent[0]["country"] == "australia" and sent[0]["include_domains_mode"] == "prefer"
    assert "country" not in sent[1]   # Tavily rejects country outside general searches
