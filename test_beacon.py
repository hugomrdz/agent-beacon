"""Offline checks. Run python3 -m unittest -v from this folder."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
import tempfile
import termios
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import beacon
import board
import codex_status
from firmware import main as firmware


def active(*flags):
    return {"type": "active", "activeFlags": list(flags)}


class HostTests(unittest.TestCase):
    def test_cable_swap_recovers_by_id_without_restarting_watcher(self):
        # Reproduce the Mac traceback, an absent device, then a different port.
        old, new = Mock(), Mock()
        old.reset_input_buffer.side_effect = termios.error(6, "Device not configured")
        old.close.side_effect = OSError(6, "Device not configured")
        new.read_until.return_value = b"C6 OK approval 1\r\n"
        serial = Mock()
        serial.Serial.return_value = new
        light = board.Light("paired")
        light.port = old
        output = io.StringIO()
        with patch.dict(sys.modules, {"serial": serial}), \
                patch.object(board, "devices", side_effect=[{}, {"old": "other", "new": "paired"}]), \
                patch.object(beacon, "Codex") as codex, patch.object(beacon, "jobs", return_value=(0, set())), \
                patch.object(time, "sleep", side_effect=[None, None, KeyboardInterrupt]), \
                contextlib.redirect_stdout(output), self.assertRaises(KeyboardInterrupt):
            codex.return_value.sample.side_effect = [
                ({"a": active()}, "live"), ({"a": active()}, "live"),
                ({"a": active("waitingOnApproval")}, "live"),
            ]
            beacon.monitor(light)
        old.close.assert_called_once()
        old.write.assert_not_called()
        self.assertEqual(serial.Serial.call_args.args, ("new",))
        new.write.assert_called_once_with(b"!C6 approval 1\n")
        self.assertIs(light.port, new)
        self.assertIn("USB disconnected, retrying", output.getvalue())
        self.assertIn("USB acknowledged", output.getvalue())

    def test_stopped_status_does_not_look_like_a_running_watcher(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["beacon", "status"]), \
                patch.object(beacon, "background_status", return_value="inactive"), \
                patch.object(beacon, "monitor") as monitor, contextlib.redirect_stdout(output):
            beacon.main()
        self.assertIn("Background watcher inactive", output.getvalue())
        monitor.assert_called_once()
        self.assertTrue(monitor.call_args.kwargs["once"])

    def test_priority_and_count(self):
        light = beacon.Indicator()
        threads = {"a": active(), "b": active("waitingOnUserInput"),
                   "c": active("waitingOnApproval"), "d": {"type": "idle"}}
        self.assertEqual(light.choose(threads, "live", 1, {"error"}, 0), ("approval", 4))
        del threads["c"]
        self.assertEqual(light.choose(threads, "live", 0, {"error"}, 1), ("input", 2))
        del threads["b"]
        self.assertEqual(light.choose(threads, "live", 0, {"error"}, 2), ("error", 1))
        self.assertEqual(light.choose(threads, "live", 0, set(), 3), ("work", 1))
        self.assertEqual(light.choose({}, "live", 0, set(), 4), ("done", 0))
        self.assertEqual(light.choose({}, "live", 0, set(), 9), ("idle", 0))

    def test_dropped_source_is_not_completion(self):
        light = beacon.Indicator()
        light.choose({"a": active()}, "live", 0, set(), 0)
        self.assertEqual(light.choose({}, "offline", 0, set(), 1), ("off", 0))
        self.assertEqual(light.choose({}, "live", 0, set(), 2), ("idle", 0))

    def test_status_only_rpc_with_pagination(self):
        socket = Mock()
        responses = [
            {"id": 1, "result": {}},
            {"method": "thread/status/changed", "params": {}},
            {"id": 2, "result": {"data": ["one"], "nextCursor": "page2"}},
            {"id": 3, "method": "item/commandExecution/requestApproval", "params": {}},
            {"id": 3, "result": {"thread": {"status": active("waitingOnApproval")}}},
            {"id": 4, "result": {"data": ["two"], "nextCursor": None}},
            {"id": 5, "result": {"thread": {"status": active()}}},
        ]
        socket.recv.side_effect = map(json.dumps, responses)
        statuses = codex_status.Runtime(socket).statuses()
        self.assertEqual(statuses["one"]["activeFlags"], ["waitingOnApproval"])
        self.assertEqual(statuses["two"]["id"], "two")
        self.assertEqual(statuses["two"]["provider"], "Codex")
        sent = [json.loads(call.args[0]) for call in socket.send.call_args_list]
        self.assertEqual([x["method"] for x in sent], ["initialize", "initialized",
                         "thread/loaded/list", "thread/read", "thread/loaded/list", "thread/read"])
        self.assertEqual(sent[4]["params"]["cursor"], "page2")
        self.assertFalse(sent[5]["params"]["includeTurns"])

    def test_activity_fallback_reads_only_latest_local_turn(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            locks = home / "thread-writer-locks"
            locks.mkdir()
            (locks / "a.lock").touch()
            (locks / "b.lock").touch()
            with contextlib.closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db:
                db.execute("CREATE TABLE thread_turns(thread_id, turn_id, status, rollout_ordinal)")
                db.executemany("INSERT INTO thread_turns VALUES(?,?,?,?)", [
                    ("a", "t1", "inProgress", 1), ("a", "t2", "completed", 2),
                    ("b", "t3", "inProgress", 1), ("old", "t4", "inProgress", 1)])
                db.commit()
            self.assertEqual(codex_status.local_activity(home), {"b": active()})

    def test_job_exit_codes_and_expiration(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(beacon, "JOBS", Path(temp)):
            self.assertEqual(beacon.run_job([sys.executable, "-c", "exit(7)"]), 7)
            self.assertEqual(beacon.run_job([sys.executable, "-c", "exit(0)"]), 0)
            self.assertEqual(beacon.jobs(), (0, {"done", "error"}))
            for path in Path(temp).iterdir():
                self.assertEqual(path.read_bytes(), b"")
                os.utime(path, (0, 0))
            self.assertEqual(beacon.jobs(), (0, set()))


class AsyncQuestionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.codex = codex_status.Codex()
        self.codex.home = Path(temp.name)
        self.codex.connection = Mock()
        self.codex.runtime = Mock()
        self.live = {"a": active()}
        self.codex.runtime.statuses.return_value = self.live
        self.db = sqlite3.connect(self.codex.home / "thread_history_1.sqlite", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE thread_turns(thread_id, turn_id, status, rollout_ordinal);
            CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, rollout_ordinal,
                                      item_json, updated_at_ordinal);
            INSERT INTO thread_turns VALUES('a', 't1', 'inProgress', 1);
        """)

    def item(self, kind, **fields):
        ordinal = self.db.total_changes + 1
        item_id = fields.pop("id", f"item_{ordinal}")
        payload = json.dumps({"type": kind, "id": item_id, **fields})
        self.db.execute("INSERT INTO thread_items VALUES('a','t1',?,?,?,?,?)",
                        (item_id, kind, ordinal, payload, ordinal))

    def ask(self, *titles, call="call_a"):
        self.item("agentMessage", id=call, delivery="async",
                  questions=[{"title": title, "options": None} for title in titles])

    def reply(self, call_id, *indices):
        data = [{"questionItemId": json.dumps(["request_user_input_async", call_id, index]),
                 "question": "Proceed?", "answer": "Yes"} for index in indices]
        text = f"<send_user_message_question_reply>\n{json.dumps(data)}\n</send_user_message_question_reply>"
        self.item("userMessage", content=[{"type": "text", "text": text}])

    def test_input_persists_during_work_until_each_matching_reply(self):
        self.ask("Proceed?", "Save?")
        self.item("agentMessage", text="Still working.")
        self.item("userMessage", content=[{"type": "text", "text": "Check the logs too."}])
        waiting = ({"a": active("waitingOnUserInput")}, "live")
        self.assertEqual(self.codex.sample(), waiting)
        self.assertEqual(self.live, {"a": active()})
        self.reply("call_a", 0)
        self.reply("call_other", 1)
        self.assertEqual(self.codex.sample(), waiting)
        self.live["a"] = active("waitingOnApproval")
        self.assertEqual(beacon.Indicator().choose(*self.codex.sample(), 0, set(), 0), ("approval", 1))
        self.assertEqual(self.live["a"], active("waitingOnApproval"))
        self.live["a"] = active()
        self.reply("call_a", 1)
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))

    def test_two_prompts_batch_reply_and_malformed_input(self):
        self.ask("Proceed?")
        self.ask("Proceed?", "Save?", call="call_b")
        self.reply("call_b", 1, 0)
        self.item("userMessage", content=[{"type": "text", "text":
                  "<send_user_message_question_reply>invalid</send_user_message_question_reply>"}])
        self.reply("call_a", False)  # A JSON boolean must not match question zero.
        self.assertEqual(self.codex.sample(), ({"a": active("waitingOnUserInput")}, "live"))
        self.reply("call_a", 0)
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))

    def test_direct_chat_exchange_supersedes_card_but_keeps_new_alerts(self):
        self.ask("Proceed?", "Save?")
        self.item("commandExecution")
        self.item("userMessage", clientId="client", content=[{"type": "text", "text": "Use my plan."}])
        waiting = ({"a": active("waitingOnUserInput")}, "live")
        self.assertEqual(self.codex.sample(), waiting)
        self.item("reasoning")
        self.item("agentMessage", phase="commentary", text="Working on it.")
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))
        self.live["a"] = active("waitingOnUserInput")
        self.assertEqual(self.codex.sample(), waiting)
        self.live["a"] = active()
        self.ask("Next step?", call="call_b")
        self.assertEqual(self.codex.sample(), waiting)
        self.reply("call_b", 0)
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))

    def test_progress_and_later_steering_do_not_silence_a_question(self):
        self.ask("Proceed?")
        self.item("agentMessage", phase="commentary", text="The tests are running.")
        self.item("userMessage", clientId="client", content=[{"type": "text", "text": "Check logs."}])
        self.item("agentMessage", phase="commentary", text="Checking.")
        self.assertEqual(self.codex.sample(), ({"a": active("waitingOnUserInput")}, "live"))

    def test_ide_single_reply_is_partial_and_legacy_reply_clears_card(self):
        self.ask("Proceed?", "Save?")
        for key, expected in [(json.dumps(["request_user_input_async", "call_a", 0]),
                               active("waitingOnUserInput")), ("call_a", active())]:
            data = json.dumps({"questionItemId": key, "question": "Proceed?", "answer": "Yes"})
            text = ("# Context from my IDE setup:\nNotes\n## My request for Codex:\n"
                    f"<send_user_message_question_reply>{data}</send_user_message_question_reply>")
            self.item("userMessage", clientId="client", content=[{"type": "text", "text": text}])
            self.item("agentMessage", phase="commentary", text="Working.")
            self.assertEqual(self.codex.sample(), ({"a": expected}, "live"))

    def test_ignore_idle_threads_and_questions_from_previous_turns(self):
        self.ask("Proceed?")
        self.live["a"] = {"type": "idle"}
        self.assertEqual(self.codex.sample(), ({"a": {"type": "idle"}}, "live"))
        self.live["a"] = active()
        self.db.execute("UPDATE thread_turns SET status='interrupted'")
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))
        self.db.execute("INSERT INTO thread_turns VALUES('a','t2','inProgress',3)")
        self.assertEqual(self.codex.sample(), ({"a": active()}, "live"))

    def test_local_fallback_tracks_question_until_answer(self):
        self.codex.retry_at = float("inf")
        locks = self.codex.home / "thread-writer-locks"
        locks.mkdir()
        (locks / "a.lock").touch()
        self.ask("Proceed?")
        self.assertEqual(self.codex.sample()[0], {"a": active("waitingOnUserInput")})
        self.reply("call_a", 0)
        self.assertEqual(self.codex.sample()[0], {"a": active()})

    def test_plain_messages_and_unreadable_history_preserve_live_flags(self):
        self.live["b"] = active("waitingOnApproval")
        expected = ({"a": active(), "b": active("waitingOnApproval")}, "live")
        self.item("agentMessage", delivery="async", text="Proceed?", questions=None)
        self.assertEqual(self.codex.sample(), expected)
        self.db.execute("UPDATE thread_items SET item_json='{'")
        self.assertEqual(self.codex.sample(), expected)
        self.db.execute("DROP TABLE thread_items")
        self.assertEqual(self.codex.sample(), expected)
        self.codex.connection.close.assert_not_called()


