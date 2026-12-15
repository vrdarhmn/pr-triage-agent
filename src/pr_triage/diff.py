"""Parse unified diffs into files, hunks and commentable line numbers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class FileDiff:
    path: str
    old_path: str | None = None
    status: str = "modified"  # added | deleted | renamed | modified
    binary: bool = False
    additions: int = 0
    deletions: int = 0
    added: dict[int, str] = field(default_factory=dict)  # new line number -> text
    removed: list[str] = field(default_factory=list)
    context_lines: set[int] = field(default_factory=set)  # new line numbers shown as context

    @property
    def changes(self) -> int:
        return self.additions + self.deletions

    def commentable(self, line: int) -> bool:
        """GitHub only accepts review comments on lines that appear in the diff."""
        return line in self.added or line in self.context_lines


@dataclass
class PatchSet:
    files: list[FileDiff]

    @property
    def additions(self) -> int:
        return sum(f.additions for f in self.files)

    @property
    def deletions(self) -> int:
        return sum(f.deletions for f in self.files)

    @property
    def changed_lines(self) -> int:
        return self.additions + self.deletions

    def get(self, path: str) -> FileDiff | None:
        return next((f for f in self.files if f.path == path), None)


def _strip_prefix(p: str) -> str:
    p = p.strip()
    if p.startswith('"') and p.endswith('"'):
        p = p[1:-1]
    if p.startswith(("a/", "b/")):
        return p[2:]
    return p


def parse_unified_diff(text: str) -> PatchSet:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    new_line = 0
    in_hunk = False

    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            parts = raw[len("diff --git ") :].split(" b/", 1)
            path = parts[1] if len(parts) == 2 else _strip_prefix(raw.split()[-1])
            cur = FileDiff(path=path, old_path=_strip_prefix(parts[0]))
            files.append(cur)
            in_hunk = False
            continue
        if cur is None:
            continue
        if not in_hunk:
            if raw.startswith("new file mode"):
                cur.status = "added"
            elif raw.startswith("deleted file mode"):
                cur.status = "deleted"
            elif raw.startswith("rename to "):
                cur.status = "renamed"
                cur.path = raw[len("rename to ") :]
            elif raw.startswith("Binary files") or raw.startswith("GIT binary patch"):
                cur.binary = True
            elif raw.startswith("+++ ") and raw[4:].strip() != "/dev/null":
                cur.path = _strip_prefix(raw[4:])
        m = _HUNK.match(raw)
        if m:
            in_hunk = True
            new_line = int(m.group(3))
            continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            cur.additions += 1
            cur.added[new_line] = raw[1:]
            new_line += 1
        elif raw.startswith("-"):
            cur.deletions += 1
            cur.removed.append(raw[1:])
        elif raw.startswith(" ") or raw == "":
            cur.context_lines.add(new_line)
            new_line += 1
        # "\ No newline at end of file" and anything else: ignore
    return PatchSet(files=files)
