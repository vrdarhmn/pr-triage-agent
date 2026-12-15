"""One triage run: fetch the pull request, score it, run the agent, post the review."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from .agent import AgentRunError, PRContext, ReviewAgent
from .config import Settings
from .diff import PatchSet, parse_unified_diff
from .github import GitHubClient, PullRequest
from .review import (
    AgentReview,
    Finding,
    TestRun,
    TriageResult,
    github_review_payload,
    merge_risk,
)
from .risk import RiskAssessment, RiskLevel, assess
from .tracing import RunLog, get_tracer
from .workspace import checkout

log = logging.getLogger(__name__)

CheckoutFn = Callable[..., AbstractContextManager[Path]]


def validate_findings(findings: list[Finding], workspace: Path) -> tuple[list[Finding], int]:
    """Drop findings that point at files or lines that don't exist (a model can misquote)."""
    kept: list[Finding] = []
    for f in findings:
        target = (workspace / f.path).resolve()
        if workspace.resolve() not in target.parents or not target.is_file():
            continue
        try:
            n_lines = sum(1 for _ in target.open(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if f.line <= max(n_lines, 1):
            kept.append(f)
    return kept, len(findings) - len(kept)


def rules_only_result(pr: PullRequest, rules: RiskAssessment, reason: str) -> TriageResult:
    level = rules.level.label
    return TriageResult(
        repo=pr.repo,
        number=pr.number,
        head_sha=pr.head_sha,
        risk=level,
        risk_reasons=rules.reasons(),
        rule_risk=level,
        summary=f"{pr.changed_files} files changed (+{pr.additions} -{pr.deletions}).",
        tests=TestRun(status="not_run", summary="not run in a rules-only review"),
        findings=[],
        skipped_agent=reason,
    )


class Triage:
    def __init__(
        self,
        settings: Settings,
        github: GitHubClient,
        agent: ReviewAgent | None = None,
        *,
        checkout_fn: CheckoutFn = checkout,
        run_log: RunLog | None = None,
    ) -> None:
        self.settings = settings
        self.github = github
        self.agent = agent or ReviewAgent(settings)
        self.checkout_fn = checkout_fn
        self.run_log = run_log or RunLog(settings.runs_path)

    def skip_reason(self, pr: PullRequest, patch: PatchSet, use_agent: bool) -> str | None:
        if not use_agent:
            return "the agent was turned off for this run"
        if patch.changed_lines > self.settings.max_diff_lines:
            limit = self.settings.max_diff_lines
            return f"the diff has {patch.changed_lines} changed lines, over the {limit} limit"
        if len(patch.files) > self.settings.max_files:
            return f"{len(patch.files)} files changed, over the {self.settings.max_files} limit"
        return None

    async def run(
        self, repo: str, number: int, *, post: bool = False, use_agent: bool = True
    ) -> TriageResult:
        tracer = get_tracer()
        started = time.monotonic()
        with tracer.start_as_current_span("prt.triage") as span:
            span.set_attribute("prt.repo", repo)
            span.set_attribute("prt.pr", number)
            pr = await self.github.get_pull(repo, number)
            diff_text = await self.github.get_diff(repo, number)
            patch = parse_unified_diff(diff_text)
            rules = assess(patch, f"{pr.title}\n{pr.body}")
            span.set_attribute("prt.rule_risk", rules.level.label)

            record: dict[str, Any] = {
                "repo": repo,
                "pr": number,
                "sha": pr.head_sha,
                "rule_risk": rules.level.label,
                "changed_lines": patch.changed_lines,
            }
            reason = self.skip_reason(pr, patch, use_agent)
            try:
                if reason:
                    result = rules_only_result(pr, rules, reason)
                else:
                    result = await self._agent_review(pr, diff_text, rules)
            except AgentRunError as exc:
                if exc.stats:
                    record |= {"cost_usd": exc.stats.cost_usd, "turns": exc.stats.turns}
                self.run_log.append(record | {"status": "error", "error": str(exc)[:300]})
                raise

            span.set_attribute("prt.risk", result.risk)
            if post:
                payload = github_review_payload(result, patch, self.settings.review_event)
                await self.github.create_review(repo, number, payload)
                await self.github.set_risk_label(
                    repo, number, result.risk, self.settings.label_prefix
                )

            stats = result.stats
            self.run_log.append(
                record
                | {
                    "status": "ok",
                    "risk": result.risk,
                    "findings": len(result.findings),
                    "tests": result.tests.status,
                    "posted": post,
                    "skipped": result.skipped_agent,
                    "cost_usd": stats.cost_usd if stats else 0.0,
                    "turns": stats.turns if stats else 0,
                    "tool_calls": stats.tool_calls if stats else 0,
                    "denied_tool_calls": stats.denied_tool_calls if stats else 0,
                    "model": stats.model if stats else None,
                    "seconds": round(time.monotonic() - started, 1),
                }
            )
            return result

    async def _agent_review(
        self, pr: PullRequest, diff_text: str, rules: RiskAssessment
    ) -> TriageResult:
        ctx = PRContext(
            repo=pr.repo,
            number=pr.number,
            title=pr.title,
            body=pr.body,
            author=pr.author,
            base_ref=pr.base_ref,
            head_sha=pr.head_sha,
            diff=diff_text,
            rule_signals=rules.reasons(min_level=RiskLevel.LOW),
        )
        with self.checkout_fn(
            pr.clone_url, pr.number, pr.head_sha, pr.base_ref, token=self.github.token
        ) as workspace:
            outcome = await self.agent.review(ctx, workspace)
            findings, dropped = validate_findings(outcome.review.findings, workspace)
        if dropped:
            log.info("dropped %d findings that pointed at missing files or lines", dropped)
        return build_result(
            pr.repo, pr.number, pr.head_sha, rules, outcome.review, findings, outcome.stats
        )


def build_result(
    repo: str,
    number: int,
    head_sha: str,
    rules: RiskAssessment,
    review: AgentReview,
    findings: list[Finding],
    stats: Any,
) -> TriageResult:
    level, reasons = merge_risk(rules, review)
    if any(f.severity == "blocker" for f in findings):
        level = RiskLevel.HIGH
    return TriageResult(
        repo=repo,
        number=number,
        head_sha=head_sha,
        risk=level.label,
        risk_reasons=reasons,
        rule_risk=rules.level.label,
        summary=review.summary,
        tests=review.tests,
        findings=findings,
        stats=stats,
    )
