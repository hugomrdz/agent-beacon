"""Antigravity CLI statusLine and optional structured-question hooks.

https://antigravity.google/docs/cli/statusline/
https://antigravity.google/docs/hooks/
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
STATE = LOCAL / "agy"
GROUP = "agent-beacon-questions"


def _write(path, data):
    """Replace a complete file atomically, private to this user."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _json(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def _entries():
    python = ROOT / ".venv/bin/python"
    command = shlex.join([str(python) if python.is_file() else sys.executable,
                          "-I", str(ROOT / "agy_status.py")])
    # 'exec' replaces the CLI's sh -c wrapper so our parent is the CLI, even
    # without a controlling terminal. Keep AGY's normal status line visible.
    status = {"type": "command", "command": "exec " + command + " status",
              "stack_with_default": True}
    handler = {"type": "command", "command": command + " hook", "timeout": 2}
    match = [{"matcher": "^ask_question$", "hooks": [handler]}]
    hooks = {"PreToolUse": match, "PostToolUse": match, "Stop": [handler]}
    home = Path.home() / ".gemini"
    return [(home / "antigravity-cli/settings.json", "statusLine", status),
            (home / "config/hooks.json", GROUP, hooks)]


def _configure(enable, questions):
    changes = []
    for path, key, value in _entries():
        if key == GROUP and not questions:
            continue
        if path.is_symlink():
            raise ValueError(f"Refusing to replace symlink {path}")
        original = path.read_bytes() if path.exists() else None
        config = json.loads(original) if original is not None else {}
        if not isinstance(config, dict):
            raise ValueError(f"Expected a JSON object in {path}")
        if enable:
            if key in config:
                if config[key] != value:
                    raise ValueError(f"Existing {key} in {path} left untouched")
                continue
            config[key] = value
        else:
            if config.get(key) != value:
                continue  # Never remove other commands or later user edits.
            del config[key]
        changes.append((path, original, _json(config)))

    if changes:
        LOCAL.mkdir(exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix="agy-backup-", dir=LOCAL))
        for path, original, _ in changes:
            if original is not None:
                _write(backup / path.name, original)
        applied = []
        try:
            for path, original, new in changes:
                if (path.read_bytes() if path.exists() else None) != original:
                    raise RuntimeError(f"{path} changed during setup")
                _write(path, new)
                applied.append((path, original, new))
        except Exception:
            for path, original, new in reversed(applied):
                if path.read_bytes() == new:
                    if original is None:
                        path.unlink()
                    else:
                        _write(path, original)
            raise


def install(questions=True):
    """Enable interactive CLI status and optionally monitor ask_question."""
    _configure(True, questions)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)


def uninstall():
    """Remove only this checkout's unmodified commands and its session records."""
    _configure(False, True)
    if STATE.is_dir():
        with _locked():
            for path in STATE.glob("*.session"):
                path.unlink(missing_ok=True)


def _processes(pids):
    """Check executable and start time together to reject reused process IDs."""
    result = subprocess.run(
        ["/bin/ps", "-ww", "-o", "pid=,ppid=,lstart=,comm=", "-p",
         ",".join(str(p) for p in pids)],
        capture_output=True, stdin=subprocess.DEVNULL, timeout=0.5,
        env={"LC_ALL": "C"}, text=True, errors="replace")
    if result.returncode not in (0, 1) or result.stderr:
        raise OSError("Cannot check Antigravity process")
    processes = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 7)
        if len(fields) == 8:
            pid, parent = map(int, fields[:2])
            processes[pid] = (parent, " ".join(fields[2:7]), Path(fields[7]).name)
    return processes


def _owner():
    pid = os.getppid()
    for _ in range(4):
        row = _processes([pid]).get(pid)
        if not row:
            break
        parent, started, binary = row
        if binary in ("agy", "antigravity-cli"):
            return pid, started
        if binary not in ("sh", "bash", "dash", "zsh"):
            break
        pid = parent
    return None


