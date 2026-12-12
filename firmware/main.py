"""SuperMini status light. Runs as main.py on MicroPython ESP32_GENERIC_C6."""

RGB_PIN = 8
BLUE_PIN = 15
BLUE_ACTIVE_HIGH = True
TIMEOUT_MS = 6000
STATES = ("idle", "work", "approval", "input", "done", "error", "off")
BLACK = (0, 0, 0)


def frame(state, count, ms):
    # Group short blue ticks with a long pause. Five ticks means five or more.
    phase = ms % 4000
    blue = phase < 360 * count and phase % 360 < 85
    if state == "work":
        # Soft cyan breath, always visible even at the darkest point.
        x = 1400 - abs(ms % 2800 - 1400)
        value = 3 + 29 * x * x // (1400 * 1400)
        rgb = (0, value * 2 // 3, value)
    elif state == "approval":
        t = ms % 1800
        rgb = (46, 15, 0) if t < 210 or 380 <= t < 590 else (3, 1, 0)
    elif state == "input":
        rgb = (29, 0, 35) if ms % 1800 < 850 else (3, 0, 4)
    elif state == "done":
        value = max(0, 32 - ms // 150)
        rgb = (0, value, value // 6)
    elif state == "error":
        t = ms % 2000
        rgb = (42, 0, 0) if t < 900 and t % 300 < 155 else (2, 0, 0)
    elif state == "idle":
        rgb = (0, 0, 2)
    else:
        return BLACK, False
    return rgb, blue


def decode(line):
    # Only a state and a clamped count cross the USB connection.
    parts = line.split()
    if (len(parts) == 3 and parts[0] == "!C6" and parts[1] in STATES
            and len(parts[2]) == 1 and parts[2] in "012345"):
        return parts[1], int(parts[2])
    return None


def main():
    import select
    import sys
    from time import ticks_ms, ticks_diff, sleep_ms
    from machine import Pin
    from neopixel import NeoPixel

    pixel = NeoPixel(Pin(RGB_PIN, Pin.OUT), 1)
    led = Pin(BLUE_PIN, Pin.OUT, value=int(not BLUE_ACTIVE_HIGH))
    poller = select.poll()
    poller.register(sys.stdin, select.POLLIN)
    line = ""
    state, count = "off", 0
    last_seen = previous = ticks_ms()
    elapsed = 0
    shown = None
    try:
        while True:
            ack = False
            now = ticks_ms()
            # Counting deltas keeps long-running displays smooth across ticks_ms wrap.
            elapsed = (elapsed + ticks_diff(now, previous)) % 252000
            previous = now
            for _ in range(64):
                if not poller.poll(0):
                    break
                ch = sys.stdin.read(1)
                if ch == "\n" or ch == "\r":
                    request = decode(line)
                    line = ""
                    if request:
                        if state != request[0]:
                            elapsed = 0
                        state, count = request
                        last_seen = now
                        ack = True
                elif ch == "!":
                    line = "!"
                elif len(line) < 32:
                    line += ch
                else:
                    line = ""
            if ticks_diff(now, last_seen) >= TIMEOUT_MS:
                state, count = "off", 0
            current = frame(state, count, elapsed)
            if current != shown:
                pixel[0] = current[0]
                pixel.write()
                led.value(int(current[1] == BLUE_ACTIVE_HIGH))
                shown = current
            if ack:
                print("C6 OK", state, count)
            sleep_ms(20)
    finally:
        pixel[0] = BLACK
        pixel.write()
        led.value(int(not BLUE_ACTIVE_HIGH))


if __name__ == "__main__":
    main()
