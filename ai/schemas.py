"""Pydantic models for Claude's structured output.

Each model doubles as the JSON Schema passed to `claude -p --json-schema`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CheckItem(BaseModel):
    source_id: str = Field(description="The ID of the source this item is based on, such as S1")
    headline: str = Field(description="A neutral headline of at most 15 words")
    summary: str = Field(description="One sentence saying what happened")


class ConnectionCheck(BaseModel):
    """Output of the Milestone 1 connection check."""

    items: list[CheckItem] = Field(description="One item per source, in the order given")
