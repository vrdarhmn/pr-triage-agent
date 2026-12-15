"""A durable job queue on SQLite, with idempotent enqueue, retries and a dead-letter state.

One job per (repo, pull request, head commit). A webhook that GitHub redelivers is ignored,
and a new push to the same pull request supersedes jobs that haven't started yet.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    pr          TEXT NOT NULL,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',
    attempts    INTEGER NOT NULL DEFAULT 0,
    run_after   REAL NOT NULL DEFAULT 0,
    last_error  TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs (status, run_after);
CREATE INDEX IF NOT EXISTS jobs_pr ON jobs (pr, status);
"""

STATUSES = ("queued", "running", "done", "retry", "dead", "superseded")


@dataclass
class Job:
    id: int
    key: str
    pr: str
    payload: dict[str, Any]
    attempts: int


class JobQueue:
    def __init__(
        self, path: Path, *, max_attempts: int = 3, backoff_s: float = 30.0, lease_s: float = 1800.0
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.max_attempts = max_attempts
        self.backoff_s = backoff_s
        self.lease_s = lease_s
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
        finally:
            conn.close()

    def enqueue(self, repo: str, number: int, head_sha: str, payload: dict[str, Any]) -> bool:
        """Add a job. Returns False if this exact commit is already queued or done."""
        pr = f"{repo}#{number}"
        key = f"{pr}@{head_sha}"
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            cur = c.execute(
                "INSERT OR IGNORE INTO jobs (key, pr, payload, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (key, pr, json.dumps(payload), now, now),
            )
            if cur.rowcount:
                c.execute(
                    "UPDATE jobs SET status='superseded', updated_at=? "
                    "WHERE pr=? AND key<>? AND status IN ('queued','retry')",
                    (now, pr, key),
                )
            c.execute("COMMIT")
            return bool(cur.rowcount)

    def claim(self) -> Job | None:
        """Take the oldest ready job, or a running job whose worker died past its lease."""
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM jobs WHERE (status IN ('queued','retry') AND run_after<=?) "
                "OR (status='running' AND updated_at<?) ORDER BY id LIMIT 1",
                (now, now - self.lease_s),
            ).fetchone()
            if row is None:
                c.execute("COMMIT")
                return None
            c.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, updated_at=? WHERE id=?",
                (now, row["id"]),
            )
            c.execute("COMMIT")
        return Job(
            row["id"], row["key"], row["pr"], json.loads(row["payload"]), row["attempts"] + 1
        )

    def complete(self, job_id: int) -> None:
        self._set(job_id, "done", None)

    def fail(self, job_id: int, error: str) -> str:
        """Schedule a retry with exponential backoff, or move the job to 'dead'."""
        with self._conn() as c:
            row = c.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
            attempts = int(row["attempts"]) if row else self.max_attempts
            now = time.time()
            if attempts >= self.max_attempts:
                status, run_after = "dead", now
            else:
                status, run_after = "retry", now + self.backoff_s * (2 ** (attempts - 1))
            c.execute(
                "UPDATE jobs SET status=?, last_error=?, run_after=?, updated_at=? WHERE id=?",
                (status, error[:2000], run_after, now, job_id),
            )
            return status

    def _set(self, job_id: int, status: str, error: str | None) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE jobs SET status=?, last_error=?, updated_at=? WHERE id=?",
                (status, error, time.time(), job_id),
            )

    def counts(self) -> dict[str, int]:
        with self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
        return {s: 0 for s in STATUSES} | {r["status"]: r["n"] for r in rows}

    def dead(self) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT key, attempts, last_error FROM jobs WHERE status='dead' ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]
