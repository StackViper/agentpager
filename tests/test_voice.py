import time
import unittest

from agentpager.channels.voice import VoiceChannel, in_quiet_hours, spoken_action
from agentpager.models import Decision, Event, Kind

from .helpers import FakeChannel, make_broker
from .test_channels import FakeRunner


class FakeVoice:
    supports_inbound = False

    def __init__(self, outcome=None, after=0.0):
        self.calls = []
        self._outcome = outcome
        self._ready_at = None
        self.after = after

    def call_for_approval(self, to, variables):
        self.calls.append((to, variables))
        self._ready_at = time.time() + self.after
        return f"conv{len(self.calls)}"

    def outcome(self, cid):
        if self._ready_at is None or time.time() < self._ready_at:
            return None
        return self._outcome


def at(hh, mm):
    return time.struct_time((2026, 12, 12, hh, mm, 0, 5, 346, 0))


class QuietHoursTest(unittest.TestCase):
    def test_wraps_midnight(self):
        self.assertTrue(in_quiet_hours("23:00-07:00", at(23, 30)))
        self.assertTrue(in_quiet_hours("23:00-07:00", at(6, 59)))
        self.assertFalse(in_quiet_hours("23:00-07:00", at(7, 0)))
        self.assertFalse(in_quiet_hours("", at(3, 0)))
        self.assertTrue(in_quiet_hours("13:00-14:00", at(13, 15)))


class VoiceEscalationTest(unittest.TestCase):
    def _approval(self, cmd="npm publish"):
        return Event(agent="claude", kind=Kind.APPROVAL, title="t", tool="Bash", tool_input={"command": cmd},
                     cwd="/Users/me/app")

    def test_unanswered_push_escalates_to_call_and_voice_answer_resolves(self):
        provider = FakeVoice(outcome={"decision": "allow"}, after=0.1)
        voice = VoiceChannel(provider, "+15550001111", poll_interval=0.05)
        b = make_broker(channels=[FakeChannel(), voice], escalate_after=0.1, approval_timeout=5)
        v = b.request_approval(self._approval())
        self.assertEqual((v.decision, v.by), (Decision.ALLOW, "voice"))
        to, variables = provider.calls[0]
        self.assertEqual(to, "+15550001111")
        self.assertEqual(variables["project"], "app")
        self.assertIn("npm publish", variables["action"])

    def test_unclear_answer_does_not_decide(self):
        voice = VoiceChannel(FakeVoice(outcome={"decision": "unclear"}), "+1555", poll_interval=0.05)
        b = make_broker(channels=[FakeChannel(), voice], escalate_after=0.05, approval_timeout=0.6)
        self.assertEqual(b.request_approval(self._approval()).by, "timeout")

    def test_quiet_hours_and_call_cap(self):
        p = FakeVoice()
        voice = VoiceChannel(p, "+1555", quiet_hours="00:00-23:59", poll_interval=0.05)
        voice.broker = make_broker()
        voice.ask(self._approval())
        self.assertEqual(p.calls, [])
        p2 = FakeVoice()
        capped = VoiceChannel(p2, "+1555", max_calls_per_hour=2, poll_interval=0.05)
        capped.broker = make_broker()
        for _ in range(4):
            capped.ask(self._approval())
        self.assertEqual(len(p2.calls), 2)

    def test_spoken_action_redacts(self):
        e = self._approval("curl -H 'Authorization: token=sk-abcdefghijklmnopqrstuvwxyz' api")
        self.assertNotIn("sk-abcdefghij", spoken_action(e))


class VoiceInboundTest(unittest.TestCase):
    def setUp(self):
        self.phone = FakeChannel()
        self.b = make_broker(channels=[self.phone])
        self.b.runner = FakeRunner()
        self.voice = VoiceChannel(FakeVoice(), "+91 98765 43210", pin="4821", default_agent="claude")
        self.voice.broker = self.b
        self.ok = {"id": "c1", "caller": "+919876543210", "pin": "4821", "project": "app", "agent": "",
                   "task": "add a health endpoint", "confirmed": True}

    def test_valid_call_starts_task(self):
        self.assertTrue(self.voice.handle_inbound(self.ok).startswith("started"))
        self.assertEqual(self.b.runner.submitted, [("claude", "app", "add a health endpoint", "voice")])

    def test_guards(self):
        for patch, why in (({"caller": "+15550009999"}, "not allow-listed"), ({"pin": "0000"}, "PIN"),
                           ({"confirmed": False}, "confirm"), ({"task": " "}, "no task")):
            self.assertIn(why, self.voice.handle_inbound({**self.ok, **patch}))
        self.assertEqual(self.b.runner.submitted, [])

    def test_no_pin_configured_rejects_everything(self):
        self.voice.pin = ""
        self.assertIn("PIN", self.voice.handle_inbound(self.ok))


if __name__ == "__main__":
    unittest.main()
