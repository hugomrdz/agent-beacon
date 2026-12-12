"""A single, optional native menu child. The pipes die with the watcher."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "menu/Beacon.swift"
BINARY = ROOT / ".local/AgentBeacon"


def build():
    if sys.platform != "darwin":
        raise RuntimeError("The menu bar needs macOS.")
    if BINARY.is_file() and BINARY.stat().st_mtime >= SOURCE.stat().st_mtime:
        return
    BINARY.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BINARY.parent) as directory:
        output = Path(directory) / BINARY.name
        subprocess.run(["xcrun", "swiftc", "-O", "-swift-version", "5", SOURCE,
                        "-o", output], check=True)
        output.replace(BINARY)


class Menu:
    def __init__(self):
        self.child = self.last = None
        self.pending = self.commands = b""
        self.retry_at = 0
        self.muted = False

    def poll(self):
        """Only accept local UI commands. No agent actions are supported."""
        if not self.child or self.child.poll() is not None:
            self.close()
            if time.monotonic() < self.retry_at:
                return
            self.retry_at = time.monotonic() + 15
            try:
                self.child = subprocess.Popen([BINARY], stdin=subprocess.PIPE,
                                              stdout=subprocess.PIPE, bufsize=0)
                for stream in (self.child.stdin, self.child.stdout):
                    os.set_blocking(stream.fileno(), False)
            except OSError:
                self.close()
                print("Menu unavailable. Run ./beacon build-menu to check Swift.")
                return
        data = self.child.stdout.read(4096)
        if data:
            self.commands += data
            while b"\n" in self.commands:
                command, self.commands = self.commands.split(b"\n", 1)
                if command == b"quit":
                    raise SystemExit(0)
                if command in (b"mute", b"unmute"):
                    self.muted = command == b"mute"
                if command == b"displayed":
                    print("Menu bar connected and displaying agent state.")

    def send(self, snapshot):
        if not self.child:
            return
        if not self.pending and self.last != snapshot:
            self.last = snapshot
            self.pending = json.dumps(snapshot, separators=(",", ":")).encode() + b"\n"
        if self.pending:
            try:
                size = self.child.stdin.write(self.pending)
                if size:
                    self.pending = self.pending[size:]
            except OSError:
                self.close()

    def close(self):
        if self.child:
            self.child.stdin.close()
            try:
                self.child.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
            self.child.stdout.close()
        self.child = self.last = None
        self.pending = self.commands = b""


def examples():
    """Synthetic data for the native, USB-free preview and README."""
    import activity
    rows = [
        ("codex-1", "Codex", "Update USB firmware", "beacon", "waitingOnApproval"),
        ("claude-1", "Claude Code", "Choose a test fixture", "sensors", "waitingOnUserInput"),
        ("agy-1", "agy", "Check the pin layout", "c6-board", ""),
        ("codex-2", "Codex", "Run the dashboard tests", "telemetry", ""),
        ("claude-2", "Claude Code", "Review the release notes", "docs", ""),
    ]
    sources = {row[1]: "demo" for row in rows}
    for index, state in enumerate(("approval", "input", "work", "idle")):
        count = 4 if index < 3 else 0
        threads = {}
        for i, (key, provider, title, project, flag) in enumerate(rows):
            threads[key] = {
                "type": "active" if i < count else "idle",
                "provider": provider, "name": title, "cwd": "/Projects/" + project,
                "activeFlags": [flag] if flag and i >= index else [],
            }
        yield activity.snapshot(activity.group_threads(threads), sources, state, count,
                                "none", 0, False)


def demo():
    import itertools
    with subprocess.Popen([BINARY, "--demo"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as child:
        try:
            for example in itertools.cycle(examples()):
                print(json.dumps(example), file=child.stdin, flush=True)
                for command in child.stdout:
                    if command.strip() == "next":
                        break
                    if command.strip() == "quit":
                        return
                else:
                    return
        finally:
            child.stdin.close()
