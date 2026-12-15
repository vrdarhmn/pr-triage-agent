"""A small GitHub REST client: pull requests, diffs, reviews, labels and App auth."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jwt

API_VERSION = "2022-11-28"
LABEL_COLORS = {"low": "2da44e", "medium": "d4a72c", "high": "cf222e"}


class GitHubError(RuntimeError):
    pass


@dataclass
class PullRequest:
    repo: str
    number: int
    title: str
    body: str
    author: str
    head_sha: str
    head_ref: str
    base_ref: str
    clone_url: str
    draft: bool
    changed_files: int
    additions: int
    deletions: int

    @classmethod
    def from_api(cls, repo: str, data: dict[str, Any]) -> PullRequest:
        return cls(
            repo=repo,
            number=int(data["number"]),
            title=data.get("title") or "",
            body=data.get("body") or "",
            author=(data.get("user") or {}).get("login", ""),
            head_sha=data["head"]["sha"],
            head_ref=data["head"]["ref"],
            base_ref=data["base"]["ref"],
            clone_url=data["base"]["repo"]["clone_url"],
            draft=bool(data.get("draft")),
            changed_files=int(data.get("changed_files") or 0),
            additions=int(data.get("additions") or 0),
            deletions=int(data.get("deletions") or 0),
        )


def parse_pr_ref(ref: str) -> tuple[str, int]:
    """Accept ``owner/repo#123`` or a pull request URL."""
    ref = ref.strip().rstrip("/")
    if "github.com/" in ref:
        parts = ref.split("github.com/", 1)[1].split("/")
        if len(parts) >= 4 and parts[2] == "pull":
            return f"{parts[0]}/{parts[1]}", int(parts[3])
    if "#" in ref:
        repo, num = ref.split("#", 1)
        if repo.count("/") == 1 and num.isdigit():
            return repo, int(num)
    raise ValueError(f"expected owner/repo#123 or a pull request URL, got {ref!r}")


def app_jwt(app_id: str, private_key: str, now: int | None = None) -> str:
    now = int(time.time()) if now is None else now
    payload = {"iat": now - 60, "exp": now + 9 * 60, "iss": app_id}
    return jwt.encode(payload, private_key, algorithm="RS256")


class GitHubClient:
    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str = "https://api.github.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "pr-triage-agent",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.token = token
        self._http = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=30.0, transport=transport
        )

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        for attempt in range(3):
            resp = await self._http.request(method, url, **kw)
            if resp.status_code in (502, 503, 504) and attempt < 2:
                continue
            if resp.status_code >= 400:
                msg = resp.text[:300]
                raise GitHubError(f"{method} {url} -> {resp.status_code}: {msg}")
            return resp
        raise GitHubError(f"{method} {url} failed after retries")  # pragma: no cover

    @classmethod
    async def for_installation(
        cls,
        app_id: str,
        private_key_path: Path,
        installation_id: int,
        *,
        base_url: str = "https://api.github.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> GitHubClient:
        token = app_jwt(app_id, private_key_path.read_text())
        async with cls(token, base_url=base_url, transport=transport) as app_client:
            resp = await app_client._request(
                "POST", f"/app/installations/{installation_id}/access_tokens"
            )
        return cls(resp.json()["token"], base_url=base_url, transport=transport)

    async def get_pull(self, repo: str, number: int) -> PullRequest:
        resp = await self._request("GET", f"/repos/{repo}/pulls/{number}")
        return PullRequest.from_api(repo, resp.json())

    async def get_diff(self, repo: str, number: int) -> str:
        resp = await self._request(
            "GET",
            f"/repos/{repo}/pulls/{number}",
            headers={"Accept": "application/vnd.github.diff"},
        )
        return resp.text

    async def create_review(
        self, repo: str, number: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            resp = await self._request(
                "POST", f"/repos/{repo}/pulls/{number}/reviews", json=payload
            )
        except GitHubError as exc:
            # One comment on a line GitHub won't accept fails the whole review,
            # so post the comments in the body instead.
            if "422" not in str(exc) or not payload.get("comments"):
                raise
            extra = "\n".join(
                f"- `{c['path']}:{c['line']}` {c['body'].splitlines()[0]}"
                for c in payload["comments"]
            )
            payload = {**payload, "comments": [], "body": payload["body"] + "\n\n" + extra}
            resp = await self._request(
                "POST", f"/repos/{repo}/pulls/{number}/reviews", json=payload
            )
        data: dict[str, Any] = resp.json()
        return data

    async def ensure_label(self, repo: str, name: str, color: str, description: str) -> None:
        try:
            await self._request("GET", f"/repos/{repo}/labels/{name}")
        except GitHubError as exc:
            if "404" not in str(exc):
                raise
            await self._request(
                "POST",
                f"/repos/{repo}/labels",
                json={"name": name, "color": color, "description": description},
            )

    async def set_risk_label(
        self, repo: str, number: int, level: str, prefix: str = "risk:"
    ) -> None:
        """Add ``risk:<level>`` and remove the other risk labels."""
        name = f"{prefix}{level}"
        await self.ensure_label(repo, name, LABEL_COLORS[level], f"PR triage: {level} risk")
        resp = await self._request("GET", f"/repos/{repo}/issues/{number}/labels")
        for label in resp.json():
            other = label["name"]
            if other.startswith(prefix) and other != name:
                await self._request("DELETE", f"/repos/{repo}/issues/{number}/labels/{other}")
        await self._request(
            "POST", f"/repos/{repo}/issues/{number}/labels", json={"labels": [name]}
        )
