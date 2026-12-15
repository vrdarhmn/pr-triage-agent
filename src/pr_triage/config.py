"""Settings, read from environment variables with the PRT_ prefix."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRT_", env_file=".env", extra="ignore")

    # Agent
    model: str = "claude-sonnet-5-5"
    fallback_model: str | None = "claude-sonnet-5"
    subagent_model: str = "claude-haiku-5-5"  # the test runner only runs and summarises
    effort: Effort = "medium"
    max_turns: int = 40
    max_budget_usd: float = Field(default=1.00, gt=0)
    run_tests: bool = True
    sandbox: bool = True
    sandbox_nested: bool = False  # weaker bubblewrap mode for unprivileged containers
    test_timeout_s: int = 600

    # When to skip the agent and post a rules-only review
    max_diff_lines: int = 3000
    max_files: int = 80

    # GitHub: a personal token, or a GitHub App (app id + private key file)
    github_token: SecretStr | None = None
    github_app_id: str | None = None
    github_private_key_path: Path | None = None
    github_api_url: str = "https://api.github.com"
    webhook_secret: SecretStr | None = None
    review_event: Literal["COMMENT", "REQUEST_CHANGES"] = "COMMENT"
    label_prefix: str = "risk:"

    # Storage and tracing
    data_dir: Path = Path(".prt")
    otel_exporter: Literal["none", "console", "otlp"] = "none"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "queue.sqlite3"

    @property
    def runs_path(self) -> Path:
        return self.data_dir / "runs.jsonl"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # The agent runs the pull request's tests, which is untrusted code. Keep the
    # GitHub credentials out of the environment that those tests inherit.
    for name in ("PRT_GITHUB_TOKEN", "PRT_WEBHOOK_SECRET", "GITHUB_TOKEN", "GH_TOKEN"):
        os.environ.pop(name, None)
    return settings
