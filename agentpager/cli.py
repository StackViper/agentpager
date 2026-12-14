"""agentpager command line."""

from __future__ import annotations

import argparse
import json
import logging
import shlex
import shutil
import sys
import time
from pathlib import Path

from . import __version__, config

AGENTS = ["claude", "codex", "gemini", "cursor", "grok", "copilot", "opencode", "aider"]
AGENT_BINARIES = {"cursor": "cursor-agent"}


def self_argv() -> list[str]:
    """Absolute argv for agentpager itself, independent of PATH and cwd."""
    exe = shutil.which("agentpager")
    if exe:
        return [exe]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "bin" / "agentpager")]


def self_command(agent: str) -> str:
    """Shell command an agent's hook should run."""
    return shlex.join([*self_argv(), "hook", agent])


def _client():
    from .client import Client

    return Client()


def _print(obj) -> None:
    print(json.dumps(obj, indent=2) if not isinstance(obj, str) else obj)


# --- commands --------------------------------------------------------------------

def cmd_init(a) -> int:
    p = config.init(force=a.force)
    cfg = config.load()
    n = cfg["channels"]["ntfy"]
    print(f"config: {p}\n")
    print("Next steps:")
    print(f"  1. Phone push (quickest): install the ntfy app, subscribe to topic  {n['topic']}")
    print(f"     then set [channels.ntfy] enabled = true in {p}")
    print("  2. Two-way chat + remote tasks: agentpager setup telegram --token <BotFather token>")
    print("  3. Allow-list projects for remote tasks under [projects] (name = \"~/path\")")
    print("  4. Wire your agents:   agentpager install claude   (dry run; add --yes to apply)")
    print("  5. Run the daemon:     agentpager daemon")
    return 0


def cmd_daemon(a) -> int:
    from .daemon import serve

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    config.init()
    serve(config.load())
    return 0


def cmd_hook(a) -> int:
    from .hook import main

    return main(a.agent, a.args)


def cmd_status(a) -> int:
    s = _client().call("GET", "/v1/status")
    print(f"presence : {s['presence']}")
    print(f"channels : {', '.join(s['channels'])}")
    print(f"projects : {', '.join(s['projects']) or '(none allow-listed)'}")
    print(f"pending  : {len(s['pending'])}")
    for e in s["pending"]:
        print(f"  {e['id']}  {e['agent']:<8} {e['tool']:<12} {e.get('tool_input', {}).get('command', '')[:70]}")
    print(f"tasks    : {len(s['tasks'])} running")
    for t in s["tasks"]:
        print(f"  {t['id']}  {t['agent']:<8} {t['project']:<12} {t['prompt'][:60]}")
    print(f"sessions : {len(s['sessions'])} wrapped")
    for w in s["sessions"]:
        print(f"  {w['id']}  {w['name']:<12} {w['cwd']}")
    return 0


def _decide(a, decision: str) -> int:
    r = _client().call("POST", f"/v1/approvals/{a.id}", {"decision": decision, "by": "cli", "reason": a.reason or "",
                                                         "remember": bool(getattr(a, "always", False))})
    print("ok" if r.get("ok") else "not pending (already answered or expired)")
    return 0 if r.get("ok") else 1


def cmd_rules(a) -> int:
    from .rules import describe

    c = _client()
    if a.action == "rm":
        ok = c.call("POST", f"/v1/rules/{a.id}/delete", {}).get("ok")
        print("removed" if ok else "no such rule")
        return 0 if ok else 1
    if a.action == "add":
        match, pattern = ("prefix", a.prefix) if a.prefix else ("exact", a.exact) if a.exact else ("tool", "")
        r = c.call("POST", "/v1/rules", {"agent": a.agent, "tool": a.tool, "project": a.project,
                                         "match": match, "pattern": pattern})
        print(f"added {r['id']}: {r['agent']} {describe(r)}")
        return 0
    rules = c.call("GET", "/v1/rules")["rules"]
    for r in rules:
        print(f"{r['id']}  {r['agent']:<8} {describe(r):<40} {r.get('hits', 0)} uses · by {r.get('by', '?')}")
    if not rules:
        print("no rules yet — tap “Always allow” on an approval, or: agentpager rules add …")
    return 0


