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
