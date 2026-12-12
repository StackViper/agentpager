import json
import os
import tempfile
import unittest

from agentpager.adapters import get_adapter
from agentpager.models import Decision, Kind, Verdict

ALLOW, DENY, DEFER = (Verdict(Decision.ALLOW, by="telegram"), Verdict(Decision.DENY, "nope", "telegram"),
                      Verdict(Decision.DEFER))

CLAUDE_PERM = {
    "session_id": "s1", "transcript_path": "/tmp/t.jsonl", "cwd": "/Users/me/app", "permission_mode": "default",
    "hook_event_name": "PermissionRequest", "tool_name": "Bash",
    "tool_input": {"command": "npm install", "description": "Install deps"},
}


class ClaudeTest(unittest.TestCase):
    a = get_adapter("claude")

    def test_permission_request(self):
        p = self.a.parse("", CLAUDE_PERM)
        self.assertTrue(p.needs_decision)
        self.assertEqual((p.event.kind, p.event.tool, p.event.command_text(), p.event.project),
                         (Kind.APPROVAL, "Bash", "npm install", "app"))

    def test_render(self):
        allow = json.loads(self.a.render("", CLAUDE_PERM, ALLOW).stdout)
        self.assertEqual(allow, {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                        "decision": {"behavior": "allow"}}})
        deny = json.loads(self.a.render("", CLAUDE_PERM, DENY).stdout)["hookSpecificOutput"]["decision"]
        self.assertEqual(deny["behavior"], "deny")
        self.assertIn("nope", deny["message"])
        self.assertEqual(self.a.render("", CLAUDE_PERM, DEFER).stdout, "")
        self.assertEqual(self.a.render("", CLAUDE_PERM, None).stdout, "")  # daemon down → normal prompt

    def test_stop_and_notification(self):
        p = self.a.parse("", {"hook_event_name": "Stop", "stop_hook_active": False,
                              "last_assistant_message": "All tests pass."})
        self.assertEqual((p.event.kind, p.event.body), (Kind.DONE, "All tests pass."))
        self.assertIsNone(self.a.parse("", {"hook_event_name": "Stop", "stop_hook_active": True}).event)
        self.assertIsNone(self.a.parse("", {"hook_event_name": "Notification",
                                            "notification_type": "permission_prompt"}).event)
        n = self.a.parse("", {"hook_event_name": "Notification", "notification_type": "agent_needs_input",
                              "message": "Which DB?"})
        self.assertEqual((n.event.kind, n.event.body), (Kind.IDLE, "Which DB?"))

    def test_install_is_idempotent_and_preserves_user_hooks(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            mine = {"type": "command", "command": "afplay /System/Library/Sounds/Glass.aiff"}
            json.dump({"model": "opus", "hooks": {"Stop": [{"hooks": [mine]}]}}, open(path, "w"))
            cmd = "/usr/local/bin/agentpager hook claude"
            self.assertIn("dry run", self.a.install(cmd, 300, path))
            self.assertNotIn("agentpager", open(path).read())  # dry run wrote nothing
            self.a.install(cmd, 300, path, apply=True)
            self.a.install(cmd, 300, path, apply=True)  # twice → still one copy
            s = json.load(open(path))
            self.assertEqual(s["model"], "opus")
            stop_cmds = [h["command"] for g in s["hooks"]["Stop"] for h in g["hooks"]]
            self.assertEqual(stop_cmds, [mine["command"], cmd])
            self.assertEqual(s["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"], 360)
            self.assertTrue(any(f.startswith("settings.json.agentpager-backup") for f in os.listdir(d)))
            self.a.uninstall(path, apply=True)
            s = json.load(open(path))
            self.assertEqual(s["hooks"], {"Stop": [{"hooks": [mine]}]})


class CodexTest(unittest.TestCase):
    a = get_adapter("codex")

    def test_notify_argv_payload(self):
        p = self.a.parse("", {"type": "agent-turn-complete", "thread-id": "t1", "cwd": "/x/api",
                              "last-assistant-message": "Refactor done"})
        self.assertEqual((p.event.agent, p.event.kind, p.event.body), ("codex", Kind.DONE, "Refactor done"))

    def test_permission_request_hook(self):
        p = self.a.parse("", {**CLAUDE_PERM})
        self.assertEqual((p.event.agent, p.event.title), ("codex", "Codex wants to use Bash"))
        self.assertEqual(json.loads(self.a.render("", CLAUDE_PERM, ALLOW).stdout)["hookSpecificOutput"]
                         ["decision"]["behavior"], "allow")


class GeminiTest(unittest.TestCase):
    a = get_adapter("gemini")

    def test_before_tool(self):
        payload = {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command",
                   "tool_input": {"command": "rm -rf build"}, "cwd": "/p"}
        p = self.a.parse("", payload)
        self.assertEqual(p.event.command_text(), "rm -rf build")
        self.assertEqual(json.loads(self.a.render("", payload, DENY).stdout)["decision"], "deny")
        self.assertEqual(self.a.render("", payload, DEFER).stdout, "")

    def test_after_agent(self):
        p = self.a.parse("", {"hook_event_name": "AfterAgent", "prompt_response": "Done!"})
        self.assertEqual((p.event.kind, p.event.body), (Kind.DONE, "Done!"))


class CursorTest(unittest.TestCase):
    a = get_adapter("cursor")

    def test_shell_and_no_decision_is_ask(self):
        payload = {"hook_event_name": "beforeShellExecution", "command": "git push", "cwd": "/repo"}
        p = self.a.parse("", payload)
        self.assertEqual(p.event.command_text(), "git push")
        # Cursor blocks on empty/invalid JSON, so "no decision" must be an explicit "ask".
        self.assertEqual(json.loads(self.a.render("", payload, None).stdout), {"permission": "ask"})
        self.assertEqual(json.loads(self.a.render("", payload, ALLOW).stdout), {"permission": "allow"})
        self.assertEqual(json.loads(self.a.render("", payload, DENY).stdout)["permission"], "deny")


class CopilotTest(unittest.TestCase):
    a = get_adapter("copilot")

    def test_tool_args_string(self):
        payload = {"sessionId": "s", "cwd": "/r", "toolName": "bash", "toolArgs": '{"command": "make deploy"}'}
        p = self.a.parse("permissionRequest", payload)
        self.assertEqual(p.event.command_text(), "make deploy")
        self.assertEqual(json.loads(self.a.render("permissionRequest", payload, ALLOW).stdout), {"behavior": "allow"})


class AiderTest(unittest.TestCase):
    def test_never_reads_stdin_and_installs_conf(self):
        a = get_adapter("aider")
        self.assertFalse(a.reads_stdin)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".aider.conf.yml")
            open(path, "w").write("model: sonnet\n")
            a.install("/bin/agentpager hook aider", 300, path, apply=True)
            a.install("/bin/agentpager hook aider", 300, path, apply=True)
            text = open(path).read()
            self.assertEqual(text.count("notifications-command"), 1)
            self.assertIn("model: sonnet", text)


