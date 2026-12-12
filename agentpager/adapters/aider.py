"""Aider adapter (tier 2: notify-only).

Aider's --notifications-command runs via `subprocess.run(cmd, shell=True)` with no
arguments, whenever aider waits for input after an LLM response (main prompt, a
y/n confirm, or a question). It can't tell "done" from "needs approval" and has no
way to answer remotely — for remote approvals run aider under `agentpager wrap`.
Its stdin is the user's TTY, so we must not read it.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..models import Event, Kind
from .base import Adapter, Parsed

CONF = "~/.aider.conf.yml"


class AiderAdapter(Adapter):
    name = "aider"
    reads_stdin = False

    def parse(self, hook: str, payload: dict) -> Parsed:
        return Parsed(Event(agent="aider", kind=Kind.IDLE, title="Aider is waiting for you",
                            body="Aider finished a response and is waiting (reply, or confirm a prompt).",
                            cwd=payload.get("cwd") or os.getcwd()))

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or CONF).expanduser()
        text = path.read_text() if path.exists() else ""
        lines = [ln for ln in text.splitlines()
                 if not ln.startswith(("notifications:", "notifications-command:")) or "agentpager" in ln]
        if any(ln.startswith("notifications-command:") and "agentpager" not in ln for ln in text.splitlines()):
            return f"{path} already has a notifications-command that isn't ours; edit it by hand."
        lines = [ln for ln in lines if "agentpager" not in ln]
        lines += ["notifications: true  # agentpager", f"notifications-command: '{command}'  # agentpager"]
        new = "\n".join(lines).strip("\n") + "\n"
        if not apply:
            return f"would write {path}:\n{new}\n(dry run — re-run with --yes to write)"
        path.write_text(new)
        return f"wrote {path}"

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or CONF).expanduser()
        if not path.exists():
            return f"{path}: not installed"
        new = "\n".join(ln for ln in path.read_text().splitlines() if "# agentpager" not in ln) + "\n"
        if apply:
            path.write_text(new)
            return f"cleaned {path}"
        return f"would write {path}:\n{new}"
