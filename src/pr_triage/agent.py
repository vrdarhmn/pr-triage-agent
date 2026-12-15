"""The reviewer: one Claude Agent SDK run per pull request."""

from __future__ import annotations

import contextlib
import json
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import policy, prompts
from .config import Settings
from .hooks import HookState, make_hooks
from .review import AgentReview, RunStats, output_schema
from .tracing import get_tracer

QueryFn = Callable[..., AsyncIterator[Any]]

MAX_PROMPT_DIFF_CHARS = 60_000


class AgentRunError(RuntimeError):
    def __init__(self, message: str, stats: RunStats | None = None) -> None:
        super().__init__(message)
        self.stats = stats


@dataclass
class PRContext:
    repo: str
    number: int
    title: str
    body: str
    author: str
    base_ref: str
    head_sha: str
    diff: str
    rule_signals: list[str]


@dataclass
class AgentOutcome:
    review: AgentReview
    stats: RunStats
    hooks: HookState


def sandbox_available() -> bool:
    """The CLI runs Bash unsandboxed, with only a warning, when these are missing."""
    if sys.platform == "darwin":
        return shutil.which("sandbox-exec") is not None
    return shutil.which("bwrap") is not None and shutil.which("socat") is not None


def _default_query() -> QueryFn:
    from claude_agent_sdk import query

    return query


