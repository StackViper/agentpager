import json
import time
import tomllib
import unittest

from agentpager import config, runners
from agentpager.models import Kind
from agentpager.redact import redact
from agentpager.wrap import detect_prompt, screen_text

from .helpers import FakeChannel, make_broker


class WrapDetectTest(unittest.TestCase):
    def test_yes_no_prompt(self):
        q, yes, no = detect_prompt("Applied edit to app.py\nRun shell command? (Y)es/(N)o [Yes]:")
        self.assertEqual((yes, no), ("y\r", "n\r"))

    def test_numbered_menu(self):
        screen = screen_text(
            "\x1b[1mBash command\x1b[0m\n  rm -rf dist\n Do you want to proceed?\n"
            " ❯ 1. Yes\n   2. Yes, and don't ask again for rm commands\n   3. No, and tell Claude what to do\n")
        q, yes, no = detect_prompt(screen)
        self.assertEqual((yes, no), ("1", "3"))
        self.assertIn("rm -rf dist", q)

    def test_plain_output_is_not_a_prompt(self):
        self.assertIsNone(detect_prompt("Compiled 42 files\n1. Install deps\n2. Run tests\nDone."))


class ConfigTest(unittest.TestCase):
    def test_toml_roundtrip(self):
        cfg = config._merge(config.DEFAULTS, {"projects": {"my app": "~/code/app"}})
        self.assertEqual(tomllib.loads(config.dumps(cfg)), cfg)


class RedactTest(unittest.TestCase):
    def test_masks_secrets(self):
        s = redact("export OPENAI_API_KEY=sk-abcdefghijklmnopqrstuv && curl -H 'token: ghp_" + "a" * 30 + "'")
        self.assertNotIn("sk-abcdefghijklmnop", s)
        self.assertNotIn("ghp_aaaa", s)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(runners.HEADLESS)
        runners.HEADLESS["fake"] = ["sh", "-c", 'echo "working on: $0"; echo all good', "{prompt}"]
        runners.HEADLESS["slow"] = ["sleep", "30"]

    def tearDown(self):
        runners.HEADLESS.clear()
        runners.HEADLESS.update(self._saved)

    def _runner(self, phone, **kw):
        import tempfile

        b = make_broker(away=False, channels=[phone])
        proj = tempfile.mkdtemp()
        return runners.TaskRunner(b, b.store, {"app": proj}, logs_dir=proj, **kw)

    def _wait(self, phone, n=1):
        for _ in range(100):
            if len([c for c in phone.calls if c[0] == "notify"]) >= n:
                return
            time.sleep(0.05)
        self.fail("no notification")

    def test_task_completes_and_notifies_even_when_present(self):
        phone = FakeChannel()
        r = self._runner(phone)
        r.submit("fake", "app", "add tests")
        self._wait(phone)
        e = phone.calls[-1][1]
        self.assertEqual(e.kind, Kind.DONE)
        self.assertIn("working on: add tests", e.body)

    def test_guards(self):
        r = self._runner(FakeChannel(), max_concurrent=1)
        with self.assertRaises(ValueError):
            r.submit("fake", "../etc", "x")
        with self.assertRaises(ValueError):
            r.submit("nope", "app", "x")
        t = r.submit("slow", "app", "x")
        with self.assertRaises(ValueError):
            r.submit("fake", "app", "x")  # concurrency limit
        self.assertTrue(r.cancel(t.id))

    def test_claude_summary_uses_result_field(self):
        out = '{"type":"result","result":"Added 3 tests","session_id":"s","total_cost_usd":0.12}'
        self.assertEqual(runners.summarize("claude", out), "Added 3 tests\n\n(cost $0.12)")


class OpenCodeServerTest(unittest.TestCase):
    def test_drives_session_and_returns_text(self):
        from agentpager.runners import OpenCodeServer

        calls = []

        class Resp:
            def __init__(self, body):
                self.body = json.dumps(body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def read(self):
                return self.body

        def opener(req, timeout):
            calls.append((req.get_method(), req.full_url.split(":", 2)[2].split("/", 1)[1], req.headers))
            path = req.full_url
            if path.endswith("/session") and req.get_method() == "GET":
                return Resp([])
            if path.endswith("/session"):
                return Resp({"id": "ses_1"})
            return Resp({"info": {"cost": 0.03}, "parts": [{"type": "reasoning", "text": "hmm"},
                                                           {"type": "text", "text": "Added /health"}]})

        srv = OpenCodeServer.__new__(OpenCodeServer)
        srv.port, srv._open, srv._auth = 4999, opener, "Basic x"
        srv.proc = type("P", (), {"poll": lambda self: None})()
        rc, text = srv.run("add a health endpoint", 60)
        self.assertEqual(rc, 0)
        self.assertEqual(text, "Added /health\n\n(cost $0.03)")
        self.assertEqual([c[1] for c in calls], ["session", "session", "session/ses_1/message"])
        self.assertTrue(all(c[2].get("Authorization") == "Basic x" for c in calls))
