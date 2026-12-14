import tempfile
import time
import unittest

from agentpager import runners
from agentpager.channels.telegram import TelegramChannel
from agentpager.models import Kind
from agentpager.nightshift import NightShift
from agentpager.scheduler import Scheduler, due

from .helpers import FakeChannel, make_broker
from .test_channels import ME, FakeTelegram, msg, press


def at(day, hh, mm):
    return time.struct_time((2026, 12, day, hh, mm, 0, 0, 340 + day, 0))


class SchedulerTest(unittest.TestCase):
    def test_due(self):
        self.assertFalse(due("01:00", "", at(14, 0, 59)))
        self.assertTrue(due("01:00", "", at(14, 1, 0)))
        self.assertTrue(due("01:00", "2026-12-13", at(14, 9, 0)))   # missed while the daemon was down
        self.assertFalse(due("01:00", "2026-12-14", at(14, 23, 0)))  # already ran today
        self.assertFalse(due("", "", at(14, 9, 0)))

    def test_runs_once_per_day_and_persists(self):
        b = make_broker()
        now = [at(14, 9, 0)]
        calls = []
        s = Scheduler(b.store, clock=lambda: now[0])
        s.daily("digest", "09:00", lambda: calls.append(1))
        s.tick()
        s.tick()
        self.assertEqual(len(calls), 1)
        s2 = Scheduler(b.store, clock=lambda: now[0])  # "restart"
        s2.daily("digest", "09:00", lambda: calls.append(1))
        s2.tick()
        self.assertEqual(len(calls), 1)
        now[0] = at(15, 9, 5)
        s2.tick()
        self.assertEqual(len(calls), 2)


class NightShiftTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(runners.HEADLESS)
        runners.HEADLESS["ok"] = ["sh", "-c", 'echo "did: $0"', "{prompt}"]
        runners.HEADLESS["bad"] = ["sh", "-c", 'echo "broke on: $0"; exit 3', "{prompt}"]
        self.phone = FakeChannel()
        self.b = make_broker(away=False, channels=[self.phone])
        self.proj = tempfile.mkdtemp()
        self.b.runner = runners.TaskRunner(self.b, self.b.store, {"app": self.proj}, max_concurrent=1,
                                           logs_dir=self.proj)
        self.ns = NightShift(self.b, self.b.store, self.b.runner, default_agent="ok", task_wait=10)

    def tearDown(self):
        runners.HEADLESS.clear()
        runners.HEADLESS.update(self._saved)

    def _wait_summary(self):
        for _ in range(200):
            s = [c[1] for c in self.phone.calls if c[0] == "notify" and c[1].agent == "nightshift"]
            if s:
                return s[0]
            time.sleep(0.05)
        self.fail("no night-shift summary")

    def test_runs_queue_sequentially_and_reports(self):
        self.ns.add("app", "write docs")
        self.ns.add("app", "fix tests", agent="bad")
        self.ns.add("app", "bump deps")
        self.assertTrue(self.ns.start(by="test"))
        self.assertFalse(self.ns.start(by="test"))  # already running
        summary = self._wait_summary()
        self.assertEqual(summary.kind, Kind.ERROR)
        self.assertIn("2/3 succeeded", summary.title)
        self.assertIn("✅ app · ok: write docs", summary.body)
        self.assertIn("❌ app · bad: fix tests", summary.body)
        self.assertEqual([i["status"] for i in self.ns.list()], ["done", "failed", "done"])
        self.assertIn("did: write docs", self.ns.list()[0]["note"])

    def test_validation_and_restart_recovery(self):
        with self.assertRaises(ValueError):
            self.ns.add("nope", "x")
        with self.assertRaises(ValueError):
            self.ns.add("app", "x", agent="not-an-agent")
        item = self.ns.add("app", "long job")
        item["status"] = "running"
        self.b.store.save_queue_item(item)
        restarted = NightShift(self.b, self.b.store, self.b.runner, default_agent="ok")
        self.assertEqual(restarted.list()[0]["status"], "failed")
        self.assertFalse(restarted.start())  # nothing queued

    def test_telegram_queue_flow(self):
        api = FakeTelegram()
        tg = TelegramChannel(api, [ME], projects={"app": self.proj}, default_agent="ok")
        self.b.add_channel(tg)
        tg.start(self.b)
        self.b.nightshift = self.ns
        tg.handle_update(msg("/queue app write the changelog"))
        button = api.sent[-1][1]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "🌙 Queue it")
        self.assertEqual(self.ns.list(), [])  # nothing queued before the tap
        tg.handle_update(press(button["callback_data"]))
        self.assertEqual([i["prompt"] for i in self.ns.list()], ["write the changelog"])
        tg.handle_update(msg("/queue"))
        self.assertIn("⏳", api.sent[-1][1]["text"])
        tg.handle_update(press("q|run"))
        self.assertIn("1/1 succeeded", self._wait_summary().title)
        tg.stop()
