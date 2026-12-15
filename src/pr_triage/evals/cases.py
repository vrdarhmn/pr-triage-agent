"""Load eval cases: a diff against evals/base_repo plus the expected outcome."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..diff import parse_unified_diff


@dataclass
class SeededBug:
    path: str
    anchor: str
    category: str
    line: int  # line in the new file, resolved from the anchor


@dataclass
class EvalCase:
    id: str
    title: str
    body: str
    diff: str
    risk: list[str]
    tests: str
    bugs: list[SeededBug] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.bugs


def default_root() -> Path:
    return Path(__file__).resolve().parents[3] / "evals"


def load_cases(root: Path | None = None, only: list[str] | None = None) -> list[EvalCase]:
    root = root or default_root()
    cases = []
    for d in sorted((root / "cases").iterdir()):
        if not (d / "case.toml").exists() or (only and d.name not in only):
            continue
        meta = tomllib.loads((d / "case.toml").read_text(encoding="utf-8"))
        diff = (d / "pr.diff").read_text(encoding="utf-8")
        patch = parse_unified_diff(diff)
        bugs = []
        for b in meta.get("bugs", []):
            fd = patch.get(b["path"])
            lines = [n for n, text in (fd.added.items() if fd else []) if b["anchor"] in text]
            if not lines:
                raise ValueError(
                    f"{d.name}: anchor {b['anchor']!r} is not an added line in {b['path']}"
                )
            bugs.append(SeededBug(b["path"], b["anchor"], b["category"], lines[0]))
        cases.append(
            EvalCase(
                d.name, meta["title"], meta["body"], diff, list(meta["risk"]), meta["tests"], bugs
            )
        )
    return cases
