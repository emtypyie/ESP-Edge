"""IEEE-style figures and tables.

Figures are vector PDFs with embedded TrueType fonts (pdf.fonttype 42, as IEEE
PDF eXpress requires), 8 pt serif text, sized for a 3.5 in column or a 7.16 in
page width. Configs keep one colour each in every figure (fixed order A, B, C,
D) and also differ by marker/line style, so the figures survive grayscale
printing and colour-vision deficiency.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from .metrics import rt_series

COL_W = 3.5
PAGE_W = 7.16
CONFIGS = ["A", "B", "C", "D"]
# Reference categorical slots 1-4 (validated adjacent-pair palette).
COLORS = {"A": "#257de0", "B": "#f47230", "C": "#00b894", "D": "#f2a600"}
LINES = {"A": "-", "B": "--", "C": "-.", "D": ":"}
MARKERS = {"A": "o", "B": "s", "C": "^", "D": "D"}
HATCH = {"A": "", "B": "//", "C": "\\\\", "D": ".."}
TEXT2 = "#666666"
STRESS_LABEL = {
    "S0": "S0 idle", "S1": "S1 AI", "S2": "S2 net", "S3": "S3 AI+net",
    "S4": "S4 flash", "S5": "S5 all",
}


def ieee_style():
    plt.rcParams.update({
        "font.family": "serif",
        "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "STIXGeneral", "DejaVu Serif"],
        "mathtext.fontset": "stix",
        "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8,
        "legend.fontsize": 7, "xtick.labelsize": 7, "ytick.labelsize": 7,
        "axes.linewidth": 0.5, "axes.edgecolor": "#555555",
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": "#e5e5e5", "grid.linewidth": 0.4,
        "xtick.major.width": 0.5, "ytick.major.width": 0.5,
        "xtick.color": TEXT2, "ytick.color": TEXT2,
        "lines.linewidth": 1.2,
        "legend.frameon": False,
        "pdf.fonttype": 42, "ps.fonttype": 42,
        "savefig.dpi": 300, "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
    })


def _mark_synthetic(fig, runs):
    label = None
    if any(int(r.meta.get("synthetic", 0)) for r in runs):
        label = "SYNTHETIC DATA\npipeline test only"
    elif any(r.meta.get("simulator") for r in runs):
        label = "QEMU SIMULATION\ntimings not meaningful"
    if label:
        fig.text(0.5, 0.5, label, ha="center", va="center",
                 fontsize=16, color="#cc0000", alpha=0.25, rotation=25, zorder=100)


def _series_by(runs, stress=None, exec_mode=None):
    """config -> concatenated per-cycle series across repeats."""
    out = {}
    for r in runs:
        if stress and r.stress != stress:
            continue
        if exec_mode and r.meta.get("exec", "task") != exec_mode:
            continue
        s = rt_series(r.table("rt"), float(r.meta.get("cpu_mhz", 240)))
        if not s.empty:
            out.setdefault(r.config, []).append(s)
    return {c: pd.concat(v, ignore_index=True) for c, v in out.items()}


def _configs(present):
    return [c for c in CONFIGS if c in present]


def fig_jitter_box(runs, path, metric="release_jitter_us", ylabel="Release jitter $|\\Delta t - T|$ (µs)",
                   exec_mode="task"):
    """Grouped box plot: stress conditions on x, one box per config.
    Boxes are p25-p75, whiskers p1-p99, x = observed maximum."""
    stresses = sorted({r.stress for r in runs})
    data = {s: _series_by(runs, s, exec_mode) for s in stresses}
    cfgs = _configs({c for d in data.values() for c in d})
    if not cfgs:
        return None
    fig, ax = plt.subplots(figsize=(PAGE_W, 2.2))
    width = 0.8 / len(cfgs)
    for i, s in enumerate(stresses):
        for j, c in enumerate(cfgs):
            if c not in data[s]:
                continue
            v = data[s][c][metric].dropna().to_numpy()
            v = np.maximum(v, 0.5)  # log axis: values below the 1 us timer resolution shown at 0.5
            x = i + (j - (len(cfgs) - 1) / 2) * width
            bp = ax.boxplot(v, positions=[x], widths=width * 0.8, whis=(1, 99), showfliers=False,
                            patch_artist=True, manage_ticks=False)
            for b in bp["boxes"]:
                b.set(facecolor=COLORS[c], edgecolor="#333333", linewidth=0.5, hatch=HATCH[c])
            for k in ("whiskers", "caps", "medians"):
                for ln in bp[k]:
                    ln.set(color="#333333", linewidth=0.6)
            ax.plot([x], [v.max()], marker="x", color="#333333", markersize=3, linewidth=0)
    ax.set_yscale("log")
    ax.set_ylim(bottom=0.4)
    ax.set_xticks(range(len(stresses)), [STRESS_LABEL.get(s, s) for s in stresses])
    ax.set_ylabel(ylabel)
    ax.axhline(1000, color="#ec4647", linewidth=0.6, linestyle="--")
    ax.text(-0.45, 1000, "period", color="#ec4647", fontsize=6, va="bottom", ha="left")
    ax.text(1.0, -0.16, "Box p25-p75, whiskers p1-p99, x = max; values < 1 µs (timer resolution) drawn at 0.5.",
            transform=ax.transAxes, ha="right", fontsize=6, color=TEXT2)
    handles = [plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[c], edgecolor="#333333", hatch=HATCH[c],
                             linewidth=0.5, label=f"Config {c}") for c in cfgs]
    ax.legend(handles=handles, ncol=len(cfgs), loc="upper left", bbox_to_anchor=(0, 1.15))
    ax.grid(axis="x", visible=False)
    _mark_synthetic(fig, runs)
    fig.savefig(path)
    plt.close(fig)
    return path


def fig_response_ccdf(runs, path, exec_mode="task"):
    """Exceedance plot of response time, one panel per stress condition.
    Log y shows the tail down to 1/N; the dashed line is the deadline."""
    stresses = sorted({r.stress for r in runs})
    if not stresses:
        return None
    ncol = 3
    nrow = int(np.ceil(len(stresses) / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(PAGE_W, 1.9 * nrow), sharey=True, squeeze=False)
    for ax, s in zip(axes.flat, stresses):
        series = _series_by(runs, s, exec_mode)
        for c in _configs(series):
            v = np.sort(series[c]["response_us"].dropna().to_numpy())
            p = 1.0 - np.arange(1, v.size + 1) / v.size
            ax.step(v, np.maximum(p, 0.5 / v.size), where="post", color=COLORS[c], linestyle=LINES[c],
                    label=f"Config {c}")
        ax.axvline(1000, color="#ec4647", linewidth=0.6, linestyle="--")
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_title(STRESS_LABEL.get(s, s), loc="left", color="#191919")
        ax.set_xlabel("Response time (µs)")
    for ax in axes[:, 0]:
        ax.set_ylabel("P(response > x)")
    for ax in list(axes.flat)[len(stresses):]:
        ax.set_visible(False)
    h, lab = axes.flat[0].get_legend_handles_labels()
    if h:
        fig.legend(h, lab, ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.04))
    fig.tight_layout()
    _mark_synthetic(fig, runs)
    fig.savefig(path)
    plt.close(fig)
    return path


def fig_flash_timeline(runs, path, stress="S4", exec_mode="task"):
    """Response time over a 2 s window of the first run per config under the
    Flash-write stressor, with the logged write windows shaded and releases that
    were never served marked at the top."""
    picked = {}
    for r in runs:
        if (r.stress == stress and r.config not in picked and not r.table("flash").empty
                and r.meta.get("exec", "task") == exec_mode):
            picked[r.config] = r
    cfgs = _configs(picked)
    if not cfgs:
        return None
    fig, axes = plt.subplots(len(cfgs), 1, figsize=(COL_W, 0.9 * len(cfgs) + 0.4), sharex=True, squeeze=False)
    for ax, c in zip(axes[:, 0], cfgs):
        r = picked[c]
        rt = r.table("rt")
        s = rt_series(rt, float(r.meta.get("cpu_mhz", 240)))
        base = int(rt["isr_us"].iloc[0])
        t0 = s["t_ms"].iloc[0] + 1000  # skip the first second
        w = s[(s["t_ms"] >= t0) & (s["t_ms"] < t0 + 2000)]
        fl = r.table("flash")
        for _, e in fl.iterrows():
            a = ((int(e["start_us"]) - base) % (1 << 32)) / 1000.0
            b = ((int(e["end_us"]) - base) % (1 << 32)) / 1000.0
            if b >= t0 and a < t0 + 2000:
                ax.axvspan(a - t0, b - t0, color="#cccccc", linewidth=0)
        ax.plot(w["t_ms"] - t0, w["response_us"], color=COLORS[c], linewidth=0.6)
        skipped = w[w["unserved_before"] > 0]
        ax.plot(skipped["t_ms"] - t0, np.full(len(skipped), 3000.0), linestyle="none", marker="v",
                markersize=2.5, color="#333333")
        ax.axhline(1000, color="#ec4647", linewidth=0.6, linestyle="--")
        ax.set_yscale("log")
        ax.set_ylim(50, 5000)
        ax.set_ylabel(f"{c} ({exec_mode})\nresp. (µs)")
    axes[-1, 0].set_xlabel("Time (ms). Grey: Flash erase/write. \u25bc: releases never served.")
    fig.tight_layout()
    _mark_synthetic(fig, runs)
    fig.savefig(path)
    plt.close(fig)
    return path


def fig_ai_latency(per_run: pd.DataFrame, runs, path):
    """AI job latency per config (cost of isolation to the non-critical side)."""
    rows = []
    for r in runs:
        ai = r.table("ai")
        if ai.empty:
            continue
        lat = ((ai["end_us"] - ai["start_us"]) % (1 << 32)) / 1000.0
        rows.append((r.config, r.stress, r.meta.get("ai", "?"), lat.to_numpy()))
    if not rows:
        return None
    stresses = sorted({s for _, s, _, _ in rows})
    cfgs = _configs({c for c, *_ in rows})
    fig, ax = plt.subplots(figsize=(COL_W, 1.9))
    width = 0.8 / len(cfgs)
    for i, s in enumerate(stresses):
        for j, c in enumerate(cfgs):
            v = np.concatenate([lat for cc, ss, _, lat in rows if cc == c and ss == s] or [np.array([])])
            if not v.size:
                continue
            x = i + (j - (len(cfgs) - 1) / 2) * width
            bp = ax.boxplot(v, positions=[x], widths=width * 0.8, whis=(1, 99), showfliers=False,
                            patch_artist=True, manage_ticks=False)
            for b in bp["boxes"]:
                b.set(facecolor=COLORS[c], edgecolor="#333333", linewidth=0.5, hatch=HATCH[c])
            for k in ("whiskers", "caps", "medians"):
                for ln in bp[k]:
                    ln.set(color="#333333", linewidth=0.6)
    ax.set_xticks(range(len(stresses)), [STRESS_LABEL.get(s, s) for s in stresses])
    models = sorted({m for _, _, m, _ in rows})
    ax.set_ylabel(f"AI job latency (ms)\n[{', '.join(models)}]")
    handles = [plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[c], edgecolor="#333333", hatch=HATCH[c],
                             linewidth=0.5, label=c) for c in cfgs]
    ax.legend(handles=handles, ncol=len(cfgs), loc="upper left", bbox_to_anchor=(0, 1.2), title=None)
    ax.grid(axis="x", visible=False)
    _mark_synthetic(fig, runs)
    fig.savefig(path)
    plt.close(fig)
    return path


def write_tables(agg: pd.DataFrame, outdir: Path, synthetic: bool):
    outdir = Path(outdir)
    agg.to_csv(outdir / "summary.csv", index=False)
    cols = [("config", "Cfg"), ("stress", "Stress"), ("exec_mode", "Exec"),
            ("jitter_p99_us", "Jitter p99"), ("jitter_max_us", "Jitter max"),
            ("isr_lat_p99_us", "ISR lat. p99"), ("exec_mean_us", "Exec mean"),
            ("wcet_us", "WCET"), ("response_max_us", "Resp. max"), ("miss_rate_pct", "Miss \\%")]
    cols = [(k, h) for k, h in cols if k in agg]
    lines = [
        "% Generated by `python -m espedge analyze`. Times in microseconds."
        + (" SYNTHETIC DATA: pipeline test only." if synthetic else ""),
        "\\begin{tabular}{" + "l" * 3 + "r" * (len(cols) - 3) + "}",
        "\\toprule",
        " & ".join(h for _, h in cols) + " \\\\",
        "\\midrule",
    ]
    prev = None
    for _, row in agg.iterrows():
        if prev is not None and row["stress"] != prev:
            lines.append("\\addlinespace")
        prev = row["stress"]
        cells = []
        for k, _ in cols:
            v = row[k]
            if isinstance(v, (float, np.floating)):
                cells.append("--" if np.isnan(v) else (f"{v:.3f}" if k == "miss_rate_pct" else f"{v:.1f}"))
            else:
                cells.append(str(v))
        lines.append(" & ".join(cells) + " \\\\")
    lines += ["\\bottomrule", "\\end{tabular}", ""]
    (outdir / "summary_table.tex").write_text("\n".join(lines))
