# Agent Beacon

Agent Beacon puts a colored dot and an active count in the Mac menu bar. Click the dot to see which Codex, Claude Code or Antigravity CLI sessions need a decision and which are still working. Plug in an ESP32-C6 SuperMini to mirror the signal on your desk.

<img src="menu/preview.png" alt="Example Agent Beacon menu showing a Codex approval, a Claude Code question and two working sessions" width="370">

The screenshot shows sample sessions. Try them locally with `./beacon menu-demo`. **Next example** cycles through approval, question, working and idle. The preview leaves the board and your agents alone.

## Quick start

Use a Mac with macOS 13 or later, Python 3.11 or newer, Git and Apple's Command Line Tools for Swift. If `xcrun swiftc --version` fails, install the tools with `xcode-select --install`. Setup needs internet access for Python packages. The menu builds locally.

```sh
git clone https://github.com/hugomrdz/agent-beacon.git
cd agent-beacon
./beacon init
```

**If someone gave you a board already running Beacon**, plug it in with a USB data cable and run the following commands. Pairing sends a test signal and checks the acknowledgement. It leaves the firmware intact.

```sh
./beacon pair
./beacon start
```

**For the menu alone**, skip pairing and run `./beacon start`. You can connect a board later with `./beacon stop`, `./beacon pair` and `./beacon start`.

