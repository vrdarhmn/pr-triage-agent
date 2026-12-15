import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from pr_triage.jobqueue import JobQueue
from pr_triage.webhook import create_app, job_from_event, verify_signature


def event(action="opened", draft=False, state="open", sha="abc"):
    return {
        "action": action,
        "repository": {"full_name": "o/r"},
        "installation": {"id": 9},
        "pull_request": {"number": 4, "draft": draft, "state": state, "head": {"sha": sha}},
    }


def signed(body: bytes, secret="s3cret") -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def client(settings, tmp_path):
    queue = JobQueue(tmp_path / "q.sqlite3")
    return TestClient(create_app(settings, queue)), queue


def post(client, payload, event_name="pull_request", secret="s3cret"):
    body = json.dumps(payload).encode()
    return client.post(
        "/webhook",
        content=body,
        headers={"X-GitHub-Event": event_name, "X-Hub-Signature-256": signed(body, secret)},
    )


def test_signature_check():
    assert verify_signature("k", b"x", signed(b"x", "k"))
    assert not verify_signature("k", b"x", signed(b"y", "k"))
    assert not verify_signature("k", b"x", None)


def test_rejects_bad_signature(client):
    c, _ = client
    assert post(c, event(), secret="wrong").status_code == 401


def test_ping(client):
    c, _ = client
    assert post(c, {"zen": "hi"}, event_name="ping").status_code == 200


def test_queues_opened_pr_once(client):
    c, queue = client
    r = post(c, event())
    assert r.status_code == 202 and r.json() == {"queued": True}
    assert post(c, event()).json() == {"queued": False}
    assert queue.claim().payload == {
        "repo": "o/r",
        "number": 4,
        "head_sha": "abc",
        "installation_id": 9,
    }


@pytest.mark.parametrize(
    "payload", [event(draft=True), event(state="closed"), event(action="labeled")]
)
def test_ignores_events_with_nothing_to_review(client, payload):
    c, queue = client
    assert post(c, payload).status_code == 204
    assert queue.claim() is None


def test_other_events_ignored():
    assert job_from_event("issues", event()) is None


def test_healthz(client):
    c, _ = client
    assert c.get("/healthz").json()["ok"] is True


def test_requires_a_secret(settings):
    with pytest.raises(RuntimeError):
        create_app(settings.model_copy(update={"webhook_secret": None}))
