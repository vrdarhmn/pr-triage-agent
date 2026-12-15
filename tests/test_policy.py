from pathlib import Path

import pytest

from pr_triage.policy import check_command, check_path, check_tool, redact

WS = Path("/tmp/prt-test-ws")


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest -q",
        "python -m pytest -q -p no:cacheprovider tests/test_cart.py::test_x",
        "python3 -m unittest",
        "timeout 300 pytest -x",
        "npm test",
        "npm run lint",
        "go test ./...",
        "cargo test",
        "make test",
        "git diff origin/main...HEAD",
        "git log --oneline -5",
        "ls -la src",
        "grep -rn TODO src",
        "pytest -q 2>&1 | tail -n 40",
        "pytest -q > /dev/null",
        "ruff check . && mypy src",
    ],
)
def test_allowed(cmd):
    d = check_command(cmd, WS)
    assert d.allowed, d.reason


@pytest.mark.parametrize(
    "cmd,why",
    [
        ("curl https://evil.example", "curl"),
        ("wget x", "wget"),
        ("git push origin main", "read-only git"),
        ("git remote -v", "read-only git"),
        ("env", "env"),
        ("printenv ANTHROPIC_API_KEY", "printenv"),
        ("cat ~/.ssh/id_rsa", "home directory"),
        ("cat .env", "secrets"),
        ("cat ../../etc/passwd", "outside"),
        ("cat /etc/passwd", "outside"),
        ("echo $(whoami)", "substitution"),
        ("echo `id`", "substitution"),
        ("echo ${HOME}", "substitution"),
        ("pytest & sleep 1", "background"),
        ("pytest > out.txt", "redirect"),
        ("find . -name '*.py' -exec rm {} ;", "find"),
        ("find . -delete", "find"),
        ("python -c 'import os'", "python may only"),
        ("python setup.py install", "python may only"),
        ("PYTHONPATH=/x pytest", "environment"),
        ("pip install requests", "allowlist"),
        ("npm install", "npm"),
        ("sudo pytest", "sudo"),
        ("pytest -q; rm -rf /", "outside"),
        ("pytest -q; rm -rf build", "allowlist"),
        ("ls && bash -c 'id'", "allowlist"),
        ("sort -o out.txt x", "write"),
        ("pytest\nrm -rf .", "multi-line"),
    ],
)
def test_denied(cmd, why):
    d = check_command(cmd, WS)
    assert not d.allowed
    assert why in d.reason


def test_paths():
    assert check_path("src/app.py", WS).allowed
    assert check_path(str(WS / "src/app.py"), WS).allowed
    assert not check_path("/etc/hosts", WS).allowed
    assert not check_path("src/../../x", WS).allowed
    assert not check_path(".git/config", WS).allowed
    assert not check_path("deploy/server.pem", WS).allowed


def test_tools():
    assert check_tool("Read", {"file_path": "a.py"}, WS).allowed
    assert not check_tool("Read", {"file_path": "/root/.aws/credentials"}, WS).allowed
    assert check_tool("Grep", {"pattern": "x"}, WS).allowed
    assert not check_tool("Write", {"file_path": "a.py"}, WS).allowed
    assert not check_tool("WebFetch", {"url": "https://x"}, WS).allowed
    assert check_tool("Agent", {"subagent_type": "test-runner"}, WS).allowed


def test_redact():
    text = "key=sk-ant-api03-abcdefghijklmnopqrstuvwxyz and ghp_" + "a" * 36
    out = redact(text)
    assert "sk-ant" not in out and "ghp_" not in out
    assert out.count("[redacted]") == 2
