"""The worker: claims jobs from the queue and runs a triage for each."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from .config import Settings
from .github import GitHubClient
from .jobqueue import Job, JobQueue
from .pipeline import Triage

log = logging.getLogger(__name__)

ClientFactory = Callable[[Job], Awaitable[GitHubClient]]


def default_client_factory(settings: Settings) -> ClientFactory:
    async def make(job: Job) -> GitHubClient:
        inst = job.payload.get("installation_id")
        if settings.github_app_id and settings.github_private_key_path and inst:
            return await GitHubClient.for_installation(
                settings.github_app_id,
                settings.github_private_key_path,
                int(inst),
                base_url=settings.github_api_url,
            )
        token = settings.github_token.get_secret_value() if settings.github_token else None
        return GitHubClient(token, base_url=settings.github_api_url)

    return make


async def process_one(queue: JobQueue, settings: Settings, make_client: ClientFactory) -> bool:
    """Run one ready job. Returns False when the queue had nothing ready."""
    job = queue.claim()
    if job is None:
        return False
    log.info("job %s attempt %d", job.key, job.attempts)
    try:
        async with await make_client(job) as gh:
            await Triage(settings, gh).run(
                job.payload["repo"], int(job.payload["number"]), post=True
            )
    except Exception as exc:
        status = queue.fail(job.id, f"{type(exc).__name__}: {exc}")
        log.warning("job %s failed (%s): %s", job.key, status, exc)
    else:
        queue.complete(job.id)
    return True


async def run_worker(settings: Settings, *, poll_s: float = 2.0, once: bool = False) -> None:
    queue = JobQueue(settings.db_path)
    make_client = default_client_factory(settings)
    while True:
        did_work = await process_one(queue, settings, make_client)
        if once and not did_work:
            return
        if not did_work:
            await asyncio.sleep(poll_s)


def main(settings: Settings) -> None:  # pragma: no cover
    asyncio.run(run_worker(settings))