def cmd_peek(a) -> int:
    from urllib.parse import quote

    c = _client()
    live = c.call("GET", "/v1/live")["sessions"]
    if not live:
        print("no active agent sessions")
        return 0
    if a.n is None and len(live) > 1:
        for i, s in enumerate(live, 1):
            print(f"{i}. {s.get('name') or s['agent']:<10} {s.get('cwd', ''):<40} {s['state']}")
        print("\nagentpager peek <n> to look at one")
        return 0
    s = live[(a.n or 1) - 1]
    print(f"{s.get('name') or s['agent']} · {s.get('cwd', '')} · {s['state']}\n")
    for line in c.call("GET", f"/v1/live/{quote(s['key'], safe='')}/peek?n={a.lines}")["lines"]:
        print(line)
    return 0


def cmd_queue(a) -> int:
    c = _client()
    if a.action == "add":
        if len(a.args) < 2:
            print("usage: agentpager queue add <project> <task…> [--agent X]")
            return 2
        item = c.call("POST", "/v1/queue", {"project": a.args[0], "prompt": " ".join(a.args[1:]), "agent": a.agent})
        print(f"queued {item['id']}: {item['agent']} in {item['project']}")
    elif a.action == "rm":
        print("removed" if c.call("POST", f"/v1/queue/{a.args[0]}/delete", {}).get("ok") else "no such item")
    elif a.action in ("run", "stop", "clear"):
        print(c.call("POST", f"/v1/queue/{a.action}", {}))
    else:
        r = c.call("GET", "/v1/queue")
        print(f"night shift: {'running' if r['running'] else 'idle'}")
        for i in r["items"]:
            print(f"  {i['id']}  {i['status']:<7} {i['agent']:<8} {i['project']:<12} {i['prompt'][:60]}")
    return 0


def cmd_report(a) -> int:
    r = _client().call("GET", "/v1/report")
    print(f"{r['title']}\n{r['body']}")
    return 0


def cmd_log(a) -> int:
    for e in reversed(_client().call("GET", f"/v1/events?limit={a.n}")["events"]):
        ts = time.strftime("%m-%d %H:%M:%S", time.localtime(e["ts"]))
        dec = f" → {e['decision']} ({e['decided_by']})" if e.get("decision") else ""
        print(f"{ts}  {e['id']}  {e['agent']:<8} {e['kind']:<8} {e['title'][:60]}{dec}")
    return 0


def cmd_run(a) -> int:
    t = _client().call("POST", "/v1/tasks", {"agent": a.agent, "project": a.project, "prompt": " ".join(a.prompt)})
    print(f"started task {t['id']} ({t['agent']} in {t['project']}); log: {t['log_path']}")
    return 0


def cmd_tasks(a) -> int:
    for t in _client().call("GET", "/v1/tasks")["tasks"][: a.n]:
        print(f"{t['id']}  {t['status']:<9} {t['agent']:<8} {t['project']:<12} {t['prompt'][:60]}")
    return 0


def cmd_cancel(a) -> int:
    ok = _client().call("POST", f"/v1/tasks/{a.id}/cancel", {}).get("ok")
    print("cancelled" if ok else "no running task with that id")
    return 0 if ok else 1


def cmd_presence(a) -> int:
    mode = {"home": "present"}.get(a.mode, a.mode)
    print(_client().call("POST", "/v1/presence", {"mode": mode})["presence"])
    return 0


def cmd_say(a) -> int:
    ok = _client().call("POST", f"/v1/sessions/{a.session}/say", {"text": " ".join(a.text)}).get("ok")
    return 0 if ok else 1


def cmd_install(a, uninstall: bool = False) -> int:
    from .adapters import get_adapter

    adapter = get_adapter(a.agent)
    cfg = config.load()
    if uninstall:
        print(adapter.uninstall(a.settings, apply=a.yes))
    else:
        print(adapter.install(self_command(a.agent), int(cfg["daemon"]["approval_timeout"]), a.settings, apply=a.yes))
    return 0


def cmd_service(a) -> int:
    from . import service

    print({"install": service.install, "uninstall": service.uninstall, "status": service.status}[a.action]())
    return 0


def cmd_wrap(a) -> int:
    from .wrap import main

    argv = a.command[1:] if a.command[:1] == ["--"] else a.command
    return main(argv, a.name)


