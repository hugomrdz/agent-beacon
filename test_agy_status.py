"""Exercise Antigravity's documented event formats without running its CLI."""

import contextlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agy_status as agy


class AgyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.root = home / "a project with 'quotes'"
        self.root.mkdir()
        self.local = self.root / ".local"
        self.state = self.local / "agy"
        paths = patch.multiple(agy, ROOT=self.root, LOCAL=self.local, STATE=self.state)
        paths.start()
        self.addCleanup(paths.stop)
        user = patch.object(Path, "home", return_value=home)
        user.start()
        self.addCleanup(user.stop)
        self.settings = home / ".gemini/antigravity-cli/settings.json"
        self.hooks = home / ".gemini/config/hooks.json"
        self.settings.parent.mkdir(parents=True)
        self.hooks.parent.mkdir(parents=True)
        self.source = agy.Agy()
        self.addCleanup(self.source.close)

    def test_install_preserves_existing_settings_and_uninstalls_cleanly(self):
        self.settings.write_text('{"other":1}')
        self.hooks.write_text('{"custom":{"enabled":false}}')
        self.assertEqual(self.source.sample(), ({}, "not configured"))
        agy.install()
        agy.install()
        self.assertEqual(len(list(self.local.glob("agy-backup-*"))), 1)
        backup = next(self.local.glob("agy-backup-*"))
        self.assertEqual((backup / "settings.json").read_text(), '{"other":1}')
        self.assertEqual((backup / "hooks.json").read_text(), '{"custom":{"enabled":false}}')
        status = json.loads(self.settings.read_bytes())["statusLine"]
        self.assertTrue(status["stack_with_default"])
        self.assertEqual(shlex.split(status["command"])[-2:], [str(self.root / "agy_status.py"), "status"])
        hooks = json.loads(self.hooks.read_bytes())
        self.assertEqual(hooks[agy.GROUP]["PreToolUse"][0]["matcher"], "^ask_question$")
        self.assertEqual(self.source.sample(), ({}, "live"))
        hooks["later"] = {}
        self.hooks.write_text(json.dumps(hooks))
        agy.uninstall()
        agy.uninstall()
        self.assertEqual(json.loads(self.settings.read_bytes()), {"other": 1})
        self.assertEqual(json.loads(self.hooks.read_bytes()), {"custom": {"enabled": False}, "later": {}})
        self.assertEqual(self.source.sample(), ({}, "not configured"))

    def test_conflicts_never_replace_other_customizations(self):
        self.settings.write_text('{"statusLine":{"command":"my-status"}}')
        with self.assertRaises(ValueError):
            agy.install()
        self.assertFalse(self.hooks.exists())
        self.settings.write_text("{}")
        self.hooks.write_text(json.dumps({agy.GROUP: {"enabled": False}}))
        with self.assertRaises(ValueError):
            agy.install()
        self.assertEqual(self.settings.read_text(), "{}")
        agy.install(questions=False)
        self.settings.write_text('{"statusLine":{"command":"changed"}}')
        agy.uninstall()
        self.assertEqual(self.settings.read_text(), '{"statusLine":{"command":"changed"}}')
        self.assertEqual(json.loads(self.hooks.read_text()), {agy.GROUP: {"enabled": False}})

    def event(self, mode, data):
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(output):
            agy.main(mode)
        return output.getvalue().strip()

    def report(self, **extra):
        data = {"conversation_id": "abc", "conversation_title": "Title", "cwd": "/project",
                "agent_state": "working", "pending_input_count": 1, "email": "sensitive",
                "transcript_path": "sensitive", **extra}
        self.assertEqual(self.event("status", data), "")

    def question(self, event, call="q"):
        data = {"conversationId": "abc", "hookEventName": event,
                "toolCall": {"id": call, "name": "ask_question", "args": {"text": "sensitive"}}}
        result = json.loads(self.event("hook", data))
        self.assertEqual(result, {"decision": "allow"} if event == "PreToolUse" else {})

    def session(self):
        sessions, source = self.source.sample()
        self.assertEqual(source, "live")
        return sessions["agy:abc"]

    @patch("agy_status._processes", return_value={17: (1, "today", "agy")})
    @patch("agy_status.os.getppid", return_value=17)
    def test_live_status_question_priority_and_exit(self, parent, processes):
        agy.install()
        self.report()
        self.assertEqual(self.session(), {"provider": "agy", "id": "abc", "name": "Title",
                                         "cwd": "/project", "type": "active", "activeFlags": []})
        self.question("PreToolUse")
        self.question("PreToolUse", "q2")
        self.report(tool_confirmation_pending=True)
        self.assertEqual(self.session()["activeFlags"], ["waitingOnApproval"])
        self.report()
        self.question("PostToolUse")
        self.assertEqual(self.session()["activeFlags"], ["waitingOnUserInput"])
        self.assertNotIn("sensitive", (self.state / "17.session").read_text())
        self.question("Stop")
        self.assertEqual(self.session()["activeFlags"], [])
        self.report(agent_state="idle", task_count=1)
        self.assertEqual(self.session()["type"], "active")
        self.report(agent_state="idle")
        self.assertEqual(self.session()["type"], "idle")
        self.report(agent_state="error")
        self.assertEqual(self.session()["type"], "systemError")
        processes.return_value = {17: (1, "tomorrow", "agy")}
        self.assertEqual(self.source.sample(), ({}, "live"))
        self.assertFalse((self.state / "17.session").exists())

    @patch("agy_status.os.getppid", return_value=45)
    @patch("agy_status.subprocess.run")
    def test_noninteractive_shell_and_process_disappearance(self, run, parent):
        agy.install()
        run.side_effect = [
            subprocess.CompletedProcess([], 0, "45 17 Fri Dec 11 08:08:08 2026 /bin/sh\n", ""),
            subprocess.CompletedProcess([], 0, "17 1 Fri Dec 11 07:07:07 2026 /space dir/agy\n", ""),
            subprocess.CompletedProcess([], 1, "", ""),
        ]
        self.report()
        self.assertTrue((self.state / "17.session").exists())
        self.assertEqual(self.source.sample(), ({}, "live"))
        self.assertFalse((self.state / "17.session").exists())
