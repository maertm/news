from datetime import datetime, timezone

import httpx
import pytest

import pipeline
from ai.schemas import FactorScores, FindingDraft
from notify import discord_webhook
from notify.discord_webhook import DiscordError, build_report, component_count, post_message, text_length
from research.sources import Source
from scoring.scoring import RankedFinding
from storage.database import Database
from utils.config import AppConfig, Topic
from utils.helpers import normalise_url

URL = "https://discord.com/api/webhooks/123/abc-DEF"
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def finding(n, url=None, summary="Summary."):
    url = url or f"https://news{n}.example/story"
    src = Source(id=f"S{n}", url=url, normalised_url=normalise_url(url), title="t", domain=url.split("/")[2],
                 snippet="", published=NOW, search_score=1, extraction="full")
    d = FindingDraft(headline=f"Headline {n}", category="recent", summary=summary, why_it_matters="Why.",
                     published_date="2026-12-21", event_date=None, organisations=["Org"], key_facts=[],
                     source_ids=[src.id], confidence="high", speculative=False, opinion=False,
                     scores=FactorScores(relevance=90, significance=80, trending_evidence=10))
    return RankedFinding(draft=d, sources=[src], components={"relevance": 90}, total=82.0,
                         confidence="high", single_source=True, rank=n)


def config():
    return AppConfig.model_validate({
        "claude": {"filter": {"model": "h"}, "analysis": {"model": "s"}},
        "tavily": {},
    })


TOPIC = Topic(slug="ai", name="Artificial Intelligence", description="d")


# ------------------------------------------------------------- packing

def card(message):
    """The components inside a report message's single card."""
    (container,) = message.payload["components"]
    assert container["type"] == 17
    return container["components"]


def texts(message):
    return [c["content"] for block in card(message) for c in [block, *block.get("components", [])] if "content" in c]


def test_report_is_one_card_with_mentions_disabled_and_sources_linked():
    messages = build_report("AI", "Daily", "Mon 21 Dec 2026", [finding(1), finding(2)], "Research Agent")
    assert len(messages) == 1 and messages[0].finding_count == 2
    p = messages[0].payload
    assert p["allowed_mentions"] == {"parse": []}
    assert p["flags"] == 32768 and "embeds" not in p and "content" not in p
    header, first, second = texts(messages[0])
    assert header.startswith("## AI · Daily") and "2 findings" in header
    assert first.startswith("### 1. [Headline 1](https://news1.example/story)")
    assert first.endswith("-# Published 2026-12-21 · news1.example")   # the headline is its link
    assert second.startswith("### 2. [Headline 2]")


def test_report_leaves_out_score_category_and_confidence():
    text = "\n".join(texts(build_report("AI", "Daily", "d", [finding(1)], "R")[0])).lower()
    for word in ("score", "82", "/100", "category", "recent", "confidence", "single source"):
        assert word not in text


def test_notes_and_event_date_are_kept():
    f = finding(1)
    f.notes = ["paywalled", "speculative"]
    f.draft.event_date = "2027-01-05"
    assert "Event 2027-01-05 · paywalled · speculative" in texts(build_report("AI", "Daily", "d", [f], "R")[0])[1]


def test_brackets_cannot_break_links():
    f = finding(1, url="https://news1.example/a_(b)")
    f.draft.headline = "[Update] Rates"
    assert "[(Update) Rates](https://news1.example/a_%28b%29)" in texts(build_report("AI", "Daily", "d", [f], "R")[0])[1]


def with_extra_source(f, url_length):
    url = "https://extra.example/" + "x" * url_length
    f.sources.append(Source(id="X", url=url, normalised_url=url, title="t", domain="extra.example", snippet="",
                            published=NOW, search_score=1))
    return f


def test_extra_sources_are_linked():
    text = texts(build_report("AI", "Daily", "d", [with_extra_source(finding(1), 3)], "R")[0])[1]
    assert text.endswith("news1.example, [extra.example](https://extra.example/xxx)")


def test_long_report_drops_extra_links_before_using_a_second_message():
    findings = [with_extra_source(finding(i, summary="y" * 500), 300) for i in range(1, 6)]
    messages = build_report("AI", "Daily", "d", findings, "R")
    assert len(messages) == 1 and messages[0].finding_count == 5
    for text in texts(messages[0])[1:]:
        assert text.endswith("example, extra.example")       # still named
        assert "](https://news" in text                      # headline still linked


def test_links_are_kept_when_dropping_them_would_not_save_a_message():
    findings = [with_extra_source(finding(i, summary="y" * 1400), 300) for i in range(1, 6)]
    messages = build_report("AI", "Daily", "d", findings, "R")
    assert len(messages) > 1
    assert all("[extra.example](" in t for m in messages for t in texts(m) if t.startswith("###"))


@pytest.mark.parametrize("summary", ["Summary.", "y" * 700, "z" * 3000])
def test_messages_respect_discord_limits(summary):
    many = [finding(i, summary=summary) for i in range(1, 21)]
    for f in many:
        f.sources[0].image_url = "https://cdn.example/pic.jpg"
    messages = build_report("AI", "Daily", "d", many, "R")
    assert len(messages) > 1 and sum(m.finding_count for m in messages) == 20
    for m in messages:
        assert text_length(m.payload["components"]) <= 4000
        assert component_count(m.payload["components"]) <= 40