def cmd_setup_telegram(a) -> int:
    from .channels.telegram import make_api

    api = make_api(a.token)
    me = api("getMe")
    print(f"Bot: @{me['username']}. Open https://t.me/{me['username']} on your phone and send /start …")
    offset, deadline = 0, time.time() + a.timeout
    user = None
    while time.time() < deadline and not user:
        for u in api("getUpdates", offset=offset, timeout=20, allowed_updates=["message"]):
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if (msg.get("text") or "").startswith("/start"):
                user = msg["from"]
    if not user:
        print("Timed out waiting for /start.")
        return 1
    api("getUpdates", offset=offset, timeout=0)  # acknowledge
    cfg = config.load()
    t = cfg["channels"]["telegram"]
    t.update(enabled=True, bot_token=a.token,
             allowed_user_ids=sorted(set(t.get("allowed_user_ids", [])) | {user["id"]}))
    config.save(cfg)
    api("sendMessage", chat_id=user["id"], text="✅ agentpager paired. Restart the daemon, then send /help.")
    print(f"Paired with {user.get('first_name', '')} (id {user['id']}). Restart `agentpager daemon`.")
    return 0


def cmd_setup_voice(a) -> int:
    import os
    import secrets

    from . import elevenlabs as el
    from .runners import HEADLESS

    key = a.api_key or os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        print("Pass --api-key or set ELEVENLABS_API_KEY.")
        return 1
    api = el.ElevenLabs(key)
    cfg = config.load()
    v = cfg["channels"]["voice"]

    number_id = a.phone_number_id or v.get("phone_number_id", "")
    if not number_id and a.twilio_sid:
        number_id = api.import_twilio_number(a.twilio_number, a.twilio_sid, a.twilio_token)
        print(f"imported Twilio number {a.twilio_number} → {number_id}")
    if not number_id:
        numbers = api.list_phone_numbers()
        if len(numbers) != 1:
            listing = ", ".join(f"{n.get('phone_number')} ({n.get('phone_number_id')})" for n in numbers) or "none"
            print(f"Pick a phone number with --phone-number-id, or import one with --twilio-*. Found: {listing}")
            return 1
        number_id = numbers[0]["phone_number_id"]

    approver = api.agent_body("agentpager approver", el.APPROVER_PROMPT, el.APPROVER_FIRST, el.APPROVER_DATA,
                              {"agent": "Claude", "action": "run a command", "project": "your project"}, a.voice_id)
    if v.get("approver_agent_id"):
        api.update_agent(v["approver_agent_id"], approver)
        approver_id = v["approver_agent_id"]
    else:
        approver_id = api.create_agent(approver)
    print(f"approval-call agent: {approver_id}")

    dispatcher_id, pin = v.get("dispatcher_agent_id", ""), a.pin or v.get("pin") or ""
    if not a.no_inbound:
        pin = pin or f"{secrets.randbelow(10**4):04d}"
        prompt = el.DISPATCHER_PROMPT.format(projects=", ".join(cfg["projects"]) or "(none configured)",
                                             agents=", ".join(HEADLESS), default_agent=cfg["tasks"]["default_agent"])
        dispatcher = api.agent_body("agentpager dispatcher", prompt, el.DISPATCHER_FIRST, el.DISPATCHER_DATA,
                                    voice_id=a.voice_id, max_seconds=420)
        if dispatcher_id:
            api.update_agent(dispatcher_id, dispatcher)
        else:
            dispatcher_id = api.create_agent(dispatcher)
        api.assign_inbound_agent(number_id, dispatcher_id)
        print(f"inbound task agent: {dispatcher_id} (assigned to your number)")

    v.update(enabled=True, to_number=a.to, phone_number_id=number_id, approver_agent_id=approver_id,
             dispatcher_agent_id=dispatcher_id, pin=pin)
    cfg["elevenlabs"]["api_key"] = key
    config.save(cfg)
    print(f"\nVoice is set up. Calls go to {a.to}" + (f"; your phone-in PIN is {pin}" if pin else "") + ".")
    print("Restart the daemon, then try:  agentpager test --call")
    return 0


def cmd_test(a) -> int:
    from .models import Event, Kind

    if a.call:
        return _test_call()
    e = Event(agent="agentpager", kind=Kind.INFO, title="Test notification", body="If you can read this, it works.")
    _client().call("POST", "/v1/events", {"event": e.to_dict(), "force": True})
    print("sent (check your phone)")
    return 0


