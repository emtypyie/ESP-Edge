"""Parse the firmware's UART dump format and store runs on disk.

Dump layout (see firmware/main/main.c):
    #BEGIN id=<id>
    #META key=value key=value ...     (several lines)
    #TABLE <name>
    <csv header>
    <csv rows>
    ...
    #END id=<id> rows=<n>
"""
from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

TABLES = ("tasks", "heap", "rt", "ai", "flash")


@dataclass
class Run:
    meta: dict = field(default_factory=dict)
    tables: dict = field(default_factory=dict)  # name -> DataFrame
    raw: str = ""

    @property
    def id(self) -> str:
        return str(self.meta.get("id", "run"))

    @property
    def config(self) -> str:
        return str(self.meta.get("config", "?"))

    @property
    def stress(self) -> str:
        return str(self.meta.get("stress", "S?"))

    def table(self, name: str) -> pd.DataFrame:
        return self.tables.get(name, pd.DataFrame())


def _coerce(v: str):
    for t in (int, float):
        try:
            return t(v)
        except ValueError:
            pass
    return v


def parse_meta_line(line: str) -> dict:
    out = {}
    for tok in line.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = _coerce(v)
    return out


def parse_dump(text: str) -> Run:
    """Parse one #BEGIN..#END block. Lines outside the block are ignored."""
    run = Run(raw=text)
    current = None
    buf: list[str] = []
    inside = False

    def flush():
        if current is not None and buf:
            run.tables[current] = pd.read_csv(io.StringIO("\n".join(buf)))

    for line in text.splitlines():
        line = line.rstrip("\r")
        if line.startswith("#BEGIN"):
            inside = True
            run.meta.update(parse_meta_line(line))
            continue
        if not inside:
            continue
        if line.startswith("#END"):
            flush()
            run.meta["end_rows"] = parse_meta_line(line).get("rows")
            break
        if line.startswith("#META"):
            run.meta.update(parse_meta_line(line))
        elif line.startswith("#TABLE"):
            flush()
            current, buf = line.split()[1], []
        elif line.startswith("#") or not line.strip():
            continue
        elif current is not None:
            buf.append(line)
    else:
        if inside:
            raise ValueError("dump truncated: no #END line")
    return run


def check_run(run: Run) -> list[str]:
    """Reasons not to trust a run (empty list = good). Checks the capture and the setup, not the timing."""
    m, bad = run.meta, []
    rt = run.table("rt")
    if len(rt) != m.get("rows"):
        bad.append(f"capture lost data: {len(rt)} rows received, board sent {m.get('rows')}")
    if any(not pd.api.types.is_numeric_dtype(rt[c]) for c in rt.columns) or rt.isna().any().any():
        bad.append("corrupted characters in the rt table")
    for k in ("staging_drops", "trace_drops"):
        if m.get(k, 0):
            bad.append(f"{k}={m[k]}: the board lost trace records, lower --rate")
    net = run.stress in ("S2", "S3", "S5")
    if run.stress in ("S1", "S3", "S5"):
        if m.get("ai_err", "ESP_OK") != "ESP_OK" or run.table("ai").empty:
            bad.append(f"AI workload did not run (ai_err={m.get('ai_err')})")
        if m.get("buffers_mem") != "psram":
            bad.append(f"AI buffers are in {m.get('buffers_mem')} memory, expected psram")
    if run.stress in ("S4", "S5"):
        fl = run.table("flash")
        if fl.empty or (fl["err"] != 0).any():
            bad.append("Flash writes missing or failed")
    if net and str(m.get("flood", "none")) != "none":
        if "udp-open" in str(m["flood"]) and not m.get("udp_rx_pkts"):
            bad.append("no flood packets reached the board (network or firewall)")
    if net and m.get("mqtt", "none") != "none" and not m.get("mqtt_tx"):
        bad.append("MQTT telemetry was not sent: check the broker")
    want = {"A": "psram", "B": "psram", "C": "internal", "D": "internal"}.get(run.config)
    if want and m.get("rt_ws_mem") != want:
        bad.append(f"RT working set is in {m.get('rt_ws_mem')} memory, expected {want}")
    return bad


def save_run(run: Run, root: Path, extra_meta: dict | None = None) -> Path:
    meta = dict(run.meta)
    if extra_meta:
        meta.update(extra_meta)
    d = Path(root) / f"config_{run.config}" / run.id
    d.mkdir(parents=True, exist_ok=True)
    (d / "raw.txt").write_text(run.raw)
    (d / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True))
    for name, df in run.tables.items():
        df.to_csv(d / f"{name}.csv", index=False)
    return d


def load_run(d: Path) -> Run:
    d = Path(d)
    run = Run(meta=json.loads((d / "meta.json").read_text()))
    for name in TABLES:
        p = d / f"{name}.csv"
        if p.exists():
            try:
                run.tables[name] = pd.read_csv(p)
            except pd.errors.EmptyDataError:
                run.tables[name] = pd.DataFrame()
    return run


def load_runs(root: Path) -> list[Run]:
    return [load_run(p.parent) for p in sorted(Path(root).rglob("meta.json"))]
