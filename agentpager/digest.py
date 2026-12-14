"""The morning report: one message summarising what your agents did since the last one."""

from __future__ import annotations

import re
import subprocess
import time
from collections import Counter
from pathlib import Path

HUMAN = {"telegram", "ntfy", "voice", "cli", "keyboard"}
COST = re.compile(r"\(cost \$([0-9]+(?:\.[0-9]+)?)\)")
TASK_TITLE = re.compile(r" task [0-9a-f]+$")


def git_activity(path: str, since: float) -> tuple[int, int, int]:
    """(commits, insertions, deletions) in a repo since a unix time."""
    try:
        out = subprocess.run(["git", "-C", str(Path(path).expanduser()), "log", f"--since=@{int(since)}",
                              "--shortstat", "--format=%H"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0, 0, 0
    commits = sum(1 for ln in out.splitlines() if re.fullmatch(r"[0-9a-f]{40}", ln.strip()))
    ins = sum(int(m) for m in re.findall(r"(\d+) insertions?\(\+\)", out))
    dels = sum(int(m) for m in re.findall(r"(\d+) deletions?\(-\)", out))
    return commits, ins, dels


def build(store, projects: dict[str, str], since: float, now: float | None = None) -> tuple[str, str, bool]:
    """→ (title, body, anything_happened)."""
    now = now or time.time()
    events = store.events_since(since)
    tasks = [t for t in store.tasks(1000) if t["created"] >= since]
    lines: list[str] = []

    if tasks:
        done = [t for t in tasks if t["status"] == "done"]
        failed = [t for t in tasks if t["status"] in ("failed", "cancelled")]
        cost = sum(float(m) for t in tasks for m in COST.findall(t.get("summary") or ""))
        head = f"🚀 Tasks: {len(done)} done · {len(failed)} failed" + (f" · ${cost:.2f}" if cost else "")
        lines.append(head)
        for t in sorted(tasks, key=lambda t: t["created"])[:12]:
            icon = {"done": "✅", "running": "🏃"}.get(t["status"], "❌")
            mins = f" ({(t['finished'] - t['created']) / 60:.0f} min)" if t.get("finished") else ""
            lines.append(f"  {icon} {t['project']} · {t['agent']}: {t['prompt'][:60]}{mins}")

    approvals = [e for e in events if e["kind"] == "approval" and e.get("decision")]
    if approvals:
        by = Counter()
        for e in approvals:
            who = e.get("decided_by") or ""
            if who in HUMAN:
                by["by you"] += 1
            elif who == "rule":
                by["by your rules"] += 1
            elif who == "risk":
                by["auto (low risk)"] += 1
            elif who == "policy":
                by["blocked by policy"] += 1
            elif who == "timeout":
                by["timed out"] += 1
            elif who == "presence":
                by["answered at the laptop"] += 1
            else:
                by[who or "other"] += 1
        denied = sum(1 for e in approvals if e["decision"] == "deny")
        parts = " · ".join(f"{n} {k}" for k, n in by.most_common())
        lines.append(f"🔐 Approvals: {len(approvals)} — {parts}" + (f" · {denied} denied" if denied else ""))

    turns = Counter(e["agent"] for e in events if e["kind"] == "done" and e["agent"] != "nightshift"
                    and not TASK_TITLE.search(e["title"]))  # remote tasks are already listed above
    if turns:
        lines.append("🤖 Turns finished: " + " · ".join(f"{a} {n}" for a, n in turns.most_common()))
    errors = sum(1 for e in events if e["kind"] == "error")
    if errors:
        lines.append(f"⚠️ Errors: {errors}")

    code = []
    for name, path in projects.items():
        commits, ins, dels = git_activity(path, since)
        if commits:
            code.append(f"{name} {commits} commit{'s' if commits != 1 else ''} +{ins} −{dels}")
    if code:
        lines.append("💾 Code: " + " · ".join(code))

    span = time.strftime("%a %H:%M", time.localtime(since))
    if not lines:
        return "☀️ Morning report", f"A quiet one: nothing happened since {span}.", False
    return "☀️ Morning report", f"Since {span}:\n" + "\n".join(lines), True