def _test_call() -> int:
    from .elevenlabs import ElevenLabs

    cfg = config.load()
    v = cfg["channels"]["voice"]
    api = ElevenLabs(cfg["elevenlabs"]["api_key"], v["phone_number_id"], v["approver_agent_id"])
    cid = api.call_for_approval(v["to_number"], {"agent": "Claude", "project": "agentpager",
                                                 "action": "run the test command: echo hello"})
    print(f"calling {v['to_number']} … answer and say allow or deny (conversation {cid})")
    deadline = time.time() + 300
    while time.time() < deadline:
        outcome = api.outcome(cid)
        if outcome is not None:
            print(f"you said: {outcome.get('decision') or '(nothing captured)'}")
            return 0
        time.sleep(4)
    print("no result after 5 minutes")
    return 1


def cmd_doctor(a) -> int:
    from .client import Client, DaemonError

    ok = True
    cfg = config.load()
    print(f"agentpager {__version__} · python {sys.version.split()[0]} · home {config.home()}")
    print(f"[{'✓' if config.config_path().exists() else '✗'}] config {config.config_path()}")
    try:
        s = Client(cfg).call("GET", "/v1/status", timeout=3)
        print(f"[✓] daemon running · channels: {', '.join(s['channels'])} · {s['presence']}")
    except DaemonError as exc:
        ok = False
        print(f"[✗] {exc}")
    ch = cfg["channels"]
    if not (ch["ntfy"]["enabled"] or ch["telegram"]["enabled"]):
        ok = False
        print("[✗] no phone channel enabled (ntfy or telegram)")
    v = ch["voice"]
    if v.get("enabled"):
        missing = [k for k in ("to_number", "phone_number_id", "approver_agent_id") if not v.get(k)]
        if not cfg["elevenlabs"].get("api_key"):
            missing.append("[elevenlabs] api_key")
        ok = ok and not missing
        print(f"[{'✗' if missing else '✓'}] voice calls → {v.get('to_number') or '?'}"
              + (f" · missing: {', '.join(missing)}" if missing else
                 f" · quiet hours {v.get('quiet_hours') or 'off'} · phone-in tasks "
                 f"{'on' if v.get('dispatcher_agent_id') else 'off'}"))
    else:
        print("[·] voice calls off (agentpager setup voice)")
    print(f"[{'✓' if cfg['elevenlabs'].get('api_key') else '·'}] Telegram voice notes "
          f"{'on' if cfg['elevenlabs'].get('api_key') else 'off (needs [elevenlabs] api_key)'}")
    from . import service

    print(f"[·] service: {service.status()}")
    for agent in AGENTS:
        exe = shutil.which(AGENT_BINARIES.get(agent, agent))
        print(f"[{'✓' if exe else '·'}] {agent:<9} {exe or 'not installed'}")
    return 0 if ok else 1


