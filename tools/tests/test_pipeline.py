import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from espedge import metrics, protocol
from espedge.simulate import synth_dump

FW_MAIN = Path(__file__).resolve().parents[2] / "firmware" / "main" / "main.c"


def test_parse_and_roundtrip(tmp_path):
    run = protocol.parse_dump("noise before\n" + synth_dump("C", "S1", "c-s1", secs=2, seed=1) + "trailing\n")
    assert run.config == "C" and run.stress == "S1"
    assert len(run.table("rt")) == 2000
    assert not run.table("ai").empty
    d = protocol.save_run(run, tmp_path)
    back = protocol.load_run(d)
    pd.testing.assert_frame_equal(back.table("rt"), run.table("rt"))


def test_truncated_dump_raises():
    text = synth_dump("A", "S0", "x", secs=1)
    with pytest.raises(ValueError):
        protocol.parse_dump(text.split("#END")[0])


def test_metrics_basic():
    run = protocol.parse_dump(synth_dump("D", "S0", "d-s0", secs=2, seed=2))
    row = metrics.run_summary(run)
    assert row["cycles"] == 2000
    assert row["miss_rate_pct"] == 0
    assert 80 < row["exec_mean_us"] < 200


def test_flash_stalls_counted_as_misses():
    run = protocol.parse_dump(synth_dump("C", "S4", "c-s4", secs=2, seed=3))
    row = metrics.run_summary(run)
    assert row["unserved_releases"] > 0
    assert row["miss_rate_pct"] > 1


def test_uint32_wraparound():
    rt = pd.DataFrame({
        "seq": [1, 2, 3], "core_s": [1] * 3, "core_e": [1] * 3,
        "isr_us": [2**32 - 1000, 0, 1000], "isr_lat_ticks": [10, 10, 10],
        "start_us": [2**32 - 995, 5, 1005], "end_us": [2**32 - 895, 105, 1105],
        "exec_cyc": [24000] * 3, "pending": [1] * 3, "flags": [0] * 3,
    })
    s = metrics.rt_series(rt)
    assert np.allclose(s["response_us"], 106.0)  # end - (isr - 1 us latency)
    assert np.nanmax(s["release_jitter_us"]) == 0


def test_exec_time_of_migrated_cycle_uses_system_clock():
    """CCOUNT is per core, so its difference is meaningless after a migration."""
    rt = pd.DataFrame({
        "seq": [1, 2], "core_s": [0, 0], "core_e": [0, 1],
        "isr_us": [1000, 2000], "isr_lat_ticks": [10, 10],
        "start_us": [1005, 2005], "end_us": [1105, 2125],
        "exec_cyc": [24000, 4_000_000_000], "pending": [1, 1], "flags": [0, 0],
    })
    assert np.allclose(metrics.rt_series(rt)["exec_us"], [100.0, 120.0])


@pytest.mark.skipif(not FW_MAIN.exists(), reason="firmware source not present")
def test_firmware_headers_match_parser():
    """The CSV headers printed by the firmware are the columns metrics.py reads."""
    src = FW_MAIN.read_text()
    rt_hdr = re.search(r'#TABLE rt\\n([a-z_,]+)\\n', src).group(1).split(",")
    for col in ("seq", "core_s", "core_e", "isr_us", "isr_lat_ticks", "start_us", "end_us", "exec_cyc", "pending"):
        assert col in rt_hdr
    sim = synth_dump("A", "S0", "x", secs=1)
    assert ",".join(rt_hdr) in sim