**For a new board**, follow [Install firmware](#install-firmware) below. Use `./beacon setup` only when you intend to replace the existing program.

## Using the light

The first matching row wins. The menu always lists separate outstanding requests, even if the desk LED is muted. Make decisions and answer questions in the original agent.

| Desk RGB | Meaning |
| --- | --- |
| Double amber flash | Approval needed |
| Long violet pulse | Input needed, including unanswered Codex question cards during work |
| Triple red flash | Agent reports a system error or a wrapped command failed |
| Breathing cyan | Work in progress |
| Green fade | Activity ended or a wrapped command succeeded. Check the agent for the outcome. |
| Steady dim green | All threads and commands are idle |
| Dark | Muted, stopped, offline or no USB heartbeat for six seconds |

The menu dot stays blue when idle and gray when offline. For other states it matches the desk light. The count includes active conversations and wrapped commands. Loaded idle sessions have their own list. Codex subagents are grouped under a loaded parent, and a waiting child raises the parent's alert. The small blue LED ticks once per active conversation or command every four seconds, up to five.

- Select a session for its project folder, active subagents if available, **Copy session ID** and **Show in Finder**.
- Expand **Sources** to check which agents are connected. **Mute desk LED** silences the programmable lights until you unmute or restart the watcher.
- **Quit Beacon** stops both the menu and watcher. Run `./beacon start` to bring them back.

## Connect the agents

| Tool | What Beacon reads | Setup |
| --- | --- | --- |
| Codex | Local [app-server thread metadata and runtime flags](https://developers.openai.com/codex/app-server/#track-thread-status-changes) plus structured question IDs from the local turn index | Automatic when your client exposes its local control socket |
| Claude Code | [`claude agents --json`](https://code.claude.com/docs/en/agent-view#list-sessions-as-json) for interactive and background sessions | Automatic with a compatible Claude Code CLI |
| Antigravity CLI (`agy`) | [Status line](https://antigravity.google/docs/cli/statusline/) events for work and approvals plus [tool hooks](https://antigravity.google/docs/hooks/) for structured questions | Run `./beacon enable-agy`, then start a new interactive session |

**Codex.** The watcher polls the current user's loaded threads about once per second. It reads metadata without subscribing or responding to server requests. It checks the current turn in `$CODEX_HOME/thread_history_1.sqlite` in read-only mode, matching async questions and replies by call ID and question index. A card normally stays visible until answered or its turn ends. If the next two chat messages are a typed follow-up from the client and a normal response from Codex, Beacon treats the earlier card as superseded. This is a heuristic. A follow-up on another subject can also silence that card. A progress update alone never clears it. Explicit runtime input and approval flags always take priority. Local history can still report activity and structured questions if the socket is down. Approval alerts require the socket. The history schema is internal and can change. Other servers and remote clients may be outside its view.

**Claude Code.** Beacon runs the session listing in a short-lived subprocess. It polls about every 4 seconds while active, 12 seconds when idle and 60 seconds when empty. Changes to the local sessions directory can wake it sooner. It recognizes permission and sandbox waits, input requests and other blocked sessions. The watcher never opens Claude transcripts or changes Claude settings.

**Antigravity CLI.** Enabling integration adds a command alongside the default status line in `~/.gemini/antigravity-cli/settings.json` and a named group in `~/.gemini/config/hooks.json`. Existing custom status lines are left alone. The shared hook group observes `ask_question` before and after use and clears open questions on Stop. Its pre-hook delegates to normal policy. It never auto-approves. Only sessions reported by the interactive CLI are tracked. Print mode and the standalone IDE are outside this integration. Queued user messages never trigger a question alert.

The installer saves existing changed files privately in `.local/agy-backup-*`. Run `./beacon disable-agy` **before moving or deleting the checkout** to remove its entries and session records. Enable it again from the new folder if needed. The integration stores absolute paths, so install from a checkout you trust and control.

Plain text questions in chat have no reliable signal across these tools. The menu tracks structured requests. It never attempts to interpret conversation prose.

## Install firmware

Use an ESP32-C6 SuperMini with native USB Serial/JTAG, an addressable RGB LED on GPIO8 and an active-high LED on GPIO15. Confirm the pinout of your board revision against the [MakerGO definition](https://github.com/espressif/arduino-esp32/blob/master/variants/makergo_c6_supermini/pins_arduino.h). Close serial monitors and connect one board.

```sh
./beacon stop
./beacon probe
./beacon setup
```

1. Probe checks the chip with [esptool](https://docs.espressif.com/projects/esptool/en/latest/esp32c6/esptool/basic-commands.html) and resets it. With multiple boards, specify a port, for example `BEACON_PORT=/dev/cu.usbmodem2101 ./beacon setup`.
2. Setup downloads a pinned [MicroPython ESP32-C6 image](https://micropython.org/download/ESP32_GENERIC_C6/), checks its SHA-256 and image headers, reads the full existing flash into `.local/backups/` and verifies the readout against the board. Keep the backup and checksum together and private.
3. **Typing INSTALL erases the existing program and files.** Press Return to cancel. Keep the cable connected through flashing, uploading [main.py](firmware/main.py) and the LED demo.
4. The foreground watcher starts. Press Ctrl-C, then run `./beacon start` to use the menu bar.

For a different pin layout, adjust the constants in `firmware/main.py` before setup. After installation, `./beacon update` replaces just that file and runs the demo. Run `./beacon stop` before pairing, probing, updating, running a hardware demo or restoring.

To restore a backup on the same board, run `./beacon restore .local/backups/NAME.bin`. Beacon checks the device identifier and SHA-256 before asking you to type `RESTORE`. Restoring overwrites the flash and clears the pairing.

## Commands and troubleshooting

| Command | Use |
| --- | --- |
| `./beacon start` | Run the menu and watcher for this macOS login |
| `./beacon status` | Show the latest change or take a fresh sample while stopped |
| `./beacon stop` | Unload the watcher and turn off both programmable LEDs |
| `./beacon watch --menu` | Run in the foreground with the menu until Ctrl-C |
| `./beacon` | Run the paired board in the foreground without the menu |
| `./beacon preview` | Watch live status in Terminal without USB |
| `./beacon demo` | Cycle through patterns on the paired board |
| `./beacon run sleep 8` | Include a terminal job in the count and report its exit status |

- **Cable changed.** The watcher retries the paired USB serial number automatically. `USB acknowledged` confirms the board processed a signal. The menu keeps working during disconnects.
- **Green flash by BAT.** Some SuperMini boards have a separate [charging indicator](https://deepbluembedded.com/esp32-c6-super-mini-pinout-datasheet-schematic/). It may flash on USB power without a battery. The mute button controls only the programmable LEDs.
- **After logout or restart.** Run `./beacon start` again. The current-session LaunchAgent is `local.agent-beacon`. There is no automatic login item. The Python watcher owns USB and feeds one native Swift menu process over pipes. They share a lifecycle. No HTTP server is required.
- **From another directory.** Use an absolute path, for example `~/Dev/tools/agent-beacon/beacon run npm test`. Only commands you wrap are counted. They keep their original working directory and exit status.

## Local data and tests

The watcher sends only the state and capped count over USB. Session titles, project paths and IDs go to the menu through a local pipe. The status log records changes in state, count, source and connection. Antigravity session metadata stays in `.local/agy/` until cleanup. Keep `.local/` and `.venv/` private. Share this repository or the flashed board, never a zip of a working checkout with its hidden files.

Run `python3 -m unittest -v` for offline tests. They use synthetic sessions, temporary homes, simulated USB and firmware, and require no signed-in agent or board. Run `./beacon menu-demo` to check the native interface.
