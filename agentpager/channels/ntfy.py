"""ntfy push channel (ntfy.sh or self-hosted). Outbound-only.

Approvals carry Allow/Deny action buttons that POST a signed payload to a *reply*
topic; the daemon subscribes to that topic over an outbound streaming GET, so the
laptop never needs an open port. Payload = "<event_id> <decision> <hmac>"; the HMAC
binds the decision to the event so a reader of the topic can't forge other answers.

Security note: anyone who knows the topic names can read notifications. Topics are
random, but for real secrecy use a self-hosted server with access tokens, or Telegram.
ntfy cannot start tasks by design.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.request

from ..models import Decision, Event, Kind, Verdict
from .base import Channel, detail, headline, risk_line, verdict_line

log = logging.getLogger("agentpager.ntfy")

PRIORITY = {Kind.APPROVAL: 5, Kind.ERROR: 4, Kind.DONE: 3, Kind.IDLE: 3, Kind.INFO: 2}
TAGS = {Kind.APPROVAL: ["lock"], Kind.ERROR: ["x"], Kind.DONE: ["white_check_mark"], Kind.IDLE: ["zzz"]}


def sign(key: bytes, event_id: str, decision: str) -> str:
    return hmac.new(key, f"{event_id}:{decision}".encode(), hashlib.sha256).hexdigest()[:24]


def parse_reply(key: bytes, text: str) -> tuple[str, str] | None:
    """→ (event_id, "allow" | "deny" | "defer" | "always") if the HMAC checks out."""
    parts = text.strip().split()
    if len(parts) != 3:
        return None
    event_id, decision, sig = parts
    if decision not in ("allow", "deny", "defer", "always"):
        return None
    if not hmac.compare_digest(sig, sign(key, event_id, decision)):
        return None
    return event_id, decision


class NtfyChannel(Channel):
    name = "ntfy"
    interactive = True

    def __init__(self, server: str, topic: str, reply_topic: str, key: bytes, token: str = "", opener=None):
        super().__init__()
        if not topic or not reply_topic:
            raise ValueError("ntfy needs topic and reply_topic (run `agentpager init`)")
        self.server = server.rstrip("/")
        self.topic = topic
        self.reply_topic = reply_topic
        self.key = key
        self.token = token
        self._open = opener or urllib.request.urlopen
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- outbound ----------------------------------------------------------------

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _publish(self, msg: dict) -> None:
        msg = {"topic": self.topic, **msg}
        req = urllib.request.Request(self.server, json.dumps(msg).encode(), self._headers(), method="POST")
        with self._open(req, timeout=10) as r:
            r.read()

    def _action(self, label: str, e: Event, decision: str) -> dict:
        a = {
            "action": "http",
            "label": label,
            "url": f"{self.server}/{self.reply_topic}",
            "method": "POST",
            "body": f"{e.id} {decision} {sign(self.key, e.id, decision)}",
            "clear": True,
        }
        if self.token:
            a["headers"] = {"Authorization": f"Bearer {self.token}"}
        return a

    def notify(self, e: Event) -> None:
        self._publish({
            "title": headline(e),
            "message": detail(e) or e.title,
            "priority": PRIORITY.get(e.kind, 3),
            "tags": TAGS.get(e.kind, []),
        })

    def ask(self, e: Event) -> None:
        level = (e.meta.get("risk") or {}).get("level", "high")
        self._publish({
            "title": headline(e),
            "message": "\n".join(x for x in (risk_line(e), f"📝 {e.meta['diffstat']}" if e.meta.get("diffstat") else "",
                                              detail(e)) if x) or "(no details)",
            "priority": {"low": 3, "medium": 4, "high": 5}[level],
            "tags": TAGS[Kind.APPROVAL],
            # ntfy shows at most three buttons: "Always" replaces "At laptop" when a rule is possible
            "actions": [
                self._action("Allow", e, "allow"),
                self._action("Deny", e, "deny"),
                self._action("Always", e, "always") if e.meta.get("rule") else self._action("At laptop", e, "defer"),
            ],
        })

    def resolved(self, e: Event, v: Verdict) -> None:
        if v.by == "ntfy":
            return  # the user just tapped it; the notification already cleared
        self._publish({"title": f"{e.agent} · {e.project}".strip(" ·"), "message": verdict_line(v), "priority": 2})

    # --- inbound (reply topic subscription) --------------------------------------

    def start(self, broker) -> None:
        super().start(broker)
        self._thread = threading.Thread(target=self._listen, name="ntfy-listen", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def handle_reply(self, text: str) -> bool:
        parsed = parse_reply(self.key, text)
        if not parsed:
            log.warning("ignored unsigned/invalid ntfy reply")
            return False
        event_id, decision = parsed
        remember = decision == "always"
        ok = self.broker.resolve(event_id, Decision.ALLOW if remember else Decision(decision), by="ntfy",
                                 remember=remember)
        if not ok:
            log.info("ntfy reply for %s ignored (already resolved or expired)", event_id)
        return ok

    def _listen(self) -> None:
        since = str(int(time.time()))  # never replay answers sent before we started
        backoff = 1.0
        while not self._stop.is_set():
            url = f"{self.server}/{self.reply_topic}/json?since={since}"
            req = urllib.request.Request(url, headers=self._headers())
            try:
                with self._open(req, timeout=90) as stream:
                    backoff = 1.0
                    for raw in stream:
                        if self._stop.is_set():
                            return
                        msg = json.loads(raw)
                        if msg.get("event") != "message":
                            continue
                        since = msg.get("id", since)
                        self.handle_reply(msg.get("message", ""))
            except Exception as exc:  # network blips are normal; reconnect with backoff
                if self._stop.is_set():
                    return
                log.debug("ntfy stream error: %s (retry in %.0fs)", exc, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)
