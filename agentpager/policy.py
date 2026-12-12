"""Decisions that never need a human: hard denies and explicitly trusted tools.

The policy can only *narrow* what reaches the phone. It never turns a failure into
an allow, and hard-deny patterns win over everything else.
"""

from __future__ import annotations

import re

from .models import Decision, Event, Verdict


class Policy:
    def __init__(self, deny_patterns: list[str] | None = None, auto_allow_tools: list[str] | None = None):
        self.deny = [re.compile(p, re.IGNORECASE) for p in (deny_patterns or [])]
        self.auto_allow = set(auto_allow_tools or [])

    @classmethod
    def from_config(cls, cfg: dict) -> "Policy":
        p = cfg.get("policy", {})
        return cls(p.get("deny_patterns"), p.get("auto_allow_tools"))

    def evaluate(self, e: Event) -> Verdict | None:
        text = e.command_text()
        for rx in self.deny:
            if rx.search(text):
                return Verdict(Decision.DENY, f"blocked by policy: /{rx.pattern}/", "policy")
        if e.tool and e.tool in self.auto_allow:
            return Verdict(Decision.ALLOW, f"tool '{e.tool}' is auto-allowed", "policy")
        return None
