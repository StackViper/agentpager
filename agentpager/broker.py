"""The heart of the daemon: routes events to channels and brokers approval decisions.

Invariants
- An approval resolves exactly once: first answer wins, later taps are rejected.
- Timeouts and errors resolve to `on_timeout` (defer or deny) — never allow.
- A slow or broken channel cannot delay other channels or the agent beyond the timeout.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import diff as diffs
from .models import Decision, Event, Kind, Verdict
from .policy import Policy
from .presence import Presence
from .risk import RiskAssessor
from .rules import RuleBook, candidate, describe
from .sessions import Sessions
from .store import Store

log = logging.getLogger("agentpager.broker")


@dataclass
class _Pending:
    event: Event
    done: threading.Event = field(default_factory=threading.Event)
    verdict: Verdict | None = None


class Broker:
    def __init__(
        self,
        store: Store,
        policy: Policy,
        presence: Presence,
        approval_timeout: float = 300,
        on_timeout: str = "defer",
        escalate_after: float = 120,
        risk: RiskAssessor | None = None,
        auto_allow_low: bool = False,
    ):
        if on_timeout not in ("defer", "deny"):
            raise ValueError("on_timeout must be 'defer' or 'deny' (never 'allow')")
        self.store = store
        self.policy = policy
        self.presence = presence
        self.approval_timeout = approval_timeout
        self.on_timeout = Decision(on_timeout)
        self.escalate_after = escalate_after
        self.risk = risk or RiskAssessor()  # heuristics always; plain-English via LLM if configured
        self.auto_allow_low = auto_allow_low
        self.channels: list = []
        self.runner = None  # set by the daemon; channels use it for remote tasks
        self.nightshift = None  # set by the daemon: queued tasks for later
        self.scheduler = None
        self.sessions = Sessions()  # live `agentpager wrap` sessions you can /say to
        self.rules = RuleBook(store)  # "always allow" rules learned from your answers
        self._diffs: OrderedDict[str, str] = OrderedDict()  # event id → diff text (most recent 50)
        self._live: dict[str, dict] = {}  # agent sessions seen via hooks, for /peek
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="channel")

    # --- channels ----------------------------------------------------------------

    def add_channel(self, ch) -> None:
        self.channels.append(ch)

    def _fanout(self, method: str, *args, escalation: bool = False, local_only: bool = False) -> None:
        for ch in self.channels:
            if getattr(ch, "escalation", False) != escalation:
                continue
            if local_only and getattr(ch, "remote", True):
                continue
            try:
                self._pool.submit(self._safe_call, ch, method, *args)
            except RuntimeError:  # pool already shut down (daemon stopping)
                return

    @staticmethod
    def _safe_call(ch, method: str, *args) -> None:
        try:
            getattr(ch, method)(*args)
        except Exception:  # a broken channel must never take the broker down
            log.exception("channel %s.%s failed", getattr(ch, "name", ch), method)

    # --- events ------------------------------------------------------------------

    def publish(self, e: Event, force: bool = False) -> None:
        """Fire-and-forget notification (done / idle / error / info).

        Your phone only buzzes when you're away, unless `force` (e.g. a task you
        started remotely finished).
        """
        self.track(e)
        if e.meta.get("silent"):
            return
        self.store.add_event(e)
        self._fanout("notify", e, local_only=not (force or self.presence.is_away()))

    def request_approval(self, e: Event, wait: float | None = None, force_remote: bool = False) -> Verdict:
        """Block until a human (or policy/timeout) decides. `force_remote` is for
        headless runs where there is no terminal to fall back to."""
        e.kind = Kind.APPROVAL
        self.track(e)
        self.store.add_event(e)
        wait = self.approval_timeout if wait is None else min(wait, self.approval_timeout)

        verdict = self.policy.evaluate(e)  # hard denies first: no rule can override them
        if verdict is None:
            rule = self.rules.match(e)
            if rule:
                verdict = Verdict(Decision.ALLOW, f"rule {rule['id']}: {describe(rule)}", "rule")
        if verdict is None and not force_remote and not self.presence.is_away():
            verdict = Verdict(Decision.DEFER, "you're at the laptop — answer locally", "presence")
        if verdict is None and not any(getattr(c, "interactive", False) for c in self.channels):
            verdict = Verdict(Decision.DEFER, "no interactive channel configured", "broker")
        if verdict is not None:
            self._record(e, verdict)
            if verdict.by == "policy" and verdict.decision == Decision.DENY:
                # tell the human we blocked something (on the phone only if away)
                self._fanout("resolved", e, verdict, local_only=not (force_remote or self.presence.is_away()))
            return verdict

        # Going to the phone: explain it first (and maybe skip asking at all).
        r = e.meta["risk"] = self.risk.assess(e)
        if self.auto_allow_low and r["heuristic"] == "low" and r["level"] == "low":
            verdict = Verdict(Decision.ALLOW, f"low risk: {r['why']}", "risk")
            self._record(e, verdict)
            return verdict
        try:
            self.attach_diff(e, diffs.for_approval(e))
        except Exception:
            log.debug("could not build diff for %s", e.id, exc_info=True)
        c = candidate(e) if r["level"] != "high" else None  # never offer "always" for high risk
        if c:  # lets channels offer "Always allow …" (and nudge after repeated approvals)
            e.meta["rule"] = {**c, "label": describe(c), "seen": self.rules.times_seen(c)}
        p = _Pending(e)
        with self._lock:
            self._pending[e.id] = p
        self._fanout("ask", e)
        timer = None
        if 0 < self.escalate_after < wait:
            timer = threading.Timer(self.escalate_after, self._escalate, args=(e.id,))
            timer.daemon = True
            timer.start()
        try:
            answered = p.done.wait(wait)
        finally:
            if timer:
                timer.cancel()
            with self._lock:
                self._pending.pop(e.id, None)

        if answered and p.verdict:
            verdict = p.verdict
            if verdict.decision == Decision.ALLOW and c:
                self.rules.note_approval(c)
        else:
            verdict = Verdict(self.on_timeout, f"no answer within {wait:.0f}s", "timeout")
        self._record(e, verdict)
        with self._lock:
            if f"{e.agent}:{e.session_id}" in self._live:
                self._live[f"{e.agent}:{e.session_id}"]["state"] = "working"
        self._fanout("resolved", e, verdict)
        self._fanout("resolved", e, verdict, escalation=True)
        return verdict

    def _escalate(self, event_id: str) -> None:
        with self._lock:
            p = self._pending.get(event_id)
        if p and not p.done.is_set():
            log.info("escalating %s", event_id)
            self._fanout("ask", p.event, escalation=True)

    def resolve(self, event_id: str, decision: Decision | str, by: str, reason: str = "",
                remember: bool = False) -> bool:
        """First answer wins. `remember` (allow only) also saves an always-allow rule."""
        decision = Decision(decision)
        if decision == Decision.DEFER:
            reason = reason or "sent back to the terminal"
        with self._lock:
            p = self._pending.get(event_id)
            if p is None or p.done.is_set():
                return False
            suggestion = p.event.meta.get("rule")
            if remember and decision == Decision.ALLOW and suggestion:
                fields = {k: suggestion[k] for k in ("agent", "tool", "project", "match", "pattern")}
                rule = self.rules.add(fields, by)
                reason = f"and always allowing {describe(rule)} from now on"
            p.verdict = Verdict(decision, reason, by)
            p.done.set()
        return True

    def attach_diff(self, e: Event, text: str | None) -> None:
        """Keep the diff for 'View diff' buttons; put a one-line stat on the event."""
        if not text:
            return
        with self._lock:
            self._diffs[e.id] = text
            while len(self._diffs) > 50:
                self._diffs.popitem(last=False)
        e.meta["diffstat"] = diffs.stat(text) or "changes"
        e.meta["has_diff"] = True

    def diff_for(self, event_id: str) -> str | None:
        with self._lock:
            return self._diffs.get(event_id)

    # --- live sessions (/peek) -------------------------------------------------------

    STATES = {Kind.APPROVAL: "waiting for your approval", Kind.DONE: "finished its turn",
              Kind.IDLE: "waiting for your input", Kind.ERROR: "hit an error"}

    def track(self, e: Event) -> None:
        if not e.session_id or any(w["id"] == e.session_id for w in self.sessions.list()):
            return  # wrapped sessions are tracked by the wrapper itself
        key = f"{e.agent}:{e.session_id}"
        with self._lock:
            for k in [k for k, s in self._live.items() if e.ts - s["last"] > 12 * 3600]:
                del self._live[k]
            if e.meta.get("ended"):
                self._live.pop(key, None)
                return
            s = self._live.setdefault(key, {"key": key, "agent": e.agent, "session_id": e.session_id,
                                            "started": e.ts, "cwd": "", "transcript": ""})
            s.update(last=e.ts, state=self.STATES.get(e.kind, "working"))
            s["cwd"] = e.cwd or s["cwd"]
            s["transcript"] = e.meta.get("transcript") or s["transcript"]

    def live(self) -> list[dict]:
        """Hook-tracked sessions plus wrapped (PTY) sessions, most recent first."""
        with self._lock:
            hooked = [dict(s) for s in self._live.values()]
        wrapped = [{"key": f"wrap:{w['id']}", "agent": w["agent"], "session_id": w["id"], "cwd": w["cwd"],
                    "last": w.get("screen_ts", w["started"]), "state": "running (wrapped)", "name": w["name"]}
                   for w in self.sessions.list()]
        return sorted(hooked + wrapped, key=lambda s: s["last"], reverse=True)

    def peek(self, key: str, n: int = 10) -> list[str]:
        if key.startswith("wrap:"):
            screen = self.sessions.screen(key[5:])
            return screen.splitlines()[-15:] if screen else []
        with self._lock:
            s = self._live.get(key)
        if not s or not s.get("transcript"):
            return []
        from .transcript import tail

        return tail(s["transcript"], n)

    # --- morning report ---------------------------------------------------------------

    def report(self, mark_sent: bool = False, send_empty: bool = True) -> tuple[str, str]:
        """Build the digest since the last one (or 24 h); optionally publish it and move the marker."""
        from .digest import build

        now = time.time()
        since = float(self.store.get_kv("digest:last") or now - 86400)
        title, body, happened = build(self.store, self.runner.projects if self.runner else {}, since, now)
        if mark_sent:
            self.store.set_kv("digest:last", str(now))
            if happened or send_empty:
                self.publish(Event(agent="agentpager", kind=Kind.INFO, title=title, body=body), force=True)
        return title, body

    def pending(self) -> list[Event]:
        with self._lock:
            return [p.event for p in self._pending.values()]

    def _record(self, e: Event, v: Verdict) -> None:
        log.info("%s %s → %s (%s: %s)", e.agent, e.id, v.decision, v.by, v.reason)
        self.store.add_decision(e.id, v)

    def shutdown(self) -> None:
        with self._lock:
            pend = list(self._pending.values())
        for p in pend:  # unblock hooks so agents fall back to their local prompt
            p.verdict = Verdict(Decision.DEFER, "daemon shutting down", "broker")
            p.done.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
