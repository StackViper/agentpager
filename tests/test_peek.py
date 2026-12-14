import json
import tempfile
import threading
import time
import unittest
from urllib.parse import quote

from agentpager import config
from agentpager.adapters import get_adapter
from agentpager.channels.telegram import TelegramChannel
from agentpager.client import Client
from agentpager.daemon import DaemonServer
from agentpager.models import Event, Kind
from agentpager.transcript import tail

from .helpers import FakeChannel, make_broker
from .test_channels import ME, FakeTelegram, msg

CLAUDE_LINES = [
    {"type": "user", "message": {"role": "user", "content": "add a /health endpoint"}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "I'll add the route first."},
                                                  {"type": "tool_use", "name": "Edit",
                                                   "input": {"file_path": "/u/app/server.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                   "input": {"command": "pytest -q"}}]}},
]
CODEX_LINES = [
    {"type": "response_item", "payload": {"type": "message", "role": "user",
                                          "content": [{"type": "input_text", "text": "fix the flaky test"}]}},
    {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                                          "arguments": json.dumps({"command": ["pytest", "-x"]})}},
    {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                          "content": [{"type": "output_text", "text": "The test is fixed."}]}},
]


def jsonl(lines):
    f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    f.write("\n".join(json.dumps(x) for x in lines) + "\n")
    f.close()
    return f.name


class TranscriptTest(unittest.TestCase):
    def test_claude_and_codex(self):
        self.assertEqual(tail(jsonl(CLAUDE_LINES)), [
            "👤 add a /health endpoint", "💬 I'll add the route first.", "🔧 Edit: /u/app/server.py",
            "🔧 Bash: pytest -q"])
        items = tail(jsonl(CODEX_LINES))
        self.assertEqual(items[0], "👤 fix the flaky test")
        self.assertTrue(items[1].startswith("🔧 shell: "))
        self.assertEqual(items[2], "💬 The test is fixed.")

    def test_raw_fallback_and_missing(self):
        f = tempfile.NamedTemporaryFile("w", delete=False)
        f.write("building...\ndone\n")
        f.close()
        self.assertEqual(tail(f.name), ["building...", "done"])
        self.assertEqual(tail("/nonexistent/x.jsonl"), [])


def ev(kind, session="s1", **meta):
    return Event(agent="claude", kind=kind, title="t", session_id=session, cwd="/u/app", meta=meta)


class LiveSessionsTest(unittest.TestCase):
    def test_lifecycle_and_peek(self):
        b = make_broker(channels=[FakeChannel(auto="allow")])
        path = jsonl(CLAUDE_LINES)
        b.publish(ev(Kind.INFO, transcript=path, silent=True))
        self.assertEqual(b.live()[0]["state"], "working")
        self.assertEqual(b.store.recent(5), [])  # silent events aren't stored or sent
        self.assertIn("🔧 Bash: pytest -q", b.peek("claude:s1"))
        approval = ev(Kind.APPROVAL)
        approval.tool, approval.tool_input = "Bash", {"command": "pytest"}
        b.request_approval(approval, wait=2)
        self.assertEqual(b.live()[0]["state"], "working")
        b.publish(ev(Kind.DONE))
        self.assertEqual(b.live()[0]["state"], "finished its turn")
        b.publish(ev(Kind.INFO, silent=True, ended=True))
        self.assertEqual(b.live(), [])

    def test_wrapped_sessions_show_screen_without_duplicates(self):
        b = make_broker()
        sid = b.sessions.register("aider", "aider", "/u/api")
        b.sessions.set_screen(sid, "Applied edit\n> ")
        b.publish(Event(agent="aider", kind=Kind.IDLE, title="t", session_id=sid))
        live = b.live()
        self.assertEqual([s["key"] for s in live], [f"wrap:{sid}"])
        self.assertEqual(b.peek(f"wrap:{sid}"), ["Applied edit", "> "])


class AdapterSessionTest(unittest.TestCase):
    def test_claude_session_hooks(self):
        a = get_adapter("claude")
        p = a.parse("", {"hook_event_name": "SessionStart", "session_id": "s", "transcript_path": "/t.jsonl"})
        self.assertEqual(p.event.meta, {"transcript": "/t.jsonl", "silent": True, "ended": False})
        self.assertTrue(a.parse("", {"hook_event_name": "SessionEnd", "session_id": "s"}).event.meta["ended"])
        self.assertIn("SessionStart", a._desired("x", 300))


class TelegramPeekTest(unittest.TestCase):
    def test_peek_command_and_button(self):
        api = FakeTelegram()
        tg = TelegramChannel(api, [ME])
        b = make_broker(channels=[tg])
        b.publish(ev(Kind.INFO, transcript=jsonl(CLAUDE_LINES), silent=True))
        tg.handle_update(msg("/peek"))
        text = api.sent[-1][1]["text"]
        self.assertIn("👀 <b>claude</b> · app · working", text)
        self.assertIn("🔧 Bash: pytest -q", text)
        approval = ev(Kind.APPROVAL)
        approval.tool, approval.tool_input = "Bash", {"command": "pytest"}
        t = threading.Thread(target=b.request_approval, args=(approval, 0.3))
        t.start()
        while not b.pending():
            time.sleep(0.01)
        time.sleep(0.05)
        ask = [p for m, p in api.sent if m == "sendMessage"][-1]
        self.assertIn("p|claude:s1", json.dumps(ask["reply_markup"]))
        t.join()
        tg.stop()


class PeekAPITest(unittest.TestCase):
    def test_endpoint_with_colon_key(self):
        b = make_broker()
        b.publish(ev(Kind.INFO, transcript=jsonl(CLAUDE_LINES), silent=True))
        server = DaemonServer(("127.0.0.1", 0), b, "tok")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cfg = config.load()
        cfg["daemon"]["port"] = server.server_address[1]
        c = Client(cfg, token="tok")
        try:
            self.assertEqual(c.call("GET", "/v1/live")["sessions"][0]["key"], "claude:s1")
            lines = c.call("GET", f"/v1/live/{quote('claude:s1', safe='')}/peek?n=2")["lines"]
            self.assertEqual(lines, ["🔧 Edit: /u/app/server.py", "🔧 Bash: pytest -q"])
        finally:
            server.shutdown()
            server.server_close()
