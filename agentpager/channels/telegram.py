"""Telegram bot channel: two-way, outbound-only (long polling), free.

- Approvals arrive as messages with Allow / Deny / At-laptop buttons.
- Only allow-listed numeric user IDs are obeyed; everything else is dropped.
- Backlog is discarded on start, so a stale "/run" never executes after a restart.
- Remote tasks always need a confirm tap and an allow-listed project.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import time
import urllib.request

from .. import multipart
from ..models import Decision, Event, Kind, Verdict, new_id
from .base import Channel, detail, headline, risk_line, verdict_line

log = logging.getLogger("agentpager.telegram")

HELP = """<b>agentpager</b>
/status – what's running, what's waiting
/pending – re-send open approvals
/run &lt;project&gt; [@agent] &lt;task&gt; – start a task
/tasks – recent tasks · /cancel &lt;id&gt;
/peek [n] – what an agent is doing right now
/sessions – live wrapped agents · /say [id] &lt;text&gt; – type into one
/queue [project task] – night-shift queue · /queue run
/report – the morning report, right now
/projects – allow-listed projects
/rules – your "always allow" rules
/away · /home · /auto – where approvals go
Plain text = /run in your default project."""


def make_api(bot_token: str, opener=urllib.request.urlopen):
    base = f"https://api.telegram.org/bot{bot_token}/"

    def api(method: str, **params):
        req = urllib.request.Request(
            base + method, json.dumps(params).encode(), {"Content-Type": "application/json"}, method="POST"
        )
        timeout = params.get("timeout", 0) + 15
        with opener(req, timeout=timeout) as r:
            body = json.loads(r.read())
        if not body.get("ok"):
            raise RuntimeError(f"telegram {method}: {body.get('description')}")
        return body["result"]

    def download(file_id: str, max_bytes: int = 20 << 20) -> bytes:
        f = api("getFile", file_id=file_id)
        if f.get("file_size", 0) > max_bytes:
            raise ValueError("file too large")
        with opener(f"https://api.telegram.org/file/bot{bot_token}/{f['file_path']}", timeout=60) as r:
            return r.read(max_bytes + 1)[:max_bytes]

    def send_document(chat_id: int, filename: str, data: bytes, caption: str = ""):
        body, ctype = multipart.encode({"chat_id": str(chat_id), "caption": caption[:1000]},
                                       {"document": (filename, data, "text/x-diff")})
        req = urllib.request.Request(base + "sendDocument", body, {"Content-Type": ctype}, method="POST")
        with opener(req, timeout=60) as r:
            return json.loads(r.read()).get("result")

    api.download = download
    api.send_document = send_document
    return api


class TelegramChannel(Channel):
    name = "telegram"
    interactive = True

    def __init__(self, api, allowed_user_ids: list[int], projects: dict | None = None,
                 default_agent: str = "claude", default_project: str = "", transcribe=None):
        super().__init__()
        if not allowed_user_ids:
            raise ValueError("telegram needs allowed_user_ids (run `agentpager setup telegram`)")
        self.api = api
        self.transcribe = transcribe  # (audio_bytes, filename) -> text, for voice notes
        self.allowed = {int(u) for u in allowed_user_ids}
        self.projects = projects or {}
        self.default_agent = default_agent
        self.default_project = default_project or (next(iter(self.projects)) if len(self.projects) == 1 else "")
        self._sent: dict[str, list[tuple[int, int]]] = {}  # event_id → [(chat_id, message_id)]
        self._drafts: dict[str, tuple[float, str, str, str]] = {}  # id → (ts, agent, project, prompt)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._offset = 0

    # --- outbound ----------------------------------------------------------------

    def _send(self, text: str, buttons: list[list[tuple[str, str]]] | None = None, event_id: str = "") -> None:
        for chat_id in self.allowed:
            params = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML",
                      "disable_web_page_preview": True}
            if buttons:
                params["reply_markup"] = {
                    "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
                }
            msg = self.api("sendMessage", **params)
            if event_id:
                with self._lock:
                    self._sent.setdefault(event_id, []).append((chat_id, msg["message_id"]))

    @staticmethod
    def _fmt(e: Event) -> str:
        text = f"<b>{html.escape(headline(e))}</b>"
        if e.kind == Kind.APPROVAL and risk_line(e):
            text += f"\n{html.escape(risk_line(e))}"
        if e.meta.get("diffstat"):
            text += f"\n📝 {html.escape(e.meta['diffstat'])}"
        d = detail(e, 1500)
        if d:
            text += f"\n<pre>{html.escape(d)}</pre>" if e.kind == Kind.APPROVAL else f"\n{html.escape(d)}"
        return text

    def notify(self, e: Event) -> None:
        self._send(self._fmt(e), [[("📄 View changes", f"d|{e.id}")]] if e.meta.get("has_diff") else None)

    def ask(self, e: Event) -> None:
        text = self._fmt(e)
        buttons = [[("✅ Allow", f"a|{e.id}|allow"), ("⛔ Deny", f"a|{e.id}|deny")]]
        rule = e.meta.get("rule")
        if rule:
            if rule.get("seen", 0) >= 2:
                text += f"\n💡 You've allowed this {rule['seen']} times before."
            buttons.append([(f"♾️ Always allow {rule['label']}"[:60], f"a|{e.id}|always")])
        row = []
        if e.meta.get("has_diff"):
            row.append(("📄 View diff", f"d|{e.id}"))
        if e.session_id and len(f"p|{e.agent}:{e.session_id}") <= 64:
            row.append(("👀 What led here", f"p|{e.agent}:{e.session_id}"))
        if row:
            buttons.append(row)
        buttons.append([("↩️ I'll answer at the laptop", f"a|{e.id}|defer")])
        self._send(text + f"\n<i>id {e.id}</i>", buttons, event_id=e.id)

    def resolved(self, e: Event, v: Verdict) -> None:
        with self._lock:
            sent = self._sent.pop(e.id, [])
        if not sent and v.by == "policy":
            self._send(self._fmt(e) + f"\n{html.escape(verdict_line(v))}")
            return
        for chat_id, message_id in sent:
            try:
                self.api("editMessageText", chat_id=chat_id, message_id=message_id, parse_mode="HTML",
                         text=self._fmt(e) + f"\n{html.escape(verdict_line(v))}")
            except Exception:
                log.debug("could not edit message %s", message_id, exc_info=True)

    # --- inbound -----------------------------------------------------------------

    def start(self, broker) -> None:
        super().start(broker)
        try:  # drop backlog: only act on messages sent after the daemon started
            last = self.api("getUpdates", offset=-1, timeout=0)
            if last:
                self._offset = last[-1]["update_id"] + 1
        except Exception:
            log.warning("telegram: could not reach API at startup; will keep retrying")
        threading.Thread(target=self._poll, name="telegram-poll", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _poll(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                updates = self.api("getUpdates", offset=self._offset, timeout=50,
                                   allowed_updates=["message", "callback_query"])
                backoff = 1.0
            except Exception as exc:
                log.debug("telegram poll error: %s", exc)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue
            for u in updates:
                self._offset = u["update_id"] + 1
                try:
                    self.handle_update(u)
                except Exception:
                    log.exception("telegram: failed to handle update")

    def handle_update(self, u: dict) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            if cq["from"]["id"] not in self.allowed:
                log.warning("telegram: rejected button press from user %s", cq["from"]["id"])
                return
            answer = self._on_button(cq.get("data", ""))
            self.api("answerCallbackQuery", callback_query_id=cq["id"], text=answer)
            return
        msg = u.get("message") or {}
        sender = (msg.get("from") or {}).get("id")
        if sender not in self.allowed:
            if sender is not None:
                log.warning("telegram: ignored message from non-allow-listed user %s", sender)
            return
        text = (msg.get("text") or "").strip()
        voice = msg.get("voice") or msg.get("audio")
        if voice and not text:
            text = self._transcribe(msg["chat"]["id"], voice)
        if text:
            reply = self._on_text(text)
            if reply:
                buttons = None
                if isinstance(reply, tuple):
                    reply, buttons = reply
                self.api("sendMessage", chat_id=msg["chat"]["id"], text=reply, parse_mode="HTML",
                         **({"reply_markup": {"inline_keyboard": [[{"text": t, "callback_data": d}
                                                                   for t, d in row] for row in buttons]}}
                            if buttons else {}))

    def _transcribe(self, chat_id: int, voice: dict) -> str:
        """Voice note → text. The text then goes through the normal flow, so a task
        still needs a confirm tap — which also catches transcription mistakes."""
        if not self.transcribe:
            self.api("sendMessage", chat_id=chat_id,
                     text="Voice notes need speech-to-text: set [voice] elevenlabs_api_key in the config.")
            return ""
        try:
            audio = self.api.download(voice["file_id"])
            text = (self.transcribe(audio, "voice.ogg") or "").strip()
        except Exception as exc:
            log.warning("voice note transcription failed: %s", exc)
            self.api("sendMessage", chat_id=chat_id, text="Couldn't transcribe that voice note, try again or type it.")
            return ""
        if text:
            self.api("sendMessage", chat_id=chat_id, parse_mode="HTML", text=f"🎙️ <i>{html.escape(text)}</i>")
        return text

    def _peek_text(self, key: str) -> str:
        s = next((x for x in self.broker.live() if x["key"] == key), None)
        lines = self.broker.peek(key, 10)
        if not s and not lines:
            return "That session isn't active any more."
        head = ""
        if s:
            ago = int(time.time() - s["last"])
            when = f"{ago // 60} min ago" if ago >= 60 else "just now"
            where = (s.get("cwd") or "").rstrip("/").rsplit("/", 1)[-1]
            head = (f"👀 <b>{html.escape(s.get('name') or s['agent'])}</b> · {html.escape(where)} · "
                    f"{html.escape(s['state'])} · last activity {when}\n")
        body = "\n".join(lines) or "(nothing to show yet)"
        return head + f"<pre>{html.escape(body[-3500:])}</pre>"

    def _send_diff(self, event_id: str) -> str:
        text = self.broker.diff_for(event_id)
        if not text:
            return "That diff is no longer available"
        if len(text) <= 3500:
            self._send(f"<pre>{html.escape(text)}</pre>")
        else:
            for chat_id in self.allowed:
                self.api.send_document(chat_id, f"agentpager-{event_id}.diff", text.encode(),
                                       caption=f"{len(text.splitlines())} lines")
        return "Sent"

    def _on_button(self, data: str) -> str:
        parts = data.split("|")
        if len(parts) == 3 and parts[0] == "a":
            _, event_id, decision = parts
            remember = decision == "always"
            ok = self.broker.resolve(event_id, Decision.ALLOW if remember else Decision(decision),
                                     by="telegram", remember=remember)
            labels = {"allow": "Allowed ✅", "deny": "Denied ⛔", "defer": "Left for the terminal",
                      "always": "Allowed, and remembered ♾️"}
            return labels[decision] if ok else "Already answered or expired"
        if len(parts) == 2 and parts[0] == "q":
            reply = self._queue_cmd(parts[1])
            return reply if isinstance(reply, str) else "OK"
        if len(parts) == 2 and parts[0] == "d":
            return self._send_diff(parts[1])
        if len(parts) == 2 and parts[0] == "p":
            self._send(self._peek_text(parts[1]))
            return "👀"
        if len(parts) == 3 and parts[0] == "r" and parts[2] == "rm":
            return "Rule removed" if self.broker.rules.remove(parts[1]) else "Already gone"
        if len(parts) == 3 and parts[0] == "t":
            _, draft_id, action = parts
            with self._lock:
                draft = self._drafts.pop(draft_id, None)
            if not draft or time.time() - draft[0] > 600:
                return "That request expired — send it again"
            if action not in ("go", "queue"):
                return "Cancelled"
            _, agent, project, prompt = draft
            if action == "queue":
                try:
                    item = self.broker.nightshift.add(project, prompt, agent, by="telegram")
                except Exception as exc:
                    self._send(f"❌ Could not queue: {html.escape(str(exc))}")
                    return "Failed"
                n = len(self.broker.nightshift.list(include_finished=False))
                self._send(f"🌙 Queued <code>{item['id']}</code> ({n} waiting). /queue to see it, "
                           f"<code>/queue run</code> to start now.")
                return "Queued"
            try:
                task = self.broker.runner.submit(agent, project, prompt, requested_by="telegram")
            except Exception as exc:
                self._send(f"❌ Could not start: {html.escape(str(exc))}")
                return "Failed"
            self._send(f"🚀 Started <b>{html.escape(agent)}</b> in <b>{html.escape(project)}</b> "
                       f"(task <code>{task.id}</code>)")
            return "Started"
        return "Unknown button"

    def _on_text(self, text: str):
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower()  # "/status@mybot" → "/status"
        b = self.broker
        if cmd in ("/start", "/help"):
            return HELP
        if cmd in ("/away", "/home", "/auto"):
            b.presence.set_mode({"/away": "away", "/home": "present", "/auto": "auto"}[cmd])
            return f"Presence: {html.escape(b.presence.describe())}"
        if cmd == "/status":
            pend = b.pending()
            running = [t for t in (b.runner.list() if b.runner else []) if t["status"] == "running"]
            lines = [f"<b>Presence</b>: {html.escape(b.presence.describe())}",
                     f"<b>Waiting on you</b>: {len(pend)}"]
            lines += [f"• {html.escape(headline(e))} <code>{e.id}</code>" for e in pend]
            lines.append(f"<b>Running tasks</b>: {len(running)}")
            lines += [f"• {html.escape(t['agent'])} in {html.escape(t['project'])}: "
                      f"{html.escape(t['prompt'][:60])} <code>{t['id']}</code>" for t in running]
            return "\n".join(lines)
        if cmd == "/pending":
            pend = b.pending()
            for e in pend:
                self.ask(e)
            return None if pend else "Nothing waiting on you 🎉"
        if cmd == "/rules":
            rules = b.rules.list()
            if not rules:
                return ("No rules yet. Tap ♾️ <b>Always allow</b> on an approval to stop being asked "
                        "about the same thing.")
            from ..rules import describe

            lines = [f"<b>{len(rules)} always-allow rule(s)</b>"]
            lines += [f"• <code>{r['id']}</code> {html.escape(r['agent'])}: {html.escape(describe(r))} "
                      f"<i>({r.get('hits', 0)} uses)</i>" for r in rules]
            return "\n".join(lines), [[(f"🗑 {r['id']}", f"r|{r['id']}|rm")] for r in rules[:20]]
        if cmd == "/projects":
            if not self.projects:
                return "No projects allow-listed. Add them under [projects] in ~/.agentpager/config.toml"
            return "\n".join(f"• <b>{html.escape(k)}</b> → <code>{html.escape(v)}</code>"
                             for k, v in self.projects.items())
        if cmd == "/tasks":
            ts = b.runner.list() if b.runner else []
            return "\n".join(f"• <code>{t['id']}</code> {t['status']} · {html.escape(t['agent'])} · "
                             f"{html.escape(t['project'])}: {html.escape(t['prompt'][:50])}" for t in ts[:10]) \
                or "No tasks yet"
        if cmd == "/cancel":
            ok = b.runner.cancel(rest.strip()) if b.runner else False
            return "Cancelled" if ok else "No running task with that id"
        if cmd == "/peek":
            live = b.live()
            if not live:
                return "No active agent sessions right now."
            arg = rest.strip()
            if arg.isdigit() and 1 <= int(arg) <= len(live):
                return self._peek_text(live[int(arg) - 1]["key"])
            if len(live) == 1 and not arg:
                return self._peek_text(live[0]["key"])
            rows = [f"{i}. {html.escape(s.get('name') or s['agent'])} · "
                    f"{html.escape((s.get('cwd') or '').rstrip('/').rsplit('/', 1)[-1])} · {html.escape(s['state'])}"
                    for i, s in enumerate(live[:9], 1)]
            return ("<b>Which one?</b>\n" + "\n".join(rows),
                    [[(f"👀 {i}", f"p|{s['key']}") for i, s in enumerate(live[:9], 1) if len(f"p|{s['key']}") <= 64]])
        if cmd == "/report":
            title, body = b.report()
            return f"<b>{html.escape(title)}</b>\n{html.escape(body)}"
        if cmd == "/queue":
            return self._queue_cmd(rest.strip())
        if cmd == "/sessions":
            ss = b.sessions.list()
            return "\n".join(f"• <code>{s['id']}</code> {html.escape(s['name'])} in "
                             f"{html.escape(s['cwd'].rsplit('/', 1)[-1])}" for s in ss) \
                or "No wrapped sessions. Start one with <code>agentpager wrap -- &lt;agent&gt;</code>"
        if cmd == "/say":
            ss = b.sessions.list()
            sid, _, text = rest.partition(" ")
            if sid not in {s["id"] for s in ss}:
                if len(ss) != 1:
                    return "Usage: <code>/say &lt;session&gt; &lt;message&gt;</code> — see /sessions"
                sid, text = ss[0]["id"], rest
            if not text.strip():
                return "What should I type?"
            return "⌨️ Sent" if b.sessions.say(sid, text.strip()) else "That session is gone"
        if cmd == "/run":
            return self._draft(rest)
        if cmd.startswith("/"):
            return "Unknown command.\n\n" + HELP
        if not self.default_project:
            return "Which project? Use <code>/run &lt;project&gt; &lt;task&gt;</code> — see /projects"
        return self._draft(f"{self.default_project} {text}")

    def _queue_cmd(self, rest: str):
        ns = self.broker.nightshift
        sub, _, arg = rest.partition(" ")
        if sub == "run":
            return "🌙 Night shift started" if ns.start(by="telegram") else "Nothing queued (or already running)"
        if sub == "stop":
            ns.stop()
            return "Will stop after the current task"
        if sub == "clear":
            return f"Removed {ns.clear()} item(s)"
        if sub == "rm":
            return "Removed" if ns.remove(arg.strip()) else "No such queued item"
        if rest:
            return self._draft(rest, later=True)
        items = ns.list()
        if not items:
            return ("Night-shift queue is empty. Add with <code>/queue &lt;project&gt; [@agent] &lt;task&gt;</code> "
                    "or tap 🌙 Tonight on a /run.")
        icons = {"queued": "⏳", "running": "🏃", "done": "✅", "failed": "❌"}
        lines = [f"<b>Night shift</b>{' (running)' if ns.running else ''}"]
        lines += [f"{icons.get(i['status'], '•')} <code>{i['id']}</code> {html.escape(i['project'])} · "
                  f"{html.escape(i['agent'])}: {html.escape(i['prompt'][:60])}" for i in items[-15:]]
        return "\n".join(lines), [[("▶️ Run now", "q|run"), ("🧹 Clear", "q|clear")]]

    def _draft(self, rest: str, later: bool = False):
        """Parse '<project> [@agent] <task>' into a draft that needs a confirm tap."""
        words = rest.split()
        if len(words) < 2:
            return f"Usage: <code>/{'queue' if later else 'run'} &lt;project&gt; [@agent] &lt;task&gt;</code>"
        project, words = words[0], words[1:]
        agent = self.default_agent
        if words[0].startswith("@"):
            agent, words = words[0][1:], words[1:]
        prompt = " ".join(words).strip()
        if project not in self.projects:
            return f"Unknown project <b>{html.escape(project)}</b>. See /projects"
        if not prompt:
            return "What should it do?"
        draft_id = new_id()
        with self._lock:
            self._drafts[draft_id] = (time.time(), agent, project, prompt)
        if later:
            return (f"Queue <b>{html.escape(agent)}</b> in <b>{html.escape(project)}</b> for the night shift?\n"
                    f"<pre>{html.escape(prompt[:1500])}</pre>",
                    [[("🌙 Queue it", f"t|{draft_id}|queue"), ("Cancel", f"t|{draft_id}|no")]])
        return (f"Run <b>{html.escape(agent)}</b> in <b>{html.escape(project)}</b>?\n"
                f"<pre>{html.escape(prompt[:1500])}</pre>",
                [[("🚀 Run", f"t|{draft_id}|go"), ("🌙 Tonight", f"t|{draft_id}|queue"),
                  ("Cancel", f"t|{draft_id}|no")]])
