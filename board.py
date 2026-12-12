"""USB discovery, opt-in installation and acknowledged LED commands."""

from contextlib import closing, suppress
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import termios
import time
import urllib.request


ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
PAIR = LOCAL / "board-id"
IMAGE = "ESP32_GENERIC_C6-20260824-v1.29.0.bin"
IMAGE_SHA256 = "3688ba4e2c3949e639f5772e99fdb0efa1258b162a496133f78c108434195c89"
URL = "https://micropython.org/resources/firmware/" + IMAGE
# macOS can report unplug during tcflush as termios.error, outside OSError.
USB_ERRORS = (OSError, termios.error)


def devices():
    """Map native Espressif USB Serial/JTAG ports to stable device identifiers."""
    from serial.tools.list_ports import comports
    return {p.device: p.serial_number for p in comports()
            if (p.vid, p.pid) == (0x303A, 0x1001) and p.serial_number}


def select_board():
    ports = devices()
    port = os.getenv("BEACON_PORT")
    if port is None and len(ports) == 1:
        port = next(iter(ports))
    if port not in ports:
        raise RuntimeError("Connect one Espressif USB Serial/JTAG board or set BEACON_PORT. "
                           f"Detected ports: {', '.join(ports) or 'none'}")
    return ports[port]


def resolve(board_id, wait=0):
    deadline = time.monotonic() + wait
    while True:
        matching = [p for p, serial in devices().items() if serial == board_id]
        if len(matching) == 1:
            return matching[0]
        if time.monotonic() >= deadline:
            raise OSError("Waiting for the selected Espressif board")
        time.sleep(0.25)


def esptool(board_id, *args, after="hard-reset"):
    port = resolve(board_id, wait=8)
    subprocess.run([sys.executable, "-m", "esptool", "--chip", "esp32c6",
                    "--port", port, "--after", after, *args], check=True)


def download(*, expected_sha256=None):
    print(f"Downloading {URL}")
    with urllib.request.urlopen(URL, timeout=45) as response:
        data = response.read(4 * 1024 * 1024)
        length = response.headers.get("Content-Length")
        if length is not None and len(data) != int(length):
            raise RuntimeError("Incomplete firmware download. No flash changes were made.")
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256:
        raise RuntimeError("MicroPython download does not match the pinned SHA-256. Stopping.")
    # Check image magic, ESP32-C6 chip ID, and the second image at the app offset.
    if not (512 * 1024 < len(data) < 4 * 1024 * 1024) or any(
        data[offset] != 0xE9 or data[offset + 12:offset + 14] != b"\x0d\x00"
        for offset in (0, 0x10000)
    ):
        raise RuntimeError("Download is not a complete ESP32-C6 firmware image")
    # ESP-IDF images normally carry an appended SHA-256 over header, segments and padding.
    for start in (0, 0x10000):
        end = start + 24
        for _ in range(data[start + 1]):
            end += 8 + int.from_bytes(data[end + 4:end + 8], "little")
        end = (end + 16) & ~15
        if end > len(data) or (data[start + 23] == 1 and
                              hashlib.sha256(data[start:end]).digest() != data[end:end + 32]):
            raise RuntimeError("Firmware failed its image integrity check. Stopping.")
    path = LOCAL / IMAGE
    path.write_bytes(data)
    return path


