from datetime import date, datetime, timezone

import httpx
import pytest

import pipeline
from ai.claude_cli import ClaudeError
from notify import discord_webhook
from notify.discord_webhook import DiscordError, build_report, render_markdown, snow_text, text_length
from research import snow
from research.search import TavilyError
from research.snow import RESORTS, SnowError, fetch_snow_report, parse_resort, parse_station, yesterday_in_japan
from storage.database import Database
from tests.test_delivery import URL, config, finding, texts
from utils.config import Topic, load_topics

NOW = datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc)      # 16:00 on the 23rd in Japan
DAY = date(2026, 12, 22)
TOPIC = Topic(slug="hakuba-snow", name="Hakuba Snow", description="d", snow_report="hakuba", light_analysis=True)

STATION = {"20261223000000": {"snow": [31, 0], "snow24h": [12, 0]}}


def resort_page(new="8", depth="115", updated="2026/12/23 08:04 Update", columns=None):
    cells = columns or [("Area / Item", "Top"), ("Weather", "Snow"), ("Temperature(℃)", "-6"),
                        ("Snow Depth(cm)", depth), ("today’s snowfall(cm)", new), ("Total snowfall(cm)", "315"),
                        ("Snow Condition", "Corn Snow Snow")]
    return (f'<html><body><p class="detail_date">{updated}</p><div class="area_detail_table"><table>'
            f'<tr>{"".join(f"<th>{h}</th>" for h, _ in cells)}</tr>'
            f'<tr>{"".join(f"<td>{v}</td>" for _, v in cells)}</tr></table></div>'
            '<div class="area_detail_table"><table><tr><th>lift name</th></tr></table></div></body></html>')


def overview(**statuses):
    return "<html><body>" + "".join(
        f'<a class="report-link" href="https://www.hakubavalley.com/en/weather_en/detail_{k}_en/">'
        f'<div class="slope_status"><span class="status-label">{v}</span></div></a>' for k, v in statuses.items()
    ) + "</body></html>"


def fetch(*, station=STATION, front="<html></html>", default=None, now=NOW, **pages):
    """fetch_snow_report against fake sites. A page given as an int is an HTTP error."""
    def handler(request):
        if request.url.host == "www.jma.go.jp":
            return httpx.Response(station) if isinstance(station, int) else httpx.Response(200, json=station)
        key = request.url.path.rstrip("/").rsplit("/", 1)[-1].removeprefix("detail_").removesuffix("_en")
        body = front if key == "weather" else pages.get(key, default or resort_page())
        return httpx.Response(body) if isinstance(body, int) else httpx.Response(200, text=body)

    return fetch_snow_report(now, transport=httpx.MockTransport(handler))


# --------------------------------------------------------------- reading

def test_yesterday_is_japans_not_utcs():
    assert yesterday_in_japan(datetime(2026, 12, 22, 14, 59, tzinfo=timezone.utc)) == date(2026, 12, 21)
    assert yesterday_in_japan(datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)) == date(2026, 12, 22)


def test_station_reads_the_whole_of_yesterday():
    s = parse_station(STATION, DAY, "Hakuba village")
    assert (s.snowfall_cm, s.depth_cm) == (12, 31)


@pytest.mark.parametrize("data", [{}, {"20261223000000": {}}, {"20261223000000": {"snow24h": [0, 4]}},
                                  {"20261223000000": {"snow24h": [None, None]}}])
def test_missing_or_low_quality_station_readings_are_not_reported_as_zero(data):
    assert parse_station(data, DAY, "x") is None


def test_resort_report_is_read():
    r = parse_resort(resort_page(), "Happo-One", "Partially Open")
    assert (r.new_cm, r.depth_cm, r.season_cm, r.temperature_c) == (8, 115, 315, -6)
    assert (r.weather, r.surface, r.updated.hour) == ("Snow", "Corn Snow", 8)


def test_columns_are_matched_by_heading_not_position():
    swapped = [("Snow Condition", "Powder"), ("today’s snowfall(cm)", "8"), ("Snow Depth(cm)", "115")]
    r = parse_resort(resort_page(columns=swapped), "x")
    assert (r.new_cm, r.depth_cm, r.surface) == (8, 115, "Powder")


