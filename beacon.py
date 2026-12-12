"""Agent Beacon. One watcher owns the USB port and feeds the menu bar."""

import argparse
from contextlib import suppress
import fcntl
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import activity
import agy_status
import board
import menubar
from claude_status import Claude
from codex_status import Codex
from firmware.main import frame

JOBS = board.LOCAL / "jobs"
LABEL = "local.agent-beacon"
LOG = board.LOCAL / "beacon.log"
COLORS = {
    "work": "breathing cyan", "approval": "double amber", "input": "pulsing violet",
    "done": "fading green", "error": "triple red", "idle": "dim green", "off": "dark",
}


def run_job(command):
    JOBS.mkdir(parents=True, exist_ok=True)
    # The lock is released by the OS even if this process dies unexpectedly.
    with tempfile.NamedTemporaryFile(dir=JOBS, suffix=".running", delete=False) as marker:
        fcntl.flock(marker, fcntl.LOCK_EX)
        code = 1
        try:
            code = subprocess.run(command).returncode
            return code if code >= 0 else 128 - code
        finally:
            path = Path(marker.name)
            path.touch()
            path.rename(path.with_suffix(".done" if code == 0 else ".error"))


def jobs():
    running = 0
    recent = set()
    for path in JOBS.glob("*"):
        with suppress(FileNotFoundError):
            if path.suffix == ".running":
                with path.open("rb") as file:
                    try:
                        fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        running += 1
                    else:
                        if time.time() - path.stat().st_mtime > 10:
                            path.unlink()
            elif path.suffix in (".error", ".done"):
                if time.time() - path.stat().st_mtime < 5:
                    recent.add(path.suffix[1:])
                else:
                    path.unlink()
    return running, recent


class Indicator:
    def __init__(self):
        self.was_active = False
        self.last_source = None
        self.finished_until = 0

    def choose(self, threads, source, running, recent, now):
        active = [s for s in threads.values() if s["type"] == "active"]
        flags = {f for status in active for f in status.get("activeFlags", [])}
        count = len(active) + running
        if source != self.last_source:
            self.finished_until = 0
        elif self.was_active and not count:
            self.finished_until = now + 5
        self.was_active = count > 0
        self.last_source = source
        if "waitingOnApproval" in flags:
            return "approval", count
        if "waitingOnUserInput" in flags:
            return "input", count
        if "error" in recent or any(s["type"] == "systemError" for s in threads.values()):
            return "error", count
        if count:
            return "work", count
        if now < self.finished_until or "done" in recent:
            return "done", 0
        return ("off" if source.startswith("offline") else "idle"), 0


def describe(state, count):
    return f"{state:8}  {COLORS[state]:16}  {count} active"


def dot(rgb):
    if not any(rgb):
        return "\033[90m○\033[0m"
    # Bring the low LED brightness range up to terminal brightness.
    color = ";".join(str(min(255, round(42 * channel ** 0.5))) for channel in rgb)
    return f"\033[38;2;{color}m●\033[0m"


def preview_line(state, count, elapsed):
    rgb, blue = frame(state, min(5, count), elapsed)
    pins = f"RGB {dot(rgb)}  15 {dot((0, 7, 36) if blue else (0, 0, 0))}"
    examples = "  ".join(f"{dot(frame(s, 0, elapsed % 5000)[0])} {s}"
                         for s in ("work", "approval", "input", "done", "error"))
    return f"{pins}   │   {examples}"


def demo(light):
    for state, count, seconds in (("work", 2, 3), ("approval", 1, 3), ("input", 1, 2),
                                  ("error", 0, 2), ("done", 0, 3), ("idle", 0, 1)):
        light.send(state, count)
        print("USB acknowledged  " + describe(state, count))
        time.sleep(seconds)


