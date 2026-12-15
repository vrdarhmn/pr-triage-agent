import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from pr_triage.agent import ReviewAgent
from pr_triage.github import GitHubClient
from pr_triage.jobqueue import JobQueue
from pr_triage.pipeline import Triage, validate_findings
from pr_triage.review import Finding
from pr_triage.worker import process_one
from pr_triage.workspace import checkout, local_checkout
from tests.conftest import EVALS, case_diff
from tests.fakes import GOOD_REVIEW, FakeGitHub, result_message, scripted_query


def fake_checkout(diff: str):
    @contextmanager
    def _checkout(clone_url, number, head_sha, base_ref, token=None):
        with local_checkout(EVALS / "base_repo", base_ref, diff) as ws:
            yield ws

    return _checkout


async def test_full_run_posts_review_and_label(settings):
    diff = case_diff("sql-injection")
    gh = FakeGitHub(diff)
    agent = ReviewAgent(
        settings, scripted_query(result_message(GOOD_REVIEW), [("Bash", {"command": "pytest -q"})])
    )
    async with GitHubClient("t", transport=gh.transport) as client:
        result = await Triage(settings, client, agent, checkout_fn=fake_checkout(diff)).run(
            "o/r", 3, post=True
        )
    assert result.risk == "high" and result.rule_risk == "high"
    assert len(result.findings) == 1
    [review] = gh.reviews
    assert review["comments"][0]["path"] == "shopcart/db.py"
    assert "Risk: high" in review["body"]
    assert gh.labels == ["risk:high"]
    [run] = Triage(settings, client).run_log.read()
    assert run["status"] == "ok" and run["cost_usd"] == pytest.approx(0.12) and run["posted"]


async def test_findings_on_missing_files_are_dropped(settings):
    diff = case_diff("docs-typo")
    bad = {
        **GOOD_REVIEW,
        "risk": "low",
        "findings": [
            {**GOOD_REVIEW["findings"][0], "path": "shopcart/nope.py"},
            {**GOOD_REVIEW["findings"][0], "line": 9999},
        ],
    }
    gh = FakeGitHub(diff)
    agent = ReviewAgent(settings, scripted_query(result_message(bad)))
    async with GitHubClient("t", transport=gh.transport) as client:
        result = await Triage(settings, client, agent, checkout_fn=fake_checkout(diff)).run(
            "o/r", 1
        )
    assert result.findings == []
    assert gh.reviews == []  # post=False


async def test_huge_diff_skips_the_agent(settings):
    diff = case_diff("sql-injection")
    gh = FakeGitHub(diff)

    def never(**_):
        raise AssertionError("agent should not run")

    small = settings.model_copy(update={"max_diff_lines": 1})
    async with GitHubClient("t", transport=gh.transport) as client:
        result = await Triage(small, client, ReviewAgent(small, never)).run("o/r", 1, post=True)
    assert result.skipped_agent and "limit" in result.skipped_agent
    assert result.risk == "high"  # the rules still caught the SQL
    assert "Rules-only result" in gh.reviews[0]["body"]


async def test_agent_failure_is_logged_and_raised(settings):
    diff = case_diff("docs-typo")
    gh = FakeGitHub(diff)
    final = result_message(None, subtype="error_max_turns", is_error=True, cost=0.4)
    agent = ReviewAgent(settings, scripted_query(final))
    async with GitHubClient("t", transport=gh.transport) as client:
        triage = Triage(settings, client, agent, checkout_fn=fake_checkout(diff))
        with pytest.raises(Exception, match="error_max_turns"):
            await triage.run("o/r", 1)
    [run] = triage.run_log.read()
    assert run["status"] == "error" and run["cost_usd"] == pytest.approx(0.4)


def test_validate_findings(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\ny = 2\n")
    f = Finding(path="a.py", line=2, severity="minor", category="bug", title="t", body="b")
    kept, dropped = validate_findings(
        [f, f.model_copy(update={"line": 3}), f.model_copy(update={"path": "../etc/passwd"})],
        tmp_path,
    )
    assert kept == [f] and dropped == 2


async def test_worker_marks_jobs_done_or_retry(settings, tmp_path):
    queue = JobQueue(tmp_path / "q.sqlite3", backoff_s=60)
    queue.enqueue("o/r", 1, "abc123", {"repo": "o/r", "number": 1})
    gh = FakeGitHub(case_diff("docs-typo"))
    off = settings.model_copy(update={"max_diff_lines": 0})  # rules-only, no agent needed

    async def make_client(job):
        return GitHubClient("t", transport=gh.transport)

    assert await process_one(queue, off, make_client) is True
    assert queue.counts()["done"] == 1 and len(gh.reviews) == 1

    queue.enqueue("o/r", 2, "def", {"repo": "o/r", "number": 2})

    async def broken(job):
        raise RuntimeError("github is down")

    assert await process_one(queue, off, broken) is True
    assert queue.counts()["retry"] == 1
    assert await process_one(queue, off, make_client) is False


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_checkout_fetches_pr_head_and_base(tmp_path):
    diff = case_diff("sql-injection")
    with local_checkout(EVALS / "base_repo", "main", diff) as src:
        head = _git(src, "rev-parse", "HEAD")
        bare = tmp_path / "remote.git"
        _git(tmp_path, "clone", "-q", "--bare", str(src), str(bare))
        _git(bare, "update-ref", "refs/pull/5/head", head)
        _git(bare, "update-ref", "refs/heads/main", _git(src, "rev-parse", "HEAD~1"))
    with checkout(str(bare), 5, head, "main", root=tmp_path) as ws:
        assert _git(ws, "rev-parse", "HEAD") == head
        changed = _git(ws, "diff", "--name-only", "origin/main...HEAD")
        assert changed == "shopcart/db.py"
        assert "extraheader" not in (ws / ".git" / "config").read_text()
    assert not ws.exists()
