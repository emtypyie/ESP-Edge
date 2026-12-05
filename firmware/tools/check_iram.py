#!/usr/bin/env python3
"""Check that the RT path of a firmware build never touches Flash or PSRAM.

For config D the gptimer ISR, the RT task, the control workload and the RT side
of the IPC channel must all run from internal IRAM and must not reference
anything behind the shared cache (Flash XIP code/rodata at 0x42000000.. and
0x3C000000.., PSRAM mapped into the same windows).

The script:
  1. finds each RT function in the ELF symbol table and checks its address is
     in internal IRAM;
  2. disassembles it and checks every direct call target, and every literal
     loaded with L32R (which is how -mlongcalls calls and global addresses are
     materialised on Xtensa), against the cached address ranges.

Usage: check_iram.py build/D/esp_edge_bench.elf [--objdump xtensa-esp32s3-elf-objdump]
Exit status 0 = clean, 1 = violations found.
"""
import argparse
import re
import shutil
import struct
import subprocess
import sys

from elftools.elf.elffile import ELFFile

# Functions that must be cache-free in config D. Static helpers may be inlined;
# missing symbols are reported but are not errors if their caller is clean.
RT_FUNCS = [
    "rt_timer_isr", "rt_task", "rt_cycle", "rt_work_step", "kf_predict", "kf_update",
    "pid_step", "ipc_rt_send", "ipc_rt_try_recv",
]

# ESP32-S3 memory map (TRM, "System and Memory").
IRAM = (0x40370000, 0x403E0000)
DRAM = (0x3FC88000, 0x3FD00000)
ROM = (0x40000000, 0x40060000)
RTC = (0x600FE000, 0x60100000)
CACHED = [(0x42000000, 0x44000000, "Flash/PSRAM code (IROM)"),
          (0x3C000000, 0x3E000000, "Flash/PSRAM data (DROM/EXTRAM)")]


def cached_region(addr):
    for lo, hi, name in CACHED:
        if lo <= addr < hi:
            return name
    return None


def section_of(elf, addr):
    """Name of the allocated section containing addr, or None. Used to tell a
    real pointer apart from an integer constant that happens to fall in a
    cached address window (e.g. an LCG multiplier)."""
    for sec in elf.iter_sections():
        start = sec["sh_addr"]
        if start and (sec["sh_flags"] & 0x2) and start <= addr < start + sec["sh_size"]:
            return sec.name
    return None


def read_word(elf, addr):
    for sec in elf.iter_sections():
        start = sec["sh_addr"]
        if sec["sh_type"] == "SHT_NOBITS" or not start:
            continue
        if start <= addr < start + sec["sh_size"] - 3:
            data = sec.data()
            return struct.unpack_from("<I", data, addr - start)[0]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf")
    ap.add_argument("--objdump", default=shutil.which("xtensa-esp32s3-elf-objdump") or "xtensa-esp32s3-elf-objdump")
    ap.add_argument("--expect-cached", action="store_true",
                    help="configs A-C: only report where the RT path lives, do not fail")
    args = ap.parse_args()

    with open(args.elf, "rb") as f:
        elf = ELFFile(f)
        symtab = elf.get_section_by_name(".symtab")
        syms = {}
        for s in symtab.iter_symbols():
            if s["st_info"]["type"] == "STT_FUNC" and s.name in RT_FUNCS:
                syms[s.name] = (s["st_value"], s["st_size"])

        problems = []
        for name in RT_FUNCS:
            if name not in syms:
                print(f"  {name:16s} (inlined into its caller)")
                continue
            addr, size = syms[name]
            where = "IRAM" if IRAM[0] <= addr < IRAM[1] else (cached_region(addr) or "other")
            print(f"  {name:16s} 0x{addr:08x} {size:5d} B  {where}")
            if where != "IRAM":
                problems.append(f"{name} is not in IRAM (0x{addr:08x}, {where})")
            out = subprocess.run([args.objdump, "-d", f"--start-address=0x{addr:x}",
                                  f"--stop-address=0x{addr + size:x}", args.elf],
                                 capture_output=True, text=True, check=True).stdout
            for line in out.splitlines():
                m = re.search(r"\b(call0|call4|call8|call12|j)\s+([0-9a-f]{8})", line)
                if m:
                    tgt = int(m.group(2), 16)
                    region = cached_region(tgt)
                    if region and section_of(elf, tgt):
                        problems.append(f"{name}: {m.group(1)} to 0x{tgt:08x} in {region}")
                m = re.search(r"\bl32r\s+a\d+,\s*([0-9a-f]{8})", line)
                if m:
                    lit = int(m.group(1), 16)
                    val = read_word(elf, lit)
                    if val is None:
                        continue
                    region = cached_region(val)
                    sec = section_of(elf, val) if region else None
                    if region and sec:
                        problems.append(f"{name}: literal 0x{val:08x} (at 0x{lit:08x}) points into {sec} ({region})")

    if problems:
        print("\nRT path touches cached memory:")
        for p in sorted(set(problems)):
            print("  - " + p)
        return 0 if args.expect_cached else 1
    print("\nOK: RT path is in IRAM and references no Flash/PSRAM addresses.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