@contextmanager
def _locked():
    with (STATE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _text(value):
    if not isinstance(value, str):
        return ""
    return "".join(c if c.isprintable() else " " for c in value).strip()


def _report(data):
    owner = _owner()
    if not owner:
        return
    pid, started = owner
    path = STATE / f"{pid}.session"
    identifier = _text(data.get("conversation_id") or data.get("session_id"))
    with _locked():
        if not identifier:
            path.unlink(missing_ok=True)
            return
        old = json.loads(path.read_bytes()) if path.is_file() else {}
        same = old.get("started") == started and old.get("id") == identifier
        # pending_input_count means queued *user* messages, never questions.
        agents = data.get("subagents") or []
        tasks = data.get("task_count")
        working = (data.get("agent_state") in ("working", "tool_use", "reviewing")
                   or (type(tasks) is int and tasks > 0)
                   or any(isinstance(a, dict) and a.get("status") in ("running", "waiting")
                          for a in agents))
        row = {"started": started, "id": identifier, "name": _text(data.get("conversation_title")),
               "cwd": _text(data.get("cwd")), "working": working,
               "error": data.get("agent_state") == "error",
               "approval": data.get("tool_confirmation_pending") is True,
               "questions": old.get("questions", []) if same else []}
        _write(path, _json(row))


def _question(data):
    event = data.get("hookEventName")
    identifier = _text(data.get("conversationId"))
    tool = data.get("toolCall") or {}
    call = _text(tool.get("id"))
    if event != "Stop" and (event not in ("PreToolUse", "PostToolUse")
                            or tool.get("name") != "ask_question" or not call):
        return
    # These hooks can be global. Only update sessions the CLI has reported.
    with _locked():
        for path in STATE.glob("*.session"):
            row = json.loads(path.read_bytes())
            if identifier != row["id"]:
                continue
            pending = set(row["questions"])
            if event == "PreToolUse":
                pending.add(call)
            elif event == "PostToolUse":
                pending.discard(call)
            else:
                pending.clear()
            if sorted(pending) != row["questions"]:
                row["questions"] = sorted(pending)
                _write(path, _json(row))


def _sessions():
    paths = {int(p.stem): p for p in STATE.glob("*.session") if p.stem.isdecimal()}
    if not paths:
        return {}
    processes = _processes(paths)
    sessions = {}
    for pid, path in paths.items():
        if not path.exists():
            continue
        raw = path.read_bytes()
        row = json.loads(raw)
        proc = processes.get(pid)
        if not proc or proc[1] != row["started"] or proc[2] not in ("agy", "antigravity-cli"):
            with _locked():
                if path.exists() and path.read_bytes() == raw:
                    path.unlink()
            continue
        flags = []
        if row["approval"]:
            flags.append("waitingOnApproval")
        elif row["questions"]:
            flags.append("waitingOnUserInput")
        kind = "systemError" if row["error"] else "idle"
        if flags or row["working"]:
            kind = "active"
        sessions["agy:" + row["id"]] = {
            "provider": "agy", "id": row["id"], "name": row["name"], "cwd": row["cwd"],
            "type": kind, "activeFlags": flags,
        }
    return sessions


class Agy:
    def __init__(self):
        self.stamp = self.configured = None

    def sample(self):
        try:
            settings, key, expected = _entries()[0]
            stamp = settings.stat().st_mtime_ns if settings.is_file() else None
            if self.stamp != stamp:
                self.configured = stamp and json.loads(settings.read_bytes()).get(key) == expected
                self.stamp = stamp
            if not self.configured:
                return {}, "not configured"
            return _sessions(), "live"
        except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError,
                AttributeError, RecursionError):
            return {}, "offline"

    def close(self):
        pass  # No persistent connection or worker.


def main(mode):
    data = {}
    try:
        data = json.load(sys.stdin)
        if mode == "status":
            _report(data)
        elif mode == "hook":
            _question(data)
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError,
            AttributeError, RecursionError):
        pass  # Monitoring must never interrupt a session or print private data.
    if mode == "hook":
        # PreToolUse requires a decision. "allow" delegates to later hooks and
        # the default policy. It does not bypass approval checks.
        pre = isinstance(data, dict) and data.get("hookEventName") == "PreToolUse"
        print('{"decision":"allow"}' if pre else "{}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) == 2 else "")
