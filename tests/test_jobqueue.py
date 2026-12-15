import time

from pr_triage.jobqueue import JobQueue


def q(tmp_path, **kw) -> JobQueue:
    return JobQueue(tmp_path / "q.sqlite3", **kw)


def test_enqueue_is_idempotent(tmp_path):
    jobs = q(tmp_path)
    assert jobs.enqueue("o/r", 1, "aaa", {"n": 1}) is True
    assert jobs.enqueue("o/r", 1, "aaa", {"n": 1}) is False
    assert jobs.counts()["queued"] == 1


def test_new_push_supersedes_queued_job(tmp_path):
    jobs = q(tmp_path)
    jobs.enqueue("o/r", 1, "aaa", {})
    jobs.enqueue("o/r", 2, "zzz", {})
    jobs.enqueue("o/r", 1, "bbb", {})
    c = jobs.counts()
    assert c["superseded"] == 1 and c["queued"] == 2
    assert jobs.claim().key == "o/r#2@zzz"
    assert jobs.claim().key == "o/r#1@bbb"
    assert jobs.claim() is None


def test_retry_with_backoff_then_dead(tmp_path):
    jobs = q(tmp_path, max_attempts=2, backoff_s=0.05)
    jobs.enqueue("o/r", 1, "aaa", {})
    job = jobs.claim()
    assert job.attempts == 1
    assert jobs.fail(job.id, "boom") == "retry"
    assert jobs.claim() is None  # still backing off
    time.sleep(0.06)
    job = jobs.claim()
    assert job.attempts == 2
    assert jobs.fail(job.id, "boom again") == "dead"
    assert jobs.dead() == [{"key": "o/r#1@aaa", "attempts": 2, "last_error": "boom again"}]


def test_running_job_is_reclaimed_after_lease(tmp_path):
    jobs = q(tmp_path, lease_s=0.0)
    jobs.enqueue("o/r", 1, "aaa", {})
    first = jobs.claim()
    time.sleep(0.01)
    again = jobs.claim()
    assert again.id == first.id and again.attempts == 2


def test_complete(tmp_path):
    jobs = q(tmp_path)
    jobs.enqueue("o/r", 1, "aaa", {"repo": "o/r"})
    job = jobs.claim()
    assert job.payload == {"repo": "o/r"}
    jobs.complete(job.id)
    assert jobs.counts()["done"] == 1