def monitor(light=None, once=False, menu=None, providers=None):
    codex, indicator = Codex(), Indicator()
    providers = providers or {}
    previous = None
    animate = (light is None and not once and sys.stdout.isatty()
               and os.getenv("TERM") != "dumb" and "NO_COLOR" not in os.environ
               and shutil.get_terminal_size().columns >= 74)
    if not once:
        print("Watching local agents and jobs. Ctrl-C stops the watcher.")
    if animate:
        print("The current LEDs are on the left. Sample patterns are on the right.")
    start = time.monotonic()
    try:
        while True:
            if menu:
                menu.poll()
            threads, sources = activity.sample(codex, providers)
            if once and sources.get("Claude Code") == "starting":
                providers["Claude Code"].worker.join(timeout=4.5)
                threads, sources = activity.sample(codex, providers)
            source = activity.availability(sources)
            running, recent = jobs()
            state, count = indicator.choose(threads, source, running, recent, time.monotonic())
            muted = bool(menu and menu.muted)
            link, usb = ("menu only" if menu else "preview"), "none"
            if light:
                try:
                    if muted:
                        light.send("off", 0)
                    else:
                        light.send(state, count)
                    link = "USB muted" if muted else "USB acknowledged"
                    usb = "connected"
                except board.USB_ERRORS as exc:
                    light.close()
                    usb = "disconnected"
                    link = f"USB disconnected, retrying ({exc})"
            if menu:
                menu.send(activity.snapshot(threads, sources, state, count, usb, running, muted))
            source = " · ".join(f"{key} {value}" for key, value in sources.items())
            current = (state, count, link, source)
            if current != previous:
                if animate:
                    print("\r\033[K", end="")
                if not previous or previous[0] != state:
                    start = time.monotonic()
                print(f"{time.strftime('%H:%M:%S')}  {describe(state, count)}  |  {source}  |  {link}")
                previous = current
            if once:
                return
            if animate:
                until = time.monotonic() + 1
                while time.monotonic() < until:
                    elapsed = int((time.monotonic() - start) * 1000)
                    print("\r" + preview_line(state, count, elapsed), end="", flush=True)
                    time.sleep(0.04)
            else:
                time.sleep(1)
    finally:
        if animate:
            print()
        codex.close()
        for adapter in providers.values():
            adapter.close()
        if menu:
            menu.close()


def background_status():
    if sys.platform != "darwin":
        return "unavailable"
    result = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
                            capture_output=True, text=True)
    if result.returncode:
        return "stopped"
    return "running" if "state = running" in result.stdout else "inactive"


def background(mode):
    """Register the project-local job in this macOS login only."""
    if sys.platform != "darwin":
        raise RuntimeError("Use ./beacon watch in a terminal on this platform.")
    domain = f"gui/{os.getuid()}"
    state = background_status()
    if mode == "stop":
        if state != "stopped":
            subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=True)
        print("Stopped the background watcher.")
        return
    if state == "running":
        print("The background watcher is already running.")
        return
    if state == "inactive":
        subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=True)
    menubar.build()
    with (board.LOCAL / "usb.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("The foreground watcher or installer is still running.") from None
    plist = board.LOCAL / (LABEL + ".plist")
    config = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-u", str(board.ROOT / "beacon.py"), "watch", "--menu"],
        "WorkingDirectory": str(board.ROOT),
        "EnvironmentVariables": {"CODEX_HOME": str(Codex().home),
                                 "CLAUDE_CONFIG_DIR": str(Claude().home.absolute())},
        "RunAtLoad": True,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }
    plist.write_bytes(plistlib.dumps(config))
    subprocess.run(["launchctl", "bootstrap", domain, plist], check=True)
    time.sleep(0.5)
    if background_status() != "running":
        raise RuntimeError(f"The watcher failed to start. See {LOG}")
    print(f"Started the watcher for this login. See {LOG}")