class OpenCodeTest(unittest.TestCase):
    def test_plugin_renders(self):
        from .helpers import temp_home

        temp_home()
        js = get_adapter("opencode").render_plugin(300)
        self.assertIn('"wait": 300', js)
        self.assertIn("permission.asked", js)
        self.assertNotIn("__CONFIG__", js)


class GrokTest(unittest.TestCase):
    a = get_adapter("grok")
    BASH = {"hook_event_name": "PreToolUse", "hookEventName": "pre_tool_use", "sessionId": "g1", "cwd": "/r",
            "toolName": "run_terminal_command", "toolInput": {"command": "make deploy"}}

    def test_gate_semantics(self):
        p = self.a.parse("", self.BASH)
        self.assertEqual((p.needs_decision, p.event.command_text()), (True, "make deploy"))
        # No hook output can grant in grok: allow == no objection (always-approve mode runs it).
        self.assertEqual(self.a.render("", self.BASH, ALLOW).stdout, "")
        self.assertEqual(json.loads(self.a.render("", self.BASH, DENY).stdout)["decision"], "deny")
        # At the laptop, timeout, or daemon down → force grok's own prompt.
        self.assertEqual(json.loads(self.a.render("", self.BASH, DEFER).stdout), {"decision": "ask"})
        self.assertEqual(json.loads(self.a.render("", self.BASH, None).stdout), {"decision": "ask"})

    def test_read_only_tools_pass_through(self):
        read = {**self.BASH, "toolName": "read_file"}
        self.assertIsNone(self.a.parse("", read).event)
        self.assertEqual(self.a.render("", read, None).stdout, "")

    def test_stop_only_on_end_turn(self):
        stop = {"hook_event_name": "Stop", "reason": "end_turn", "lastAssistantMessage": "Shipped."}
        self.assertEqual(self.a.parse("", stop).event.body, "Shipped.")
        self.assertIsNone(self.a.parse("", {**stop, "reason": "shutdown"}).event)

    def test_claude_hooks_ignore_grok_invocations(self):
        import io

        from agentpager import hook

        os.environ["GROK_HOOK_EVENT"] = "stop"
        try:
            out = hook.run("claude", [], io.StringIO(json.dumps({"hook_event_name": "Stop"})))
        finally:
            del os.environ["GROK_HOOK_EVENT"]
        self.assertEqual(out.stdout, "")

    def test_install_sets_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "agentpager.json")
            self.a.install("/bin/agentpager hook grok", 300, path, apply=True)
            pre = json.load(open(path))["hooks"]["PreToolUse"][0]
            self.assertEqual(pre["matcher"], ".*")
            self.assertEqual(pre["hooks"][0]["failClosed"], True)
            self.assertEqual(pre["hooks"][0]["timeout"], 360)
