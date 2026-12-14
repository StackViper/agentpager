"""OpenAI Codex CLI adapter (tier 1 via hooks, tier 2 via `notify`).

Contract (learn.chatgpt.com/docs/hooks, /docs/config-file/config-advanced):
- Hooks in ~/.codex/hooks.json, Claude-style nesting. PermissionRequest fires only
  when Codex is about to prompt; output mirrors Claude Code's
  {"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":…}}}.
  Stop carries last_assistant_message. User-added hooks must be trusted once via `/hooks`.
- notify (config.toml root key): program gets ONE JSON argv arg, type "agent-turn-complete",
  fields thread-id, turn-id, cwd, input-messages, last-assistant-message.
"""

from __future__ import annotations

from pathlib import Path

from ..models import Event, Kind
from . import jsonsettings
from .base import Parsed
from .claude import ClaudeAdapter


class CodexAdapter(ClaudeAdapter):
    name = "codex"

    def parse(self, hook: str, payload: dict) -> Parsed:
        if payload.get("type") == "agent-turn-complete":  # legacy `notify` program
            return Parsed(Event(agent="codex", kind=Kind.DONE, title="Codex finished",
                                body=payload.get("last-assistant-message") or "",
                                session_id=payload.get("thread-id", ""), cwd=payload.get("cwd", "")))
        parsed = ClaudeAdapter.parse(self, hook, payload)
        if parsed.event:
            parsed.event.agent = "codex"
            parsed.event.title = parsed.event.title.replace("Claude", "Codex")
        return parsed

    @staticmethod
    def _path(settings_path: str | None) -> Path:
        return Path(settings_path or "~/.codex/hooks.json").expanduser()

    def _desired(self, command: str, approval_timeout: int) -> dict:
        h = lambda t: {"type": "command", "command": command, "timeout": t}  # noqa: E731
        return {
            "PermissionRequest": {"matcher": "*", "hooks": [h(approval_timeout + 60)]},
            "Stop": {"hooks": [h(15)]},
            "SessionStart": {"hooks": [h(10)]},
            "SessionEnd": {"hooks": [h(3)]},  # Codex caps SessionEnd hooks at 3 s
        }

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        after = self._strip(before)
        hooks = after.setdefault("hooks", {})
        for event, group in self._desired(command, approval_timeout).items():
            hooks.setdefault(event, []).append(group)
        msg = jsonsettings.write(path, before, after, apply)
        if apply:
            msg += "\nIn Codex, run /hooks once and trust the agentpager hooks, then restart sessions."
        return msg