def main():
    parser = argparse.ArgumentParser(prog="beacon", description="Agent Beacon · menu bar and USB status light")
    commands = parser.add_subparsers(dest="mode")
    for mode, help_text in (
        ("probe", "identify the ESP32 and flash size without writing flash"),
        ("setup", "back up flash, confirm installation, demo, then watch"),
        ("update", "replace only main.py on the paired MicroPython board"),
        ("pair", "pair a board that already runs Beacon without flashing"),
        ("init", "install dependencies and build the macOS menu"),
        ("build-menu", "compile the native menu bar companion"),
        ("menu-demo", "preview the menu with example data, without USB"),
        ("enable-agy", "enable status and question reporting for Antigravity CLI"),
        ("disable-agy", "remove this checkout's Antigravity CLI integration"),
        ("start", "run in the background for this Mac login"),
        ("stop", "stop the background Mac watcher"),
        ("demo", "show every LED pattern on the paired board"),
        ("preview", "watch in this terminal without using USB"),
        ("status", "print a single status sample without using USB"),
    ):
        commands.add_parser(mode, help=help_text)
    watch = commands.add_parser("watch", help="run in the foreground")
    watch.add_argument("--menu", action="store_true", help="show the macOS menu bar companion")
    run = commands.add_parser("run", help="report a command to an already running watcher")
    run.add_argument("command", nargs=argparse.REMAINDER)
    restore = commands.add_parser("restore", help="restore a verified backup to the same board")
    restore.add_argument("filename", help="a .bin file from .local/backups/")
    args = parser.parse_args()
    if args.mode in ("init", "build-menu", "menu-demo"):
        menubar.build()
        if args.mode == "menu-demo":
            menubar.demo()
        else:
            print("Menu ready. Run ./beacon start to launch Agent Beacon.")
        return
    if args.mode in ("enable-agy", "disable-agy"):
        if args.mode == "enable-agy":
            agy_status.install()
            print("Antigravity CLI monitoring enabled. Start a new agy session to use it.")
        else:
            agy_status.uninstall()
            print("Removed matching Antigravity CLI integration entries.")
        return
    if args.mode == "run":
        if not args.command:
            parser.error("Give a command to run, e.g. ./beacon run npm test")
        return run_job(args.command)
    if args.mode == "status":
        state = background_status()
        if state == "running" and LOG.exists():
            print("Background watcher running. Latest change recorded by the watcher")
            with LOG.open("rb") as file:
                file.seek(max(0, LOG.stat().st_size - 2048))
                lines = file.read().decode(errors="replace").splitlines()
            last = next((line for line in reversed(lines) if "  |  " in line), None)
            print(last or (lines[-1] if lines else "Starting…"))
            return
        if state in ("stopped", "inactive"):
            print(f"Background watcher {state}. Run ./beacon start to start it.")
    if args.mode in ("preview", "status"):
        monitor(once=args.mode == "status", providers={"Claude Code": Claude(), "agy": agy_status.Agy()})
        return
    if args.mode in ("start", "stop"):
        background(args.mode)
        return

    with_menu = getattr(args, "menu", False)
    if with_menu:
        menubar.build()
    board.LOCAL.mkdir(exist_ok=True)
    # Keep concurrent watchers and installers from interrupting each other.
    with (board.LOCAL / "usb.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another watcher is using USB. Use ./beacon stop or Ctrl-C first.") from None
        if args.mode == "pair":
            board.pair()
            return
        if args.mode == "probe":
            board.esptool(board.select_board(), "flash-id")
            monitor(once=True)
            return
        if args.mode == "restore":
            board.restore(args.filename)
            return
        if args.mode == "setup" and not board.install():
            return
        if args.mode == "update":
            board.upload(board.paired())
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        light = None if with_menu and not board.PAIR.is_file() else board.Light(board.paired())
        try:
            if args.mode in ("setup", "demo", "update"):
                demo(light)
            if args.mode != "demo":
                monitor(light, menu=menubar.Menu() if with_menu else None,
                        providers={"Claude Code": Claude(), "agy": agy_status.Agy()})
        finally:
            if light and light.port:
                with suppress(*board.USB_ERRORS):
                    light.send("off", 0)
                light.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(130)
    except (*board.USB_ERRORS, RuntimeError, subprocess.CalledProcessError, EOFError, ImportError, ValueError) as error:
        sys.exit(f"Beacon stopped. {error}")
