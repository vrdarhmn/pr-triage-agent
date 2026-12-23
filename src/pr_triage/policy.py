"""What the agent may run and read. Checked in a PreToolUse hook before every tool call.

The pull request is untrusted: its code, its tests and its text may all try to make the
agent do something else. So the agent gets read-only tools plus a short allowlist of
test and inspection commands, every path must stay inside the checkout, and anything
that reaches the network, touches git remotes or reads secrets is refused. The OS
sandbox (bubblewrap, no network) is a second layer under this one.
"""

from __future__ import annotations

import glob
import re
import shlex
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


ALLOW = Decision(True)


def deny(reason: str) -> Decision:
    return Decision(False, reason)


# First word of each command segment -> optional check of the remaining words.
_TEST_RUNNERS = {
    "pytest",
    "tox",
    "nox",
    "jest",
    "vitest",
    "mocha",
    "rspec",
    "phpunit",
    "ctest",
}
_LINTERS = {"ruff", "mypy", "flake8", "pylint", "eslint", "tsc", "black", "isort", "pyright"}
_READ_ONLY = {
    "ls",
    "cat",
    "head",
    "tail",
    "wc",
    "grep",
    "rg",
    "find",
    "tree",
    "diff",
    "sort",
    "uniq",
    "cut",
    "file",
    "stat",
    "du",
    "pwd",
    "echo",
    "true",
    "which",
    "basename",
    "dirname",
}
_FIND_WRITES = {
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-delete",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-fls",
}
_GIT_READ = {"diff", "log", "show", "status", "blame", "ls-files", "rev-parse", "grep", "shortlog"}
_NPM_SCRIPTS = {"test", "lint", "typecheck", "check"}
_MAKE_TARGETS = {"test", "tests", "check", "lint"}

_BLOCKED_WORDS = {
    "curl",
    "wget",
    "nc",
    "ncat",
    "netcat",
    "ssh",
    "scp",
    "sftp",
    "rsync",
    "ftp",
    "telnet",
    "sudo",
    "su",
    "doas",
    "env",
    "printenv",
    "export",
    "set",
    "chmod",
    "chown",
    "dd",
    "mkfs",
    "mount",
    "kill",
    "pkill",
    "killall",
    "crontab",
    "nohup",
    "eval",
    "exec",
    "source",
    ".",
    "docker",
    "podman",
    "kubectl",
    "gh",
    "aws",
    "gcloud",
    "az",
}
_SECRET_PATH = re.compile(
    r"(^|/)(\.env(\..*)?|\.netrc|\.npmrc|\.pypirc|\.git-credentials|id_(rsa|ed25519|ecdsa)[^/]*|"
    r"credentials(\.json)?|.*\.pem|.*\.key)$|(^|/)\.(ssh|aws|gnupg|docker|kube|config/gh)(/|$)"
    r"|^/proc/|^/etc/(shadow|passwd|sudoers)"
)
_SHELL_META = re.compile(r"`|\$\(|\$\{|<\(|>\(")
# $HOME, $1, $$ ... outside single quotes. `echo $ANTHROPIC_API_KEY | cut -c8-` would print the key
# past the redaction pattern, and `cat $HOME/x` reads outside the checkout.
_VAR_EXPANSION = re.compile(r"\$[A-Za-z_0-9@*#?!$-]")
# {a,b} and {1..3} expand into several words the path check never sees: `cat .git/{config,HEAD}`.
_BRACE_EXPANSION = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
_SINGLE_QUOTED = re.compile(r"'[^']*'")
_GLOB_CHARS = re.compile(r"[*?\[]")
# A redirect may only go to /dev/null or to another file descriptor, with nothing after the
# target: `>&1foo` writes a file called 1foo.
_REDIRECT = re.compile(r"(?<!>)>>?(?!\s*(?:/dev/null|&\d)(?![\w./-]))")
_HARMLESS_REDIRECT = re.compile(r"\d?>>?\s*(?:/dev/null|&\d)(?![\w./-])")
_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")


_RUNS_PROJECT_CODE = (
    _TEST_RUNNERS | _LINTERS | {"python", "python3", "npm", "pnpm", "yarn", "go", "cargo", "make"}
)

