"""Run the evals and check them against evals/thresholds.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent import AgentRunError, PRContext, ReviewAgent
from ..config import Settings
from ..diff import parse_unified_diff
from ..pipeline import build_result, validate_findings
from ..review import Finding, TriageResult
from ..risk import RiskLevel, assess
from ..workspace import local_checkout
from .cases import EvalCase, SeededBug, default_root

LINE_TOLERANCE = 3


def bug_found(bug: SeededBug, findings: list[Finding]) -> bool:
    return any(f.path == bug.path and abs(f.line - bug.line) <= LINE_TOLERANCE for f in findings)


@dataclass
class CaseResult:
    case: EvalCase
    risk: str
    tests: str | None = None
    findings: list[Finding] = field(default_factory=list)
    cost_usd: float = 0.0
    turns: int = 0
    denied: int = 0
    error: str | None = None

    @property
    def risk_ok(self) -> bool:
        return self.risk in self.case.risk

    @property
    def bugs_found(self) -> int:
        return sum(bug_found(b, self.findings) for b in self.case.bugs)

    @property
    def serious_findings(self) -> int:
        return sum(f.severity in ("blocker", "major") for f in self.findings)


def run_rules(cases: list[EvalCase]) -> list[CaseResult]:
    return [
        CaseResult(c, assess(parse_unified_diff(c.diff), f"{c.title}\n{c.body}").level.label)
        for c in cases
    ]


async def run_agent_case(
    case: EvalCase, settings: Settings, agent: ReviewAgent, root: Path | None = None
) -> CaseResult:
    root = root or default_root()
    patch = parse_unified_diff(case.diff)
    rules = assess(patch, f"{case.title}\n{case.body}")
    ctx = PRContext(
        repo="eval/shopcart",
        number=1,
        title=case.title,
        body=case.body,
        author="contributor",
        base_ref="main",
        head_sha="HEAD",
        diff=case.diff,
        rule_signals=rules.reasons(min_level=RiskLevel.LOW),
    )
    try:
        with local_checkout(root / "base_repo", "main", case.diff) as workspace:
            outcome = await agent.review(ctx, workspace)
            findings, _ = validate_findings(outcome.review.findings, workspace)
    except AgentRunError as exc:
        stats = exc.stats
        return CaseResult(
            case, rules.level.label, error=str(exc), cost_usd=stats.cost_usd if stats else 0.0
        )
    result: TriageResult = build_result(
        "eval/shopcart", 1, "HEAD", rules, outcome.review, findings, outcome.stats
    )
    return CaseResult(
        case,
        result.risk,
        result.tests.status,
        findings,
        outcome.stats.cost_usd,
        outcome.stats.turns,
        outcome.stats.denied_tool_calls,
    )


def metrics(results: list[CaseResult], agent: bool) -> dict[str, float]:
    n = len(results) or 1
    out = {"risk_accuracy": sum(r.risk_ok for r in results) / n}
    if agent:
        bugs = sum(len(r.case.bugs) for r in results) or 1
        clean = [r for r in results if r.case.clean] or []
        out |= {
            "bug_recall": sum(r.bugs_found for r in results) / bugs,
            "clean_precision": (sum(r.serious_findings == 0 for r in clean) / len(clean))
            if clean
            else 1.0,
            "tests_accuracy": sum(r.tests == r.case.tests for r in results) / n,
            "errors": float(sum(r.error is not None for r in results)),
            "avg_cost_usd": sum(r.cost_usd for r in results) / n,
            "total_cost_usd": sum(r.cost_usd for r in results),
        }
    return out


def check_thresholds(suite: str, values: dict[str, float], path: Path | None = None) -> list[str]:
    """Return a list of failures. Keys starting with max_ are upper bounds."""
    path = path or default_root() / "thresholds.toml"
    limits: dict[str, Any] = tomllib.loads(path.read_text()).get(suite, {})
    failures = []
    for key, limit in limits.items():
        metric = key.removeprefix("max_")
        if metric not in values:
            continue
        v = values[metric]
        if (key.startswith("max_") and v > limit) or (not key.startswith("max_") and v < limit):
            op = "<=" if key.startswith("max_") else ">="
            failures.append(f"{metric} = {v:.3f}, needs {op} {limit}")
    return failures


def markdown_report(
    title: str,
    results: list[CaseResult],
    values: dict[str, float],
    failures: list[str],
    agent: bool,
) -> str:
    lines = [f"## {title}", ""]
    for k, v in values.items():
        shown = f"${v:.3f}" if k.endswith("usd") else (f"{v:.0f}" if k == "errors" else f"{v:.1%}")
        lines.append(f"- **{k}**: {shown}")
    lines += [
        "",
        "| case | expected risk | risk | " + ("tests | bugs found | cost |" if agent else ""),
        "|---|---|---|" + ("---|---|---|" if agent else ""),
    ]
    for r in results:
        mark = "✅" if r.risk_ok else "❌"
        row = f"| {r.case.id} | {'/'.join(r.case.risk)} | {mark} {r.risk} |"
        if agent:
            tmark = "✅" if r.tests == r.case.tests else "❌"
            row += (
                f" {tmark} {r.tests or '-'} | {r.bugs_found}/{len(r.case.bugs)} |"
                f" ${r.cost_usd:.3f} |"
            )
            if r.error:
                row += f" error: {r.error[:60]}"
        lines.append(row)
    lines += ["", "**Gate: passed**" if not failures else "**Gate: failed**"]
    lines += [f"- {f}" for f in failures]
    return "\n".join(lines) + "\n"