@pytest.mark.parametrize("html", [resort_page(new="", depth=""), resort_page(updated=""), "<html></html>"])
def test_blank_resort_report_is_none(html):
    assert parse_resort(html, "Iwatake") is None


def test_unclear_new_snow_is_left_unknown():
    assert parse_resort(resort_page(new="10-15"), "x").new_cm is None
    assert parse_resort(resort_page(new="１５"), "x").new_cm == 15      # full-width digits


def test_reports_older_than_yesterday_are_left_out():
    report = fetch(happo=resort_page(new="40", updated="2026/12/21 08:00 Update"),
                   goryu=resort_page(updated="2026/12/22 08:00 Update"))
    assert report.no_report == ["Happo-One"]
    assert "Goryu" in [r.name for r in report.resorts]


def test_open_resorts_come_first_then_most_new_snow():
    report = fetch(front=overview(norikura="Before Opening", happo="Partially Open", goryu="Partially Open"),
                   norikura=resort_page(new="50"), happo=resort_page(new="20"), goryu=resort_page(new="30"))
    names = [r.name for r in report.resorts]
    assert names[:2] == ["Goryu", "Happo-One"] and names[-1] == "Norikura"


def test_one_source_failing_keeps_the_other():
    assert fetch(station=503).stations == [] and len(fetch(station=503).resorts) == len(RESORTS)
    only_stations = fetch(front=500, default=500)
    assert len(only_stations.stations) == 2 and only_stations.resorts == []


def test_one_odd_page_does_not_lose_the_rest():
    report = fetch(happo=resort_page(updated="2026/13/45 08:00 Update"), goryu="<!-- -->", tsugaike=404)
    assert set(report.no_report) == {"Happo-One", "Goryu", "Tsugaike"} and len(report.resorts) == 7


def test_nothing_readable_is_an_error_not_zero_snow():
    with pytest.raises(SnowError):
        fetch(station=500, front=500, default=500)


# --------------------------------------------------------------- showing

def test_snowfall_text():
    text = snow_text(fetch(iwatake=resort_page(new="", depth="")))
    assert text.startswith("### Snowfall for Tue 22 Dec\n- **Hakuba village:** 12 cm")
    assert "**On the mountain: 8 cm new** at the open resorts" in text
    assert "- **Tsugaike:** 8 cm new · 115 cm deep · 315 cm this season · -6 °C · snow · corn snow (Wed 08:04)" in text
    assert "- No current report: Iwatake" in text
    assert "Japan Meteorological Agency" in text and "hakubavalley.com" in text


def test_headline_range_ignores_resorts_that_are_not_open():
    text = snow_text(fetch(front=overview(norikura="Before Opening"), norikura=resort_page(new="50"),
                           happo=resort_page(new="3")))
    assert "**On the mountain: 3 to 8 cm new**" in text and "**Norikura:** 50 cm new" in text


def test_failed_sources_are_stated():
    assert "weather stations couldn't be read" in snow_text(fetch(station=500))
    assert "No resort has posted a current report" in snow_text(fetch(default=500))


def test_snowfall_and_news_share_one_card():
    (message,) = build_report("Hakuba Snow", "Daily", "d", [finding(1)], "R", snow=fetch())
    header, snowfall, news = texts(message)
    assert "1 finding" in header and snowfall.startswith("### Snowfall") and news.startswith("### 1.")
    assert message.finding_count == 1 and text_length(message.payload["components"]) <= 4000


def test_snowfall_alone_is_a_full_report():
    (message,) = build_report("Hakuba Snow", "Daily", "d", [], "R", snow=fetch())
    assert len(texts(message)) == 2 and "finding" not in texts(message)[0]
    assert "Snowfall for Tue 22 Dec" in render_markdown("Hakuba Snow", "Daily", "d", [], fetch())


# ------------------------------------------------------------- whole runs

