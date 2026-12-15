import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from pr_triage.github import GitHubClient, GitHubError, app_jwt, parse_pr_ref
from tests.fakes import FakeGitHub


@pytest.mark.parametrize(
    "ref,expected",
    [
        ("octo/repo#12", ("octo/repo", 12)),
        ("https://github.com/octo/repo/pull/12", ("octo/repo", 12)),
        ("https://github.com/octo/repo/pull/12/files", ("octo/repo", 12)),
    ],
)
def test_parse_pr_ref(ref, expected):
    assert parse_pr_ref(ref) == expected


def test_parse_pr_ref_rejects_junk():
    with pytest.raises(ValueError):
        parse_pr_ref("octo/repo")


async def test_get_pull_and_diff():
    gh = FakeGitHub("diff --git a/x b/x\n")
    async with GitHubClient("t", transport=gh.transport) as client:
        pr = await client.get_pull("o/r", 5)
        diff = await client.get_diff("o/r", 5)
    assert pr.number == 5 and pr.head_sha == "abc123" and pr.base_ref == "main"
    assert diff.startswith("diff --git")
    assert gh.requests[0].headers["authorization"] == "Bearer t"


async def test_review_falls_back_to_body_when_inline_comments_are_rejected():
    gh = FakeGitHub("", reject_inline=True)
    payload = {
        "commit_id": "abc",
        "event": "COMMENT",
        "body": "Summary",
        "comments": [{"path": "a.py", "line": 3, "side": "RIGHT", "body": "Bug here\nmore"}],
    }
    async with GitHubClient("t", transport=gh.transport) as client:
        await client.create_review("o/r", 1, payload)
    [posted] = gh.reviews
    assert posted["comments"] == [] and "`a.py:3` Bug here" in posted["body"]


async def test_risk_label_replaces_old_one():
    gh = FakeGitHub("", labels=["risk:low", "bug"])
    async with GitHubClient("t", transport=gh.transport) as client:
        await client.set_risk_label("o/r", 1, "high")
    assert sorted(gh.labels) == ["bug", "risk:high"]
    assert "risk:high" in gh.existing_labels


async def test_errors_raise():
    transport = httpx.MockTransport(lambda r: httpx.Response(403, json={"message": "nope"}))
    async with GitHubClient("t", transport=transport) as client:
        with pytest.raises(GitHubError, match="403"):
            await client.get_pull("o/r", 1)


async def test_github_app_auth(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    token = app_jwt("123", pem, now=1_700_000_000)
    claims = jwt.decode(
        token, key.public_key(), algorithms=["RS256"], options={"verify_exp": False}
    )
    assert claims["iss"] == "123" and claims["exp"] - claims["iat"] == 600

    key_file = tmp_path / "app.pem"
    key_file.write_text(pem)
    gh = FakeGitHub("")
    client = await GitHubClient.for_installation("123", key_file, 42, transport=gh.transport)
    async with client:
        assert client.token == "ghs_installation"
    assert gh.requests[0].url.path == "/app/installations/42/access_tokens"
    assert json.loads(gh.requests[0].content or b"{}") == {}
