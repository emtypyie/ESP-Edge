"""Functional validation of a firmware build in Espressif's QEMU (esp32s3 machine).

What this checks: the image boots with the config's settings, the RT timer and
task start on the intended core, the UART protocol works, every on-board
stressor runs, the trace path delivers every cycle with no drops, buffers land
in the memory the config promises, and the dump parses into the analysis
pipeline.

What it cannot check: QEMU does not model caches, the shared SPI0/1 bus, bus
contention, real instruction timing or Wi-Fi. Timing numbers from QEMU say
nothing about the hardware and must never be reported as results. Runs saved
from here are tagged `simulator=qemu`, and figures made from them are
watermarked.

Needs `qemu-system-xtensa` from `python $IDF_PATH/tools/idf_tools.py install qemu-xtensa`
(on Linux also the libslirp0 package) and esptool.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import protocol

# eFuse image for chip revision v0.3, as used by `idf.py qemu` for esp32s3.
_EFUSE_S3 = bytes.fromhex("00" * 37 + "0c" + "00" * (1024 - 38))

# Scenario: (RUN arguments, expectations). Short runs: QEMU is slower than real time.
SCENARIO = [
    ("stress=S0 secs=2", {}),
    ("stress=S1 secs=2 ai=kws gap_ms=5", {"ai_jobs": True}),
    ("stress=S1 secs=2 ai=ic gap_ms=5", {"ai_jobs": True}),
    ("stress=S1 secs=3 ai=vww gap_ms=5", {"ai_jobs": True}),
    ("stress=S1 secs=2 ai=fft ws_kb=64 gap_ms=5", {"ai_jobs": True}),
    ("stress=S1 secs=2 ai=sweep ws_kb=128 gap_ms=5", {"ai_jobs": True}),
    # Just above the 16 KB malloc threshold: must still be in PSRAM in A and B.
    ("stress=S1 secs=2 ai=sweep ws_kb=24 gap_ms=5", {"ai_jobs": True}),
    ("stress=S4 secs=2 flash=both flash_ms=50", {"flash_ops": True}),
    ("stress=S5 secs=2 ai=kws flash=nvs", {"ai_jobs": True, "flash_ops": True}),
    ("stress=S4 secs=2 exec=isr flash=both flash_ms=50", {"flash_ops": True, "isr": True}),
]

EXPECT = {  # config -> (rt core, timer core, rt_ws_mem, ipc)
    "A": (None, 0, "psram", "queue"),
    "B": (1, 1, "psram", "queue"),
    "C": (1, 1, "internal", "spsc"),
    "D": (1, 1, "internal", "spsc"),
}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_flash_image(build_dir: Path, out: Path):
    subprocess.run([sys.executable, "-m", "esptool", "--chip", "esp32s3", "merge_bin", "-o", str(out),
                    "--fill-flash-size", "16MB", "@flash_args"], cwd=build_dir, check=True,
                   stdout=subprocess.DEVNULL)


def start_qemu(flash_img: Path, workdir: Path, port: int, log: Path):
    qemu = shutil.which("qemu-system-xtensa")
    if not qemu:
        raise SystemExit("qemu-system-xtensa not found: python $IDF_PATH/tools/idf_tools.py install qemu-xtensa")
    efuse = workdir / "efuse.bin"
    efuse.write_bytes(_EFUSE_S3)
    args = [
        qemu, "-M", "esp32s3", "-m", "8M",  # the N16R8 has 8 MB of PSRAM
        "-drive", f"file={flash_img},if=mtd,format=raw",
        "-drive", f"file={efuse},if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32s3.efuse,property=drive,value=efuse",
        "-global", "driver=timer.esp32s3.timg,property=wdt_disable,value=true",
        "-global", "driver=ssi_psram,property=is_octal,value=true",
        "-nic", "user,model=open_eth",
        "-display", "none", "-monitor", "none",
        "-serial", f"tcp:127.0.0.1:{port},server=on,wait=on",
    ]
    return subprocess.Popen(args, stdout=log.open("w"), stderr=subprocess.STDOUT)


def check_run(cfg: str, run, exp: dict, secs: int) -> list[str]:
    errs = []
    m = run.meta
    rt = run.table("rt")
    want_rows = secs * 1000
    if m.get("config") != cfg:
        errs.append(f"config {m.get('config')} != {cfg}")
    if len(rt) != want_rows:
        errs.append(f"rt rows {len(rt)} != {want_rows}")
    for k in ("staging_drops", "trace_drops", "ipc_drops"):
        if int(m.get(k, 0)) != 0:
            errs.append(f"{k}={m.get(k)}")
    rt_core, timer_core, ws_mem, ipc = EXPECT[cfg]
    if int(m.get("timer_core", -9)) != timer_core:
        errs.append(f"timer_core {m.get('timer_core')} != {timer_core}")
    if m.get("rt_ws_mem") != ws_mem:
        errs.append(f"rt_ws_mem {m.get('rt_ws_mem')} != {ws_mem}")
    if m.get("ipc") != ipc:
        errs.append(f"ipc {m.get('ipc')} != {ipc}")
    if not rt.empty:
        if (rt["seq"].diff().dropna() < 1).any():
            errs.append("seq not increasing")
        if rt_core is not None and not (rt["core_s"] == rt_core).all():
            errs.append(f"RT ran off core {rt_core}")
        in_isr = (rt["flags"] & 0x4) != 0
        if exp.get("isr") and not in_isr.all():
            errs.append("exec=isr but records not flagged IN_ISR")
        if not exp.get("isr") and in_isr.any():
            errs.append("task mode but records flagged IN_ISR")
    tasks = run.table("tasks")
    if not tasks.empty and rt_core is not None:
        row = tasks[tasks["name"] == "rt"]
        if row.empty or int(row["core"].iloc[0]) != rt_core or int(row["priority"].iloc[0]) != 24:
            errs.append("rt task priority/affinity wrong in task table")
    if exp.get("ai_jobs"):
        if m.get("ai_err") != "ESP_OK":
            errs.append(f"ai_err={m.get('ai_err')}")
        if run.table("ai").empty:
            errs.append("no AI jobs logged")
        want_buf = "psram"
        if m.get("buffers_mem") != want_buf:
            errs.append(f"AI buffers in {m.get('buffers_mem')}, expected {want_buf}")
        if m.get("model_bytes", 0):
            want_model = "psram" if cfg in ("C", "D") else "flash"
            if m.get("model_mem") != want_model:
                errs.append(f"model in {m.get('model_mem')}, expected {want_model}")
    if exp.get("flash_ops"):
        fl = run.table("flash")
        if fl.empty:
            errs.append("no flash operations logged")
        elif (fl["err"] != 0).any():
            errs.append(f"flash ops with errors: {sorted(set(fl['err']))}")
    return errs


def validate(build_dir: Path, out: Path, timeout_boot=60.0) -> int:
    from .link import BoardLink

    build_dir = Path(build_dir).resolve()
    work = Path(tempfile.mkdtemp(prefix="espedge-qemu-"))
    img = work / "flash.bin"
    make_flash_image(build_dir, img)
    port = _free_port()
    qlog = work / "qemu.log"
    proc = start_qemu(img, work, port, qlog)
    failures = 0
    try:
        link = None
        for _ in range(50):  # QEMU opens the TCP server immediately; retry until it does
            try:
                link = BoardLink(f"socket://127.0.0.1:{port}", timeout=0.5)
                break
            except OSError:  # serial.SerialException is an OSError
                time.sleep(0.2)
        if link is None or not link.wait_ready(timeout=timeout_boot):
            print("FAIL: no READY from the firmware in QEMU")
            return 1
        cfg = link.config
        print(f"QEMU: config {cfg} booted")
        for args, exp in SCENARIO:
            secs = int(args.split("secs=")[1].split()[0])
            rid = f"qemu-{cfg}-s{SCENARIO.index((args, exp))}"
            t0 = time.time()
            try:
                text = link.run(f"id={rid} {args}", timeout=240)
                run = protocol.parse_dump(text)
                errs = check_run(cfg, run, exp, secs)
                protocol.save_run(run, out, {"simulator": "qemu"})
            except Exception as e:  # noqa: BLE001
                errs = [f"{type(e).__name__}: {e}"]
            status = "ok  " if not errs else "FAIL"
            failures += bool(errs)
            print(f"  {status} {args:48s} ({time.time() - t0:5.1f} s)" + ("" if not errs else "  " + "; ".join(errs)))
            link.wait_ready(timeout=10, poke=False)
        link.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if failures and qlog.exists():
            print(qlog.read_text()[-2000:])
        shutil.rmtree(work, ignore_errors=True) if not failures else None
    print(f"config {cfg}: {len(SCENARIO) - failures}/{len(SCENARIO)} scenarios passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(validate(Path(sys.argv[1]), Path(os.environ.get("OUT", "data/qemu"))))
