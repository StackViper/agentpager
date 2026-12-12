"""Cursor agent CLI adapter (`cursor-agent`, hooks.json format).

Contract (docs.grok.com/build/agents-window/hooks — Cursor is now Grok Build):
- ~/.cursor/hooks.json: {"version":1,"hooks":{"beforeShellExecution":[{"command":…,"timeout":s}]}}
- beforeShellExecution stdin: command, cwd, …; beforeMCPExecution: tool_name, tool_input, …
- stdout {"permission":"allow"|"deny"|"ask","user_message":…,"agent_message":…}.
  INVALID/EMPTY JSON BLOCKS a permission hook, so "no decision" must be rendered as "ask".
- stop stdin: status (completed/aborted/error). Community reports say the legacy CLI
  doesn't fire `stop`; shell/MCP hooks do.
The new `grok` CLI uses a different (Claude-style, camelCase) hook format — not covered yet.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from ..models import Decision, Event, Kind, Verdict
from . import jsonsettings
from .base import Adapter, Output, Parsed

PERMISSION_HOOKS = ("beforeShellExecution", "beforeMCPExecution")


class CursorAdapter(Adapter):
    name = "cursor"

    def parse(self, hook: str, payload: dict) -> Parsed:
        hook = payload.get("hook_event_name") or hook
        roots = payload.get("workspace_roots") or []
        common = dict(agent="cursor", session_id=payload.get("conversation_id", ""),
                      cwd=payload.get("cwd") or (roots[0] if roots else ""))
        if hook == "beforeShellExecution":
            return Parsed(Event(kind=Kind.APPROVAL, title="Cursor wants to run a command", tool="shell",
                                tool_input={"command": payload.get("command", "")}, **common), needs_decision=True)
        if hook == "beforeMCPExecution":
            tool = payload.get("tool_name", "")
            ti = payload.get("tool_input") or {}
            if isinstance(ti, str):
                try:
                    ti = json.loads(ti)
                except json.JSONDecodeError:
                    ti = {"input": ti}
            return Parsed(Event(kind=Kind.APPROVAL, title=f"Cursor wants to use {tool}", tool=tool,
                                tool_input=ti, body=payload.get("mcp_server_name", ""), **common),
                          needs_decision=True)
        if hook == "stop":
            status = payload.get("status", "completed")
            return Parsed(Event(kind=Kind.ERROR if status == "error" else Kind.DONE,
                                title=f"Cursor {status}", **common))
        return Parsed(None)

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        hook = payload.get("hook_event_name") or hook
        if hook not in PERMISSION_HOOKS:
            return Output("{}") if hook == "stop" else Output()
        if verdict is None or verdict.decision == Decision.DEFER:
            return Output(json.dumps({"permission": "ask"}))
        if verdict.decision == Decision.ALLOW:
            return Output(json.dumps({"permission": "allow"}))
        msg = f"Denied via agentpager. {verdict.reason}".strip()
        return Output(json.dumps({"permission": "deny", "user_message": msg, "agent_message": msg}))

    @staticmethod
    def _path(settings_path: str | None) -> Path:
        return Path(settings_path or "~/.cursor/hooks.json").expanduser()

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        after = self._strip(before)
        after.setdefault("version", 1)
        hooks = after.setdefault("hooks", {})
        for event, timeout in (("beforeShellExecution", approval_timeout + 60),
                               ("beforeMCPExecution", approval_timeout + 60), ("stop", 15)):
            hooks.setdefault(event, []).append({"command": f"{command} {event}", "timeout": timeout})
        return jsonsettings.write(path, before, after, apply)

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        return jsonsettings.write(path, before, self._strip(before), apply)

    @staticmethod
    def _strip(settings: dict) -> dict:
        out = copy.deepcopy(settings)
        hooks = out.get("hooks", {})
        for event in list(hooks):
            hooks[event] = [h for h in hooks[event] if not jsonsettings.is_ours(h)]
            if not hooks[event]:
                del hooks[event]
        return out
