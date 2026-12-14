"""Voice channel: phone calls for unanswered approvals, and tasks you phone in.

- Escalation only: the broker calls `ask()` after `escalate_after` seconds without an
  answer on your other channels. The call reads the request out and asks allow/deny.
- Outbound-only networking: the provider places the call; we poll its API for the
  structured outcome after the call ends — no webhook, no tunnel, no open port.
- Inbound tasks: calls to your number are handled by a dispatcher voice agent; we poll
  for finished calls and start a task only if the caller is allow-listed, the spoken
  PIN matches, the project is allow-listed and the caller confirmed the read-back.
- Guard rails: quiet hours and a per-hour call cap.
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import deque

from ..models import Decision, Event, Kind, Verdict
from ..redact import redact
from .base import Channel

log = logging.getLogger("agentpager.voice")


def in_quiet_hours(spec: str, now: time.struct_time | None = None) -> bool:
    """spec like "23:00-07:00" (may wrap midnight). Empty → never quiet."""
    if not spec:
        return False
    now = now or time.localtime()
    start_s, end_s = spec.split("-")
    to_min = lambda s: int(s.split(":")[0]) * 60 + int(s.split(":")[1])  # noqa: E731
    start, end, cur = to_min(start_s), to_min(end_s), now.tm_hour * 60 + now.tm_min
    return start <= cur < end if start <= end else (cur >= start or cur < end)


def spoken_action(e: Event, limit: int = 160) -> str:
    """Short, speakable description of what the agent wants to do."""
    text = redact(e.command_text(), limit).replace("\n", " ").strip()
    tool = e.tool or "a tool"
    return f"use {tool}: {text}" if text else f"use {tool}"


def _norm_number(n: str) -> str:
    return "".join(ch for ch in n or "" if ch.isdigit())


class VoiceChannel(Channel):
    name = "voice"
    interactive = True
    escalation = True

    def __init__(self, provider, to_number: str, quiet_hours: str = "", max_calls_per_hour: int = 6,
                 pin: str = "", allowed_callers: list[str] | None = None, default_agent: str = "claude",
                 poll_interval: float = 4.0, max_wait: float = 900.0):
        super().__init__()
        if not to_number:
            raise ValueError("voice needs to_number (your phone, E.164 like +9198xxxxxxx)")
        self.provider = provider
        self.to_number = to_number
        self.quiet_hours = quiet_hours
        self.max_calls_per_hour = max_calls_per_hour
        self.pin = pin
        self.allowed_callers = {_norm_number(n) for n in (allowed_callers or [to_number])}
        self.default_agent = default_agent
        self.poll_interval = poll_interval
        self.max_wait = max_wait
        self._calls: deque[float] = deque()
        self._seen: set[str] = set()
        self._stop = threading.Event()

    # --- outbound: approval calls ---------------------------------------------------

    def _may_call(self) -> str:
        if in_quiet_hours(self.quiet_hours):
            return f"quiet hours ({self.quiet_hours})"
        now = time.time()
        while self._calls and now - self._calls[0] > 3600:
            self._calls.popleft()
        if len(self._calls) >= self.max_calls_per_hour:
            return f"call cap reached ({self.max_calls_per_hour}/hour)"
        return ""

    def ask(self, e: Event) -> None:
        blocked = self._may_call()
        if blocked:
            log.info("not calling for %s: %s", e.id, blocked)
            return
        self._calls.append(time.time())
        action = spoken_action(e)
        risk = e.meta.get("risk") or {}
        if risk.get("level") == "high":
            action += f". Warning, this is high risk: it {risk['why']}"
        cid = self.provider.call_for_approval(self.to_number, {
            "agent": e.agent, "project": e.project or "your laptop", "action": action,
        })
        log.info("calling %s for %s (conversation %s)", self.to_number, e.id, cid)
        threading.Thread(target=self._await_outcome, args=(e, cid), name=f"voice-{e.id}", daemon=True).start()

    def _await_outcome(self, e: Event, cid: str) -> None:
        deadline = time.time() + self.max_wait
        while time.time() < deadline and not self._stop.is_set():
            if e.id not in {p.id for p in self.broker.pending()}:
                return  # answered elsewhere (or timed out) while the phone was ringing
            outcome = self.provider.outcome(cid)
            if outcome is not None:
                decision = (outcome.get("decision") or "").strip().lower()
                if decision in ("allow", "deny"):
                    self.broker.resolve(e.id, Decision(decision), by="voice")
                else:
                    log.info("call %s ended without a clear decision (%r)", cid, decision)
                return
            self._stop.wait(self.poll_interval)

    def resolved(self, e: Event, v: Verdict) -> None:
        pass  # nothing to update on a phone call

    # --- inbound: tasks you phone in ------------------------------------------------

    def start(self, broker) -> None:
        super().start(broker)
        if getattr(self.provider, "supports_inbound", False):
            threading.Thread(target=self._inbound_loop, name="voice-inbound", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _inbound_loop(self) -> None:
        since = int(time.time())
        while not self._stop.is_set():
            try:
                for call in self.provider.finished_inbound_calls(since, skip=self._seen):
                    if call["id"] in self._seen:
                        continue
                    self._seen.add(call["id"])
                    self.handle_inbound(call)
            except Exception:
                log.debug("voice inbound poll failed", exc_info=True)
            self._stop.wait(max(self.poll_interval * 3, 10))

    def handle_inbound(self, call: dict) -> str:
        """call = {id, caller, pin, project, agent, task, confirmed}. Returns what happened."""
        reason = ""
        if _norm_number(call.get("caller", "")) not in self.allowed_callers:
            reason = f"caller {call.get('caller') or 'unknown'} is not allow-listed"
        elif not self.pin or not hmac.compare_digest(str(call.get("pin", "")).replace(" ", ""), self.pin):
            reason = "wrong or missing PIN"
        elif not call.get("confirmed"):
            reason = "you didn't confirm the read-back"
        elif not (call.get("task") or "").strip():
            reason = "no task was captured"
        if reason:
            self.broker.publish(Event(agent="voice", kind=Kind.ERROR, title="📞 Phoned-in task rejected",
                                      body=reason), force=True)
            return reason
        agent = (call.get("agent") or self.default_agent).strip().lower()
        project = (call.get("project") or "").strip()
        try:
            task = self.broker.runner.submit(agent, project, call["task"].strip(), requested_by="voice")
        except Exception as exc:
            self.broker.publish(Event(agent="voice", kind=Kind.ERROR, title="📞 Couldn't start phoned-in task",
                                      body=str(exc)), force=True)
            return str(exc)
        self.broker.publish(Event(agent=agent, kind=Kind.INFO, title=f"📞 Started {agent} task {task.id}",
                                  body=f"{project}: {call['task'].strip()}\n(/cancel {task.id} to stop)"),
                            force=True)
        return f"started {task.id}"
