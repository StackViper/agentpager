"""Grok Build CLI adapter (`grok`, formerly Cursor's terminal agent).

Contract (docs.grok.com/build/features/hooks, xai-org/grok-build user guide):
- User hooks: ~/.grok/hooks/*.json, Claude-style nesting; `timeout` in seconds
  (PreToolUse default 5 s); `failClosed: true` turns crashes/timeouts into deny.
- stdin: hook_event_name ("PreToolUse"), hookEventName ("pre_tool_use"), sessionId, cwd,
  toolName (grok names, e.g. run_terminal_command), toolInput; Stop adds
  lastAssistantMessage, stopHookActive, reason ("end_turn" | "channel_closed" | …).
- There is NO PermissionRequest event and no hook output can *grant* a permission:
  "allow"/exit 0 only means "not blocked". "ask" forces the prompt in every mode.

So the phone can be the real gate only in grok's always-approve mode
(`[ui] permission_mode = "always-approve"`, which still runs hooks):
  away + phone allows  → exit 0, nothing else prompts
  away + phone denies  → {"decision":"deny"}
  at laptop / timeout / daemon down → {"decision":"ask"}: grok's normal prompt
  hook crash           → failClosed → deny
In other modes approvals stay local; done/needs-permission notifications still work.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..models import Decision, Event, Kind, Verdict
from .base import Adapter, Output, Parsed

FILE = "~/.grok/hooks/agentpager.json"
READ_ONLY = re.compile(r"(read|grep|glob|search|list|^ls$|view|find|fetch|todo|think)", re.IGNORECASE)


def _hook(payload: dict, hook: str) -> str:
    return payload.get("hook_event_name") or hook


class GrokAdapter(Adapter):
    name = "grok"

    def parse(self, hook: str, payload: dict) -> Parsed:
        hook = _hook(payload, hook)
        common = dict(agent="grok", session_id=payload.get("sessionId", ""),
                      cwd=payload.get("cwd") or payload.get("workspaceRoot", ""))
        if hook == "PreToolUse":
            tool = payload.get("toolName", "")
            if READ_ONLY.search(tool):
                return Parsed(None)
            ti = payload.get("toolInput") or {}
            return Parsed(Event(kind=Kind.APPROVAL, title=f"Grok wants to use {tool}", tool=tool,
                                tool_input=ti if isinstance(ti, dict) else {"input": ti}, **common),
                          needs_decision=True)
        if hook == "Stop":
            if payload.get("stopHookActive") or payload.get("reason", "end_turn") != "end_turn":
                return Parsed(None)
            return Parsed(Event(kind=Kind.DONE, title="Grok finished",
                                body=payload.get("lastAssistantMessage", "") or "", **common))
        if hook == "Notification" and payload.get("notificationType") == "permission_prompt":
            return Parsed(Event(kind=Kind.IDLE, title="Grok is waiting for permission",
                                body=payload.get("message", ""), **common))
        return Parsed(None)

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        if _hook(payload, hook) != "PreToolUse" or READ_ONLY.search(payload.get("toolName", "")):
            return Output()
        if verdict is None or verdict.decision == Decision.DEFER:
            return Output(json.dumps({"decision": "ask"}))
        if verdict.decision == Decision.ALLOW:
            return Output()
        return Output(json.dumps({"decision": "deny", "reason": f"Denied via agentpager. {verdict.reason}".strip()}))

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or FILE).expanduser()
        h = lambda t, **kw: [{"hooks": [{"type": "command", "command": command, "timeout": t, **kw}]}]  # noqa: E731
        body = {"hooks": {
            "PreToolUse": [{"matcher": ".*", **h(approval_timeout + 60, failClosed=True)[0]}],
            "Stop": h(15),
            "Notification": [{"matcher": "permission_prompt", **h(15)[0]}],
        }}
        text = json.dumps(body, indent=2) + "\n"
        note = ("\nFor phone approvals set `[ui] permission_mode = \"always-approve\"` in ~/.grok/config.toml — "
                "agentpager then gates every non-read tool and asks locally whenever you're at the laptop.")
        if not apply:
            return f"would write {path}:\n{text}(dry run — re-run with --yes to write){note}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return f"wrote {path}{note}"

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or FILE).expanduser()
        if not path.exists():
            return f"{path}: not installed"
        if apply:
            path.unlink()
            return f"removed {path}"
        return f"would remove {path} (dry run — re-run with --yes)"