class BoardTests(unittest.TestCase):
    def test_installer_and_restore_only_after_confirmation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(board, "LOCAL", Path(temp)), \
                patch.object(board, "PAIR", Path(temp) / "board-id"), \
                patch.object(board, "devices", return_value={"usb": "abc"}), \
                patch.dict(os.environ, {"BEACON_PORT": "usb"}), \
                patch.object(board, "download", return_value="firmware.bin"), \
                patch.object(board, "upload") as upload, patch.object(board, "esptool") as esp, \
                patch("builtins.input", side_effect=["INSTALL", "", "RESTORE"]), \
                contextlib.redirect_stdout(io.StringIO()):
            def read(_serial, op, *args, **options):
                if op == "read-flash":
                    self.assertEqual(options["after"], "no-reset")
                    args[-1].write_bytes(bytes(4 << 20))

            esp.side_effect = read
            self.assertTrue(board.install())
            self.assertEqual([c.args[1] for c in esp.call_args_list],
                             ["flash-id", "read-flash", "verify-flash", "write-flash"])
            esp.assert_called_with("abc", "write-flash", "--erase-all", "0", "firmware.bin")
            upload.assert_called_once_with("abc")
            esp.reset_mock()
            image, = Path(temp).rglob("*.bin")
            board.restore(image)
            self.assertEqual(board.paired(), "abc")
            esp.assert_not_called()
            board.restore(image)
            esp.assert_called_once_with("abc", "write-flash", "0", image)
            self.assertFalse(board.PAIR.exists())
            image.write_bytes(b"damaged")
            with self.assertRaises(RuntimeError):
                board.restore(image)
            esp.assert_called_once()

    def test_download_rejects_wrong_chip_and_corruption(self):
        def section(length):
            data = bytearray(32 + length + 16)
            data[0:2] = bytes([0xE9, 1])
            data[12] = 13
            data[23] = 1
            data[28:32] = length.to_bytes(4, "little")
            data[-1] = 0xEF
            return data + hashlib.sha256(data).digest()

        binary = section(2048).ljust(65536, b"\xff") + section(524288)
        with tempfile.TemporaryDirectory() as temp, patch.object(board, "LOCAL", Path(temp)), \
                patch("urllib.request.urlopen") as request, contextlib.redirect_stdout(io.StringIO()):
            response = request.return_value.__enter__.return_value
            response.headers = {"Content-Length": str(len(binary))}
            response.read.return_value = binary
            self.assertEqual(board.download().read_bytes(), binary)
            binary[-1] ^= 1
            with self.assertRaises(RuntimeError):
                board.download()
            binary[12] = 1
            with self.assertRaises(RuntimeError):
                board.download()

    def test_ambiguous_board_and_replug(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(board, "devices") as ports:
            ports.return_value = {"a": "original", "b": "another"}
            with self.assertRaises(RuntimeError):
                board.select_board()
            os.environ["BEACON_PORT"] = "a"
            selected = board.select_board()
            ports.return_value = {"a": "another", "c": "original"}
            self.assertEqual(board.resolve(selected), "c")
            with self.assertRaises(OSError):
                board.resolve("missing")

    def test_flash_cancel_and_backup_verification_failure(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(board, "LOCAL", Path(temp)), \
                patch.object(board, "devices", return_value={"usb": "abc"}), \
                patch.dict(os.environ, {"BEACON_PORT": "usb"}), \
                patch.object(board, "download"), patch.object(board, "esptool") as esp, \
                patch("builtins.input", return_value=""), contextlib.redirect_stdout(io.StringIO()):
            def read(_serial, op, *args, **options):
                if op == "read-flash":
                    self.assertEqual(options["after"], "no-reset")
                    args[-1].write_bytes(bytes(4 << 20))

            esp.side_effect = read
            self.assertFalse(board.install())
            self.assertEqual([c.args[1] for c in esp.call_args_list],
                             ["flash-id", "read-flash", "verify-flash"])
            image, = Path(temp).rglob("*.bin")
            self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(),
                             image.with_suffix(".sha256").read_text().split()[0])
            esp.reset_mock()
            with patch.object(board, "backup", side_effect=subprocess.CalledProcessError(1, "verify")), \
                    self.assertRaises(subprocess.CalledProcessError):
                board.install()
            self.assertEqual([c.args[1] for c in esp.call_args_list], ["flash-id"])

    def test_packet_and_ack(self):
        light = board.Light("fake")
        light.port = Mock()
        light.port.read_until.side_effect = [b"boot\n", b"C6 OK idle 0\n", b"C6 OK work 5\r\n"]
        light.send("work", 8)
        light.port.write.assert_called_once_with(b"!C6 work 5\n")
        self.assertEqual(light.port.read_until.call_count, 3)
        for line in ("", "!C6 bogus 1", "!C6 input 55", "!C6 work 0 x", "!C6 work -1"):
            self.assertIsNone(firmware.decode(line))

    def test_idle_is_steady_green_and_off_is_dark(self):
        for ms in (0, 1400, 4000, 6000, 251980):
            self.assertEqual(firmware.frame("idle", 0, ms), ((0, 2, 0), False))
            self.assertEqual(firmware.frame("off", 0, ms), (firmware.BLACK, False))

    def test_patterns(self):
        for name in firmware.STATES:
            frames = [firmware.frame(name, 3, t) for t in range(0, 4000, 20)]
            self.assertTrue(all(0 <= channel <= 48 for rgb, _ in frames for channel in rgb))
            ticks = sum(blue and (not i or not frames[i - 1][1])
                        for i, (_, blue) in enumerate(frames))
            self.assertEqual(ticks, 0 if name == "off" else 3)
        self.assertEqual(firmware.frame("done", 0, 4900), ((0, 0, 0), False))
        for state, flashes in (("approval", 2), ("input", 1), ("error", 3)):
            phases = [firmware.frame(state, 1, t)[0][0] > 10 for t in range(0, 1800, 10)]
            self.assertEqual(sum(on and (not i or not phases[i - 1])
                                 for i, on in enumerate(phases)), flashes)

    def test_firmware_loop_ack_heartbeat_timeout_and_shutdown(self):
        # Run the actual board loop on a simulated clock, pin pair and serial stream.
        clock = 0
        frames = {}
        stream = io.StringIO("garbage!C6 work 2\r\n")
        poller, led = Mock(), Mock()
        poller.poll.side_effect = lambda _: stream.tell() < len(stream.getvalue())
        pin = Mock(return_value=led)
        pixel = [None]

        class FakePixel:
            def __setitem__(self, index, color):
                pixel[index] = color

            def write(self):
                pass

        def advance(delay):
            nonlocal clock
            frames[clock] = pixel[0], led.value.call_args.args[0]
            clock += delay
            if clock == 1000:
                stream.seek(0)
            if clock >= 7060:
                raise KeyboardInterrupt

        output = io.StringIO()
        modules = {"machine": SimpleNamespace(Pin=pin), "neopixel": SimpleNamespace(NeoPixel=lambda *_: FakePixel())}
        with patch.dict(sys.modules, modules), patch.object(sys, "stdin", stream), \
                patch.object(select, "poll", return_value=poller), \
                patch.object(time, "ticks_ms", lambda: clock, create=True), \
                patch.object(time, "ticks_diff", lambda a, b: a - b, create=True), \
                patch.object(time, "sleep_ms", advance, create=True), \
                contextlib.redirect_stdout(output), self.assertRaises(KeyboardInterrupt):
            firmware.main()
        self.assertEqual(output.getvalue().splitlines(), ["C6 OK work 2"] * 2)
        self.assertEqual(frames[1400][0], (0, 21, 32))
        self.assertNotEqual(frames[6980][0], firmware.BLACK)
        self.assertEqual(frames[7000], (firmware.BLACK, 0))
        self.assertEqual(pixel[0], firmware.BLACK)


if __name__ == "__main__":
    unittest.main()
