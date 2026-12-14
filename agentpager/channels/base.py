"""Channel interface + shared message formatting."""

from __future__ import annotations

import time

from ..models import Decision, Event, Kind, Verdict
from ..redact import redact
from ..risk import ICON as RISK_ICON

ICONS = {Kind.APPROVAL: "🔐", Kind.DONE: "✅", Kind.IDLE: "💤", Kind.ERROR: "❌", Kind.INFO: "ℹ️"}
DECISION_LABEL = {
    Decision.ALLOW: "✅ Allowed",
    Decision.DENY: "⛔ Denied",
    Decision.DEFER: "↩️ Sent to terminal",
}


class Channel:
    name = "base"
    interactive = False  # can it deliver allow/deny answers back to the broker?
    escalation = False   # only engaged after `escalate_after` seconds unanswered
    remote = True        # reaches your phone (suppressed while you're at the laptop)

    def __init__(self) -> None:
        self.broker = None

    def start(self, broker) -> None:
        self.broker = broker

    def stop(self) -> None:
        pass

    def notify(self, e: Event) -> None:
        pass

    def ask(self, e: Event) -> None:
        pass

    def resolved(self, e: Event, v: Verdict) -> None:
        pass


def headline(e: Event) -> str:
    where = f" · {e.project}" if e.project else ""
    if e.kind == Kind.APPROVAL:
        what = f"wants to use {e.tool}" if e.tool else "needs your approval"
        icon = RISK_ICON[e.meta["risk"]["level"]] if e.meta.get("risk") else ICONS[e.kind]
        return f"{icon} {e.agent} {what}{where}"
    return f"{ICONS.get(e.kind, '')} {e.title}{where}".strip()


def risk_line(e: Event) -> str:
    """'Runs `npm publish` · 🔴 high risk: publishes a package publicly' (or '' if unassessed)."""
    r = e.meta.get("risk")
    if not r:
        return ""
    return f"{r['summary']} · {RISK_ICON[r['level']]} {r['level']} risk: {r['why']}"


def detail(e: Event, limit: int = 600) -> str:
    if e.kind == Kind.APPROVAL:
        return redact(e.command_text(), limit)
    return redact(e.body, limit)


def verdict_line(v: Verdict) -> str:
    who = f" by {v.by}" if v.by else ""
    why = f" — {v.reason}" if v.reason and (v.by in ("policy", "timeout", "presence", "broker", "rule", "risk")
                                            or v.reason.startswith("and always")) else ""
    return f"{DECISION_LABEL[v.decision]}{who}{why} · {time.strftime('%H:%M:%S')}"