class ReviewAgent:
    def __init__(
        self,
        settings: Settings,
        query_fn: QueryFn | None = None,
        sandbox_check: Callable[[], bool] = sandbox_available,
    ) -> None:
        self.settings = settings
        self._query = query_fn
        self._sandbox_check = sandbox_check

    def tests_blocked_reason(self) -> str | None:
        """Tests run the pull request's code, so they only run inside the OS sandbox."""
        if not self.settings.run_tests:
            return "tests are turned off for this run"
        if self.settings.sandbox and not self._sandbox_check():
            return "the OS sandbox (bubblewrap and socat) is not installed"
        return None

    def build_options(self, ctx: PRContext, workspace: Path, state: HookState) -> Any:
        from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, SandboxSettings

        s = self.settings
        blocked = self.tests_blocked_reason()
        tests_step = (
            prompts.TESTS_STEP_ON
            if blocked is None
            else prompts.TESTS_STEP_OFF.format(reason=blocked)
        )
        agents = {
            "security-reviewer": AgentDefinition(
                description="Security pass over the pull request's changes. Read-only.",
                prompt=prompts.SECURITY_REVIEWER_PROMPT.format(base=ctx.base_ref),
                tools=["Read", "Grep", "Glob"],
                model="inherit",
                maxTurns=15,
            ),
        }
        if blocked is None:
            agents["test-runner"] = AgentDefinition(
                description="Runs the repository's test suite once and reports the result.",
                prompt=prompts.TEST_RUNNER_PROMPT,
                tools=["Bash", "Read", "Glob"],
                model=s.subagent_model,
                maxTurns=10,
            )
        sandbox: SandboxSettings | None = None
        if s.sandbox:
            sandbox = {
                "enabled": True,
                "autoAllowBashIfSandboxed": False,  # the policy hook still decides
                "allowUnsandboxedCommands": False,
                "network": {"allowedDomains": []},
            }
            if s.sandbox_nested:
                sandbox["enableWeakerNestedSandbox"] = True
        return ClaudeAgentOptions(
            model=s.model,
            fallback_model=s.fallback_model,
            effort=s.effort,
            system_prompt=prompts.SYSTEM_PROMPT.format(base=ctx.base_ref, tests_step=tests_step),
            tools=["Read", "Grep", "Glob", "Bash", "Agent"],
            disallowed_tools=["Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch"],
            permission_mode="dontAsk",
            agents=agents,
            hooks=make_hooks(state),
            cwd=str(workspace),
            # Ignore .claude/ settings, hooks and CLAUDE.md in the pull request's repository.
            setting_sources=[],
            sandbox=sandbox,
            max_turns=s.max_turns,
            max_budget_usd=s.max_budget_usd,
            output_format={"type": "json_schema", "schema": output_schema()},
        )

    async def review(self, ctx: PRContext, workspace: Path) -> AgentOutcome:
        tracer = get_tracer()
        state = HookState(
            workspace=workspace,
            bash_timeout_ms=self.settings.test_timeout_s * 1000,
            tracer=tracer,
            allow_tests=self.tests_blocked_reason() is None,
        )
        diff = ctx.diff
        truncated = len(diff) > MAX_PROMPT_DIFF_CHARS
        if truncated:
            diff = diff[:MAX_PROMPT_DIFF_CHARS]
        prompt = prompts.user_prompt(
            repo=ctx.repo,
            number=ctx.number,
            title=ctx.title,
            body=ctx.body,
            author=ctx.author,
            base=ctx.base_ref,
            rule_signals=ctx.rule_signals,
            diff=diff,
            diff_truncated=truncated,
        )
        options = self.build_options(ctx, workspace, state)
        query = self._query or _default_query()

        result: Any = None
        with tracer.start_as_current_span("prt.agent_run") as span:
            span.set_attribute("prt.repo", ctx.repo)
            span.set_attribute("prt.pr", ctx.number)
            span.set_attribute("prt.model", self.settings.model)
            try:
                async for message in query(prompt=prompt, options=options):
                    if type(message).__name__ == "ResultMessage":
                        result = message
            except Exception as exc:  # the SDK raises on CLI and API failures
                raise AgentRunError(f"agent SDK error: {exc}", self._stats(result, state)) from exc
            stats = self._stats(result, state)
            span.set_attribute("prt.cost_usd", stats.cost_usd)
            span.set_attribute("prt.turns", stats.turns)
            span.set_attribute("prt.tool_calls", stats.tool_calls)
            span.set_attribute("prt.denied_tool_calls", stats.denied_tool_calls)

        if result is None:
            raise AgentRunError("the agent ended without a result", stats)
        if result.is_error or result.subtype != "success":
            raise AgentRunError(f"agent run failed: {result.subtype}", stats)
        review = parse_review(result.structured_output, result.result)
        return AgentOutcome(review=scrub(review), stats=stats, hooks=state)

    def _stats(self, result: Any, state: HookState) -> RunStats:
        usage = (getattr(result, "usage", None) or {}) if result is not None else {}
        return RunStats(
            model=self.settings.model,
            cost_usd=float(getattr(result, "total_cost_usd", 0.0) or 0.0),
            turns=int(getattr(result, "num_turns", 0) or 0),
            duration_ms=int(getattr(result, "duration_ms", 0) or 0),
            input_tokens=int(usage.get("input_tokens", 0) or 0),
            output_tokens=int(usage.get("output_tokens", 0) or 0),
            cache_read_tokens=int(usage.get("cache_read_input_tokens", 0) or 0),
            tool_calls=state.tool_calls,
            denied_tool_calls=len(state.denied),
            subagents=sorted(set(state.subagents)),
        )


def parse_review(structured: Any, text: str | None) -> AgentReview:
    candidates: list[Any] = []
    if structured is not None:
        candidates.append(structured)
    if text:
        t = text.strip()
        if t.startswith("```"):
            t = t.strip("`").removeprefix("json").strip()
        start, end = t.find("{"), t.rfind("}")
        if start != -1 and end > start:
            with contextlib.suppress(json.JSONDecodeError):
                candidates.append(json.loads(t[start : end + 1]))
    errors: list[str] = []
    for c in candidates:
        try:
            return AgentReview.model_validate(c)
        except ValidationError as exc:
            errors.append(str(exc))
    raise AgentRunError("the agent's review did not match the schema: " + "; ".join(errors)[:500])


def scrub(review: AgentReview) -> AgentReview:
    """Redact token-shaped strings from everything that will be posted publicly."""
    data = json.loads(policy.redact(review.model_dump_json()))
    return AgentReview.model_validate(data)
