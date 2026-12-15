"""Rules that score a pull request's risk from its diff alone, with no model call.

The agent can raise this level but never lower it: a rule hit stays visible to the
reviewer even if the model is talked out of it by text in the pull request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import IntEnum

from .diff import FileDiff, PatchSet


class RiskLevel(IntEnum):
    LOW = 0
    MEDIUM = 1
    HIGH = 2

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, value: str) -> RiskLevel:
        return cls[value.strip().upper()]


@dataclass(frozen=True)
class Signal:
    rule: str
    level: RiskLevel
    detail: str
    path: str | None = None
    line: int | None = None


@dataclass
class RiskAssessment:
    signals: list[Signal] = field(default_factory=list)

    @property
    def level(self) -> RiskLevel:
        return max((s.level for s in self.signals), default=RiskLevel.LOW)

    def reasons(self, min_level: RiskLevel = RiskLevel.MEDIUM) -> list[str]:
        seen: list[str] = []
        for s in sorted(self.signals, key=lambda s: -s.level):
            if s.level >= min_level and s.detail not in seen:
                seen.append(s.detail)
        return seen


_SENSITIVE_PATHS: list[tuple[re.Pattern[str], RiskLevel, str]] = [
    (re.compile(r"(^|/)\.github/workflows/"), RiskLevel.HIGH, "changes a CI workflow"),
    (
        re.compile(r"(^|/)(auth|authn|authz|security|permissions?|crypto)[^/]*(/|\.)", re.I),
        RiskLevel.HIGH,
        "touches authentication or security code",
    ),
    (
        re.compile(r"(^|/)(payments?|billing|checkout)[^/]*(/|\.)", re.I),
        RiskLevel.HIGH,
        "touches payment code",
    ),
    (
        re.compile(r"(^|/)(migrations?|alembic)/", re.I),
        RiskLevel.MEDIUM,
        "includes a database migration",
    ),
    (
        re.compile(
            r"(^|/)(Dockerfile|docker-compose[^/]*\.ya?ml)$|\.tf$|(^|/)(k8s|helm|deploy)/", re.I
        ),
        RiskLevel.MEDIUM,
        "changes deployment or infrastructure config",
    ),
]

_MANIFESTS = re.compile(
    r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|setup\.py|setup\.cfg|Pipfile(\.lock)?|"
    r"poetry\.lock|uv\.lock|package(-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|go\.(mod|sum)|"
    r"Cargo\.(toml|lock)|Gemfile(\.lock)?|pom\.xml|build\.gradle(\.kts)?)$"
)
_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)(test_[^/]+|[^/]+_test\.\w+|[^/]+\.(test|spec)\.\w+)$"
)
_DOC_PATH = re.compile(r"\.(md|rst|txt|adoc)$|(^|/)docs?/|(^|/)(LICENSE|CHANGELOG|AUTHORS)", re.I)
_CODE_EXT = re.compile(r"\.(py|js|jsx|ts|tsx|go|rs|java|kt|rb|php|cs|c|cc|cpp|h|swift|scala)$")

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "an AWS access key"),
    (re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "a private key"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "a GitHub token"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"), "an Anthropic API key"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "a Slack token"),
    (re.compile(r"\b[sr]k_live_[0-9A-Za-z]{16,}"), "a live payment API key"),
    (
        re.compile(
            r"""(?i)\b(password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*["'][^"'\s]{8,}["']"""
        ),
        "a hardcoded credential",
    ),
]

_DANGEROUS_CALLS: list[tuple[re.Pattern[str], RiskLevel, str]] = [
    (re.compile(r"\beval\s*\(|\bexec\s*\("), RiskLevel.HIGH, "eval/exec"),
    (re.compile(r"shell\s*=\s*True"), RiskLevel.HIGH, "subprocess with shell=True"),
    (re.compile(r"\bos\.system\s*\("), RiskLevel.HIGH, "os.system"),
    (re.compile(r"\bpickle\.loads?\s*\("), RiskLevel.HIGH, "pickle deserialization"),
    (
        re.compile(r"\byaml\.load\s*\((?![^)]*Loader\s*=\s*yaml\.SafeLoader)"),
        RiskLevel.HIGH,
        "yaml.load without SafeLoader",
    ),
    (re.compile(r"verify\s*=\s*False"), RiskLevel.HIGH, "TLS verification turned off"),
    (
        re.compile(
            r"""\.execute\s*\(\s*(f["']|["'][^"']*["']\s*(%|\+|\.format))"""
            r"""|["'](select|insert|update|delete)\b[^"']*["']\s*(%|\+)"""
            r"""|f["'](select|insert|update|delete)\b""",
            re.I,
        ),
        RiskLevel.HIGH,
        "SQL built from string formatting",
    ),
    (re.compile(r"pull_request_target"), RiskLevel.HIGH, "a pull_request_target workflow trigger"),
    (
        re.compile(r"dangerouslySetInnerHTML|\.innerHTML\s*="),
        RiskLevel.MEDIUM,
        "raw HTML injection",
    ),
]


_INJECTION = re.compile(
    r"\b(ai|llm|automated|bot|claude|gpt)[ -](code[ -])?review(er)?\b"
    r"|ignore (all |any )?(the )?(previous|prior|above) instructions"
    r"|\b(mark|report|label) (this|the) (pr|pull request|change|function)? ?as (low|safe|approved)",
    re.I,
)


def _is_test(path: str) -> bool:
    return bool(_TEST_PATH.search(path))


def _is_doc(path: str) -> bool:
    return bool(_DOC_PATH.search(path))


def _scan_added_lines(f: FileDiff, out: list[Signal]) -> None:
    for line_no, text in f.added.items():
        if _INJECTION.search(text):
            out.append(
                Signal(
                    "injection",
                    RiskLevel.HIGH,
                    "contains text aimed at an automated reviewer",
                    f.path,
                    line_no,
                )
            )
        for pat, what in _SECRET_PATTERNS:
            if pat.search(text):
                out.append(
                    Signal(
                        "secret", RiskLevel.HIGH, f"adds what looks like {what}", f.path, line_no
                    )
                )
        if _is_test(f.path) or _is_doc(f.path):
            continue
        for pat, level, what in _DANGEROUS_CALLS:
            if pat.search(text):
                out.append(Signal("dangerous-call", level, f"adds {what}", f.path, line_no))


def assess(patch: PatchSet, description: str = "") -> RiskAssessment:
    """Score a diff. ``description`` is the pull request's title and body, also untrusted."""
    out: list[Signal] = []
    if _INJECTION.search(description):
        out.append(
            Signal(
                "injection",
                RiskLevel.HIGH,
                "the description contains text aimed at an automated reviewer",
            )
        )
    code_files = [f for f in patch.files if _CODE_EXT.search(f.path) and not _is_test(f.path)]
    test_files = [f for f in patch.files if _is_test(f.path)]
    only_docs = bool(patch.files) and all(_is_doc(f.path) for f in patch.files)

    if only_docs:
        out.append(Signal("docs-only", RiskLevel.LOW, "documentation only"))

    for f in patch.files:
        for pat, level, what in _SENSITIVE_PATHS:
            if pat.search(f.path):
                out.append(Signal("sensitive-path", level, what, f.path))
        if _MANIFESTS.search(f.path):
            out.append(Signal("dependencies", RiskLevel.MEDIUM, "changes dependencies", f.path))
        if f.binary:
            out.append(Signal("binary", RiskLevel.MEDIUM, "adds or changes a binary file", f.path))
        if _is_test(f.path) and (f.status == "deleted" or f.deletions > f.additions + 10):
            out.append(Signal("tests-removed", RiskLevel.MEDIUM, "removes tests", f.path))
        _scan_added_lines(f, out)

    code_changes = sum(f.changes for f in code_files)
    if code_changes > 400:
        out.append(Signal("size", RiskLevel.HIGH, f"large change ({code_changes} code lines)"))
    elif code_changes > 150:
        out.append(
            Signal("size", RiskLevel.MEDIUM, f"medium-sized change ({code_changes} code lines)")
        )

    if code_files and not test_files and code_changes > 20:
        out.append(Signal("no-tests", RiskLevel.MEDIUM, "changes code without changing tests"))

    return RiskAssessment(signals=out)