def backup(board_id):
    folder = LOCAL / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha256(board_id.encode()).hexdigest()[:8]
    path = folder / (prefix + ".bin")
    temp = path.with_suffix(".partial")
    checksum = path.with_suffix(".sha256")
    if path.exists() or temp.exists() or checksum.exists():
        raise RuntimeError("Backup name already in use. Try again in a second.")
    # Flash may include credentials. Restrict access before esptool writes any bytes.
    temp.touch(mode=0o600, exist_ok=False)
    # Don't let the original program boot and change NVS before verification.
    esptool(board_id, "read-flash", "--no-progress", "0", "ALL", temp, after="no-reset")
    if temp.stat().st_size not in (4 << 20, 8 << 20, 16 << 20):
        raise RuntimeError("Unexpected flash size. Keeping the readout and stopping.")
    esptool(board_id, "verify-flash", "0", temp)
    temp.rename(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    checksum.touch(mode=0o600, exist_ok=False)
    checksum.write_text(f"{digest}  {path.name}\n")
    print(f"Verified backup saved to {path}")
    return path


def restore(filename):
    board_id = select_board()
    image = LOCAL / "backups" / Path(filename).name
    suffix = hashlib.sha256(board_id.encode()).hexdigest()[:8]
    if not image.name.endswith(f"-{suffix}.bin"):
        raise RuntimeError("Select a .bin backup made for this USB device.")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    if image.with_suffix(".sha256").read_text().strip() != f"{digest}  {image.name}":
        raise RuntimeError("Backup checksum mismatch. Stopping.")
    print(f"Restoring {image.name} will overwrite all flash on {resolve(board_id)}.")
    if input("Type RESTORE to continue, or press Return to cancel: ").strip() == "RESTORE":
        esptool(board_id, "write-flash", "0", image)
        if PAIR.exists() and PAIR.read_text().strip() == board_id:
            PAIR.unlink()
        print("Backup restored. Run setup again if you want to install Beacon.")


def upload(board_id):
    time.sleep(2)
    port = resolve(board_id, wait=10)
    subprocess.run([sys.executable, "-m", "mpremote", "connect", port,
                    "fs", "cp", ROOT / "firmware/main.py", ":main.py", "+", "reset"], check=True)
    time.sleep(2)


def _save_pair(board_id):
    # Replace atomically so a failed write cannot truncate an existing pairing.
    PAIR.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=PAIR.parent) as folder:
        temp = Path(folder) / PAIR.name
        temp.touch(mode=0o600)
        temp.write_text(board_id)
        temp.replace(PAIR)


def pair():
    """Identify a board already running Beacon without touching its flash."""
    board_id = select_board()
    with closing(Light(board_id)) as light:
        light.send("idle", 0)
    _save_pair(board_id)
    print("Paired with the board running Beacon.")
    return True


def install():
    board_id = select_board()
    LOCAL.mkdir(exist_ok=True)
    esptool(board_id, "flash-id")
    image = download(expected_sha256=IMAGE_SHA256)
    backup(board_id)
    print(f"Ready to erase the ESP32-C6 on {resolve(board_id, wait=8)} and replace "
          "its firmware and files with MicroPython and Agent Beacon.")
    if input("Type INSTALL to continue, or press Return to cancel: ").strip() != "INSTALL":
        print("Cancelled. The original firmware is unchanged.")
        return False
    esptool(board_id, "write-flash", "--erase-all", "0", image)
    _save_pair(board_id)
    upload(board_id)
    return True


def paired():
    if not PAIR.is_file():
        raise RuntimeError("Use ./beacon pair for a board running Beacon, ./beacon setup to "
                           "install it, or ./beacon preview without a board.")
    return PAIR.read_text().strip()


class Light:
    def __init__(self, board_id):
        self.board_id = board_id
        self.port = None

    def send(self, state, count):
        if self.port is None:
            from serial import Serial
            self.port = Serial(resolve(self.board_id), baudrate=115200, timeout=0.15,
                               write_timeout=1, exclusive=True)
        payload = f"{state} {min(5, count)}".encode("ascii")
        self.port.reset_input_buffer()
        self.port.write(b"!C6 " + payload + b"\n")
        until = time.monotonic() + 1
        while time.monotonic() < until:
            if self.port.read_until(b"\n", size=128).strip() == b"C6 OK " + payload:
                return
        raise OSError("No Agent Beacon acknowledgement. Check the board or run ./beacon update.")

    def close(self):
        port, self.port = self.port, None
        if port is not None:
            # A removed device may fail even during close. Always rediscover by ID.
            with suppress(*USB_ERRORS):
                port.close()
