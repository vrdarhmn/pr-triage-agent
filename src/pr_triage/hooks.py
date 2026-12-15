"""Agent SDK hooks: the policy gate, Bash timeouts, output redaction and tracing."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from opentelemetry import trace

from . import policy

if TYPE_CHECKING:
    from claude_agent_sdk import HookContext, HookInput, HookJSONOutput, HookMatcher
    from claude_agent_sdk.types import HookEvent


@dataclass
class ToolEvent:
    tool: str
    allowed: bool
    reason: str = ""
    agent: str = "main"
    duration_ms: int | None = None
    detail: str = ""


@dataclass
class HookState:
    """Everything the hooks saw during one run. Read it after the run ends."""

    workspace: Path
    bash_timeout_ms: int
    tracer: trace.Tracer
    allow_tests: bool = True
    events: list[ToolEvent] = field(default_factory=list)
    subagents: list[str] = field(default_factory=list)
    _spans: dict[str, tuple[trace.Span, float, ToolEvent]] = field(default_factory=dict)

    @property
    def tool_calls(self) -> int:
        return sum(1 for e in self.events if e.allowed)

    @property
    def denied(self) -> list[ToolEvent]:
        return [e for e in self.events if not e.allowed]


def _detail(tool: str, tool_input: dict[str, Any]) -> str:
    if tool == "Bash":
        return str(tool_input.get("command", ""))[:200]
    for key in ("file_path", "path", "pattern", "subagent_type", "description"):
        if key in tool_input:
            return f"{key}={str(tool_input[key])[:200]}"
    return ""


def make_hooks(state: HookState) -> dict[HookEvent, list[HookMatcher]]:
    """Build the ``hooks`` option for ClaudeAgentOptions."""
    from claude_agent_sdk import HookMatcher

    async def pre_tool_use(
        hook_input: HookInput, tool_use_id: str | None, _ctx: HookContext
    ) -> HookJSONOutput:
        data = cast(dict[str, Any], hook_input)
        tool = str(data.get("tool_name", ""))
        tool_input = dict(data.get("tool_input") or {})
        agent = str(data.get("agent_type") or "main")
        decision = policy.check_tool(tool, tool_input, state.workspace, state.allow_tests)
        event = ToolEvent(
            tool, decision.allowed, decision.reason, agent, detail=_detail(tool, tool_input)
        )
        state.events.append(event)

        if not decision.allowed:
            with state.tracer.start_as_current_span(f"tool.{tool}.denied") as span:
                span.set_attribute("prt.tool", tool)
                span.set_attribute("prt.agent", agent)
                span.set_attribute("prt.denied_reason", decision.reason)
            return cast(
                "HookJSONOutput",
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": f"Blocked by review policy: {decision.reason}",
                    }
                },
            )

        span = state.tracer.start_span(f"tool.{tool}")
        span.set_attribute("prt.tool", tool)
        span.set_attribute("prt.agent", agent)
        span.set_attribute("prt.detail", event.detail)
        if tool_use_id:
            state._spans[tool_use_id] = (span, time.monotonic(), event)
        else:
            span.end()

        out: dict[str, Any] = {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
        if tool == "Bash":
            requested = tool_input.get("timeout")
            limit = state.bash_timeout_ms
            timeout = min(int(requested), limit) if isinstance(requested, (int, float)) else limit
            if requested != timeout:
                out["updatedInput"] = {**tool_input, "timeout": timeout}
        return cast("HookJSONOutput", {"hookSpecificOutput": out})

    async def post_tool_use(
        hook_input: HookInput, tool_use_id: str | None, _ctx: HookContext
    ) -> HookJSONOutput:
        data = cast(dict[str, Any], hook_input)
        if tool_use_id and tool_use_id in state._spans:
            span, started, event = state._spans.pop(tool_use_id)
            event.duration_ms = int((time.monotonic() - started) * 1000)
            span.set_attribute("prt.duration_ms", event.duration_ms)
            span.end()
        response = data.get("tool_response")
        if data.get("tool_name") == "Bash" and isinstance(response, dict):
            cleaned = {
                k: policy.redact(v) if isinstance(v, str) else v for k, v in response.items()
            }
            if cleaned != response:
                return cast(
                    "HookJSONOutput",
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PostToolUse",
                            "updatedToolOutput": cleaned,
                        }
                    },
                )
        return {}

    async def subagent_start(
        hook_input: HookInput, _tool_use_id: str | None, _ctx: HookContext
    ) -> HookJSONOutput:
        data = cast(dict[str, Any], hook_input)
        state.subagents.append(str(data.get("agent_type", "unknown")))
        return {}

    return {
        "PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool_use])],
        "PostToolUse": [HookMatcher(matcher=None, hooks=[post_tool_use])],
        "SubagentStart": [HookMatcher(matcher=None, hooks=[subagent_start])],
    }
