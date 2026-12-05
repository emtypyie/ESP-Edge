"""UART link to the benchmark firmware."""
from __future__ import annotations

import re
import time

READY_RE = re.compile(r"^READY config=(\w) ip=([\d.]+)")


class BoardLink:
    def __init__(self, port, baud=921600, timeout=0.2, reset=False):
        import serial
        # serial_for_url also accepts socket://host:port (e.g. the QEMU UART).
        self.ser = serial.serial_for_url(port, baudrate=baud, timeout=timeout, do_not_open=True)
        self.is_socket = port.startswith("socket://")
        if not self.is_socket:
            # Opening the port toggles DTR/RTS on most USB-UART bridges, which resets
            # the ESP32-S3. Keep both de-asserted unless a reset is wanted.
            self.ser.dtr = False
            self.ser.rts = False
        self.ser.open()
        self.config = None
        self.ip = None
        if reset:
            self.hard_reset()

    def hard_reset(self):
        if self.is_socket:
            return
        self.ser.rts = True   # EN low
        time.sleep(0.1)
        self.ser.rts = False
        time.sleep(0.1)

    def readline(self) -> str | None:
        b = self.ser.readline()
        return b.decode("utf-8", "replace").rstrip("\r\n") if b else None

    def send(self, line: str):
        self.ser.write((line + "\n").encode())
        self.ser.flush()

    def wait_ready(self, timeout=40.0, poke=True) -> bool:
        t_end = time.time() + timeout
        last_poke = 0.0
        while time.time() < t_end:
            if poke and time.time() - last_poke > 2.0:
                self.send("PING")
                last_poke = time.time()
            ln = self.readline()
            if ln is None:
                continue
            m = READY_RE.match(ln)
            if m:
                self.config, self.ip = m.group(1), m.group(2)
                return True
        return False

    def run(self, args: str, on_armed=None, on_begin=None, timeout=300.0, echo=None) -> str:
        """Send RUN, return the text from #BEGIN to #END (inclusive)."""
        self.ser.reset_input_buffer()
        self.send("RUN " + args)
        buf: list[str] = []
        capturing = False
        t_end = time.time() + timeout
        while time.time() < t_end:
            ln = self.readline()
            if ln is None:
                continue
            if echo and not capturing:
                echo(ln)
            if ln.startswith("#ERROR"):
                raise RuntimeError(ln)
            if ln.startswith("#ARMED") and on_armed:
                on_armed(ln)
            if ln.startswith("#BEGIN"):
                capturing = True
                if on_begin:
                    on_begin(ln)
            if capturing:
                buf.append(ln)
                if ln.startswith("#END"):
                    return "\n".join(buf) + "\n"
        raise TimeoutError(f"no #END from the board ({len(buf)} lines received)")

    def close(self):
        self.ser.close()
