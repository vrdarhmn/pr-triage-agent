from __future__ import annotations

from pathlib import Path

import pytest

from pr_triage.config import Settings

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        sandbox=False,  # type: ignore[call-arg]
        github_token=None,
        webhook_secret="s3cret",
    )


def case_diff(case_id: str) -> str:
    return (EVALS / "cases" / case_id / "pr.diff").read_text()