# Options that make an otherwise read-only command run another program or write a file.
# Matched as the whole word or as a prefix followed by "=" (or, for short options, attached).
_EXEC_OR_WRITE_OPTIONS: dict[str, tuple[str, ...]] = {
    "rg": ("--pre",),  # runs a program on every file searched
    "sort": ("--compress-program", "-o", "--output"),
    "uniq": (),  # checked by position below
    "tree": ("-o", "--output"),
    "file": ("-C", "--compile"),
    "git": ("--output", "-O", "--open-files-in-pager", "--ext-diff"),
    "eslint": ("--fix", "-o", "--output-file"),
    "ruff": ("--fix", "--unsafe-fixes", "--add-noqa", "--output-file", "-o"),
}
# Reads a list of paths from a file, so the paths themselves are never checked.
_ANY_COMMAND_DENIED = ("--files0-from",)
# Formatters that rewrite files unless told to only check.
_CHECK_ONLY = {
    "black": {"--check", "--diff"},
    "isort": {"--check", "--check-only", "-c", "--diff"},
}


def _has_option(args: list[str], options: tuple[str, ...]) -> str | None:
    for a in args:
        for opt in options:
            if a == opt or a.startswith(opt + "="):
                return opt
            # Short options can be grouped and carry their value attached: -O./script, -no out.txt.
            if len(opt) == 2 and a.startswith("-") and not a.startswith("--") and opt[1] in a[1:]:
                return opt
    return None


def _uniq_writes(args: list[str]) -> bool:
    """`uniq INPUT OUTPUT` writes OUTPUT. Count positional words, skipping option values."""
    positional = 0
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}:
            skip = True
            continue
        if a.startswith("-") and a != "-":
            continue
        positional += 1
    return positional > 1


def _segment_ok(words: list[str], allow_tests: bool = True) -> Decision:
    if not words:
        return ALLOW
    # Leading VAR=value assignments can smuggle in things like PYTHONPATH or LD_PRELOAD.
    if "=" in words[0] and not words[0].startswith("-"):
        return deny("environment assignments are not allowed")
    cmd, args = Path(words[0]).name, words[1:]

    if cmd in _BLOCKED_WORDS:
        return deny(f"`{cmd}` is not allowed")
    if not allow_tests and cmd in _RUNS_PROJECT_CODE:
        return deny("running the project's code is turned off for this review")
    if cmd == "find" and any(a in _FIND_WRITES for a in args):
        return deny("find may not run commands or delete files")
    if _has_option(args, _ANY_COMMAND_DENIED):
        return deny("reading a list of files from a file is not allowed")
    risky = _has_option(args, _EXEC_OR_WRITE_OPTIONS.get(cmd, ()))
    if risky:
        return deny(f"`{cmd} {risky}` can run programs or write files")
    if cmd == "uniq" and _uniq_writes(args):
        return deny("uniq may not write files")
    if cmd in _CHECK_ONLY and not any(a in _CHECK_ONLY[cmd] for a in args):
        return deny(f"{cmd} rewrites files; run it with --check or --diff")
    if cmd == "ruff" and args[:1] == ["format"] and not {"--check", "--diff"} & set(args):
        return deny("ruff format rewrites files; run it with --check or --diff")
    if cmd == "tsc" and "--noEmit" not in args:
        return deny("tsc writes JavaScript files unless run with --noEmit")
    if cmd in _TEST_RUNNERS or cmd in _LINTERS or cmd in _READ_ONLY:
        return ALLOW
    if cmd in {"python", "python3"}:
        if args[:2] in (["-m", "pytest"], ["-m", "unittest"], ["-m", "mypy"], ["-m", "ruff"]):
            return ALLOW
        return deny("python may only run `-m pytest`, `-m unittest`, `-m mypy` or `-m ruff`")
    if cmd == "git":
        if args and args[0] in _GIT_READ:
            return ALLOW
        return deny("only read-only git commands are allowed")
    if cmd in {"npm", "pnpm", "yarn"}:
        if args[:1] == ["test"] or (args[:1] == ["run"] and args[1:2] and args[1] in _NPM_SCRIPTS):
            return ALLOW
        return deny(f"{cmd} may only run test, lint or typecheck scripts")
    if cmd == "go" and args[:1] in (["test"], ["vet"]):
        return ALLOW
    if cmd == "cargo" and args[:1] in (["test"], ["check"], ["clippy"]):
        return ALLOW
    if cmd == "make" and args and all(a in _MAKE_TARGETS for a in args):
        return ALLOW
    if cmd == "timeout" and len(args) >= 2:
        return _segment_ok(args[1:], allow_tests)
    return deny(f"`{cmd}` is not on the allowlist")


