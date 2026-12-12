"""GitHub Copilot CLI adapter (tier 1: native hooks).

Contract (docs.github.com/en/copilot/reference/copilot-cli-reference/cli-hooks-reference):
- Hooks live in ~/.copilot/hooks/*.json: {"version":1,"hooks":{"<event>":[{"type":"command","bash":…,"timeoutSec":N}]}}
- permissionRequest (CLI only): stdout {"behavior":"allow"|"deny","message":…}
  We use it instead of preToolUse because a *timed-out* preToolUse lets the call proceed.
- agentStop: {transcriptPath, stopReason}. notification: {message, title?, notification_type}.
- camelCase event names → camelCase payload fields; PascalCase → snake_case. We accept both.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..models import Decision, Event, Kind, Verdict
from .base import Adapter, Output, Parsed

FILE = "~/.copilot/hooks/agentpager.json"
NOTIFY_TYPES = ("elicitation_dialog",)


def _get(p: dict, *keys, default=None):
    for k in keys:
        if k in p and p[k] not in (None, ""):
            return p[k]
    return default


class CopilotAdapter(Adapter):
    name = "copilot"

    def parse(self, hook: str, payload: dict) -> Parsed:
        hook = hook or _get(payload, "hookEventName", "hook_event_name", default="")
        common = dict(agent="copilot", session_id=_get(payload, "sessionId", "session_id", default=""),
                      cwd=_get(payload, "cwd", default=""))
        if hook in ("permissionRequest", "PermissionRequest"):
            tool = _get(payload, "toolName", "tool_name", default="")
            args = _get(payload, "toolArgs", "tool_args", "tool_input", default={})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"command": args}
            return Parsed(Event(kind=Kind.APPROVAL, title=f"Copilot wants to use {tool}", tool=tool,
                                tool_input=args if isinstance(args, dict) else {"input": args}, **common),
                          needs_decision=True)
        if hook in ("agentStop", "AgentStop"):
            reason = _get(payload, "stopReason", "stop_reason", default="")
            return Parsed(Event(kind=Kind.DONE, title="Copilot finished", body=f"stop reason: {reason}", **common))
        if hook in ("notification", "Notification"):
            if _get(payload, "notification_type", "notificationType") not in NOTIFY_TYPES:
                return Parsed(None)
            return Parsed(Event(kind=Kind.IDLE, title=payload.get("title") or "Copilot needs your input",
                                body=payload.get("message", ""), **common))
        return Parsed(None)

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        if hook not in ("permissionRequest", "PermissionRequest") or verdict is None \
                or verdict.decision == Decision.DEFER:
            return Output()
        if verdict.decision == Decision.ALLOW:
            return Output(json.dumps({"behavior": "allow"}))
        return Output(json.dumps({"behavior": "deny", "message": f"Denied via agentpager. {verdict.reason}".strip()}))

    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or FILE).expanduser()
        h = lambda ev, t: [{"type": "command", "bash": f"{command} {ev}", "timeoutSec": t}]  # noqa: E731
        body = {"version": 1, "hooks": {
            "permissionRequest": h("permissionRequest", approval_timeout + 60),
            "agentStop": h("agentStop", 15),
            "notification": h("notification", 15),
        }}
        text = json.dumps(body, indent=2) + "\n"
        if not apply:
            return f"would write {path}:\n{text}\n(dry run — re-run with --yes to write)"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return f"wrote {path}"

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        path = Path(settings_path or FILE).expanduser()
        if not path.exists():
            return f"{path}: not installed"
        if apply:
            path.unlink()
            return f"removed {path}"
        return f"would remove {path} (dry run — re-run with --yes)"
