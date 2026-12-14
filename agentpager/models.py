"""Normalized, agent-agnostic data model. Adapters translate to/from these."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum


class Kind(StrEnum):
    APPROVAL = "approval"  # agent is blocked waiting for allow/deny
    DONE = "done"          # agent finished its turn / task
    IDLE = "idle"          # agent is waiting for new input
    ERROR = "error"        # task or agent failed
    INFO = "info"          # anything else worth a quiet notification


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    DEFER = "defer"  # no remote decision: the agent shows its normal local prompt


def new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class Event:
    agent: str
    kind: Kind
    title: str
    body: str = ""
    session_id: str = ""
    cwd: str = ""
    tool: str = ""
    tool_input: dict = field(default_factory=dict)
    id: str = field(default_factory=new_id)
    ts: float = field(default_factory=time.time)
    meta: dict = field(default_factory=dict)  # daemon-side annotations: rule suggestion, risk, diff…

    def to_dict(self) -> dict:
        d = asdict(self)
        d["kind"] = str(self.kind)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        known["kind"] = Kind(known.get("kind", Kind.INFO))
        return cls(**known)

    @property
    def project(self) -> str:
        return self.cwd.rstrip("/").rsplit("/", 1)[-1] if self.cwd else ""

    def command_text(self) -> str:
        """Best-effort human-readable rendering of what the agent wants to do."""
        ti = self.tool_input or {}
        for key in ("command", "cmd", "file_path", "path", "url", "query", "pattern"):
            if isinstance(ti.get(key), str) and ti[key]:
                return ti[key]
        return self.body


@dataclass
class Verdict:
    decision: Decision
    reason: str = ""
    by: str = ""  # which channel/user/policy decided

    def to_dict(self) -> dict:
        return {"decision": str(self.decision), "reason": self.reason, "by": self.by}

    @classmethod
    def from_dict(cls, d: dict) -> "Verdict":
        return cls(Decision(d.get("decision", Decision.DEFER)), d.get("reason", ""), d.get("by", ""))


@dataclass
class Task:
    agent: str
    project: str
    prompt: str
    id: str = field(default_factory=new_id)
    status: str = "pending"  # pending → running → done | failed | cancelled
    requested_by: str = ""
    created: float = field(default_factory=time.time)
    finished: float = 0.0
    exit_code: int | None = None
    summary: str = ""
    log_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
