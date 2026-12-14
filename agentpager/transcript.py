"""Read the tail of an agent's own transcript (JSONL) as a short activity feed.

Understands Claude Code transcripts ({"type":"assistant","message":{"content":[…]}})
and Codex rollouts ({"type":"response_item","payload":{…}}); anything else falls back
to raw text lines. Only the last ~256 KB of the file is read.
"""

from __future__ import annotations

import json
from pathlib import Path

from .redact import redact

TAIL_BYTES = 256 * 1024


def _short(value, limit: int = 140) -> str:
    if isinstance(value, dict):
        for k in ("command", "file_path", "path", "pattern", "query", "url", "description"):
            if isinstance(value.get(k), str):
                return redact(value[k], limit)
        value = json.dumps(value, ensure_ascii=False)
    return redact(" ".join(str(value).split()), limit)


def _items(obj: dict) -> list[str]:
    out: list[str] = []
    if obj.get("type") in ("assistant", "user") and isinstance(obj.get("message"), dict):  # Claude Code
        role, content = obj["type"], obj["message"].get("content")
        if isinstance(content, str):
            return [f"👤 {_short(content)}"] if role == "user" else [f"💬 {_short(content, 300)}"]
        for c in content or []:
            if c.get("type") == "text" and c.get("text", "").strip():
                out.append(("👤 " if role == "user" else "💬 ") + _short(c["text"], 300 if role == "assistant" else 140))
            elif c.get("type") == "tool_use":
                out.append(f"🔧 {c.get('name', 'tool')}: {_short(c.get('input', ''))}")
        return out
    p = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj  # Codex rollout
    if p.get("type") == "message" and p.get("role") in ("assistant", "user"):
        for c in p.get("content") or []:
            if isinstance(c, dict) and c.get("text", "").strip() and not c["text"].startswith("<"):
                out.append(("👤 " if p["role"] == "user" else "💬 ") + _short(c["text"], 300))
    elif p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
        args = p.get("arguments") or p.get("input") or p.get("action") or ""
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                pass
        out.append(f"🔧 {p.get('name') or 'shell'}: {_short(args)}")
    return out


def tail(path: str, n: int = 10) -> list[str]:
    try:
        f = Path(path).expanduser()
        size = f.stat().st_size
        with f.open("rb") as fh:
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read().decode(errors="replace")
    except OSError:
        return []
    lines = raw.splitlines()[1:] if size > TAIL_BYTES else raw.splitlines()
    items: list[str] = []
    parsed_any = False
    for line in lines:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            parsed_any = True
            items.extend(_items(obj))
    if not parsed_any:  # not JSONL we understand: show raw text
        items = [redact(ln, 200) for ln in lines if ln.strip()]
    return items[-n:]
