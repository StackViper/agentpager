import time
import unittest

from agentpager.models import Decision, Event, Kind

from .helpers import FakeChannel, make_broker


def approval(cmd="npm test", tool="Bash"):
    return Event(agent="claude", kind=Kind.APPROVAL, title="t", tool=tool, tool_input={"command": cmd})


class BrokerTest(unittest.TestCase):
    def test_remote_allow(self):
        ch = FakeChannel(auto="allow")
        b = make_broker(channels=[ch])
        v = b.request_approval(approval(), wait=5)
        self.assertEqual(v.decision, Decision.ALLOW)
        self.assertEqual(v.by, "fake")

    def test_policy_hard_deny_never_reaches_phone_as_question(self):
        ch = FakeChannel(auto="allow")
        b = make_broker(channels=[ch])
        v = b.request_approval(approval("rm -rf / "), wait=5)
        self.assertEqual((v.decision, v.by), (Decision.DENY, "policy"))
        self.assertFalse(ch.asked.is_set())

    def test_auto_allow_tool(self):
        b = make_broker(channels=[FakeChannel()], auto_allow_tools=["Read"])
        self.assertEqual(b.request_approval(approval(tool="Read"), wait=1).decision, Decision.ALLOW)

    def test_at_laptop_defers_instantly(self):
        ch = FakeChannel(auto="allow")
        b = make_broker(away=False, channels=[ch])
        t0 = time.time()
        v = b.request_approval(approval(), wait=5)
        self.assertEqual(v.decision, Decision.DEFER)
        self.assertLess(time.time() - t0, 1)
        self.assertFalse(ch.asked.is_set())

    def test_force_remote_ignores_presence(self):
        b = make_broker(away=False, channels=[FakeChannel(auto="deny")])
        self.assertEqual(b.request_approval(approval(), wait=5, force_remote=True).decision, Decision.DENY)

    def test_no_interactive_channel_defers(self):
        b = make_broker(channels=[])
        self.assertEqual(b.request_approval(approval(), wait=5).decision, Decision.DEFER)

    def test_timeout_never_allows(self):
        b = make_broker(channels=[FakeChannel()], approval_timeout=0.2)
        v = b.request_approval(approval())
        self.assertEqual((v.decision, v.by), (Decision.DEFER, "timeout"))
        b2 = make_broker(channels=[FakeChannel()], approval_timeout=0.2, on_timeout="deny")
        self.assertEqual(b2.request_approval(approval()).decision, Decision.DENY)

    def test_on_timeout_allow_is_rejected(self):
        with self.assertRaises(ValueError):
            make_broker(on_timeout="allow")

    def test_first_answer_wins(self):
        b = make_broker(channels=[FakeChannel()])
        e = approval()
        import threading

        result = {}
        t = threading.Thread(target=lambda: result.update(v=b.request_approval(e, wait=5)))
        t.start()
        while not b.pending():
            time.sleep(0.01)
        self.assertTrue(b.resolve(e.id, "deny", "telegram"))
        self.assertFalse(b.resolve(e.id, "allow", "ntfy"))
        t.join()
        self.assertEqual(result["v"].decision, Decision.DENY)

    def test_escalation_fires_only_when_unanswered(self):
        normal, call = FakeChannel(), FakeChannel(escalation=True)
        b = make_broker(channels=[normal, call], escalate_after=0.1, approval_timeout=0.4)
        b.request_approval(approval())
        self.assertTrue(call.asked.is_set())

        normal2, call2 = FakeChannel(auto="allow"), FakeChannel(escalation=True)
        b2 = make_broker(channels=[normal2, call2], escalate_after=0.3, approval_timeout=2)
        b2.request_approval(approval())
        time.sleep(0.4)
        self.assertFalse(call2.asked.is_set())

    def test_notifications_respect_presence(self):
        phone, local = FakeChannel(), FakeChannel(remote=False)
        b = make_broker(away=False, channels=[phone, local])
        b.publish(Event(agent="claude", kind=Kind.DONE, title="done"))
        b.publish(Event(agent="claude", kind=Kind.DONE, title="task done"), force=True)
        time.sleep(0.1)
        self.assertEqual([c[1].title for c in phone.calls if c[0] == "notify"], ["task done"])
        self.assertEqual(len([c for c in local.calls if c[0] == "notify"]), 2)

    def test_audit_trail(self):
        b = make_broker(channels=[FakeChannel(auto="allow")])
        e = approval()
        b.request_approval(e, wait=5)
        row = b.store.recent(1)[0]
        self.assertEqual((row["id"], row["decision"], row["decided_by"]), (e.id, "allow", "fake"))
