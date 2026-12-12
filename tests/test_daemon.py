"""End-to-end over real HTTP: hook process → daemon → phone channel → decision → agent output."""

import io
import json
import threading
import time
import unittest

from agentpager import config, hook
from agentpager.client import Client, DaemonError
from agentpager.daemon import DaemonServer
from agentpager.runners import TaskRunner

from .helpers import FakeChannel, make_broker
from .test_adapters import CLAUDE_PERM


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self.phone = FakeChannel()
        self.broker = make_broker(channels=[self.phone], approval_timeout=5)
        self.broker.runner = TaskRunner(self.broker, self.broker.store, {}, logs_dir=config.home())
        self.server = DaemonServer(("127.0.0.1", 0), self.broker, "s3cret")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        port = self.server.server_address[1]
        cfg = config.load()
        cfg["daemon"].update(port=port, approval_timeout=5)
        self.client = Client(cfg, token="s3cret")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_auth_required(self):
        with self.assertRaises(DaemonError):
            Client(self.client_cfg(), token="wrong").call("GET", "/v1/status")

    def client_cfg(self):
        cfg = config.load()
        cfg["daemon"]["port"] = self.server.server_address[1]
        return cfg

    def test_claude_hook_round_trip(self):
        result = {}

        def run_hook():
            out = hook.run("claude", [], io.StringIO(json.dumps(CLAUDE_PERM)), client=self.client)
            result["out"] = out

        t = threading.Thread(target=run_hook)
        t.start()
        self.assertTrue(self.phone.asked.wait(3), "phone was never asked")
        pending = self.client.call("GET", "/v1/status")["pending"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["tool_input"]["command"], "npm install")
        t0 = time.time()
        self.client.call("POST", f"/v1/approvals/{pending[0]['id']}", {"decision": "allow", "by": "test"})
        t.join(5)
        self.assertLess(time.time() - t0, 1)
        decision = json.loads(result["out"].stdout)["hookSpecificOutput"]["decision"]
        self.assertEqual(decision, {"behavior": "allow"})

    def test_hook_with_daemon_down_is_silent(self):
        cfg = config.load()
        cfg["daemon"]["port"] = 1  # nothing listens here
        out = hook.run("claude", [], io.StringIO(json.dumps(CLAUDE_PERM)), client=Client(cfg, token="x"))
        self.assertEqual((out.stdout, out.exit_code), ("", 0))

    def test_hook_with_garbage_input_is_silent(self):
        out = hook.run("claude", [], io.StringIO("not json"), client=self.client)
        self.assertEqual((out.stdout, out.exit_code), ("", 0))

    def test_sessions_inbox(self):
        sid = self.client.call("POST", "/v1/sessions", {"name": "aider", "agent": "aider", "cwd": "/x"})["id"]
        self.client.call("POST", f"/v1/sessions/{sid}/say", {"text": "add tests"})
        msgs = self.client.call("GET", f"/v1/sessions/{sid}/inbox?wait=1")["messages"]
        self.assertEqual(msgs, ["add tests"])
