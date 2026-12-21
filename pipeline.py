"""One research run: plan, collect, filter, extract, analyse, rank, store, report.

Usage limits: the run stops calling Claude when the subscription limit or the
per-run call cap is reached. Findings already stored stay stored, a short
notice is posted (unless this is a dry run), and the next run carries on.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ai.analyser import analyse_topic
from ai.claude_cli import (
    ClaudeAuthError,
    ClaudeCallBudgetError,
    ClaudeCLI,
    ClaudeError,
    ClaudeUsageLimitError,
)
from notify import discord_webhook
from research.agent_reach import AgentReachClient, AgentReachError
from research.extractor import extract_sources
from research.planner import WINDOW_DAYS, plan_recent_searches
from research.search import TavilyClient, TavilyError
from research.sources import interleave, select_candidates
from scoring.scoring import RankedFinding, rank_findings
from storage.database import Database
from utils.config import AppConfig, Topic

log = logging.getLogger(__name__)

MODE_LABELS = {"daily": "Daily"}


@dataclass
class TopicOutcome:
    topic: Topic
    findings: list[RankedFinding] = field(default_factory=list)
    posted_messages: int = 0
    error: str = ""


@dataclass
class RunStats:
    search_credits: int = 0
    claude_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class StopRun(Exception):
    """Stop calling Claude for the rest of this run."""


def report_key(topic: Topic, mode: str, report_date: str, findings: list[RankedFinding]) -> str:
    """Same topic, date and findings give the same key, so a report is never posted twice."""
    content = "|".join(sorted(f.primary_url for f in findings))
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    return f"{topic.slug}:{mode}:{report_date}:{digest}"


def research_topic(
    topic: Topic,
    *,
    config: AppConfig,
    db: Database,
    tavily: TavilyClient,
    claude: ClaudeCLI,
    agent_reach: AgentReachClient | None,
    stats: RunStats,
    now: datetime,
) -> list[RankedFinding]:
    r = config.research

    # 1-2. Plan and collect.
    per_search = []
    for planned in plan_recent_searches(topic, topic.searches or r.searches_per_topic):
        response = tavily.search(
            planned.query, topic=planned.topic, time_range=planned.time_range,
            max_results=r.results_per_query, search_depth=config.tavily.search_depth,
            exclude_domains=topic.blocked_domains or None,
            include_domains=topic.preferred_domains if topic.preferred_domains_mode != "off" else None,
            include_domains_mode="prefer" if topic.preferred_domains_mode == "prefer" else "restrict",
            country=topic.country,
        )
        stats.search_credits += response.credits_used
        per_search.append(response.results)

    # 3. Filter in code (repeats, blocked sites, exclusions) before Claude.
    candidates = select_candidates(
        interleave(per_search), topic,
        already_reported=db.reported_urls(topic.slug), limit=topic.max_sources or r.max_sources,
    )
    if not candidates:
        log.info("No new candidates for %s", topic.slug)
        return []

    # 4. Extract page text (Trafilatura, then Agent-Reach, else snippet).
    sources = extract_sources(
        candidates, agent_reach, timeout_seconds=r.fetch_timeout_seconds,
        max_bytes=r.fetch_max_bytes, max_chars=r.source_text_chars,
    )
    if not sources:
        return []

    # 5. Analyse with Claude.
    try:
        drafts, call_stats = analyse_topic(
            claude, topic, sources, choice=config.claude.analysis, now=now,
            window_days=WINDOW_DAYS[topic.time_range],
        )
    except (ClaudeUsageLimitError, ClaudeCallBudgetError) as exc:
        raise StopRun(str(exc)) from exc
    finally:
        stats.claude_calls = claude.calls_made
    stats.input_tokens += call_stats.input_tokens + call_stats.cache_read_tokens + call_stats.cache_creation_tokens
    stats.output_tokens += call_stats.output_tokens

    # 6. Rank and drop repeats.
    return rank_findings(
        drafts, sources, topic, now,
        reported_headlines=db.reported_headlines(topic.slug, r.repeat_lookback_days),
        repeat_similarity=r.repeat_headline_similarity,
    )


def deliver(
    topic: Topic, findings: list[RankedFinding], finding_ids: list[int], *,
    config: AppConfig, db: Database, run_id: int, mode: str, report_date: str, webhook_url: str,
) -> int:
    """Post the report; mark findings delivered message by message. Returns messages posted."""
    payloads = discord_webhook.build_report(
        topic.name, MODE_LABELS[mode], report_date, findings, config.discord.username,
        image_style=config.discord.image_style,
    )
    key = report_key(topic, mode, report_date, findings)
    posted = 0
    next_finding = 0
    for part, payload in enumerate(payloads, start=1):
        # Embeds keep their order: the header comes first, then one per finding.
        count = len(payload["embeds"]) - (1 if part == 1 else 0)
        in_part = finding_ids[next_finding: next_finding + count]
        next_finding += count
        if db.part_delivered(key, part):
            log.info("Report %s part %d already posted; skipping", key, part)
            db.mark_delivered(in_part)
            continue
        message_id = discord_webhook.post_message(webhook_url, payload, max_retries=config.discord.max_retries)
        db.record_delivery(key, part, topic.slug, run_id, "posted", message_id)
        db.mark_delivered(in_part)
        posted += 1
    log.info("Posted %d message(s) for %s", posted, topic.slug)
    return posted


def run(config: AppConfig, topics: list[Topic], *, mode: str = "daily", dry_run: bool = False) -> int:
    started = time.monotonic()
    tz = ZoneInfo(config.research.timezone)
    now = datetime.now(timezone.utc)
    report_date = now.astimezone(tz).strftime("%a %d %b %Y")
    webhook_url = os.environ.get(discord_webhook.ENV_VAR, "")
    if not dry_run and not webhook_url:
        print(f"[fail] {discord_webhook.ENV_VAR} is not set. {discord_webhook.SETUP_HINT}")
        return 1

    claude = ClaudeCLI(config.claude.binary, timeout_seconds=config.claude.timeout_seconds,
                       max_calls=config.claude.max_calls_per_run)
    print(f"[ok] Claude Code auth method: {claude.require_subscription()} (subscription)")

    db = Database(config.storage.database)
    run_id = db.start_run(mode, dry_run)
    stats = RunStats()
    outcomes: list[TopicOutcome] = []
    status, notes = "ok", ""

    agent_reach = None
    if config.agent_reach.enabled:
        try:
            agent_reach = AgentReachClient(config.agent_reach.binary, timeout_seconds=config.agent_reach.timeout_seconds)
        except AgentReachError as exc:
            log.warning("Agent-Reach unavailable, continuing without it: %s", exc)

    try:
        with TavilyClient(os.environ.get("TAVILY_API_KEY", ""), timeout_seconds=config.tavily.timeout_seconds) as tavily:
            for topic in topics:
                outcome = TopicOutcome(topic)
                outcomes.append(outcome)
                try:
                    outcome.findings = research_topic(
                        topic, config=config, db=db, tavily=tavily, claude=claude,
                        agent_reach=agent_reach, stats=stats, now=now,
                    )
                    finding_ids = db.save_findings(run_id, topic.slug, outcome.findings)
                    if outcome.findings and not dry_run:
                        outcome.posted_messages = deliver(
                            topic, outcome.findings, finding_ids, config=config, db=db, run_id=run_id,
                            mode=mode, report_date=report_date, webhook_url=webhook_url,
                        )
                except StopRun as exc:
                    status, notes = "usage_limit", str(exc)
                    outcome.error = notes
                    log.warning("Stopping Claude calls for this run: %s", exc)
                    break
                except ClaudeAuthError:
                    raise
                except (TavilyError, discord_webhook.DiscordError, ClaudeError) as exc:
                    status = "partial"
                    outcome.error = f"{type(exc).__name__}: {exc}"
                    log.error("Topic %s failed: %s", topic.slug, outcome.error)

        if status == "usage_limit" and not dry_run:
            discord_webhook.post_notice(
                webhook_url,
                "Research run paused: the Claude usage limit (or this run's call cap) was reached. "
                "Progress is saved and the next scheduled run will carry on.",
                config.discord.username,
            )
    finally:
        db.finish_run(run_id, status=status, search_credits=stats.search_credits, claude_calls=stats.claude_calls,
                      input_tokens=stats.input_tokens, output_tokens=stats.output_tokens, notes=notes)
        db.close()

    _print_summary(outcomes, report_date, mode, dry_run, stats, time.monotonic() - started)
    return 0 if status == "ok" else 1


def _print_summary(outcomes, report_date, mode, dry_run, stats: RunStats, seconds: float) -> None:
    sections = [discord_webhook.render_markdown(o.topic.name, MODE_LABELS[mode], report_date, o.findings)
                + (f"\n**Error:** {o.error}\n" if o.error else "") for o in outcomes]
    footer = (f"\n---\n{'Dry run: nothing was posted. ' if dry_run else ''}"
              f"Tavily credits: {stats.search_credits} · Claude calls: {stats.claude_calls} · "
              f"tokens in/out: {stats.input_tokens}/{stats.output_tokens} · {seconds:.0f}s\n")
    text = "\n".join(sections) + footer
    print(text)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(text)
    for o in outcomes:
        state = "error" if o.error else ("dry run" if dry_run else f"{o.posted_messages} message(s) posted")
        print(f"[{o.topic.slug}] {len(o.findings)} finding(s), {state}")
