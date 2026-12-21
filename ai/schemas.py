"""Pydantic models for Claude's structured output.

Each model doubles as the JSON Schema passed to `claude -p --json-schema`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CheckItem(BaseModel):
    source_id: str = Field(description="The ID of the source this item is based on, such as S1")
    headline: str = Field(description="A neutral headline of at most 15 words")
    summary: str = Field(description="One sentence saying what happened")


class ConnectionCheck(BaseModel):
    """Output of the Milestone 1 connection check."""

    items: list[CheckItem] = Field(description="One item per source, in the order given")


# --------------------------------------------------------------- analysis


class FactorScores(BaseModel):
    relevance: int = Field(ge=0, le=100, description="How closely this matches the topic description")
    significance: int = Field(
        ge=0, le=100, description="Impact, scale, novelty, and whether it is a real decision or result"
    )
    trending_evidence: int = Field(
        ge=0, le=100, description="How much the sources show broad or fast-growing coverage"
    )


class FindingDraft(BaseModel):
    headline: str = Field(description="Neutral headline, at most 15 words")
    category: Literal["recent", "upcoming", "trending"] = Field(
        description="recent: has happened; upcoming: a source confirms a future date; "
        "trending: many publishers or fast-growing attention"
    )
    summary: str = Field(description="Two or three sentences on what happened")
    why_it_matters: str = Field(description="One or two sentences")
    published_date: str | None = Field(description="YYYY-MM-DD of the earliest report, or null")
    event_date: str | None = Field(description="YYYY-MM-DD of a confirmed scheduled event, or null")
    organisations: list[str] = Field(description="Organisations involved, at most 5")
    key_facts: list[str] = Field(description="Up to 4 short facts, with numbers and dates where available")
    source_ids: list[str] = Field(min_length=1, description="IDs of every source covering this development")
    confidence: Literal["high", "medium", "low"]
    speculative: bool = Field(description="True for rumours, predictions or unconfirmed claims")
    opinion: bool = Field(description="True if this rests mainly on opinion or analysis rather than reporting")
    scores: FactorScores


class TopicAnalysis(BaseModel):
    findings: list[FindingDraft] = Field(description="Distinct developments, most important first")
