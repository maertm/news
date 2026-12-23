"""Each topic can post to its own Discord channel."""

import logging

import pytest
import yaml
from pydantic import ValidationError

import main
import pipeline
from notify import discord_webhook
from notify.discord_webhook import ENV_VAR, DiscordError, WebhookInfo, webhook_for
from tests.test_delivery import config, finding
from utils.config import ROOT, Topic, load_topics
from utils.logger import RedactSecrets

MAIN = "https://discord.com/api/webhooks/1/main-token"
SNOW = "https://discord.com/api/webhooks/2/snow-token"


def topic(slug, webhook=None):
    return Topic(slug=slug, name=slug.title(), description="d", webhook=webhook)


AI, SKI = topic("ai"), topic("ski", "DISCORD_WEBHOOK_SKI")


@pytest.fixture(autouse=True)
def no_real_webhooks(monkeypatch):
    for name in {ENV_VAR, "DISCORD_WEBHOOK_SKI", *(t.webhook for t in load_topics() if t.webhook)}:
        monkeypatch.delenv(name, raising=False)


# -------------------------------------------------------------- settings

def test_topic_uses_its_own_webhook_then_the_main_one(monkeypatch):
    assert webhook_for(SKI) == ("DISCORD_WEBHOOK_SKI", "")
    monkeypatch.setenv(ENV_VAR, MAIN)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", " ")            # GitHub passes unset secrets as empty
    assert webhook_for(SKI) == webhook_for(AI) == (ENV_VAR, MAIN)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", f"{SNOW}\n")
    assert webhook_for(SKI) == ("DISCORD_WEBHOOK_SKI", SNOW)
    assert webhook_for(AI) == (ENV_VAR, MAIN)


@pytest.mark.parametrize("bad", [SNOW, "TAVILY_API_KEY", "discord_webhook_ski", "DISCORD_WEBHOOK_"])
def test_only_webhook_secret_names_are_accepted(bad):
    with pytest.raises(ValidationError, match="name of a secret"):
        topic("ski", bad)


def test_pasted_webhook_address_is_not_repeated_in_the_error(tmp_path):
    path = tmp_path / "topics.yaml"
    path.write_text(yaml.safe_dump({"topics": [{"slug": "a", "name": "A", "description": "d", "webhook": SNOW}]}))
    with pytest.raises(ValidationError) as exc:
        load_topics(path)
    assert "snow-token" not in str(exc.value)


@pytest.mark.parametrize("workflow, command", [("research.yml", "main.py"), ("connection-check.yml", "main.py check")])
def test_workflows_pass_on_every_webhook_in_topics_yaml(workflow, command):
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
    (env,) = [s["env"] for job in jobs.values() for s in job["steps"] if command in s.get("run", "")]
    for name in {ENV_VAR, *(t.webhook for t in load_topics() if t.webhook)}:
        assert env.get(name) == f"${{{{ secrets.{name} }}}}", f"add {name} to {workflow}"


def test_topic_webhooks_are_hidden_in_logs(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)
    record = logging.LogRecord("x", logging.INFO, "", 0, "posting to %s", (SNOW,), None)
    RedactSecrets().filter(record)
    assert record.getMessage() == "posting to <DISCORD_WEBHOOK_SKI>"


# --------------------------------------------------------------- posting

