"""Claude Code adapter (tier 1: native hooks with blocking approvals).

Contract (code.claude.com/docs/en/hooks):
- PermissionRequest stdin: session_id, transcript_path, cwd, permission_mode,
  hook_event_name, tool_name, tool_input, permission_suggestions?
  stdout allow: {"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}
  stdout deny:  {... "decision":{"behavior":"deny","message":"...","interrupt":false}}
  no output    → normal permission prompt. Fires in `claude -p` too.
- Notification stdin: message, title?, notification_type (permission_prompt, idle_prompt,
  agent_needs_input, elicitation_dialog, …). Cannot block.
- Stop stdin: stop_hook_active, last_assistant_message.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from ..models import Decision, Event, Kind, Verdict
from . import jsonsettings
from .base import Adapter, Output, Parsed

# Notification types worth a ping. permission_prompt is covered by PermissionRequest;
# idle_prompt would duplicate the Stop notification.
NOTIFY_TYPES = ("agent_needs_input", "elicitation_dialog", "elicitation_url_dialog")


class ClaudeAdapter(Adapter):
    name = "claude"

    def parse(self, hook: str, payload: dict) -> Parsed:
        hook = payload.get("hook_event_name") or hook
        common = dict(agent="claude", session_id=payload.get("session_id", ""), cwd=payload.get("cwd", ""),
                      meta={"transcript": payload["transcript_path"]} if payload.get("transcript_path") else {})
        if hook in ("SessionStart", "SessionEnd"):  # silent: only keeps /peek's list of live sessions current
            common["meta"].update(silent=True, ended=hook == "SessionEnd")
            return Parsed(Event(kind=Kind.INFO, title=f"session {hook[7:].lower()}", **common))
        if hook == "PermissionRequest":
            tool = payload.get("tool_name", "")
            ti = payload.get("tool_input") or {}
            body = ti.get("description", "") if isinstance(ti, dict) else ""
            return Parsed(Event(kind=Kind.APPROVAL, title=f"Claude wants to use {tool}", tool=tool,
                                tool_input=ti if isinstance(ti, dict) else {"input": ti}, body=body, **common),
                          needs_decision=True)
        if hook == "Notification":
            ntype = payload.get("notification_type", "")
            if ntype not in NOTIFY_TYPES:
                return Parsed(None)
            return Parsed(Event(kind=Kind.IDLE, title=payload.get("title") or "Claude needs your input",
                                body=payload.get("message", ""), **common))
        if hook == "Stop":
            if payload.get("stop_hook_active"):
                return Parsed(None)  # a hook-forced continuation, not a real stop
            return Parsed(Event(kind=Kind.DONE, title="Claude finished",
                                body=payload.get("last_assistant_message", "") or "", **common))
        return Parsed(None)

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        hook = payload.get("hook_event_name") or hook
        if hook != "PermissionRequest" or verdict is None or verdict.decision == Decision.DEFER:
            return Output()
        if verdict.decision == Decision.ALLOW:
            decision = {"behavior": "allow"}
        else:
            who = f" by {verdict.by}" if verdict.by else ""
            decision = {"behavior": "deny", "interrupt": False,
                        "message": f"Denied{who} via agentpager. {verdict.reason}".strip()}
        return Output(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))

    # --- install -----------------------------------------------------------------

    @staticmethod
    def _path(settings_path: str | None) -> Path:
        return Path(settings_path or "~/.claude/settings.json").expanduser()

    def _desired(self, command: str, approval_timeout: int) -> dict:
        h = lambda t: {"type": "command", "command": command, "timeout": t}  # noqa: E731
        return {
            "PermissionRequest": {"matcher": "*", "hooks": [h(approval_timeout + 60)]},
            "Notification": {"matcher": "|".join(NOTIFY_TYPES), "hooks": [h(15)]},
            "Stop": {"hooks": [h(15)]},
            "SessionStart": {"hooks": [h(10)]},
            "SessionEnd": {"hooks": [h(10)]},
        }

    @staticmethod
    def _strip(settings: dict) -> dict:
        out = copy.deepcopy(settings)
        hooks = out.get("hooks", {})
        for event in list(hooks):
            groups = []
            for g in hooks[event]:
                kept = [h for h in g.get("hooks", []) if not jsonsettings.is_ours(h)]
                if kept:
                    groups.append({**g, "hooks": kept})
            if groups:
                hooks[event] = groups
            else:
                del hooks[event]
        if "hooks" in out and not out["hooks"]:
            del out["hooks"]
        return out

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        after = self._strip(before)
        hooks = after.setdefault("hooks", {})
        for event, group in self._desired(command, approval_timeout).items():
            hooks.setdefault(event, []).append(group)
        msg = jsonsettings.write(path, before, after, apply)
        if apply:
            msg += "\nRestart running Claude Code sessions to pick up the hooks."
        return msg

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        path = self._path(settings_path)
        before = jsonsettings.load(path)
        return jsonsettings.write(path, before, self._strip(before), apply)
