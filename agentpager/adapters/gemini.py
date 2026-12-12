"""Gemini CLI adapter (tier 1: native hooks).

Contract (geminicli.com/docs/hooks/reference):
- Hooks in ~/.gemini/settings.json, Claude-style nesting; `timeout` is in MILLISECONDS.
- BeforeTool stdin: tool_name, tool_input, … ; stdout JSON only: {"decision":"allow"|"deny","reason":…}.
  Empty stdout = no decision. BeforeTool fires on every matching call (not only ones
  that would prompt), so we match only side-effecting tools, and the broker defers
  instantly while you're at the laptop.
- AfterAgent stdin: prompt, prompt_response, stop_hook_active → our "done" signal.
Note: Google moved free/Pro users to Antigravity CLI (2026-06); this targets Gemini CLI
with API-key auth. Antigravity hook compatibility is unverified.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..models import Decision, Event, Kind, Verdict
from . import jsonsettings
from .base import Output, Parsed
from .claude import ClaudeAdapter

MATCHER = "run_shell_command|write_file|replace"


class GeminiAdapter(ClaudeAdapter):
    name = "gemini"

    def parse(self, hook: str, payload: dict) -> Parsed:
        hook = payload.get("hook_event_name") or hook
        common = dict(agent="gemini", session_id=payload.get("session_id", ""), cwd=payload.get("cwd", ""))
        if hook == "BeforeTool":
            tool = payload.get("tool_name", "")
            ti = payload.get("tool_input") or {}
            return Parsed(Event(kind=Kind.APPROVAL, title=f"Gemini wants to use {tool}", tool=tool,
                                tool_input=ti if isinstance(ti, dict) else {"input": ti}, **common),
                          needs_decision=True)
        if hook == "AfterAgent":
            if payload.get("stop_hook_active"):
                return Parsed(None)
            return Parsed(Event(kind=Kind.DONE, title="Gemini finished",
                                body=payload.get("prompt_response") or "", **common))
        return Parsed(None)

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        hook = payload.get("hook_event_name") or hook
        if hook != "BeforeTool" or verdict is None or verdict.decision == Decision.DEFER:
            return Output()
        if verdict.decision == Decision.ALLOW:
            return Output(json.dumps({"decision": "allow"}))
        return Output(json.dumps({"decision": "deny", "reason": f"Denied via agentpager. {verdict.reason}".strip()}))

    @staticmethod
    def _path(settings_path: str | None) -> Path:
        return Path(settings_path or "~/.gemini/settings.json").expanduser()

    def _desired(self, command: str, approval_timeout: int) -> dict:
        h = lambda ms: {"type": "command", "name": "agentpager", "command": command, "timeout": ms}  # noqa: E731
        return {
            "BeforeTool": {"matcher": MATCHER, "sequential": True, "hooks": [h((approval_timeout + 60) * 1000)]},
            "AfterAgent": {"hooks": [h(15000)]},
        }

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        after = self._strip(before)
        hooks = after.setdefault("hooks", {})
        for event, group in self._desired(command, approval_timeout).items():
            hooks.setdefault(event, []).append(group)
        return jsonsettings.write(path, before, after, apply)
