"""Network stress generators aimed at the board (S2, S3, S5).

Profiles (comma-separated):
  udp-open    UDP datagrams to the port the board listens on (default 5001):
              every packet goes through the Wi-Fi driver, LwIP and a socket.
  udp-closed  UDP datagrams to a closed port (default 5002): driver + LwIP only,
              the stack answers with ICMP port-unreachable.
  icmp        ICMP echo requests (needs root / CAP_NET_RAW for a raw socket).
  mqtt        Publishes to espedge/flood on the broker the board subscribes to.

Each generator runs in its own process so one slow sender does not throttle
the others. Rates are per process; 0 means as fast as possible.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import socket
import struct
import time


def _pace(rate_pps):
    if rate_pps <= 0:
        return lambda: None
    interval = 1.0 / rate_pps
    nxt = [time.perf_counter()]

    def wait():
        nxt[0] += interval
        d = nxt[0] - time.perf_counter()
        if d > 0:
            time.sleep(d)
        elif d < -1.0:
            nxt[0] = time.perf_counter()
    return wait


def _udp(ip, port, size, rate, stop, counter):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = os.urandom(size)
    wait = _pace(rate)
    n = 0
    while not stop.is_set():
        try:
            s.sendto(payload, (ip, port))
            n += 1
        except OSError:
            time.sleep(0.001)
        wait()
    with counter.get_lock():
        counter.value += n


def _checksum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f"!{len(b) // 2}H", b))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


def _icmp(ip, size, rate, stop, counter):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except PermissionError:
        print("[flood] icmp: needs root (Linux) or an Administrator terminal (Windows); skipping")
        return
    wait = _pace(rate)
    ident = os.getpid() & 0xFFFF
    payload = b"\x5a" * size
    seq = n = 0
    while not stop.is_set():
        hdr = struct.pack("!BBHHH", 8, 0, 0, ident, seq & 0xFFFF)
        pkt = struct.pack("!BBHHH", 8, 0, _checksum(hdr + payload), ident, seq & 0xFFFF) + payload
        try:
            s.sendto(pkt, (ip, 0))
            n += 1
        except OSError:
            time.sleep(0.001)
        seq += 1
        wait()
    with counter.get_lock():
        counter.value += n


def _mqtt(broker, size, rate, stop, counter):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("[flood] mqtt: pip install paho-mqtt; skipping")
        return
    from urllib.parse import urlparse
    u = urlparse(broker if "://" in broker else f"mqtt://{broker}")
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"espedge-flood-{os.getpid()}")
    c.connect(u.hostname, u.port or 1883)
    c.loop_start()
    wait = _pace(rate)
    payload = os.urandom(size)
    n = 0
    while not stop.is_set():
        c.publish("espedge/flood", payload, qos=0)
        n += 1
        wait()
    c.loop_stop()
    c.disconnect()
    with counter.get_lock():
        counter.value += n


class Flood:
    """Context manager: `with Flood(ip, "udp-open,icmp"): ...`"""

    def __init__(self, ip, profiles="udp-open", rate=0, size=1024, procs=2, open_port=5001,
                 closed_port=5002, broker=None):
        self.ip = ip
        self.profiles = [p.strip() for p in profiles.split(",") if p.strip()] if profiles else []
        self.rate, self.size, self.procs = rate, size, procs
        self.open_port, self.closed_port, self.broker = open_port, closed_port, broker
        self.stop = mp.Event()
        self.counter = mp.Value("Q", 0)
        self.workers: list[mp.Process] = []
        self.started = self.stopped = 0.0

    def start(self):
        self.stop.clear()
        for p in self.profiles:
            for _ in range(self.procs if p.startswith("udp") else 1):
                if p == "udp-open":
                    args = (_udp, (self.ip, self.open_port, self.size, self.rate, self.stop, self.counter))
                elif p == "udp-closed":
                    args = (_udp, (self.ip, self.closed_port, self.size, self.rate, self.stop, self.counter))
                elif p == "icmp":
                    args = (_icmp, (self.ip, min(self.size, 1400), self.rate, self.stop, self.counter))
                elif p == "mqtt":
                    if not self.broker:
                        print("[flood] mqtt: no --broker given; skipping")
                        continue
                    args = (_mqtt, (self.broker, min(self.size, 256), self.rate, self.stop, self.counter))
                else:
                    raise ValueError(f"unknown flood profile {p!r}")
                w = mp.Process(target=args[0], args=args[1], daemon=True)
                w.start()
                self.workers.append(w)
        self.started = time.time()
        return self

    def halt(self):
        self.stop.set()
        for w in self.workers:
            w.join(timeout=3)
            if w.is_alive():
                w.terminate()
        self.workers.clear()
        self.stopped = time.time()

    @property
    def sent(self):
        return int(self.counter.value)

    def describe(self):
        return {"flood": ",".join(self.profiles) or "none", "flood_rate_pps": self.rate,
                "flood_size": self.size, "flood_procs": self.procs, "flood_sent": self.sent}

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.halt()
