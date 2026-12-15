"""The review the agent returns, and how it is turned into a GitHub review."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .diff import PatchSet
from .risk import RiskAssessment, RiskLevel

Severity = Literal["blocker", "major", "minor", "nit"]
Category = Literal["bug", "security", "tests", "performance", "maintainability", "docs"]
TestStatus = Literal["passed", "failed", "error", "not_run"]

_SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "nit": 3}
_SEVERITY_ICON = {"blocker": "🔴", "major": "🟠", "minor": "🟡", "nit": "⚪"}


class Finding(BaseModel):
    path: str = Field(description="File path relative to the repository root")
    line: int = Field(ge=1, description="Line number in the new version of the file")
    severity: Severity
    category: Category
    title: str = Field(max_length=120, description="One line naming the problem")
    body: str = Field(description="Why it is a problem and how to fix it, in 1 to 4 sentences")


class TestRun(BaseModel):
    __test__ = False  # not a pytest test class

    status: TestStatus
    command: str | None = None
    summary: str = Field(description="One line: counts of passed and failed tests, or why not run")
    failures: list[str] = Field(default_factory=list, description="Failing test ids, at most 10")


class AgentReview(BaseModel):
    """What the agent must return. Its JSON schema is passed to the Agent SDK."""

    risk: Literal["low", "medium", "high"]
    risk_reasons: list[str] = Field(description="1 to 4 short reasons for the risk level")
    summary: str = Field(description="What the pull request does, in 1 to 3 sentences")
    tests: TestRun
    findings: list[Finding] = Field(default_factory=list)


def output_schema() -> dict[str, Any]:
    return AgentReview.model_json_schema()


class RunStats(BaseModel):
    model: str
    cost_usd: float = 0.0
    turns: int = 0
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    tool_calls: int = 0
    denied_tool_calls: int = 0
    subagents: list[str] = Field(default_factory=list)


class TriageResult(BaseModel):
    repo: str
    number: int
    head_sha: str
    risk: Literal["low", "medium", "high"]
    risk_reasons: list[str]
    rule_risk: Literal["low", "medium", "high"]
    summary: str
    tests: TestRun
    findings: list[Finding]
    skipped_agent: str | None = None
    stats: RunStats | None = None


def merge_risk(rules: RiskAssessment, agent: AgentReview | None) -> tuple[RiskLevel, list[str]]:
    """The final level is the higher of the rules and the agent. The agent can't lower it."""
    level = rules.level
    reasons = rules.reasons()
    if agent is not None:
        agent_level = RiskLevel.parse(agent.risk)
        if agent.tests.status == "failed":
            agent_level = max(agent_level, RiskLevel.MEDIUM)
        level = max(level, agent_level)
        reasons = [*agent.risk_reasons, *[r for r in reasons if r not in agent.risk_reasons]]
    if agent is not None and agent.tests.status == "failed" and "tests fail" not in reasons:
        reasons.append("tests fail")
    return level, reasons[:6]


def sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (_SEVERITY_ORDER[f.severity], f.path, f.line))


def render_body(result: TriageResult) -> str:
    risk_icon = {"low": "🟢", "medium": "🟠", "high": "🔴"}[result.risk]
    lines = [f"### {risk_icon} Risk: {result.risk}", ""]
    if result.risk_reasons:
        lines += [f"- {r}" for r in result.risk_reasons] + [""]
    lines += [result.summary, ""]
    t = result.tests
    test_icon = {"passed": "✅", "failed": "❌", "error": "⚠️", "not_run": "⏭️"}[t.status]
    cmd = f" (`{t.command}`)" if t.command else ""
    lines.append(f"**Tests** {test_icon} {t.summary}{cmd}")
    for failure in t.failures[:10]:
        lines.append(f"- `{failure}`")
    lines.append("")
    if result.findings:
        counts: dict[str, int] = {}
        for f in result.findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        tally = ", ".join(
            f"{n} {s}" for s, n in sorted(counts.items(), key=lambda kv: _SEVERITY_ORDER[kv[0]])
        )
        lines.append(f"**Findings:** {tally}")
    else:
        lines.append("**Findings:** none")
    if result.skipped_agent:
        lines += ["", f"_Automated review skipped: {result.skipped_agent}. Rules-only result._"]
    if result.stats:
        s = result.stats
        lines += [
            "",
            f"<sub>{s.turns} turns · {s.tool_calls} tool calls · "
            f"${s.cost_usd:.3f} · {s.duration_ms / 1000:.0f}s</sub>",
        ]
    return "\n".join(lines)


def _finding_markdown(f: Finding) -> str:
    return f"{_SEVERITY_ICON[f.severity]} **{f.title}** ({f.severity}, {f.category})\n\n{f.body}"


def github_review_payload(
    result: TriageResult, patch: PatchSet, event: str = "COMMENT"
) -> dict[str, Any]:
    """Inline comments go on lines that are in the diff; the rest are listed in the body."""
    comments: list[dict[str, Any]] = []
    off_diff: list[Finding] = []
    for f in sort_findings(result.findings):
        fd = patch.get(f.path)
        if fd is not None and fd.commentable(f.line):
            comments.append(
                {"path": f.path, "line": f.line, "side": "RIGHT", "body": _finding_markdown(f)}
            )
        else:
            off_diff.append(f)
    body = render_body(result)
    if off_diff:
        body += "\n\n**Outside the diff**\n" + "\n".join(
            f"- `{f.path}:{f.line}` {_SEVERITY_ICON[f.severity]} {f.title}" for f in off_diff
        )
    has_blocker = any(f.severity == "blocker" for f in result.findings)
    review_event = event if (event == "COMMENT" or has_blocker) else "COMMENT"
    return {"commit_id": result.head_sha, "event": review_event, "body": body, "comments": comments}
