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


# Bypasses found in review (December 2026). Each one passed the policy before the fix.
@pytest.mark.parametrize(
    "cmd,why",
    [
        ("echo $ANTHROPIC_API_KEY | cut -c8-", "variable expansion"),
        ("cat $HOME/.bashrc", "variable expansion"),
        ('grep -rn "$1" src', "variable expansion"),
        ("cat .git/{config,HEAD}", "brace expansion"),
        ("rg --pre ./evil.sh TODO .", "can run programs"),
        ("rg --pre=bash x", "can run programs"),
        ("sort --compress-program=./evil.sh big.txt", "can run programs"),
        ("sort -no out.txt in.txt", "can run programs"),
        ("git grep --open-files-in-pager=./evil.sh foo", "can run programs"),
        ("git grep -O./evil.sh foo", "can run programs"),
        ("git diff --output=out.txt", "can run programs"),
        ("git log --ext-diff -p", "can run programs"),
        ("uniq in.txt out.txt", "uniq may not write"),
        ("find . -fprint0 out", "find may not"),
        ("echo pwned >&1foo", "redirects"),
        ("echo pwned > /dev/nullx", "redirects"),
        ("sort --files0-from=list.txt", "list of files"),
        ("file -C -m magic", "can run programs"),
        ("ruff check --fix .", "can run programs"),
        ("ruff format .", "rewrites files"),
        ("black .", "rewrites files"),
        ("isort src", "rewrites files"),
        ("eslint --fix .", "can run programs"),
        ("tsc -p .", "--noEmit"),
    ],
)
def test_review_bypasses_are_denied(cmd, why):
    d = check_command(cmd, WS)
    assert not d.allowed, cmd
    assert why in d.reason


@pytest.mark.parametrize(
    "cmd",
    [
        "grep -rn 'error$' src",
        "grep -E 'a{1,3}' src",
        "rg -n 'cost: \\$' src",
        "sort -n data.txt | uniq -c",
        "uniq -c data.txt",
        "uniq -f 2 data.txt",
        "git grep -n TODO",
        "git log -5 --stat",
        "ruff check .",
        "ruff format --check .",
        "black --check .",
        "isort --check-only --diff src",
        "eslint .",
        "tsc --noEmit -p .",
        "pytest -q 2>/dev/null",
        "pytest -q 2>&1",
    ],
)
def test_ordinary_review_commands_stay_allowed(cmd):
    d = check_command(cmd, WS)
    assert d.allowed, d.reason


def test_globs_are_checked_against_what_they_match(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[remote]\n")
    (tmp_path / ".env").write_text("KEY=1\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n")
    assert not check_command("cat .git/conf*", tmp_path).allowed
    assert not check_command("cat .en?", tmp_path).allowed
    assert not check_command("cat .[e]nv", tmp_path).allowed
    assert check_command("cat src/*.py", tmp_path).allowed
    assert check_command("pytest tests/*.py", tmp_path).allowed  # matches nothing: passed as is