@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the pipeline with fake services. Returns (exit code, posted payloads, researched slugs)."""
    class Fake:
        calls_made = 0
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def require_subscription(self): return "test"

    monkeypatch.setattr(pipeline, "ClaudeCLI", Fake)
    monkeypatch.setattr(pipeline, "TavilyClient", Fake)
    monkeypatch.setattr(pipeline, "fetch_snow_report", lambda now: fetch())
    monkeypatch.setattr(pipeline, "yesterday_in_japan", lambda now: DAY)
    monkeypatch.setenv(discord_webhook.ENV_VAR, URL)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cfg = config()
    cfg.agent_reach.enabled = False
    cfg.storage.database = str(tmp_path / "t.db")

    def go(topics=(TOPIC,), research=lambda topic: [], post=None, **kwargs):
        posted, researched = [], []

        def fake_research(topic, **kw):
            researched.append(topic.slug)
            return research(topic)

        def fake_post(url, payload, **kw):
            if post:
                post()
            posted.append(payload)
            return "m"

        monkeypatch.setattr(pipeline, "research_topic", fake_research)
        monkeypatch.setattr(discord_webhook, "post_message", fake_post)
        return pipeline.run(cfg, list(topics), **kwargs), posted, researched
    return go


def raiser(exc):
    def fail(*args):
        raise exc
    return fail


def test_snowfall_is_posted_without_news_and_only_once_a_day(run):
    code, posted, _ = run()
    assert code == 0 and len(posted) == 1
    assert run()[1] == []                                             # nothing new
    (payload,) = run(research=lambda topic: [finding(1)])[1]          # later news comes without the snowfall
    assert "Snowfall" not in str(payload) and "Headline 1" in str(payload)


def test_failed_post_leaves_the_snowfall_for_the_next_run(run):
    assert run(post=raiser(DiscordError("down")))[:2] == (1, [])
    assert len(run()[1]) == 1


@pytest.mark.parametrize("error", [TavilyError("x"), ClaudeError("x")])
def test_snowfall_is_posted_when_the_news_search_fails(run, error):
    code, posted, _ = run(research=raiser(error))
    assert code == 1 and len(posted) == 1 and "Snowfall" in str(posted[0])


def test_snowfall_is_posted_after_claudes_limit_is_reached(run):
    ai, economy = (Topic(slug=s, name=s, description="d") for s in ("ai", "economy"))
    code, posted, researched = run([ai, economy, TOPIC], research=raiser(pipeline.StopRun("limit")))
    assert code == 1 and researched == ["ai"]                         # no more Claude calls
    assert "Snowfall" in str(posted[0]) and "usage limit" in posted[1]["content"] and len(posted) == 2


def test_news_is_posted_when_the_snowfall_fails(run, monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_snow_report", raiser(SnowError("no figures")))
    code, posted, _ = run(research=lambda topic: [finding(1)])
    assert code == 1 and "Headline 1" in str(posted) and "Snowfall" not in str(posted)


def test_dry_run_shows_the_snowfall_and_posts_nothing(run, capsys):
    run()
    capsys.readouterr()
    assert run(dry_run=True)[1] == []
    assert "Snowfall for Tue 22 Dec" in capsys.readouterr().out       # even when already posted


def test_hakuba_topic_is_light():
    topic = next(t for t in load_topics() if t.slug == "hakuba-snow")
    assert topic.enabled and topic.snow_report == "hakuba" and topic.light_analysis
    assert topic.searches == 1 and len(topic.search_queries) == 1


@pytest.mark.parametrize("light, model", [(True, "h"), (False, "s")])
def test_light_topics_use_the_smaller_model(monkeypatch, light, model):
    class Stop(Exception):
        pass

    seen = []
    monkeypatch.setattr(pipeline, "plan_recent_searches", lambda *a: [])
    monkeypatch.setattr(pipeline, "select_candidates", lambda *a, **k: ["candidate"])
    monkeypatch.setattr(pipeline, "extract_sources", lambda *a, **k: ["source"])

    def fake_analyse(*args, choice, **kw):
        seen.append(choice.model)
        raise Stop

    monkeypatch.setattr(pipeline, "analyse_topic", fake_analyse)

    class FakeDB:
        def reported_urls(self, slug): return set()

    class FakeClaude:
        calls_made = 0

    with pytest.raises(Stop):
        pipeline.research_topic(TOPIC.model_copy(update={"light_analysis": light}), config=config(), db=FakeDB(),
                                tavily=None, claude=FakeClaude(), agent_reach=None, stats=pipeline.RunStats(), now=NOW)
    assert seen == [model]
