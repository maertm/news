"""Entry point for the research agent.

    python main.py run                   # research enabled topics, post to Discord
    python main.py run --dry-run         # same, but print the report instead of posting
    python main.py run --topic ai        # one topic only
    python main.py check                 # connection check (Claude, Tavily, Agent-Reach, Discord)
    python main.py check --claude-only   # skip Tavily (no credits used)
    python main.py check --search-only   # skip Claude
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from ai.claude_cli import ClaudeCLI, ClaudeError
from ai.schemas import ConnectionCheck
from notify import discord_webhook
from notify.discord_webhook import DiscordError
from research.agent_reach import AgentReachClient, AgentReachError
from research.search import SearchResult, TavilyClient, TavilyError
import pipeline
from utils.config import AppConfig, load_config, load_topics
from utils.logger import setup_logging

log = logging.getLogger("main")

CHECK_QUERY = "artificial intelligence"
AGENT_REACH_TEST_URL = "https://example.com/"

SAMPLE_SOURCES = [
    SearchResult(
        title="Sample: city council approves new cycling lanes",
        url="https://example.com/cycling",
        content="The council voted 7-2 on Monday to build 12 km of protected cycling lanes by 2028.",
    ),
    SearchResult(
        title="Sample: library extends weekend opening hours",
        url="https://example.com/library",
        content="From March the central library will open until 8 pm on Saturdays and Sundays.",
    ),
]


def check_discord() -> int:
    """Show which webhook each enabled topic posts through, and whether it works. Posts nothing."""
    failed = needed = False
    checked: dict[str, str] = {}   # URL -> result, so a shared webhook is checked once
    for topic in load_topics():
        if not topic.enabled:
            continue
        name, url = discord_webhook.webhook_for(topic)
        if not url:
            print(f"[needed] Discord: {topic.name} has no webhook: {name} is not set")
            needed = True
            continue
        if url not in checked:
            try:
                info = discord_webhook.check_webhook(url, name=name)
                checked[url] = f"webhook '{info.name}' (channel {info.channel_id}), from {name}"
            except DiscordError as exc:
                print(f"[fail] Discord: {exc}")
                checked[url] = ""
                failed = True
        if checked[url]:
            fallback = f"; {topic.webhook} is not set, so this is the main channel" if topic.webhook not in (None, name) else ""
            print(f"[ok] Discord: {topic.name} -> {checked[url]}{fallback}")
    if needed:
        print(f"         {discord_webhook.SETUP_HINT}")
    print("     Nothing was posted")
    return 1 if failed else 0


def check_agent_reach(config: AppConfig) -> int:
    if not config.agent_reach.enabled:
        print("[skip] Agent-Reach: disabled in config.yaml")
        return 0
    client = AgentReachClient(config.agent_reach.binary, timeout_seconds=config.agent_reach.timeout_seconds)
    print(f"[ok] Agent-Reach installed: {client.version()}")
    text = client.read(AGENT_REACH_TEST_URL)
    if not text.strip():
        print(f"[fail] Agent-Reach read {AGENT_REACH_TEST_URL} but got no text")
        return 1
    print(f"[ok] Agent-Reach: read {len(text)} characters from {AGENT_REACH_TEST_URL}")
    return 0


def run_check(config: AppConfig, *, use_claude: bool, use_search: bool) -> int:
    if check_discord():
        return 1
    sources = SAMPLE_SOURCES

    if use_search and check_agent_reach(config):
        return 1

    if use_search:
        with TavilyClient(
            os.environ.get("TAVILY_API_KEY", ""), timeout_seconds=config.tavily.timeout_seconds
        ) as tavily:
            response = tavily.search(CHECK_QUERY, topic="news", time_range="day", max_results=3)
        print(f"[ok] Tavily: {len(response.results)} results, {response.credits_used} credit(s) used")
        for r in response.results:
            print(f"     - {r.title} <{r.url}>")
        if not response.results:
            print("[fail] Tavily returned no results")
            return 1
        sources = response.results

    if not use_claude:
        return 0

    claude = ClaudeCLI(
        config.claude.binary,
        timeout_seconds=config.claude.timeout_seconds,
        max_calls=config.claude.max_calls_per_run,
    )
    method = claude.require_subscription()
    print(f"[ok] Claude Code auth method: {method} (subscription)")

    # Claude sees source IDs only; code maps the IDs back to URLs afterwards.
    by_id = {f"S{i}": s for i, s in enumerate(sources, start=1)}
    payload = [
        {"id": sid, "title": s.title, "published": s.published_date, "text": s.content[:1500]}
        for sid, s in by_id.items()
    ]
    choice = config.claude.filter
    result = claude.call(
        prompt="Summarise each source on standard input. Cite each by its id.",
        system="You summarise news sources for a research digest. Be factual and neutral.",
        input_text=json.dumps(payload, ensure_ascii=False, indent=1),
        output_model=ConnectionCheck,
        model=choice.model,
        effort=choice.effort,
    )
    s = result.stats
    print(
        f"[ok] Claude: structured output validated ({s.model}, {s.attempts} attempt(s), "
        f"tokens: {s.input_tokens} in + {s.cache_read_tokens + s.cache_creation_tokens} cached in"
        f" / {s.output_tokens} out, {s.duration_ms / 1000:.1f}s)"
    )

    unknown = [item.source_id for item in result.data.items if item.source_id not in by_id]
    for item in result.data.items:
        if item.source_id in by_id:
            print(f"     - [{item.source_id}] {item.headline}\n       {item.summary}\n       {by_id[item.source_id].url}")
    if unknown:
        print(f"[fail] Claude cited unknown source IDs: {unknown}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local AI research agent")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Milestone 1: prove Claude and Tavily connections work")
    group = check.add_mutually_exclusive_group()
    group.add_argument("--claude-only", action="store_true", help="skip Tavily and use built-in sample text")
    group.add_argument("--search-only", action="store_true", help="skip Claude")
    run_cmd = sub.add_parser("run", help="research topics and post reports to Discord")
    run_cmd.add_argument("--dry-run", action="store_true", help="build the report but don't post it")
    run_cmd.add_argument("--topic", action="append", help="topic slug to run (repeatable); default: all enabled")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    setup_logging(args.log_level)
    config = load_config()

    try:
        if args.command == "check":
            return run_check(config, use_claude=not args.search_only, use_search=not args.claude_only)
        if args.command == "run":
            topics = load_topics()
            if args.topic:
                unknown = set(args.topic) - {t.slug for t in topics}
                if unknown:
                    print(f"[fail] Unknown topic slug(s): {', '.join(sorted(unknown))}")
                    return 2
                topics = [t for t in topics if t.slug in args.topic]
            else:
                topics = [t for t in topics if t.enabled]
            if not topics:
                print("[fail] No topics to run. Enable one in config/topics.yaml.")
                return 2
            return pipeline.run(config, topics, dry_run=args.dry_run)
    except (ClaudeError, TavilyError, DiscordError, AgentReachError) as exc:
        print(f"[fail] {type(exc).__name__}: {exc}")
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
