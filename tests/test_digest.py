import os
import subprocess
import tempfile
import time
import unittest

from agentpager import digest
from agentpager.channels.telegram import TelegramChannel
from agentpager.models import Decision, Event, Kind, Task, Verdict

from .helpers import FakeChannel, make_broker
from .test_channels import ME, FakeTelegram, msg


def approval(store, by, decision="allow"):
    e = Event(agent="claude", kind=Kind.APPROVAL, title="t", tool="Bash", tool_input={"command": "x"})
    store.add_event(e)
    store.add_decision(e.id, Verdict(Decision(decision), "", by))


class DigestTest(unittest.TestCase):
    def test_full_report(self):
        b = make_broker()
        repo = tempfile.mkdtemp()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
        with open(f"{repo}/a.py", "w") as f:
            f.write("a\nb\nc\n")
        subprocess.run(["git", "-C", repo, "add", "."], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-qm", "x"], check=True, env=env)
        since = time.time() - 60
        now = time.time()
        b.store.upsert_task(Task(agent="claude", project="app", prompt="add /health", status="done",
                                 created=now - 30, finished=now, summary="Added it\n\n(cost $0.40)"))
        b.store.upsert_task(Task(agent="codex", project="api", prompt="fix flaky test", status="failed",
                                 created=now - 20, summary="exit 1"))
        for by in ("telegram", "telegram", "rule", "risk", "timeout"):
            approval(b.store, by)
        approval(b.store, "policy", "deny")
        b.store.add_event(Event(agent="claude", kind=Kind.DONE, title="Claude finished"))
        b.store.add_event(Event(agent="claude", kind=Kind.DONE, title="claude done task 0a1b2c3d4e"))
        b.store.add_event(Event(agent="gemini", kind=Kind.ERROR, title="boom"))
        title, body, happened = digest.build(b.store, {"app": repo}, since)
        self.assertTrue(happened)
        self.assertIn("🚀 Tasks: 1 done · 1 failed · $0.40", body)
        self.assertIn("✅ app · claude: add /health (0 min)", body)
        self.assertIn("🔐 Approvals: 6 — 2 by you · 1 by your rules · 1 auto (low risk) · 1 timed out · "
                      "1 blocked by policy · 1 denied", body)
        self.assertIn("🤖 Turns finished: claude 1", body)  # the task's own done event isn't double-counted
        self.assertIn("⚠️ Errors: 1", body)
        self.assertIn("💾 Code: app 1 commit +3 −0", body)

    def test_quiet_and_marker(self):
        phone = FakeChannel()
        b = make_broker(away=False, channels=[phone])
        title, body = b.report(mark_sent=True, send_empty=False)
        self.assertIn("quiet", body)
        time.sleep(0.05)
        self.assertEqual([c for c in phone.calls if c[0] == "notify"], [])  # quiet days stay quiet
        approval(b.store, "telegram")
        b.report(mark_sent=True, send_empty=False)
        time.sleep(0.05)
        sent = [c[1] for c in phone.calls if c[0] == "notify"]
        self.assertEqual(sent[0].title, "☀️ Morning report")  # forced through even while "at the laptop"
        self.assertIn("quiet", b.report()[1])  # marker moved: nothing new since

    def test_telegram_report(self):
        api = FakeTelegram()
        tg = TelegramChannel(api, [ME])
        b = make_broker(channels=[tg])
        approval(b.store, "ntfy")
        tg.handle_update(msg("/report"))
        self.assertIn("1 by you", api.sent[-1][1]["text"])
        tg.stop()