def check_command(command: str, workspace: Path, allow_tests: bool = True) -> Decision:
    """Decide whether a Bash command may run inside ``workspace``."""
    if len(command) > 2000:
        return deny("command is too long")
    if "\n" in command:
        return deny("multi-line commands are not allowed")
    if _SHELL_META.search(command):
        return deny("command substitution and variable expansion are not allowed")
    unquoted = _SINGLE_QUOTED.sub("''", command)
    if _VAR_EXPANSION.search(unquoted):
        return deny("command substitution and variable expansion are not allowed")
    if _BRACE_EXPANSION.search(unquoted):
        return deny("brace expansion is not allowed")
    if re.search(r"(?<![&>])&(?!&)", command):
        return deny("background jobs are not allowed")
    if _REDIRECT.search(command):
        return deny("writing files with redirects is not allowed")

    for segment in _SPLIT.split(command.strip()):
        segment = _HARMLESS_REDIRECT.sub("", segment).strip()
        try:
            words = shlex.split(segment)
        except ValueError:
            return deny("could not parse the command")
        for w in words[1:]:
            if w.startswith("-"):
                if "=" not in w:
                    continue
                w = w.split("=", 1)[1]
            path_decision = check_path(w, workspace)
            if path_decision.allowed and _GLOB_CHARS.search(w):
                path_decision = _check_glob(w, workspace)
            if not path_decision.allowed:
                return path_decision
        decision = _segment_ok(words, allow_tests)
        if not decision.allowed:
            return decision
    return ALLOW


def _check_glob(pattern: str, workspace: Path) -> Decision:
    """The shell expands a glob before the command sees it, so check every path it would match:
    `cat .git/conf*` reads .git/config even though the pattern itself looks harmless."""
    root = workspace.resolve()
    base = pattern if Path(pattern).is_absolute() else str(root / pattern)
    for match in glob.glob(base):
        decision = check_path(match, workspace)
        if not decision.allowed:
            name = Path(match).name
            return deny(f"{pattern} matches {name}, which is not allowed: {decision.reason}")
    return ALLOW


def check_path(path: str, workspace: Path) -> Decision:
    """Decide whether the agent may read ``path``. It must resolve inside the workspace."""
    if not path:
        return ALLOW
    if path.startswith("~"):
        return deny("paths in the home directory are not allowed")
    root = workspace.resolve()
    p = Path(path)
    resolved = (p if p.is_absolute() else root / p).resolve()
    if resolved != root and root not in resolved.parents:
        return deny(f"{path} is outside the checkout")
    rel = resolved.relative_to(root).as_posix()
    if _SECRET_PATH.search(rel) or _SECRET_PATH.search(path):
        return deny(f"{path} looks like a secrets file")
    if rel == ".git/config" or (rel.startswith(".git/") and "credential" in rel):
        return deny("git config may hold credentials")
    return ALLOW


READ_TOOLS = {"Read": "file_path", "Grep": "path", "Glob": "path"}


def check_tool(
    tool_name: str, tool_input: dict[str, object], workspace: Path, allow_tests: bool = True
) -> Decision:
    if tool_name == "Bash":
        return check_command(str(tool_input.get("command", "")), workspace, allow_tests)
    if tool_name in READ_TOOLS:
        value = tool_input.get(READ_TOOLS[tool_name])
        return check_path(str(value), workspace) if value else ALLOW
    if tool_name == "Agent":
        return ALLOW
    return deny(f"tool {tool_name} is not available to the reviewer")


_REDACT = re.compile(
    r"sk-ant-[A-Za-z0-9_\-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|\b[sr]k_live_[0-9A-Za-z]{16,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)


def redact(text: str) -> str:
    """Remove token-shaped strings, so test output can't carry a secret into a public review."""
    return _REDACT.sub("[redacted]", text)
