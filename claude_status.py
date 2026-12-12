"""Read Claude Code's public session list without delaying USB heartbeats."""

import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import threading
import time


TIMEOUT = 4
MAX_BYTES = 1024 * 1024


def _text(value):
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value).strip()


def sessions(rows):
    """Use only display metadata and the documented status fields from agents --json."""
    if not isinstance(rows, list):
        raise ValueError("Invalid session list")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        status, state = row.get("status"), row.get("state")
        if state in ("failed", "stopped"):
            continue
        identifier = _text(row.get("sessionId")) or _text(row.get("id"))
        pid = row.get("pid")
        if not identifier and type(pid) is int and pid > 0:
            identifier = str(pid)
        if not identifier:
            continue
        flags = []
        if status == "waiting" or state == "blocked":
            approval = row.get("waitingFor") in ("permission prompt", "sandbox request")
            flags.append("waitingOnApproval" if approval else "waitingOnUserInput")
        active = bool(flags) or status == "busy" or state == "working"
        entry = {
            "provider": "Claude Code", "id": identifier,
            "name": _text(row.get("name")), "cwd": _text(row.get("cwd")),
            "type": "active" if active else "idle", "activeFlags": flags,
        }
        started = row.get("startedAt")
        if type(started) in (int, float) and 0 < started < 253402300800000:
            entry["startedAt"] = started / 1000
        result["claude:" + identifier] = entry
    return result


class Claude:
    def __init__(self):
        self.home = Path(os.getenv("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
        self.snapshot = ({}, "starting")
        self.worker = self.child = None
        self.closed = False
        self.due = self.wake = 0
        self.stamp = None

    def _stamp(self):
        # Directory changes wake an idle poller. Never open session files.
        try:
            return (self.home / "sessions").stat().st_mtime_ns
        except OSError:
            return None

    def sample(self):
        if self.closed or (self.worker and self.worker.is_alive()):
            return self.snapshot
        now = time.monotonic()
        if now >= self.due or (now >= self.wake and self.stamp != self._stamp()):
            self.worker = threading.Thread(target=self._refresh, name="claude-list", daemon=True)
            self.worker.start()
        return self.snapshot

    def _refresh(self):
        paths = [os.environ.get("PATH") or os.defpath, "/opt/homebrew/bin",
                 str(Path.home() / ".local/bin"), "/usr/local/bin"]
        cli = shutil.which("claude", path=os.pathsep.join(paths))
        rows, source, delay = {}, "unavailable", 60
        if cli:
            try:
                rows = self._read(cli)
                source = "live"
                if rows:
                    delay = 4 if any(r["type"] == "active" for r in rows.values()) else 12
            except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
                source, delay = "offline", 15
        self.snapshot = rows, source
        self.stamp = self._stamp()
        now = time.monotonic()
        self.due = now + delay
        self.wake = now + 4

    def _read(self, cli):
        with subprocess.Popen([cli, "agents", "--json"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            self.child = child
            try:
                deadline = time.monotonic() + TIMEOUT
                data = bytearray()
                while not self.closed:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([child.stdout], [], [], left)[0]:
                        raise TimeoutError
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk:
                        if child.wait(timeout=max(0, deadline - time.monotonic())):
                            raise ValueError("Claude session query failed")
                        return sessions(json.loads(data))
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise ValueError("Claude session list too large")
                    data.extend(chunk)
                return {}
            finally:
                if child.poll() is None:
                    child.kill()
                self.child = None

    def close(self):
        self.closed = True
        child = self.child
        if child is not None and child.poll() is None:
            child.kill()
        if self.worker:
            self.worker.join(timeout=0.5)
