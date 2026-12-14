"""Show the exact change behind an approval (or a finished task) as a unified diff.

- File edits (Claude Edit/MultiEdit/Write, Gemini replace/write_file, …): apply the
  proposed edit to the current file contents in memory and diff the result.
- Patches (Codex apply_patch, anything already shaped like a diff): passed through.
- `git commit` / `git push`: what would be committed or pushed.
- Finished tasks: the project's uncommitted changes.

Nothing here writes to disk. Secrets are masked before the diff leaves the machine.
"""

from __future__ import annotations

import difflib
import os
import re
import shlex
import subprocess
from pathlib import Path

from .models import Event
from .redact import redact

MAX = 200_000
DIFF_LIKE = re.compile(r"^(diff --git |--- |\*\*\* Begin Patch|@@ )", re.MULTILINE)


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX:
            return None
        return path.read_text(errors="replace")
    except OSError:
        return None


def _udiff(before: str, after: str, rel: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        f"a/{rel}", f"b/{rel}"))


def _git(cwd: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def for_edit(e: Event) -> str | None:
    ti = e.tool_input or {}
    raw = ti.get("file_path") or ti.get("path") or ti.get("notebook_path")
    for v in ti.values():  # pre-made patches (e.g. Codex apply_patch)
        if isinstance(v, str) and DIFF_LIKE.search(v):
            return v
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw) if os.path.isabs(raw) else Path(e.cwd or ".") / raw
    try:
        rel = str(path.resolve().relative_to(Path(e.cwd).resolve())) if e.cwd else raw
    except ValueError:
        rel = str(path)
    current = _read(path)
    if "content" in ti and isinstance(ti["content"], str):  # Write / write_file
        return _udiff(current or "", ti["content"], rel)
    edits = ti.get("edits") if isinstance(ti.get("edits"), list) else [ti]  # MultiEdit or Edit/replace
    if not all(isinstance(x, dict) and isinstance(x.get("old_string"), str) for x in edits):
        return None
    if current is None:  # can't read the file: show just the replaced fragments
        return "".join(_udiff(x["old_string"], x.get("new_string", ""), rel) for x in edits)
    after = current
    for x in edits:
        if x["old_string"] not in after:
            return "".join(_udiff(y["old_string"], y.get("new_string", ""), rel) for y in edits)
        after = after.replace(x["old_string"], x.get("new_string", ""), -1 if x.get("replace_all") else 1)
    return _udiff(current, after, rel)


def for_git_command(e: Event) -> str | None:
    cmd = (e.tool_input or {}).get("command")
    if not isinstance(cmd, str) or not e.cwd:
        return None
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    if toks[:2] == ["git", "commit"]:
        all_tracked = any(t.startswith("-") and not t.startswith("--") and "a" in t for t in toks[2:]) or "--all" in toks
        return _git(e.cwd, "diff", "HEAD" if all_tracked else "--cached") or None
    if toks[:2] == ["git", "push"]:
        return _git(e.cwd, "log", "-p", "--stat", "@{upstream}..HEAD") or _git(e.cwd, "log", "-p", "--stat", "-3") or None
    return None


def for_approval(e: Event) -> str | None:
    text = for_edit(e) or for_git_command(e)
    return redact(text, MAX) if text else None


def for_project(cwd: str) -> str | None:
    """Uncommitted changes in a project, plus a list of new files."""
    if not cwd or not _git(cwd, "rev-parse", "--git-dir"):
        return None
    diff = _git(cwd, "diff", "HEAD")
    untracked = [ln[3:] for ln in _git(cwd, "status", "--porcelain").splitlines() if ln.startswith("?? ")]
    if untracked:
        diff += "\n# new files (not shown): " + ", ".join(untracked[:30]) + "\n"
    return redact(diff, MAX) if diff.strip() else None


def stat(diff: str, limit: int = 4) -> str:
    """'src/app.py +12 −3 · tests/test_app.py +40' from a unified diff."""
    files: dict[str, list[int]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[4:].removeprefix("b/").strip()
            if current == "/dev/null":
                current = None
            files.setdefault(current or "?", [0, 0])
        elif line.startswith("--- ") and current is None:
            continue
        elif line.startswith("diff --git "):
            current = line.rsplit(" b/", 1)[-1]
            files.setdefault(current, [0, 0])
        elif current and line.startswith("+") and not line.startswith("+++"):
            files[current][0] += 1
        elif current and line.startswith("-") and not line.startswith("---"):
            files[current][1] += 1
    parts = [f"{f} +{a} −{d}" if d else f"{f} +{a}" for f, (a, d) in files.items() if f != "?"]
    more = f" · +{len(parts) - limit} more" if len(parts) > limit else ""
    return " · ".join(parts[:limit]) + more
