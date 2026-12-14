"""Local HTTP API (127.0.0.1 only, bearer-token auth). Hooks and the CLI talk to this."""

from __future__ import annotations

import hmac
import json
import logging
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import config
from .broker import Broker
from .models import Decision, Event
from .policy import Policy
from .presence import Presence
from .risk import RiskAssessor
from .nightshift import NightShift
from .runners import TaskRunner
from .scheduler import Scheduler
from .store import Store

log = logging.getLogger("agentpager.daemon")
MAX_BODY = 1 << 20


class _Handler(BaseHTTPRequestHandler):
    server: "DaemonServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # route http.server noise to debug
        log.debug("%s " + fmt, self.address_string(), *args)

    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self) -> bool:
        got = self.headers.get("Authorization", "")
        if hmac.compare_digest(got.encode(), f"Bearer {self.server.token}".encode()):
            return True
        self._reply(401, {"error": "unauthorized"})
        return False

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/v1/health":
            return self._reply(200, {"ok": True})
        if not self._authed():
            return
        b, q = self.server.broker, parse_qs(url.query)
        if url.path == "/v1/status":
            return self._reply(200, {
                "presence": b.presence.describe(),
                "channels": [c.name for c in b.channels],
                "pending": [e.to_dict() for e in b.pending()],
                "tasks": [t for t in b.runner.list() if t["status"] == "running"],
                "sessions": b.sessions.list(),
                "projects": b.runner.projects,
            })
        if url.path == "/v1/events":
            return self._reply(200, {"events": b.store.recent(int(q.get("limit", ["20"])[0]))})
        if url.path == "/v1/tasks":
            return self._reply(200, {"tasks": b.runner.list()})
        if url.path == "/v1/sessions":
            return self._reply(200, {"sessions": b.sessions.list()})
        if url.path == "/v1/rules":
            return self._reply(200, {"rules": b.rules.list()})
        if url.path == "/v1/live":
            return self._reply(200, {"sessions": b.live()})
        if url.path == "/v1/report":
            title, body = b.report()
            return self._reply(200, {"title": title, "body": body})
        if url.path == "/v1/queue":
            return self._reply(200, {"items": b.nightshift.list(), "running": b.nightshift.running})
        parts = [unquote(p) for p in url.path.strip("/").split("/")]
        if len(parts) == 4 and parts[:2] == ["v1", "live"] and parts[3] == "peek":
            return self._reply(200, {"lines": b.peek(parts[2], int(q.get("n", ["10"])[0]))})
        if len(parts) == 4 and parts[:2] == ["v1", "sessions"] and parts[3] == "inbox":
            wait = min(float(q.get("wait", ["25"])[0]), 60)
            msgs = b.sessions.drain(parts[2], wait)
            if msgs is None:
                return self._reply(404, {"error": "no such session"})
            return self._reply(200, {"messages": msgs})
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        if not self._authed():
            return
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._reply(400, {"error": str(exc)})
        b = self.server.broker
        parts = urlparse(self.path).path.strip("/").split("/")
        try:
            match parts:
                case ["v1", "events"]:
                    b.publish(Event.from_dict(body["event"]), force=bool(body.get("force")))
                    return self._reply(202, {"ok": True})
                case ["v1", "approvals"]:
                    v = b.request_approval(Event.from_dict(body["event"]), body.get("wait"),
                                           force_remote=bool(body.get("force_remote")))
                    return self._reply(200, v.to_dict())
                case ["v1", "approvals", event_id]:
                    ok = b.resolve(event_id, Decision(body["decision"]), by=body.get("by", "cli"),
                                   reason=body.get("reason", ""), remember=bool(body.get("remember")))
                    return self._reply(200 if ok else 409, {"ok": ok})
                case ["v1", "tasks"]:
                    t = b.runner.submit(body.get("agent") or self.server.default_agent, body["project"],
                                        body["prompt"], requested_by=body.get("by", "cli"))
                    return self._reply(201, t.to_dict())
                case ["v1", "tasks", task_id, "cancel"]:
                    return self._reply(200, {"ok": b.runner.cancel(task_id)})
                case ["v1", "presence"]:
                    b.presence.set_mode(body["mode"])
                    return self._reply(200, {"presence": b.presence.describe()})
                case ["v1", "queue"]:
                    return self._reply(201, b.nightshift.add(body["project"], body["prompt"], body.get("agent", ""),
                                                             by=body.get("by", "cli")))
                case ["v1", "queue", "run"]:
                    return self._reply(200, {"started": b.nightshift.start(by=body.get("by", "cli"))})
                case ["v1", "queue", "stop"]:
                    b.nightshift.stop()
                    return self._reply(200, {"ok": True})
                case ["v1", "queue", "clear"]:
                    return self._reply(200, {"removed": b.nightshift.clear()})
                case ["v1", "queue", item_id, "delete"]:
                    return self._reply(200, {"ok": b.nightshift.remove(item_id)})
                case ["v1", "rules"]:
                    rule = {k: body[k] for k in ("agent", "tool", "match")}
                    rule.update(project=body.get("project") or "*", pattern=body.get("pattern", ""))
                    if rule["match"] not in ("exact", "prefix", "tool"):
                        raise ValueError("match must be exact, prefix or tool")
                    return self._reply(201, b.rules.add(rule, body.get("by", "cli")))
                case ["v1", "rules", rule_id, "delete"]:
                    return self._reply(200, {"ok": b.rules.remove(rule_id)})
                case ["v1", "sessions"]:
                    sid = b.sessions.register(body.get("name", ""), body.get("agent", ""),
                                              body.get("cwd", ""), int(body.get("pid", 0)))
                    return self._reply(201, {"id": sid})
                case ["v1", "sessions", sid, "say"]:
                    ok = b.sessions.say(sid, body["text"])
                    return self._reply(200 if ok else 404, {"ok": ok})
                case ["v1", "sessions", sid, "screen"]:
                    return self._reply(200, {"ok": b.sessions.set_screen(sid, str(body.get("text", "")))})
                case ["v1", "sessions", sid, "close"]:
                    b.sessions.close(sid)
                    return self._reply(200, {"ok": True})
        except (KeyError, ValueError) as exc:
            return self._reply(400, {"error": str(exc)})
        self._reply(404, {"error": "not found"})


class DaemonServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, broker: Broker, token: str, default_agent: str = "claude"):
        super().__init__(addr, _Handler)
        self.broker = broker
        self.token = token
        self.default_agent = default_agent


def build_channels(cfg: dict) -> list:
    from .channels.console import ConsoleChannel

    ch_cfg = cfg["channels"]
    out: list = []
    if ch_cfg["console"].get("enabled", True):
        out.append(ConsoleChannel(interactive=bool(ch_cfg["console"].get("interactive", False))))
    n = ch_cfg["ntfy"]
    if n.get("enabled"):
        from .channels.ntfy import NtfyChannel

        out.append(NtfyChannel(n["server"], n["topic"], n["reply_topic"], config.hmac_key(), n.get("token", "")))
    el_key = cfg["elevenlabs"].get("api_key", "")
    t = ch_cfg["telegram"]
    if t.get("enabled"):
        from .channels.telegram import TelegramChannel, make_api

        transcribe = None
        if el_key:
            from .elevenlabs import ElevenLabs

            transcribe = ElevenLabs(el_key).transcribe
        out.append(TelegramChannel(make_api(t["bot_token"]), t["allowed_user_ids"], cfg["projects"],
                                   cfg["tasks"]["default_agent"], cfg["tasks"].get("default_project", ""),
                                   transcribe=transcribe))
    v = ch_cfg["voice"]
    if v.get("enabled"):
        from .channels.voice import VoiceChannel
        from .elevenlabs import ElevenLabs

        provider = ElevenLabs(el_key, v["phone_number_id"], v["approver_agent_id"], v.get("dispatcher_agent_id", ""))
        out.append(VoiceChannel(provider, v["to_number"], v.get("quiet_hours", ""), v.get("max_calls_per_hour", 6),
                                v.get("pin", ""), v.get("allowed_callers") or None, cfg["tasks"]["default_agent"]))
    return out


def build(cfg: dict) -> tuple[DaemonServer, Broker]:
    d = cfg["daemon"]
    home = config.home()
    home.mkdir(parents=True, exist_ok=True)
    store = Store(home / "agentpager.db")
    broker = Broker(
        store,
        Policy.from_config(cfg),
        Presence(cfg["presence"]["mode"], cfg["presence"]["idle_threshold"]),
        approval_timeout=d["approval_timeout"],
        on_timeout=d["on_timeout"],
        escalate_after=d["escalate_after"],
        risk=RiskAssessor(cfg["risk"].get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY", ""),
                          cfg["risk"].get("model", "claude-haiku-5-5")),
        auto_allow_low=bool(cfg["risk"].get("auto_allow_low")),
    )
    broker.runner = TaskRunner(broker, store, cfg["projects"], cfg["tasks"]["max_concurrent"],
                               cfg["tasks"]["timeout"], home / "tasks")
    broker.nightshift = NightShift(broker, store, broker.runner, cfg["tasks"]["default_agent"])
    broker.scheduler = Scheduler(store)
    broker.scheduler.daily("nightshift", cfg["nightshift"].get("start_at", ""), broker.nightshift.start)
    send_empty = bool(cfg["digest"].get("send_empty"))
    broker.scheduler.daily("digest", cfg["digest"].get("at", ""),
                           lambda: broker.report(mark_sent=True, send_empty=send_empty))
    for ch in build_channels(cfg):
        broker.add_channel(ch)
    server = DaemonServer((d["host"], d["port"]), broker, config.token(), cfg["tasks"]["default_agent"])
    return server, broker


def serve(cfg: dict) -> None:
    server, broker = build(cfg)
    if cfg["daemon"].get("keep_awake", True):
        from .service import keep_awake

        keep_awake()  # exits with us (caffeinate -w <pid>)
    for ch in broker.channels:
        ch.start(broker)
    broker.scheduler.start()
    host, port = server.server_address[:2]
    log.info("agentpager listening on http://%s:%s · channels: %s · %s", host, port,
             ", ".join(c.name for c in broker.channels), broker.presence.describe())

    def _stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        broker.scheduler.stop()
        broker.shutdown()
        for ch in broker.channels:
            ch.stop()
        server.server_close()
        log.info("agentpager stopped")
