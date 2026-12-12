"""Offline integration checks. No real agents, ports or user settings."""

import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

import activity
import beacon
import menubar


def session(provider="Codex", flag=None, **kwargs):
    return {"type": "active", "provider": provider, "activeFlags": [flag] if flag else [],
            **kwargs}


class ActivityTests(unittest.TestCase):
    def test_nested_agents_are_counted_once_and_keep_highest_priority(self):
        rows = {
            "child": session(parent="root", name="Design"),
            "root": session(name="Firmware"),
            "nested": session(parent="child", flag="waitingOnApproval"),
            "idle": {"type": "idle", "parent": "root"},
            "claude:b": session("Claude Code", "waitingOnUserInput"),
            "agy:c": session("agy"),
        }
        groups = activity.group_threads(rows)
        self.assertEqual(beacon.Indicator().choose(groups, "live", 0, set(), 0), ("approval", 3))
        data = activity.snapshot(groups, {}, "approval", 3, "connected", 0, False)
        self.assertEqual([r["state"] for r in data["rows"]], ["approval", "input", "work"])
        self.assertEqual(len(data["rows"][0]["children"]), 2)
        self.assertEqual(rows["root"]["activeFlags"], [])

    def test_only_known_metadata_reaches_menu_and_project_paths_are_decoded(self):
        row = session(cwd="file:///Users/example/Example%20Project", preview="sensitive", turns=["sensitive"])
        groups = activity.group_threads({"short": row})
        encoded = activity.snapshot(groups, {}, "work", 1, "none", 0, False)
        self.assertNotIn("sensitive", json.dumps(encoded))
        self.assertEqual(encoded["rows"][0]["name"], "Example Project")

    def test_optional_adapter_cannot_interrupt_healthy_sources(self):
        codex, claude, agy = Mock(), Mock(), Mock()
        codex.sample.return_value = ({"one": session()}, "live")
        claude.sample.side_effect = OSError("offline")
        agy.sample.return_value = ({"agy:a": session("agy", "waitingOnApproval")}, "live")
        grouped, sources = activity.sample(codex, {"Claude Code": claude, "agy": agy})
        self.assertEqual(sources["Claude Code"], "offline")
        self.assertEqual(beacon.Indicator().choose(grouped, "live", 0, set(), 0), ("approval", 2))

    def test_demo_counts_and_priorities(self):
        examples = list(menubar.examples())
        self.assertEqual([s["state"] for s in examples], ["approval", "input", "work", "idle"])
        for example in examples:
            rows = [r for r in example["rows"] if r["state"] != "idle"]
            self.assertEqual(len(rows), example["count"])
            if rows:
                self.assertEqual(rows[0]["state"], example["state"])

    def test_a_provider_dropping_does_not_flash_green(self):
        led = beacon.Indicator()
        up = activity.availability({"Codex": "live", "Claude Code": "live"})
        down = activity.availability({"Codex": "live", "Claude Code": "offline"})
        led.choose({"claude:1": session("Claude Code")}, up, 0, set(), 0)
        self.assertEqual(led.choose({}, down, 0, set(), 1), ("idle", 0))
        self.assertEqual(activity.availability({"agy": "configured"}), activity.availability({"agy": "live"}))

    def test_child_restart_does_not_unmute_desk(self):
        menu = menubar.Menu()
        menu.muted = True
        menu.close()
        self.assertTrue(menu.muted)

    def test_mute_only_affects_light_and_log_has_no_session_names(self):
        menu, light, adapter = Mock(), Mock(), Mock()
        menu.muted = True
        adapter.sample.return_value = ({"agy:x": session("agy", "waitingOnUserInput", name="sensitive")}, "live")
        out = io.StringIO()
        with patch.object(beacon, "Codex") as codex, contextlib.redirect_stdout(out), \
                patch.object(beacon, "jobs", return_value=(0, set())):
            codex.return_value.sample.return_value = ({}, "live")
            beacon.monitor(light=light, once=True, menu=menu, providers={"agy": adapter})
        self.assertNotIn("sensitive", out.getvalue())
        light.send.assert_called_once_with("off", 0)
        self.assertEqual(menu.send.call_args.args[0]["state"], "input")
        menu.close.assert_called_once()
        adapter.close.assert_called_once()

    def test_nonblocking_pipe_and_quit(self):
        menu = menubar.Menu()
        fake = Mock()
        menu.child = fake
        fake.poll.return_value = None
        fake.stdout.read.side_effect = [b"mu", b"te\n", b"unmute\nquit\n"]
        fake.stdin.write.side_effect = [2, None, 1024]
        menu.poll()
        self.assertFalse(menu.muted)
        menu.poll()
        self.assertTrue(menu.muted)
        for _ in range(4):
            menu.send({"hello": "world"})
        self.assertEqual(fake.stdin.write.call_count, 3)
        self.assertEqual(menu.pending, b"")
        with self.assertRaises(SystemExit):
            menu.poll()
        menu.close()
        fake.stdin.close.assert_called_once()
        fake.stdout.close.assert_called_once()
