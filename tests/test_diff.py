import os
import subprocess
import tempfile
import threading
import time
import unittest

from agentpager import diff
from agentpager.channels.telegram import TelegramChannel
from agentpager.models import Event, Kind

from .helpers import make_broker
from .test_channels import ME, FakeTelegram, press


def edit_event(cwd, tool, **ti):
    return Event(agent="claude", kind=Kind.APPROVAL, title="t", tool=tool, tool_input=ti, cwd=cwd)


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


class EditDiffTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(f"{self.d}/src")
        with open(f"{self.d}/src/app.py", "w") as f:
            f.write("def hello():\n    return 'hi'\n\nprint(hello())\n")

    def test_edit_applies_to_current_file(self):
        e = edit_event(self.d, "Edit", file_path=f"{self.d}/src/app.py", old_string="return 'hi'",
                       new_string="return 'hello'")
        text = diff.for_approval(e)
        self.assertIn("--- a/src/app.py", text)
        self.assertIn("-    return 'hi'", text)
        self.assertIn("+    return 'hello'", text)
        self.assertIn(" def hello():", text)  # context from the real file
        self.assertEqual(diff.stat(text), "src/app.py +1 −1")

    def test_multiedit_write_and_missing_fragment(self):
        multi = edit_event(self.d, "MultiEdit", file_path="src/app.py", edits=[
            {"old_string": "hello", "new_string": "greet", "replace_all": True},
            {"old_string": "'hi'", "new_string": "'hey'"}])
        self.assertEqual(diff.stat(diff.for_approval(multi)), "src/app.py +3 −3")  # hello ×2 lines, hi ×1
        new = edit_event(self.d, "Write", file_path=f"{self.d}/README.md", content="# App\n\nHello.\n")
        self.assertEqual(diff.stat(diff.for_approval(new)), "README.md +3")
        stale = edit_event(self.d, "Edit", file_path=f"{self.d}/src/app.py", old_string="nope", new_string="x")
        self.assertIn("+x", diff.for_approval(stale))

    def test_patch_passthrough_and_redaction(self):
        patch = "*** Begin Patch\n*** Update File: a.py\n-x = 1\n+API_KEY = 'sk-abcdefghijklmnopqrstuvwxyz'\n"
        text = diff.for_approval(edit_event(self.d, "apply_patch", input=patch))
        self.assertIn("Begin Patch", text)
        self.assertNotIn("sk-abcdefghijklmnop", text)

    def test_non_edit_tools_have_no_diff(self):
        self.assertIsNone(diff.for_approval(edit_event(self.d, "Bash", command="npm test")))


class GitDiffTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        git(self.d, "init", "-q")
        with open(f"{self.d}/a.txt", "w") as f:
            f.write("one\n")
        git(self.d, "add", ".")
        git(self.d, "commit", "-qm", "init")

    def test_commit_shows_staged_changes_and_project_diff(self):
        with open(f"{self.d}/a.txt", "a") as f:
            f.write("two\n")
        with open(f"{self.d}/new.txt", "w") as f:
            f.write("x\n")
        git(self.d, "add", "a.txt")
        e = Event(agent="claude", kind=Kind.APPROVAL, title="t", tool="Bash",
                  tool_input={"command": "git commit -m 'add two'"}, cwd=self.d)
        self.assertEqual(diff.stat(diff.for_approval(e)), "a.txt +1")
        project = diff.for_project(self.d)
        self.assertIn("+two", project)
        self.assertIn("new.txt", project)

    def test_push_without_upstream_shows_recent_commits(self):
        e = Event(agent="claude", kind=Kind.APPROVAL, title="t", tool="Bash",
                  tool_input={"command": "git push origin main"}, cwd=self.d)
        self.assertIn("init", diff.for_approval(e))

    def test_not_a_repo(self):
        self.assertIsNone(diff.for_project(tempfile.mkdtemp()))


class TelegramDiffTest(unittest.TestCase):
    def test_diff_button_short_and_long(self):
        d = tempfile.mkdtemp()
        with open(f"{d}/big.py", "w") as f:
            f.write("".join(f"line {i}\n" for i in range(400)))
        api = FakeTelegram()
        docs = []
        api.send_document = lambda chat, name, data, caption="": docs.append((chat, name, len(data)))
        tg = TelegramChannel(api, [ME])
        b = make_broker(channels=[tg])
        for content, expect_doc in (("tiny\n", False), ("".join(f"new {i}\n" for i in range(400)), True)):
            e = edit_event(d, "Write", file_path=f"{d}/big.py", content=content)
            t = threading.Thread(target=b.request_approval, args=(e, 0.5))
            t.start()
            while not b.pending():
                time.sleep(0.01)
            time.sleep(0.05)
            ask = [p for m, p in api.sent if m == "sendMessage"][-1]
            self.assertIn("📝 big.py", ask["text"])
            self.assertIn(f"d|{e.id}", str(ask["reply_markup"]))
            tg.handle_update(press(f"d|{e.id}"))
            if expect_doc:
                self.assertEqual(docs[-1][:2], (ME, f"agentpager-{e.id}.diff"))
            else:
                self.assertIn("<pre>", [p for m, p in api.sent if m == "sendMessage"][-1]["text"])
            t.join()
        tg.stop()
