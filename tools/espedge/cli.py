"""Command line: python -m espedge <command> ...

  wifi      store Wi-Fi/MQTT settings on the board (no rebuild needed)
  run       run a stress campaign on a connected board (UART + optional flood)
  flood     flood the board's IP by hand (Ctrl-C to stop)
  analyze   compute metrics, write summary tables and IEEE figures
  qemu      boot builds in Espressif QEMU and check the protocol, stressors and trace path
  simulate  write synthetic runs (pipeline test only)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

from . import protocol

NET_STRESS = {"S2", "S3", "S5"}


def cmd_run(a):
    from .flood import Flood
    from .link import BoardLink

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    link = BoardLink(a.port, a.baud, reset=a.reset)
    if not link.wait_ready():
        print("board did not answer READY; check port/baud", file=sys.stderr)
        return 2
    print(f"board: config {link.config}, ip {link.ip}")
    stamp = dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    log = (out / "campaign.jsonl").open("a")
    failed = suspect = 0
    plan = [(s, e, r) for r in range(a.repeats) for s in a.stress for e in a.exec]
    for k, (stress, exec_mode, rep) in enumerate(plan, 1):
        run_id = f"{link.config}-{stress}-{exec_mode}-r{rep}-{stamp}"
        args = f"id={run_id} stress={stress} secs={a.secs} exec={exec_mode} " + " ".join(a.set or [])
        if a.broker:
            args += f" mqtt={a.broker}"
        flood = None
        if stress in NET_STRESS and a.flood != "none":
            if link.ip in (None, "0.0.0.0"):
                print("  board has no IP: skipping flood")
            else:
                flood = Flood(link.ip, a.flood, rate=a.rate, size=a.size, procs=a.procs, broker=a.broker).start()
        print(f"[{k}/{len(plan)}] {run_id}" + (f" (flood {a.flood})" if flood else ""))
        try:
            text = link.run(args, on_begin=lambda _l, f=flood: f and f.halt(),
                            timeout=a.secs + 120,
                            # warm-up + the firmware's own 5 s overtime limit + margin
                            quiet_after=a.secs + 8, on_quiet=flood.halt if flood else None)
            run = protocol.parse_dump(text)
        except (TimeoutError, RuntimeError, ValueError) as e:
            failed += 1
            print(f"    FAILED: {e}")
            log.write(json.dumps({"id": run_id, "failed": str(e)}) + "\n")
            log.flush()
            link.wait_ready(timeout=40)
            continue
        finally:
            if flood:
                flood.halt()
        extra = {"host_time": stamp, "repeat": rep}
        extra.update(flood.describe() if flood else {"flood": "none"})
        run.meta.update(extra)
        problems = protocol.check_run(run)
        extra["problems"] = "; ".join(problems)
        d = protocol.save_run(run, out, extra)
        log.write(json.dumps({"id": run_id, "dir": str(d), **extra}) + "\n")
        log.flush()
        print(f"    {run.meta.get('rows')} cycles -> {d}")
        for msg in problems:
            print(f"    CHECK: {msg}")
        suspect += bool(problems)
        link.wait_ready(timeout=10, poke=False)
        time.sleep(a.pause)
    link.close()
    print(f"done: {len(plan)} runs, {failed} failed, {suspect} with CHECK warnings")
    return 1 if failed or suspect else 0


def cmd_wifi(a):
    from .link import BoardLink

    link = BoardLink(a.port, a.baud)
    if not link.wait_ready(timeout=20):
        print("board did not answer READY; check port/baud", file=sys.stderr)
        return 2
    link.send(f"SSID {a.ssid}")
    link.send(f"PASS {a.password}")
    if a.mqtt:
        link.send(f"MQTT {a.mqtt}")
    link.send("SAVE")
    # Every command is answered with a READY line, so skip those until the reboot.
    if not link.wait_line("#SAVED"):
        print("board did not confirm SAVE", file=sys.stderr)
        return 2
    if not link.wait_ready(timeout=40, poke=False):
        print("board did not come back after reboot", file=sys.stderr)
        return 2
    print(f"saved; board rebooted as config {link.config} with IP {link.ip}")
    if link.ip == "0.0.0.0":
        print("Wi-Fi did not connect: check SSID/password (2.4 GHz only)")
    link.close()
    return 0


def cmd_qemu(a):
    from .qemu import validate

    rc = 0
    for b in a.build_dirs:
        rc |= validate(Path(b), Path(a.out))
    return rc


def cmd_flood(a):
    from .flood import Flood

    f = Flood(a.ip, a.flood, rate=a.rate, size=a.size, procs=a.procs, broker=a.broker).start()
    print(f"flooding {a.ip} with {a.flood}; Ctrl-C to stop")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    f.halt()
    dur = f.stopped - f.started
    print(f"sent {f.sent} packets in {dur:.1f} s ({f.sent / max(dur, 1e-9):.0f} pps)")
    return 0


def cmd_analyze(a):
    from . import metrics, plots

    runs = protocol.load_runs(Path(a.data))
    if not runs:
        print(f"no runs under {a.data}", file=sys.stderr)
        return 2
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    per_run = metrics.summarize(runs)
    per_run.to_csv(out / "per_run.csv", index=False)
    agg = metrics.aggregate(per_run)
    synthetic = bool(per_run.get("synthetic", 0).astype(int).any()) if "synthetic" in per_run else False
    plots.ieee_style()
    plots.write_tables(agg, out, synthetic)
    made = [
        plots.fig_jitter_box(runs, out / "fig_jitter_box.pdf"),
        plots.fig_jitter_box(runs, out / "fig_isr_latency_box.pdf", metric="isr_lat_us",
                             ylabel="Interrupt latency (µs)"),
        plots.fig_response_ccdf(runs, out / "fig_response_ccdf.pdf"),
        plots.fig_flash_timeline(runs, out / "fig_flash_timeline.pdf"),
        plots.fig_ai_latency(per_run, runs, out / "fig_ai_latency.pdf"),
    ]
    if any(r.meta.get("exec") == "isr" for r in runs):
        made.append(plots.fig_response_ccdf(runs, out / "fig_response_ccdf_isr.pdf", exec_mode="isr"))
        made.append(plots.fig_flash_timeline(runs, out / "fig_flash_timeline_isr.pdf", exec_mode="isr"))
    if a.png:  # PNG previews from the same functions
        for fn, name in ((plots.fig_jitter_box, "fig_jitter_box.png"), (plots.fig_response_ccdf, "fig_response_ccdf.png"),
                         (plots.fig_flash_timeline, "fig_flash_timeline.png")):
            fn(runs, out / name)
    print(agg.to_string(index=False, float_format=lambda v: f"{v:.2f}"))
    print("\nwrote:", ", ".join(sorted(p.name for p in out.iterdir())))
    flagged = [r for r in runs if r.meta.get("problems")]
    if flagged:
        print(f"NOTE: {len(flagged)} runs carry CHECK warnings and are included above; repeat or remove them:")
        for r in flagged:
            print(f"  {r.id}: {r.meta['problems']}")
    if synthetic:
        print("NOTE: input contains SYNTHETIC runs; figures are watermarked.")
    if any(r.meta.get("simulator") for r in runs):
        print("NOTE: input contains QEMU runs. QEMU does not model caches, bus contention or real timing;"
              " use them only to check the pipeline. Figures are watermarked.")
    return 0


def cmd_simulate(a):
    from .simulate import synth_dump

    out = Path(a.out)
    seed = 0
    for cfg in a.configs:
        for s in a.stress:
            for e in a.exec:
                for r in range(a.repeats):
                    seed += 1
                    rid = f"{cfg}-{s}-{e}-r{r}-synthetic"
                    run = protocol.parse_dump(synth_dump(cfg, s, rid, a.secs, e, seed))
                    protocol.save_run(run, out, {"synthetic": 1})
    print(f"wrote synthetic runs to {out}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="espedge", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    stresses = ["S0", "S1", "S2", "S3", "S4", "S5"]

    r = sub.add_parser("run", help="run a campaign on the board")
    r.add_argument("--port", required=True, help="serial port, e.g. /dev/ttyUSB0 or COM5")
    r.add_argument("--baud", type=int, default=921600)
    r.add_argument("--out", default="data/campaign")
    r.add_argument("--stress", nargs="+", default=stresses, choices=stresses)
    r.add_argument("--exec", nargs="+", default=["task"], choices=["task", "isr"])
    r.add_argument("--repeats", type=int, default=5)
    r.add_argument("--secs", type=int, default=10)
    r.add_argument("--set", nargs="*", help="extra RUN keys, e.g. ai=kws rt_ws_kb=48 flash=nvs")
    r.add_argument("--flood", default="udp-open,icmp", help="flood profiles for S2/S3/S5, or 'none'")
    r.add_argument("--rate", type=int, default=0, help="packets/s per flood process (0 = max)")
    r.add_argument("--size", type=int, default=1024)
    r.add_argument("--procs", type=int, default=2)
    r.add_argument("--broker", help="MQTT broker URI for telemetry and the mqtt flood")
    r.add_argument("--pause", type=float, default=2.0, help="seconds between runs")
    r.add_argument("--reset", action="store_true", help="reset the board before the campaign")
    r.set_defaults(fn=cmd_run)

    q = sub.add_parser("qemu", help="functional check of firmware builds in QEMU (no timing results)")
    q.add_argument("build_dirs", nargs="+", help="firmware build directories, e.g. ../firmware/build/D")
    q.add_argument("--out", default="data/qemu")
    q.set_defaults(fn=cmd_qemu)

    w = sub.add_parser("wifi", help="store Wi-Fi (and MQTT) settings on the board")
    w.add_argument("--port", required=True)
    w.add_argument("--baud", type=int, default=921600)
    w.add_argument("--ssid", required=True)
    w.add_argument("--password", default="")
    w.add_argument("--mqtt", help="default broker URI, e.g. mqtt://192.168.1.10:1883")
    w.set_defaults(fn=cmd_wifi)

    f = sub.add_parser("flood", help="flood the board by hand")
    f.add_argument("ip")
    f.add_argument("--flood", default="udp-open")
    f.add_argument("--rate", type=int, default=0)
    f.add_argument("--size", type=int, default=1024)
    f.add_argument("--procs", type=int, default=2)
    f.add_argument("--broker")
    f.set_defaults(fn=cmd_flood)

    an = sub.add_parser("analyze", help="metrics, tables and figures")
    an.add_argument("data", help="campaign directory (searched recursively)")
    an.add_argument("--out", default="results")
    an.add_argument("--png", action="store_true", help="also write PNG previews")
    an.set_defaults(fn=cmd_analyze)

    s = sub.add_parser("simulate", help="synthetic runs for testing the pipeline")
    s.add_argument("--out", default="data/synthetic")
    s.add_argument("--configs", nargs="+", default=["A", "B", "C", "D"])
    s.add_argument("--stress", nargs="+", default=stresses)
    s.add_argument("--exec", nargs="+", default=["task"])
    s.add_argument("--repeats", type=int, default=2)
    s.add_argument("--secs", type=int, default=10)
    s.set_defaults(fn=cmd_simulate)
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    return a.fn(a)
