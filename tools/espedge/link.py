"""UART link to the benchmark firmware."""
from __future__ import annotations

import re
import threading
import time

READY_RE = re.compile(r"^READY config=(\w) ip=([\d.]+)")


class BoardLink:
    def __init__(self, port, baud=921600, timeout=0.2, reset=False):
        import serial
        # serial_for_url also accepts socket://host:port (e.g. the QEMU UART).
        self.ser = serial.serial_for_url(port, baudrate=baud, timeout=timeout, do_not_open=True)
        self.timeout = timeout
        self.is_socket = port.startswith("socket://")
        if not self.is_socket:
            # Opening the port toggles DTR/RTS on most USB-UART bridges, which resets
            # the ESP32-S3. Keep both de-asserted unless a reset is wanted.
            self.ser.dtr = False
            self.ser.rts = False
        self.ser.open()
        if hasattr(self.ser, "set_buffer_size"):  # Windows: the default driver buffer is only 4 KB
            self.ser.set_buffer_size(rx_size=1 << 20)
        # A thread empties the port all the time. The dump arrives at ~92 kB/s, and
        # pyserial's readline() (one read call per byte) cannot be relied on to keep up,
        # nor can the caller while it is busy stopping the flood.
        self._buf = bytearray()
        self._cv = threading.Condition()
        self._closing = False
        self._error: Exception | None = None
        self._rx = threading.Thread(target=self._pump, daemon=True)
        self._rx.start()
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

    def _pump(self):
        try:
            while not self._closing:
                b = self.ser.read(max(1, self.ser.in_waiting))
                if b:
                    with self._cv:
                        self._buf += b
                        self._cv.notify()
        except (OSError, TypeError, AttributeError) as e:  # unplugged (SerialException is an OSError) or closed mid-read
            if not self._closing:
                with self._cv:
                    self._error = e
                    self._cv.notify()

    def readline(self) -> str | None:
        """Next complete line, or None if none arrives within the timeout."""
        with self._cv:
            self._cv.wait_for(lambda: b"\n" in self._buf or self._error, self.timeout)
            i = self._buf.find(b"\n")
            if i < 0:
                if self._error:
                    raise ConnectionError(f"serial port lost: {self._error}") from self._error
                return None
            b = bytes(self._buf[:i])
            del self._buf[:i + 1]
        return b.decode("utf-8", "replace").rstrip("\r")

    def flush_input(self):
        with self._cv:
            self._buf.clear()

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

    def wait_line(self, prefix: str, timeout=10.0) -> bool:
        t_end = time.time() + timeout
        while time.time() < t_end:
            ln = self.readline()
            if ln is not None and ln.startswith(prefix):
                return True
        return False

    def run(self, args: str, on_armed=None, on_begin=None, timeout=300.0, echo=None,
            quiet_after=None, on_quiet=None) -> str:
        """Send RUN, return the text from #BEGIN to #END (inclusive).

        on_quiet is called once, quiet_after seconds after #ARMED (or 30 s after RUN if the
        board never arms). It stops the flood when the recording must be over: a flood that
        saturates Core 0 can also starve the console task that would print #BEGIN.
        """
        self.flush_input()
        self.send("RUN " + args)
        buf: list[str] = []
        capturing = False
        t_end = time.time() + timeout
        t_quiet = time.time() + 30.0 if on_quiet else None
        while time.time() < t_end:
            if t_quiet and time.time() > t_quiet:
                t_quiet = None
                on_quiet()
            ln = self.readline()
            if ln is None:
                continue
            if echo and not capturing:
                echo(ln)
            if ln.startswith("#ERROR"):
                raise RuntimeError(ln)
            if ln.startswith("#ARMED"):
                if on_armed:
                    on_armed(ln)
                if t_quiet:
                    t_quiet = time.time() + (quiet_after or 0.0)
            if ln.startswith("#BEGIN"):
                capturing = True
                t_quiet = None
                if on_begin:
                    on_begin(ln)
            if capturing:
                buf.append(ln)
                if ln.startswith("#END"):
                    return "\n".join(buf) + "\n"
        raise TimeoutError(f"no #END from the board ({len(buf)} lines received)")

    def close(self):
        self._closing = True
        self._rx.join(timeout=2)
        self.ser.close()
