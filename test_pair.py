"""Offline pairing and flash safety checks using simulated devices."""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import board


class PairTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        local = Path(stack.enter_context(TemporaryDirectory())) / ".local"
        stack.enter_context(patch.object(board, "LOCAL", local))
        stack.enter_context(patch.object(board, "PAIR", local / "board-id"))
        stack.enter_context(patch.dict(os.environ, {"BEACON_PORT": "usb2"}))
        stack.enter_context(patch.object(board, "devices", return_value={"usb1": "a", "usb2": "b"}))
        self.serial = Mock()
        self.port = self.serial.Serial.return_value
        stack.enter_context(patch.dict(sys.modules, {"serial": self.serial}))
        self.run = stack.enter_context(patch.object(board.subprocess, "run"))
        stack.enter_context(redirect_stdout(io.StringIO()))

    def test_pair_requires_exact_idle_ack_before_saving(self):
        def acknowledge(*args, **kwargs):
            self.assertFalse(board.PAIR.exists())
            return b"C6 OK idle 0\r\n"

        self.port.read_until.side_effect = acknowledge
        self.assertTrue(board.pair())
        self.assertEqual(self.serial.Serial.call_args.args, ("usb2",))
        self.port.write.assert_called_once_with(b"!C6 idle 0\n")
        self.port.close.assert_called_once()
        self.run.assert_not_called()
        self.assertEqual(board.paired(), "b")
        self.assertEqual(board.PAIR.stat().st_mode & 0o777, 0o600)

    def test_wrong_ack_keeps_previous_pair_and_closes_port(self):
        board.LOCAL.mkdir()
        board.PAIR.write_text("a")
        self.port.read_until.return_value = b"C6 OK idle 1\n"
        with patch.object(board.time, "monotonic", side_effect=[0, 0, 0, 2]), \
                self.assertRaisesRegex(OSError, "acknowledgement"):
            board.pair()
        self.port.close.assert_called_once()
        self.run.assert_not_called()
        self.assertEqual(board.paired(), "a")

    def test_backup_is_private_even_during_readout(self):
        def simulate(_board_id, command, *args, **kwargs):
            if command == "read-flash":
                self.assertEqual(args[-1].stat().st_mode & 0o777, 0o600)
                args[-1].write_bytes(bytes(4 << 20))

        with patch.object(board, "esptool", side_effect=simulate):
            image = board.backup("b")
        for path in (image, image.with_suffix(".sha256")):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_setup_rejects_wrong_digest_before_backup_or_flash(self):
        with patch.object(board, "esptool") as tool, patch("urllib.request.urlopen") as request:
            response = request.return_value.__enter__.return_value
            response.headers = {}
            response.read.return_value = b"unexpected release"
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                board.install()
        tool.assert_called_once_with("b", "flash-id")
        self.assertFalse((board.LOCAL / board.IMAGE).exists())
