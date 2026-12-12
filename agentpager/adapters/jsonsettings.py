"""Safe edits of an agent's JSON settings file: idempotent, backed up, diff-first."""

from __future__ import annotations

import difflib
import json
import os
import shutil
import time
from pathlib import Path

MARKER = "agentpager"


def load(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text()
    return json.loads(text) if text.strip() else {}


def is_ours(hook: dict) -> bool:
    return MARKER in str(hook.get("command", "")) and " hook " in str(hook.get("command", ""))


def write(path: Path, before: dict, after: dict, apply: bool) -> str:
    a = json.dumps(before, indent=2).splitlines()
    b = json.dumps(after, indent=2).splitlines()
    diff = "\n".join(difflib.unified_diff(a, b, str(path), str(path) + " (new)", lineterm=""))
    if not diff:
        return f"{path}: already up to date"
    if not apply:
        return diff + "\n\n(dry run — re-run with --yes to write)"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.{MARKER}-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
        note = f"backup: {backup}"
    else:
        note = "created new file"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(after, indent=2) + "\n")
    os.replace(tmp, path)
    return diff + f"\n\nwrote {path} ({note})"
