"""Load config/config.yaml, config/topics.yaml and secrets from .env."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "config.yaml"
DEFAULT_TOPICS_PATH = ROOT / "config" / "topics.yaml"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class _Strict(BaseModel):
    # Reject unknown keys so a typo in the YAML fails loudly. Errors leave out the
    # value, in case a webhook address or key was pasted into a file by mistake.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ModelChoice(_Strict):
    model: str
    effort: Effort | None = None


class ClaudeSettings(_Strict):
    binary: str | None = None
    filter: ModelChoice
    analysis: ModelChoice
    timeout_seconds: int = 300
    max_calls_per_run: int = 20


class TavilySettings(_Strict):
    search_depth: Literal["basic", "advanced"] = "basic"
    max_results: int = 5
    timeout_seconds: int = 30


class AgentReachSettings(_Strict):
    enabled: bool = True
    binary: str | None = None
    timeout_seconds: int = 90


class ResearchSettings(_Strict):
    timezone: str = "Australia/Sydney"
    searches_per_topic: int = 3
    results_per_query: int = 8
    max_sources: int = 12
    source_text_chars: int = 3500
    fetch_timeout_seconds: int = 15
    fetch_max_bytes: int = 2_000_000
    repeat_headline_similarity: float = 0.85
    repeat_lookback_days: int = 30


class StorageSettings(_Strict):
    database: str = "data/agent.db"


class DiscordSettings(_Strict):
    username: str = "Research Agent"
    max_retries: int = 3
    # Article pictures: a small thumbnail beside each finding when the article
    # has a preview image (default), a full-width image, or none.
    image_style: Literal["thumbnail", "large", "none"] = "thumbnail"


class AppConfig(_Strict):
    claude: ClaudeSettings
    tavily: TavilySettings
    agent_reach: AgentReachSettings = AgentReachSettings()
    research: ResearchSettings = ResearchSettings()
    storage: StorageSettings = StorageSettings()
    discord: DiscordSettings = DiscordSettings()


class Topic(_Strict):
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str
    enabled: bool = True
    description: str
    search_queries: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    preferred_domains: list[str] = Field(default_factory=list)
    blocked_domains: list[str] = Field(default_factory=list)
    max_findings: int = 5
    min_score: int = 55
    # Search window and Tavily index. Local topics with little coverage
    # suit "month" and "general" (which also finds council and event pages).
    time_range: Literal["day", "week", "month"] = "week"
    search_topic: Literal["news", "general"] = "news"
    # Hard age limit: articles older than this, or with no date, are never reported.
    # Searches then use it in place of time_range.
    max_article_age_hours: int | None = Field(default=None, ge=1)
    # Optional per-topic overrides of the research settings in config.yaml.
    searches: int | None = Field(default=None, ge=1, le=5)      # brief: max 5 a day, follow-ups included
    max_sources: int | None = Field(default=None, ge=1, le=25)
    # Search focus. preferred_domains_mode: "prefer" ranks those sites higher
    # but still searches the whole web; "restrict" searches only them.
    preferred_domains_mode: Literal["off", "prefer", "restrict"] = "off"
    # Tavily country boost, lowercase English name (e.g. "australia"); general searches only.
    country: str | None = None
    # If set, a result must mention at least one of these (in its title,
    # snippet or web address) or it is dropped before Claude sees it.
    require_any: list[str] = Field(default_factory=list)
    # Start the report with yesterday's measured snowfall (research/snow.py).
    # It uses no search credits or Claude calls, so it is posted even with no news.
    snow_report: Literal["hakuba"] | None = None
    # Show the latest rate for a currency pair, such as "AUD/JPY" (research/exchange.py).
    exchange_rate: str | None = Field(default=None, pattern=r"^[A-Z]{3}/[A-Z]{3}$")
    # Use the smaller Claude model (claude.filter in config.yaml) for this topic.
    light_analysis: bool = False
    # The channel to post to: the NAME of the secret holding its webhook URL.
    # Without one, or while that secret isn't set, the topic posts to the main
    # channel (DISCORD_WEBHOOK_URL).
    webhook: str | None = None

    def oldest_article(self, now: datetime) -> datetime | None:
        """The earliest publication time this topic accepts, or None if it has no age limit."""
        return now - timedelta(hours=self.max_article_age_hours) if self.max_article_age_hours else None

    @field_validator("webhook")
    @classmethod
    def _webhook_is_a_secret_name(cls, value: str | None) -> str | None:
        # The prefix also marks it as a secret for utils/logger.py.
        if value is not None and not re.fullmatch(r"DISCORD_WEBHOOK_[A-Z0-9_]+", value):
            raise ValueError(
                "webhook must be the name of a secret, such as DISCORD_WEBHOOK_SNOW (capitals, digits and "
                "underscores), never the webhook address itself")
        return value


class TopicsFile(_Strict):
    topics: list[Topic]


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    load_dotenv(ROOT / ".env")
    with open(path, encoding="utf-8") as fh:
        return AppConfig.model_validate(yaml.safe_load(fh))


def load_topics(path: Path = DEFAULT_TOPICS_PATH) -> list[Topic]:
    with open(path, encoding="utf-8") as fh:
        topics = TopicsFile.model_validate(yaml.safe_load(fh)).topics
    slugs = [t.slug for t in topics]
    if len(slugs) != len(set(slugs)):
        raise ValueError("Topic slugs in topics.yaml must be unique")
    return topics
