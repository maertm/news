from datetime import datetime, timezone

import httpx
import pytest

import pipeline
from ai.schemas import FactorScores, FindingDraft
from notify import discord_webhook
from notify.discord_webhook import DiscordError, build_report, pack_messages, post_message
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

def test_report_disables_mentions_and_links_sources():
    payloads = build_report("AI", "Daily", "Mon 21 Dec 2026", [finding(1)], "Research Agent")
    assert len(payloads) == 1
    p = payloads[0]
    assert p["allowed_mentions"] == {"parse": []}
    assert p["embeds"][0]["title"].startswith("AI · Daily")
    embed = p["embeds"][1]
    assert embed["url"] == "https://news1.example/story"
    assert "[news1.example](https://news1.example/story)" in embed["fields"][-1]["value"]
    assert "single source" in embed["fields"][2]["value"]


def test_messages_respect_embed_count_and_character_limits():
    many = [finding(i) for i in range(1, 15)]
    payloads = build_report("AI", "Daily", "d", many, "R")
    assert all(len(p["embeds"]) <= 10 for p in payloads)
    assert sum(len(p["embeds"]) for p in payloads) == 15

    big = [{"title": "x", "description": "y" * 2000} for _ in range(5)]
    packed = pack_messages(big, "R")
    assert all(sum(discord_webhook.embed_chars(e) for e in p["embeds"]) <= 6000 for p in packed)
    assert [len(p["embeds"]) for p in packed] == [2, 2, 1]   # 2 x 2,001 chars fit under 5,800; 3 don't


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
    first_message_findings = len(flaky.calls[0]["embeds"]) - 1
    assert len(delivered) == first_message_findings
    assert 0 < first_message_findings < 6
    db.close()


# --------------------------------------------------------------- images

def test_thumbnail_is_default_when_article_has_an_image():
    f = finding(1)
    f.sources[0].image_url = "https://cdn.example/pic.jpg"
    embed = build_report("AI", "Daily", "d", [f], "R")[0]["embeds"][1]
    assert embed["thumbnail"] == {"url": "https://cdn.example/pic.jpg"}
    assert "image" not in embed


def test_no_image_when_article_has_none():
    embed = build_report("AI", "Daily", "d", [finding(1)], "R")[0]["embeds"][1]
    assert "thumbnail" not in embed and "image" not in embed


@pytest.mark.parametrize("style, key", [("large", "image"), ("none", None)])
def test_image_style_setting(style, key):
    f = finding(1)
    f.sources[0].image_url = "https://cdn.example/pic.jpg"
    embed = build_report("AI", "Daily", "d", [f], "R", image_style=style)[0]["embeds"][1]
    assert ("image" in embed) == (key == "image")
    assert "thumbnail" not in embed


def test_image_falls_back_to_next_source():
    f = finding(1)
    extra = Source(id="S9", url="https://other.example/x", normalised_url="https://other.example/x", title="t",
                   domain="other.example", snippet="", published=NOW, search_score=1, image_url="https://cdn.other/p.png")
    f.sources.append(extra)
    assert f.image_url == "https://cdn.other/p.png"