# --- parser ------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentpager", description="Page your phone when coding agents need you.")
    p.add_argument("--version", action="version", version=f"agentpager {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create ~/.agentpager config, token and ntfy topics")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("daemon", help="run the daemon in the foreground")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_daemon)

    s = sub.add_parser("hook", help="(called by agents) relay a hook event")
    s.add_argument("agent")
    s.add_argument("args", nargs="*")
    s.set_defaults(fn=cmd_hook)

    sub.add_parser("status", help="presence, pending approvals, running tasks").set_defaults(fn=cmd_status)

    for name, decision in (("approve", "allow"), ("deny", "deny")):
        s = sub.add_parser(name, help=f"{name} a pending request")
        s.add_argument("id")
        s.add_argument("reason", nargs="?")
        if name == "approve":
            s.add_argument("--always", action="store_true", help="also remember it as an always-allow rule")
        s.set_defaults(fn=lambda a, d=decision: _decide(a, d))

    s = sub.add_parser("rules", help="list, add or remove always-allow rules")
    s.add_argument("action", nargs="?", choices=["list", "add", "rm"], default="list")
    s.add_argument("id", nargs="?", help="rule id (for rm)")
    s.add_argument("--agent", default="*")
    s.add_argument("--tool", default="Bash")
    s.add_argument("--project", default="*")
    s.add_argument("--prefix", default="", help='e.g. "npm test"')
    s.add_argument("--exact", default="", help="exact command")
    s.set_defaults(fn=cmd_rules)

    s = sub.add_parser("peek", help="what an agent is doing right now")
    s.add_argument("n", nargs="?", type=int)
    s.add_argument("--lines", type=int, default=15)
    s.set_defaults(fn=cmd_peek)

    s = sub.add_parser("queue", help="night-shift queue: list | add <project> <task> | rm <id> | run | stop | clear")
    s.add_argument("action", nargs="?", choices=["list", "add", "rm", "run", "stop", "clear"], default="list")
    s.add_argument("args", nargs="*")
    s.add_argument("--agent", default="")
    s.set_defaults(fn=cmd_queue)

    sub.add_parser("report", help="the morning report, right now").set_defaults(fn=cmd_report)

    s = sub.add_parser("log", help="recent events and decisions")
    s.add_argument("-n", type=int, default=20)
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("run", help="start a headless task in an allow-listed project")
    s.add_argument("project")
    s.add_argument("prompt", nargs="+")
    s.add_argument("--agent", default=None)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("tasks", help="list tasks")
    s.add_argument("-n", type=int, default=20)
    s.set_defaults(fn=cmd_tasks)

    s = sub.add_parser("cancel", help="cancel a running task")
    s.add_argument("id")
    s.set_defaults(fn=cmd_cancel)

    s = sub.add_parser("presence", help="where approvals go: away | home | auto")
    s.add_argument("mode", choices=["away", "home", "present", "auto"])
    s.set_defaults(fn=cmd_presence)

    s = sub.add_parser("say", help="type text into a wrapped session")
    s.add_argument("session")
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_say)

    for name, fn in (("install", cmd_install), ("uninstall", lambda a: cmd_install(a, uninstall=True))):
        s = sub.add_parser(name, help=f"{name} agentpager hooks for an agent (dry run unless --yes)")
        s.add_argument("agent", choices=AGENTS)
        s.add_argument("--yes", action="store_true", help="actually write (a backup is kept)")
        s.add_argument("--settings", help="override the agent's settings file path")
        s.set_defaults(fn=fn)

    s = sub.add_parser("service", help="run the daemon at login (launchd / systemd --user)")
    s.add_argument("action", choices=["install", "uninstall", "status"])
    s.set_defaults(fn=cmd_service)

    s = sub.add_parser("wrap", help="run ANY agent under a PTY that relays prompts to your phone")
    s.add_argument("--name", default="")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_wrap)

    s = sub.add_parser("setup", help="interactive channel setup")
    ssub = s.add_subparsers(dest="channel", required=True)
    t = ssub.add_parser("telegram", help="pair a Telegram bot with your account")
    t.add_argument("--token", required=True, help="bot token from @BotFather")
    t.add_argument("--timeout", type=int, default=180)
    t.set_defaults(fn=cmd_setup_telegram)

    v = ssub.add_parser("voice", help="set up phone calls via ElevenLabs + a Twilio number")
    v.add_argument("--to", required=True, help="your phone number, E.164 (e.g. +9198xxxxxxxx)")
    v.add_argument("--api-key", default="", help="ElevenLabs API key (or env ELEVENLABS_API_KEY)")
    v.add_argument("--phone-number-id", default="", help="ElevenLabs id of an already-imported number")
    v.add_argument("--twilio-number", default="", help="import this Twilio number (E.164)")
    v.add_argument("--twilio-sid", default="")
    v.add_argument("--twilio-token", default="")
    v.add_argument("--pin", default="", help="PIN for phoned-in tasks (random if omitted)")
    v.add_argument("--voice-id", default="", help="ElevenLabs voice id (default voice if omitted)")
    v.add_argument("--no-inbound", action="store_true", help="only outbound approval calls")
    v.set_defaults(fn=cmd_setup_voice)

    s = sub.add_parser("test", help="send a test notification (or --call to test a phone call)")
    s.add_argument("--call", action="store_true")
    s.set_defaults(fn=cmd_test)
    sub.add_parser("doctor", help="check config, daemon, channels, agents").set_defaults(fn=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args) or 0
    except Exception as exc:  # friendly one-liners for expected failures
        from .client import DaemonError

        if isinstance(exc, (DaemonError, ValueError)):
            print(f"agentpager: {exc}", file=sys.stderr)
            return 1
        raise
