"""Synthetic dumps in the firmware's exact output format.

Only for testing the capture -> parse -> analyze -> plot pipeline without a
board. Every run is tagged `synthetic=1`, and every figure made from it carries
a "SYNTHETIC DATA" watermark. The effect sizes are invented placeholders that
follow the hypotheses H1-H4; they are not predictions.
"""
from __future__ import annotations

import numpy as np

# Invented per-config, per-stress mean extra latency (us) and tail scale.
_BASE_EXEC = {"A": 118.0, "B": 118.0, "C": 96.0, "D": 92.0}
_EFFECT = {  # (extra exec us, tail prob, tail us)
    "S0": {"A": (2, 1e-3, 30), "B": (0, 1e-4, 5), "C": (0, 1e-4, 4), "D": (0, 1e-4, 2)},
    "S1": {"A": (60, 5e-3, 400), "B": (45, 2e-3, 200), "C": (12, 1e-3, 60), "D": (3, 1e-4, 8)},
    "S2": {"A": (30, 2e-2, 600), "B": (2, 1e-3, 20), "C": (1, 1e-3, 15), "D": (0, 1e-4, 5)},
    "S3": {"A": (90, 3e-2, 900), "B": (50, 3e-3, 250), "C": (14, 2e-3, 70), "D": (4, 2e-4, 10)},
    "S4": {"A": (5, 0, 0), "B": (2, 0, 0), "C": (1, 0, 0), "D": (1, 0, 0)},
    "S5": {"A": (95, 3e-2, 900), "B": (52, 3e-3, 250), "C": (15, 2e-3, 70), "D": (4, 2e-4, 10)},
}


def synth_dump(config: str, stress: str, run_id: str, secs: int = 10, exec_mode: str = "task", seed: int = 0) -> str:
    rng = np.random.default_rng(seed)
    n = secs * 1000
    extra, p_tail, tail = _EFFECT[stress][config]
    lat_ticks = rng.integers(8, 25, n) + (rng.random(n) < p_tail) * rng.integers(0, int(tail * 10) + 1, n)
    exec_us = _BASE_EXEC[config] + extra + rng.gamma(2.0, 2.0, n) + (rng.random(n) < p_tail) * rng.exponential(tail + 1, n)
    start_delay = 3.0 + rng.gamma(1.5, 0.6, n)
    flash = []
    t0 = 5_000_000
    if stress in ("S4", "S5"):
        # A Flash write parks the RT task (cache off, scheduler suspended). Only ISR execution in D survives.
        k = 0
        t = t0 + 50_000
        while t < t0 + n * 1000:
            dur = int(rng.uniform(18_000, 22_000))
            flash.append((2, t, t + dur, 0))
            flash.append((3, t + dur + 50, t + dur + 50 + int(rng.uniform(9_000, 12_000)), 0))
            t += 100_000
            k += 1
    survives = config == "D" and exec_mode == "isr"
    rows = []
    seq = 0
    i = 0
    rel = t0
    while i < n:
        seq += 1
        rel = t0 + seq * 1000
        blocked_until = None
        if not survives:
            for _, a, b, _ in flash:
                if a <= rel < b:
                    blocked_until = b
                    break
        if blocked_until is not None:
            skipped = (blocked_until - rel) // 1000
            seq += int(skipped)
            rel = t0 + seq * 1000
            sd = (blocked_until - rel) % 1000 + start_delay[i]
            pending = int(skipped) + 1
        else:
            sd = start_delay[i]
            pending = 1
        lat = int(lat_ticks[i])
        isr_us = rel + lat // 10
        start = int(rel + sd + lat / 10)
        end = int(start + exec_us[i])
        flags = (4 if exec_mode == "isr" else 0)
        if end - rel > 1000 or pending > 1:
            flags |= 1
        if pending > 1:
            flags |= 2
        core = 1 if config != "A" else int(rng.random() < 0.5)
        rows.append(f"{seq},{core},{core},{isr_us % 2**32},{lat},{start % 2**32},{end % 2**32},"
                    f"{int(exec_us[i] * 240)},{pending},{flags}")
        i += 1
    ai_rows = []
    if stress in ("S1", "S3", "S5"):
        t = t0
        j = 0
        base = {"A": 160e3, "B": 158e3, "C": 152e3, "D": 153e3}[config]
        while t < t0 + n * 1000:
            d = int(base + rng.normal(0, 3e3))
            ai_rows.append(f"{j},{t},{t + d},{j % 2}")
            t += d + 10_000
            j += 1
    fl_rows = [f"{op},{a},{b},{e}" for op, a, b, e in flash]
    ws_mem = "internal" if config in ("C", "D") else "psram"
    lines = [
        f"#BEGIN id={run_id}",
        f"#META config={config}",
        "#META fw_version=synthetic elf_sha=0000000000000000 idf=v5.5.6",
        "#META cpu_mhz=240 flash_bytes=16777216 psram_bytes=8388608",
        f"#META id={run_id} stress={stress} secs={secs} warm_ms=1000 exec={exec_mode} rt_ws_kb=24 rt_filters=4 rt_ws_mem={ws_mem}",
        f"#META ai={'vww' if ai_rows else 'none'} ai_err=ESP_OK ws_kb=256 gap_ms=10",
        "#META period_us=1000 timer_hz=10000000 synthetic=1",
        f"#META isr_count={seq} staging_drops=0 ipc_drops=0 trace_drops=0 rows={len(rows)}",
        "#TABLE tasks", "name,priority,core", "rt,24,1", "wifi,23,0",
        "#TABLE heap",
        "phase,internal_free,internal_min_free,internal_largest,psram_free,psram_min_free,psram_largest",
        "pre,180000,170000,90000,7800000,7700000,7600000",
        "post,179000,165000,90000,7790000,7650000,7600000",
        "#TABLE rt", "seq,core_s,core_e,isr_us,isr_lat_ticks,start_us,end_us,exec_cyc,pending,flags", *rows,
        "#TABLE ai", "job,start_us,end_us,result", *ai_rows,
        "#TABLE flash", "op,start_us,end_us,err", *fl_rows,
        f"#END id={run_id} rows={len(rows)}",
    ]
    return "\n".join(lines) + "\n"
