"""Offline checks with synthetic status records and local stand-ins for the CLI."""

from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import claude_status


class ClaudeTests(unittest.TestCase):
    def test_sessions_and_display_metadata(self):
        rows = claude_status.sessions([
            {"sessionId": "example", "kind": "interactive", "pid": 123, "status": "busy",
             "cwd": "/tmp/project", "name": "One\nTwo", "startedAt": 1700000000123,
             "detail": "ignored"},
            {"pid": 234, "status": "idle"},
            {"id": "bg", "state": "working", "status": "idle"},
            {"id": "finished", "state": "done"},
            {"id": "broken", "state": "failed"},
            {"id": "stopped", "state": "stopped"},
            {}, None,
        ])
        self.assertEqual(rows.pop("claude:example"), {
            "id": "example", "provider": "Claude Code", "type": "active", "activeFlags": [],
            "name": "One Two", "cwd": "/tmp/project", "startedAt": 1700000000.123,
        })
        self.assertEqual({k: v["type"] for k, v in rows.items()},
                         {"claude:234": "idle", "claude:bg": "active", "claude:finished": "idle"})

    def test_waiting_and_blocked_without_a_process(self):
        for reason in ("permission prompt", "sandbox request", "input needed", "dialog open", None):
            row = {"id": "a", "state": "blocked"} if reason is None else {
                "sessionId": "a", "status": "waiting", "waitingFor": reason,
            }
            result = claude_status.sessions([row])["claude:a"]
            self.assertEqual(result["type"], "active")
            flag = ("waitingOnApproval" if reason in ("permission prompt", "sandbox request")
                    else "waitingOnUserInput")
            self.assertEqual(result["activeFlags"], [flag])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = claude_status.Claude()
        self.client.home = Path(temp.name)
        self.addCleanup(self.client.close)

    def fake_command(self, script):
        real_popen = subprocess.Popen

        def stand_in(argv, **options):
            return real_popen([sys.executable, "-c", script], **options)

        return patch.object(subprocess, "Popen", side_effect=stand_in)

    @patch("claude_status.shutil.which", return_value="/test/claude")
    def test_single_nonblocking_query_then_idle_backoff(self, _which):
        with self.fake_command("import time; time.sleep(0.1); print('[]')") as run:
            for _ in range(10):
                self.assertEqual(self.client.sample(), ({}, "starting"))
            self.client.worker.join(2)
            self.assertEqual(self.client.sample(), ({}, "live"))
            self.assertGreater(self.client.due - time.monotonic(), 50)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ["/test/claude", "agents", "--json"])
            (self.client.home / "sessions").mkdir()
            self.client.wake = 0
            self.client.sample()
            self.client.worker.join(2)
            self.assertEqual(run.call_count, 2)

    @patch("claude_status.shutil.which", return_value="/test/claude")
    def test_bad_output_and_timeout_drop_stale_alerts(self, _which):
        for script in ("print('invalid')", "print('{}')", "print('x'*70000)", "raise SystemExit(1)",
                       "import time; time.sleep(20)"):
            with self.subTest(script=script), self.fake_command(script), \
                    patch.object(claude_status, "MAX_BYTES", 100), \
                    patch.object(claude_status, "TIMEOUT", 0.4):
                self.client.due = 0
                self.client.snapshot = ({"claude:a": {"type": "active"}}, "live")
                self.client.sample()
                self.client.worker.join(2)
                self.assertFalse(self.client.worker.is_alive())
                self.assertIsNone(self.client.child)
                self.assertEqual(self.client.sample(), ({}, "offline"))

    @patch("claude_status.shutil.which", return_value="/test/claude")
    def test_close_reaps_hung_query(self, _which):
        with self.fake_command("import time; time.sleep(20)"):
            self.client.sample()
            until = time.monotonic() + 2
            while self.client.child is None and time.monotonic() < until:
                time.sleep(0.01)
            child = self.client.child
            self.assertIsNotNone(child)
            self.client.close()
            self.assertFalse(self.client.worker.is_alive())
            self.assertIsNotNone(child.poll())

    def test_cli_missing(self):
        with patch("claude_status.shutil.which", return_value=None), \
                patch.object(subprocess, "Popen") as run:
            self.client.sample()
            self.client.worker.join(2)
            self.assertEqual(self.client.sample(), ({}, "unavailable"))
            run.assert_not_called()
