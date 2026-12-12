import threading
import time
import unittest

from agentpager.channels.ntfy import parse_reply, sign
from agentpager.channels.telegram import TelegramChannel
from agentpager.models import Decision, Event, Kind

from .helpers import make_broker

ME, STRANGER = 111, 999


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.n = 0

    def __call__(self, method, **params):
        if method == "getUpdates":
            time.sleep(min(params.get("timeout", 0), 0.2))  # behave like a long poll
            return []
        self.sent.append((method, params))
        self.n += 1
        return {"message_id": self.n}


class FakeRunner:
    def __init__(self):
        self.submitted = []

    def submit(self, agent, project, prompt, requested_by=""):
        self.submitted.append((agent, project, prompt, requested_by))
        return type("T", (), {"id": "t1"})()

    def list(self):
        return []

    def cancel(self, _):
        return False


def msg(text, user=ME):
    return {"update_id": 1, "message": {"from": {"id": user}, "chat": {"id": user}, "text": text}}


def press(data, user=ME):
    return {"update_id": 2, "callback_query": {"id": "cb", "from": {"id": user}, "data": data}}


class NtfyTest(unittest.TestCase):
    def test_signature_binds_decision_to_event(self):
        key = b"k"
        good = f"abc allow {sign(key, 'abc', 'allow')}"
        self.assertEqual(parse_reply(key, good), ("abc", Decision.ALLOW))
        forged = f"abc allow {sign(key, 'abc', 'deny')}"
        self.assertIsNone(parse_reply(key, forged))
        self.assertIsNone(parse_reply(key, f"xyz allow {sign(key, 'abc', 'allow')}"))
        self.assertIsNone(parse_reply(b"other", good))


class TelegramTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeTelegram()
        self.tg = TelegramChannel(self.api, [ME], projects={"app": "/tmp"}, default_agent="claude")
        self.broker = make_broker(channels=[self.tg])
        self.broker.runner = FakeRunner()

    def tearDown(self):
        self.tg.stop()

    def test_button_resolves_pending_approval(self):
        e = Event(agent="claude", kind=Kind.APPROVAL, title="t", tool="Bash", tool_input={"command": "ls"})
        out = {}
        t = threading.Thread(target=lambda: out.update(v=self.broker.request_approval(e, wait=5)))
        t.start()
        while not self.broker.pending():
            time.sleep(0.01)
        self.tg.handle_update(press(f"a|{e.id}|allow", user=STRANGER))  # ignored
        self.assertTrue(self.broker.pending())
        self.tg.handle_update(press(f"a|{e.id}|allow"))
        t.join(3)
        self.assertEqual(out["v"].decision, Decision.ALLOW)

    def test_strangers_are_ignored(self):
        self.tg.handle_update(msg("/status", user=STRANGER))
        self.assertFalse([s for s in self.api.sent if s[0] == "sendMessage"])

    def test_run_needs_confirmation_and_allowlisted_project(self):
        self.tg.handle_update(msg("/run nope fix it"))
        self.assertIn("Unknown project", self.api.sent[-1][1]["text"])
        self.tg.handle_update(msg("/run app @codex add a health endpoint"))
        markup = self.api.sent[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertEqual(self.broker.runner.submitted, [])  # nothing runs before the tap
        self.tg.handle_update(press(markup))
        self.assertEqual(self.broker.runner.submitted, [("codex", "app", "add a health endpoint", "telegram")])
        self.tg.handle_update(press(markup))  # replaying the button does nothing
        self.assertEqual(len(self.broker.runner.submitted), 1)

    def test_plain_text_uses_single_default_project(self):
        self.tg.handle_update(msg("write the README"))
        self.assertIn("Run <b>claude</b> in <b>app</b>", self.api.sent[-1][1]["text"])

    def test_presence_commands(self):
        self.tg.handle_update(msg("/home"))
        self.assertFalse(self.broker.presence.is_away())
        self.tg.handle_update(msg("/away"))
        self.assertTrue(self.broker.presence.is_away())


class TelegramVoiceNoteTest(unittest.TestCase):
    def test_voice_note_becomes_confirmable_draft(self):
        api = FakeTelegram()
        api.download = lambda file_id: b"OggS..."
        heard = []
        tg = TelegramChannel(api, [ME], projects={"app": "/tmp"},
                             transcribe=lambda audio, name: heard.append(audio) or "add dark mode")
        b = make_broker(channels=[tg])
        b.runner = FakeRunner()
        tg.handle_update({"update_id": 5, "message": {"from": {"id": ME}, "chat": {"id": ME},
                                                      "voice": {"file_id": "F1", "duration": 3}}})
        tg.stop()
        self.assertEqual(heard, [b"OggS..."])
        texts = [p.get("text", "") for m, p in api.sent if m == "sendMessage"]
        self.assertIn("add dark mode", texts[0])
        self.assertIn("Run <b>claude</b> in <b>app</b>", texts[-1])
        self.assertEqual(b.runner.submitted, [])  # still needs the confirm tap
