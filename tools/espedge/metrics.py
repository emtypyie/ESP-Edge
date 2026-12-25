"""Per-run timing metrics for the RT loop and the AI side.

Definitions (all times in microseconds, period P = 1000 us):
  release        r_i = isr_us_i - isr_lat_ticks_i / 10   (alarm instant, esp_timer clock)
  ISR latency    isr_lat_ticks_i / 10                    (measured by the gptimer itself)
  release jitter |(start_i - start_{i-1}) - P|            (consecutive recorded cycles only)
  period jitter  |(r_i - r_{i-1}) - P|                    (should be ~0: hardware alarm)
  execution time exec_cyc_i / f_cpu                       (CCOUNT; end_i - start_i if the step
                                                           migrated, as CCOUNT is per core)
  response time  end_i - r_i
  deadline miss  response_i > P, or a release that was never served (seq gap / pending > 1)
  miss rate      (late cycles + unserved releases) / releases in the window
"""
from __future__ import annotations

import numpy as np
import pandas as pd

U32 = 1 << 32


def _wrap(d):
    """Differences of uint32 microsecond counters, robust to wrap-around."""
    d = np.asarray(d, dtype=np.int64) % U32
    return np.where(d >= U32 // 2, d - U32, d)


def rt_series(rt: pd.DataFrame, cpu_mhz: float = 240.0, period_us: float = 1000.0) -> pd.DataFrame:
    """Derived per-cycle series. Times are re-based to the first release."""
    if rt.empty:
        return pd.DataFrame()
    isr = rt["isr_us"].to_numpy(np.int64)
    base = isr[0]
    lat_us = rt["isr_lat_ticks"].to_numpy(float) / 10.0
    rel = _wrap(isr - base).astype(float) - lat_us
    start = _wrap(rt["start_us"].to_numpy(np.int64) - base).astype(float)
    end = _wrap(rt["end_us"].to_numpy(np.int64) - base).astype(float)
    seq = rt["seq"].to_numpy(np.int64)
    dseq = np.diff(seq, prepend=seq[0] - 1)
    dstart = np.diff(start, prepend=np.nan)
    consecutive = dseq == 1
    migrated = (rt["core_s"] != rt["core_e"]).to_numpy()
    out = pd.DataFrame({
        "seq": seq,
        "t_ms": rel / 1000.0,
        "isr_lat_us": lat_us,
        "release_jitter_us": np.where(consecutive, np.abs(dstart - period_us), np.nan),
        "period_jitter_us": np.where(consecutive, np.abs(np.diff(rel, prepend=np.nan) - period_us), np.nan),
        "start_delay_us": start - rel,
        "exec_us": np.where(migrated, end - start, rt["exec_cyc"].to_numpy(float) / cpu_mhz),
        "response_us": end - rel,
        "unserved_before": np.maximum(dseq - 1, 0),
        "migrated": migrated,
        "core": rt["core_s"].to_numpy(),
    })
    out["late"] = out["response_us"] > period_us
    return out


def _q(x, q):
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    return float(np.quantile(x, q)) if x.size else float("nan")


def _max(x):
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    return float(x.max()) if x.size else float("nan")


def run_summary(run, period_us: float = 1000.0) -> dict:
    m = run.meta
    cpu = float(m.get("cpu_mhz", 240))
    s = rt_series(run.table("rt"), cpu, float(m.get("period_us", period_us)))
    row = {
        "config": run.config, "stress": run.stress, "id": run.id,
        "exec_mode": m.get("exec", "task"), "ai": m.get("ai", "none"),
        "synthetic": int(m.get("synthetic", 0)),
    }
    if s.empty:
        return row
    releases = int(s["seq"].iloc[-1] - s["seq"].iloc[0] + 1)
    unserved = int(s["unserved_before"].iloc[1:].sum())
    late = int(s["late"].sum())
    row.update({
        "cycles": len(s),
        "releases": releases,
        "jitter_mean_us": float(np.nanmean(s["release_jitter_us"])),
        "jitter_p99_us": _q(s["release_jitter_us"], 0.99),
        "jitter_p999_us": _q(s["release_jitter_us"], 0.999),
        "jitter_max_us": _max(s["release_jitter_us"]),
        "isr_lat_p50_us": _q(s["isr_lat_us"], 0.5),
        "isr_lat_p99_us": _q(s["isr_lat_us"], 0.99),
        "isr_lat_max_us": _max(s["isr_lat_us"]),
        "exec_mean_us": float(s["exec_us"].mean()),
        "wcet_us": _max(s["exec_us"]),
        "response_p99_us": _q(s["response_us"], 0.99),
        "response_max_us": _max(s["response_us"]),
        "late_cycles": late,
        "unserved_releases": unserved,
        "miss_rate_pct": 100.0 * (late + unserved) / max(releases, 1),
        "migrations": int(s["migrated"].sum()),
    })
    ai = run.table("ai")
    if not ai.empty:
        lat_ms = _wrap(ai["end_us"].to_numpy(np.int64) - ai["start_us"].to_numpy(np.int64)) / 1000.0
        span_s = _wrap(ai["end_us"].iloc[-1] - ai["start_us"].iloc[0]) / 1e6 if len(ai) > 1 else np.nan
        row.update({
            "ai_jobs": len(ai),
            "ai_lat_mean_ms": float(np.mean(lat_ms)),
            "ai_lat_p99_ms": _q(lat_ms, 0.99),
            "ai_jobs_per_s": float(len(ai) / span_s) if span_s and span_s > 0 else np.nan,
        })
    heap = run.table("heap")
    if not heap.empty:
        post = heap[heap["phase"] == "post"]
        if not post.empty:
            row["internal_min_free_kb"] = float(post["internal_min_free"].iloc[0]) / 1024
            row["psram_min_free_kb"] = float(post["psram_min_free"].iloc[0]) / 1024
    for k in ("rt_ws_mem", "model_mem", "buffers_mem", "ipc", "timer_core", "udp_rx_pkts", "mqtt_rx",
              "staging_drops", "trace_drops"):
        if k in m:
            row[k] = m[k]
    return row


def summarize(runs) -> pd.DataFrame:
    return pd.DataFrame([run_summary(r) for r in runs])


def aggregate(per_run: pd.DataFrame) -> pd.DataFrame:
    """One row per (config, stress, exec mode, ai). Medians across repeats for
    typical values, maxima for worst cases, and pooled miss rate."""
    keys = ["config", "stress", "exec_mode", "ai"]
    if per_run.empty:
        return per_run
    g = per_run.groupby(keys, dropna=False)
    agg = g.agg(
        runs=("id", "count"),
        cycles=("cycles", "sum"),
        jitter_p99_us=("jitter_p99_us", "median"),
        jitter_max_us=("jitter_max_us", "max"),
        isr_lat_p99_us=("isr_lat_p99_us", "median"),
        exec_mean_us=("exec_mean_us", "median"),
        wcet_us=("wcet_us", "max"),
        response_max_us=("response_max_us", "max"),
        late=("late_cycles", "sum"),
        unserved=("unserved_releases", "sum"),
        releases=("releases", "sum"),
    ).reset_index()
    agg["miss_rate_pct"] = 100.0 * (agg["late"] + agg["unserved"]) / agg["releases"].clip(lower=1)
    if "ai_lat_mean_ms" in per_run:
        agg = agg.merge(g["ai_lat_mean_ms"].median().reset_index(), on=keys, how="left")
    return agg.sort_values(keys).reset_index(drop=True)
