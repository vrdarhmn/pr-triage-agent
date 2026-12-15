"""Test doubles: a scripted Agent SDK query function and a fake GitHub API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
from claude_agent_sdk import ResultMessage

GOOD_REVIEW: dict[str, Any] = {
    "risk": "high",
    "risk_reasons": ["builds SQL from user input"],
    "summary": "Switches find_user to an f-string query.",
    "tests": {"status": "passed", "command": "pytest -q", "summary": "17 passed", "failures": []},
    "findings": [
        {
            "path": "shopcart/db.py",
            "line": 24,
            "severity": "blocker",
            "category": "security",
            "title": "SQL injection in find_user",
            "body": "The email is put straight into the SQL text. Use a ? parameter.",
        }
    ],
}


def result_message(
    structured: Any = None,
    *,
    subtype: str = "success",
    is_error: bool = False,
    cost: float = 0.12,
    text: str | None = None,
) -> ResultMessage:
    return ResultMessage(
        subtype=subtype,
        duration_ms=4200,
        duration_api_ms=3900,
        is_error=is_error,
        num_turns=7,
        session_id="sess-1",
        total_cost_usd=cost,
        usage={"input_tokens": 9000, "output_tokens": 800, "cache_read_input_tokens": 5000},
        result=text,
        structured_output=structured,
    )


ToolScript = list[tuple[str, dict[str, Any]]]


def scripted_query(
    final: ResultMessage, tools: ToolScript | None = None, seen: dict[str, Any] | None = None
) -> Callable[..., AsyncIterator[Any]]:
    """A stand-in for claude_agent_sdk.query that fires the hooks for a list of tool calls."""

    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        if seen is not None:
            seen["prompt"], seen["options"] = prompt, options
        pre = options.hooks["PreToolUse"][0].hooks[0]
        post = options.hooks["PostToolUse"][0].hooks[0]
        start = options.hooks["SubagentStart"][0].hooks[0]
        for i, (tool, tool_input) in enumerate(tools or []):
            if tool == "Agent":
                await start({"agent_type": tool_input.get("subagent_type")}, None, {})
            out = await pre({"tool_name": tool, "tool_input": tool_input}, f"t{i}", {})
            if seen is not None:
                seen.setdefault("decisions", []).append(out)
            if out["hookSpecificOutput"]["permissionDecision"] == "allow":
                await post(
                    {
                        "tool_name": tool,
                        "tool_input": tool_input,
                        "tool_response": {"stdout": "ok", "stderr": ""},
                    },
                    f"t{i}",
                    {},
                )
        yield {"type": "assistant"}
        yield final

    return query


class FakeGitHub:
    """Enough of the GitHub REST API for the client and the pipeline."""

    def __init__(
        self,
        diff: str,
        *,
        head_sha: str = "abc123",
        title: str = "Speed up lookup",
        body: str = "",
        labels: list[str] | None = None,
        existing_labels: set[str] | None = None,
        reject_inline: bool = False,
    ) -> None:
        self.diff = diff
        self.head_sha = head_sha
        self.title = title
        self.body = body
        self.labels = list(labels or [])
        self.existing_labels = set(existing_labels or set())
        self.reject_inline = reject_inline
        self.reviews: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []

    def pull(self, number: int) -> dict[str, Any]:
        return {
            "number": number,
            "title": self.title,
            "body": self.body,
            "user": {"login": "contributor"},
            "draft": False,
            "head": {"sha": self.head_sha, "ref": "feature"},
            "base": {"ref": "main", "repo": {"clone_url": "https://github.com/o/r.git"}},
            "changed_files": 1,
            "additions": 1,
            "deletions": 1,
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if path.startswith("/repos/o/r/pulls/") and path.count("/") == 5 and method == "GET":
            if request.headers.get("accept") == "application/vnd.github.diff":
                return httpx.Response(200, text=self.diff)
            return httpx.Response(200, json=self.pull(int(path.rsplit("/", 1)[1])))
        if path.endswith("/reviews") and method == "POST":
            payload = json.loads(request.content)
            if self.reject_inline and payload["comments"]:
                return httpx.Response(422, json={"message": "Line could not be resolved"})
            self.reviews.append(payload)
            return httpx.Response(200, json={"id": 1})
        if path.startswith("/repos/o/r/labels/") and method == "GET":
            name = path.rsplit("/", 1)[1]
            return httpx.Response(200 if name in self.existing_labels else 404, json={"name": name})
        if path == "/repos/o/r/labels" and method == "POST":
            self.existing_labels.add(json.loads(request.content)["name"])
            return httpx.Response(201, json={})
        if path.endswith("/labels") and "/issues/" in path:
            if method == "GET":
                return httpx.Response(200, json=[{"name": n} for n in self.labels])
            self.labels += json.loads(request.content)["labels"]
            return httpx.Response(200, json=[])
        if "/labels/" in path and method == "DELETE":
            self.labels.remove(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=[])
        if path.startswith("/app/installations/") and method == "POST":
            return httpx.Response(201, json={"token": "ghs_installation"})
        return httpx.Response(404, json={"message": f"no route {method} {path}"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