# ------------------------------------------------------------- posting

def test_post_retries_rate_limit_then_succeeds():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"retry_after": 0.5})
        return httpx.Response(200, json={"id": "999"})

    slept = []
    message_id = post_message(URL, {"content": "hi"}, transport=httpx.MockTransport(handler), sleep=slept.append)
    assert message_id == "999" and slept == [0.5] and len(calls) == 2
    assert calls[0].url.params["wait"] == "true"
    assert "with_components" not in calls[0].url.params


def test_post_asks_discord_to_show_components():
    calls = []
    transport = httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200, json={"id": "1"}))
    post_message(URL, build_report("AI", "Daily", "d", [finding(1)], "R")[0].payload, transport=transport)
    assert calls[0].url.params["with_components"] == "true"


def test_post_raises_on_client_error_without_leaking_url():
    transport = httpx.MockTransport(lambda r: httpx.Response(400, json={"message": "bad"}))
    with pytest.raises(DiscordError) as exc:
        post_message(URL, {"content": "x"}, transport=transport, sleep=lambda s: None)
    assert "abc-DEF" not in str(exc.value)


# -------------------------------------------------- database and repeats

def test_delivery_is_never_repeated(tmp_path, monkeypatch):
    db = Database(tmp_path / "t.db")
    run_id = db.start_run("daily", False)
    findings = [finding(1), finding(2)]
    ids = db.save_findings(run_id, "ai", findings)

    posted = []
    monkeypatch.setattr(discord_webhook, "post_message", lambda url, payload, **kw: posted.append(payload) or "m1")
    kwargs = dict(config=config(), db=db, run_id=run_id, mode="daily", report_date="d", webhook_url=URL)

    assert pipeline.deliver(TOPIC, findings, ids, **kwargs) == 1
    assert pipeline.deliver(TOPIC, findings, ids, **kwargs) == 0     # same report: skipped
    assert len(posted) == 1

    # Posted sources and headlines now count as repeats for later runs.
    assert db.reported_urls("ai") == {"https://news1.example/story", "https://news2.example/story"}
    assert set(db.reported_headlines("ai", days=30)) == {"Headline 1", "Headline 2"}
    db.close()


def test_findings_marked_delivered_per_message(tmp_path, monkeypatch):
    db = Database(tmp_path / "t.db")
    run_id = db.start_run("daily", False)
    long = "z" * 1400
    findings = [finding(i, summary=long) for i in range(1, 7)]     # forces more than one message
    ids = db.save_findings(run_id, "ai", findings)

    def flaky(url, payload, **kw):
        if len(flaky.calls) == 1:
            raise DiscordError("boom")
        flaky.calls.append(payload)
        return "m"
    flaky.calls = []
    monkeypatch.setattr(discord_webhook, "post_message", flaky)

    with pytest.raises(DiscordError):
        pipeline.deliver(TOPIC, findings, ids, config=config(), db=db, run_id=run_id,
                         mode="daily", report_date="d", webhook_url=URL)
    delivered = {r[0] for r in db.conn.execute("SELECT headline FROM findings WHERE delivered_at IS NOT NULL")}
    first_message_findings = build_report(TOPIC.name, "Daily", "d", findings, "R")[0].finding_count
    assert len(delivered) == first_message_findings
    assert 0 < first_message_findings < 6
    db.close()


# --------------------------------------------------------------- images

def test_each_article_keeps_its_own_thumbnail():
    findings = [finding(1), finding(2)]
    for f in findings:
        f.sources[0].image_url = f"https://cdn.example/{f.rank}.jpg"
    sections = [c for c in card(build_report("AI", "Daily", "d", findings, "R")[0]) if c["type"] == 9]
    assert [s["accessory"] for s in sections] == [
        {"type": 11, "media": {"url": f"https://cdn.example/{n}.jpg"}} for n in (1, 2)
    ]


def test_no_image_when_article_has_none():
    # A section must have an accessory, so a finding without a picture is plain text.
    assert [c["type"] for c in card(build_report("AI", "Daily", "d", [finding(1)], "R")[0])] == [10, 14, 10]


@pytest.mark.parametrize("style, types", [("large", [10, 14, 10, 12]), ("none", [10, 14, 10])])
def test_image_style_setting(style, types):
    f = finding(1)
    f.sources[0].image_url = "https://cdn.example/pic.jpg"
    blocks = card(build_report("AI", "Daily", "d", [f], "R", image_style=style)[0])
    assert [c["type"] for c in blocks] == types
    if style == "large":
        assert blocks[-1]["items"] == [{"media": {"url": "https://cdn.example/pic.jpg"}}]


def test_image_falls_back_to_next_source():
    f = finding(1)
    extra = Source(id="S9", url="https://other.example/x", normalised_url="https://other.example/x", title="t",
                   domain="other.example", snippet="", published=NOW, search_score=1, image_url="https://cdn.other/p.png")
    f.sources.append(extra)
    assert f.image_url == "https://cdn.other/p.png"