@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the pipeline with fake services. Returns (exit code, [(url, payload), ...], researched slugs)."""
    class Fake:
        calls_made = 0
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def require_subscription(self): return "test"

    monkeypatch.setattr(pipeline, "ClaudeCLI", Fake)
    monkeypatch.setattr(pipeline, "TavilyClient", Fake)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cfg = config()
    cfg.agent_reach.enabled = False
    cfg.storage.database = str(tmp_path / "t.db")

    def go(topics, research=lambda topic: [finding(1)], **kwargs):
        posted, researched = [], []

        def fake_research(topic, **kw):
            researched.append(topic.slug)
            return research(topic)

        monkeypatch.setattr(pipeline, "research_topic", fake_research)
        monkeypatch.setattr(discord_webhook, "post_message",
                            lambda url, payload, **kw: posted.append((url, payload)) or "m")
        return pipeline.run(cfg, topics, **kwargs), posted, researched
    return go


def test_each_topic_posts_to_its_own_channel(run, monkeypatch):
    monkeypatch.setenv(ENV_VAR, MAIN)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)
    code, posted, _ = run([AI, SKI])
    assert code == 0
    assert [(url, title in str(payload)) for (url, payload), title in zip(posted, ("## Ai", "## Ski"))] == [
        (MAIN, True), (SNOW, True)]


def test_unset_topic_webhook_falls_back_to_the_main_channel_and_says_so(run, monkeypatch, capsys):
    monkeypatch.setenv(ENV_VAR, MAIN)
    code, posted, _ = run([SKI])
    assert code == 0 and [url for url, _ in posted] == [MAIN]
    assert "DISCORD_WEBHOOK_SKI is not set, so it posts to the main channel" in capsys.readouterr().out


def test_main_webhook_is_not_needed_when_every_topic_has_its_own(run, monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)
    assert [url for url, _ in run([SKI])[1]] == [SNOW]


@pytest.mark.parametrize("value", ["", "https://example.com/not-discord-secret"])
def test_missing_or_wrong_webhook_stops_before_using_credits(run, monkeypatch, capsys, value):
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", value)
    code, posted, researched = run([SKI])
    out = capsys.readouterr().out
    assert code == 1 and posted == [] and researched == []
    assert "Ski: DISCORD_WEBHOOK_SKI" in out and "not-discord-secret" not in out


def test_dry_run_needs_no_webhook(run):
    code, posted, researched = run([SKI], dry_run=True)
    assert code == 0 and posted == [] and researched == ["ski"]


@pytest.mark.parametrize("main_url, expected", [(MAIN, MAIN), ("", SNOW)])
def test_usage_limit_notice_goes_to_the_main_channel_if_there_is_one(run, monkeypatch, main_url, expected):
    monkeypatch.setenv(ENV_VAR, main_url)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)

    def limit(topic):
        raise pipeline.StopRun("limit")

    ((url, payload),) = run([SKI], research=limit)[1]
    assert url == expected and "usage limit" in payload["content"]


# ------------------------------------------------------ connection check

def test_check_lists_each_topics_channel_and_checks_a_shared_one_once(monkeypatch, capsys):
    checked = []

    def fake_check(url, *, name):
        checked.append(url)
        return WebhookInfo(name="snow hook" if url == SNOW else "main hook", channel_id="42")

    monkeypatch.setattr(main, "load_topics", lambda: [AI, topic("news", "DISCORD_WEBHOOK_NEWS"), SKI])
    monkeypatch.setattr(discord_webhook, "check_webhook", fake_check)
    monkeypatch.setenv(ENV_VAR, MAIN)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)
    assert main.check_discord() == 0
    out = capsys.readouterr().out
    assert "Ai -> webhook 'main hook' (channel 42), from DISCORD_WEBHOOK_URL\n" in out
    assert "News -> webhook 'main hook'" in out and "DISCORD_WEBHOOK_NEWS is not set, so this is the main channel" in out
    assert "Ski -> webhook 'snow hook' (channel 42), from DISCORD_WEBHOOK_SKI\n" in out
    assert checked == [MAIN, SNOW]


def test_check_fails_when_discord_rejects_a_topics_webhook(monkeypatch, capsys):
    def reject(url, *, name):
        raise DiscordError(f"Discord rejected the webhook in {name}")

    monkeypatch.setattr(main, "load_topics", lambda: [SKI])
    monkeypatch.setattr(discord_webhook, "check_webhook", reject)
    monkeypatch.setenv("DISCORD_WEBHOOK_SKI", SNOW)
    assert main.check_discord() == 1
    assert "[fail] Discord: Discord rejected the webhook in DISCORD_WEBHOOK_SKI" in capsys.readouterr().out
