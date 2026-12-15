"""The GitHub App's webhook endpoint. It verifies, filters and enqueues; a worker does the rest."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response

from .config import Settings, get_settings
from .jobqueue import JobQueue

log = logging.getLogger(__name__)

REVIEW_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}


def verify_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def job_from_event(event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return the job to run for this delivery, or None if there is nothing to review."""
    if event != "pull_request" or payload.get("action") not in REVIEW_ACTIONS:
        return None
    pr = payload.get("pull_request") or {}
    if pr.get("draft") or pr.get("state") != "open":
        return None
    return {
        "repo": payload["repository"]["full_name"],
        "number": int(pr["number"]),
        "head_sha": pr["head"]["sha"],
        "installation_id": (payload.get("installation") or {}).get("id"),
    }


def create_app(settings: Settings | None = None, queue: JobQueue | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.webhook_secret is None:
        raise RuntimeError("PRT_WEBHOOK_SECRET is required to serve webhooks")
    secret = settings.webhook_secret.get_secret_value()
    jobs = queue or JobQueue(settings.db_path)
    app = FastAPI(title="pr-triage-agent", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "jobs": jobs.counts()}

    @app.post("/webhook", status_code=202)
    async def webhook(
        request: Request,
        x_github_event: str = Header(default=""),
        x_hub_signature_256: str | None = Header(default=None),
    ) -> Response:
        body = await request.body()
        if not verify_signature(secret, body, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="bad signature")
        if x_github_event == "ping":
            return Response(status_code=200, content='{"pong":true}', media_type="application/json")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="invalid JSON") from exc
        job = job_from_event(x_github_event, payload)
        if job is None:
            return Response(status_code=204)
        added = jobs.enqueue(job["repo"], job["number"], job["head_sha"], job)
        log.info(
            "webhook %s#%s@%s queued=%s", job["repo"], job["number"], job["head_sha"][:7], added
        )
        content = json.dumps({"queued": added})
        return Response(status_code=202, content=content, media_type="application/json")

    return app
