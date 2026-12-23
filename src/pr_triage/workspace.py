"""Check out a pull request's head commit into a throwaway directory."""

from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class WorkspaceError(RuntimeError):
    pass


def _remove_tree(path: Path) -> None:
    """Delete a checkout. Git marks its object files read-only, which makes a plain rmtree fail on
    Windows; clear the flag and retry, so pull request code never piles up in the temp folder."""

    def retry_writable(func: Callable[..., Any], target: str, _exc: object) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry_writable)
    else:  # pragma: no cover - Python 3.11
        shutil.rmtree(path, onerror=retry_writable)


def _git(args: list[str], cwd: Path, token: str | None = None, timeout: int = 300) -> str:
    cmd = ["git"]
    if token:
        # Pass the token as a one-off header so it is never written to .git/config.
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.extraheader=AUTHORIZATION: basic {basic}"]
    cmd += args
    proc = subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )
    if proc.returncode != 0:
        raise WorkspaceError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


@contextmanager
def checkout(
    clone_url: str,
    number: int,
    head_sha: str,
    base_ref: str,
    token: str | None = None,
    root: Path | None = None,
) -> Iterator[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="prt-", dir=root))
    repo = tmp / "repo"
    try:
        repo.mkdir()
        _git(["init", "-q"], repo)
        _git(["remote", "add", "origin", clone_url], repo)
        _git(
            [
                "fetch",
                "-q",
                "--depth",
                "200",
                "--no-tags",
                "origin",
                f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}",
                f"+refs/pull/{number}/head:refs/remotes/origin/pr-{number}",
            ],
            repo,
            token,
        )
        _git(["checkout", "-q", "--detach", head_sha], repo)
        yield repo
    finally:
        _remove_tree(tmp)


@contextmanager
def local_checkout(source: Path, base_ref: str, diff: str) -> Iterator[Path]:
    """Copy a local repository and apply a diff on top. Used by the evals."""
    tmp = Path(tempfile.mkdtemp(prefix="prt-eval-"))
    repo = tmp / "repo"
    try:
        shutil.copytree(source, repo)
        env_args = ["-c", "user.name=eval", "-c", "user.email=eval@example.com"]
        _git(["init", "-q", "-b", base_ref], repo)
        _git(["add", "-A"], repo)
        _git([*env_args, "commit", "-q", "-m", "base"], repo)
        _git(["update-ref", f"refs/remotes/origin/{base_ref}", "HEAD"], repo)
        patch = tmp / "pr.diff"
        # Bytes, not text: on Windows text mode writes \r\n and the patch stops applying.
        patch.write_bytes(diff.encode("utf-8"))
        _git(["apply", "--index", str(patch)], repo)
        _git([*env_args, "commit", "-q", "-m", "pull request"], repo)
        patch.unlink()
        yield repo
    finally:
        _remove_tree(tmp)
