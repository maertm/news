"""Load config/config.yaml and secrets from .env."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "config.yaml"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class _Strict(BaseModel):
    # Reject unknown keys so a typo in the YAML fails loudly.
    model_config = ConfigDict(extra="forbid")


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


class AppConfig(_Strict):
    claude: ClaudeSettings
    tavily: TavilySettings
    agent_reach: AgentReachSettings = AgentReachSettings()


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    load_dotenv(ROOT / ".env")
    with open(path, encoding="utf-8") as fh:
        return AppConfig.model_validate(yaml.safe_load(fh))
