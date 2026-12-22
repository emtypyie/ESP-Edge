# ESP-Edge

[![build](https://github.com/emtypyie/ESP-Edge/actions/workflows/build.yml/badge.svg?branch=main)](https://github.com/emtypyie/ESP-Edge/actions/workflows/build.yml)
![target: ESP32-S3](https://img.shields.io/badge/target-ESP32--S3--N16R8-blue)
![ESP-IDF v5.5.6](https://img.shields.io/badge/ESP--IDF-v5.5.6-red)
![status: pre-hardware](https://img.shields.io/badge/status-not%20yet%20validated%20on%20hardware-orange)

**A benchmark suite for mixed-criticality interference on a dual-core microcontroller.** ESP-Edge measures how much timing interference reaches a 1 kHz hard real-time control loop on the ESP32-S3 when the same chip also runs INT8 neural-network inference over Octal PSRAM, takes a Wi-Fi packet flood, and writes to Flash. It then measures how much of that interference each step of a toolchain-only isolation ladder removes.

The suite contains the ESP-IDF firmware (four isolation configurations, six stress levels), a host tool that drives the board, floods it and turns the UART dumps into IEEE-ready tables and figures, and the literature review behind the design. It accompanies an IEEE conference paper in preparation.

> **Status:** firmware builds for all four configurations and passes a functional check in QEMU in CI. **No hardware runs have been done yet, so there are no timing results in this repository.** See [Status](#status).

---

## Contents

- [Motivation](#motivation)
- [Research question and hypotheses](#research-question-and-hypotheses)
- [Configurations A to D](#configurations-a-to-d)
- [Stress levels S0 to S5](#stress-levels-s0-to-s5)
- [Metrics](#metrics)
- [Hardware](#hardware)
- [Quick start (prebuilt firmware)](#quick-start-prebuilt-firmware)
- [Building from source](#building-from-source)
- [Repository layout](#repository-layout)
- [Continuous integration](#continuous-integration)
- [Status](#status)
- [Citing](#citing)
- [Acknowledgements and third-party material](#acknowledgements-and-third-party-material)

## Motivation

Low-cost dual-core MCUs such as the ESP32-S3 are now asked to do three things at once: close a control loop at 1 kHz, run a small neural network, and stay on Wi-Fi. The common advice is to "put the real-time task on Core 1 and the network on Core 0". That advice has not been measured, and the ESP32-S3 has several channels through which one core can still disturb the other:

- **Shared cache and SPI0 path.** Both cores reach external Flash (code) and the 8 MB Octal PSRAM (data) through one cache. Inference over PSRAM on Core 0 can evict and stall Core 1.
- **Wi-Fi interrupts and driver tasks.** ESP-IDF pins the Wi-Fi driver to Core 0, but the LwIP `tcpip` task has **no affinity by default**.
- **Flash writes.** Any SPI1 erase or write (NVS commit, OTA) disables the cache on **both** cores and, in ESP-IDF v5.5, suspends the other core's scheduler for the whole operation. Only IRAM-safe ISRs keep running.
- **Cross-core locks.** ESP-IDF ring buffers and FreeRTOS stream buffers use critical sections that are cross-core spinlocks on this chip.

Existing work studies these channels one at a time and mostly on other platforms: network interference on the classic ESP32, Flash and bus contention on Cortex-M dual-cores, and mitigation that needs PMUs, coloured caches or a hypervisor, none of which the ESP32-S3 offers. The full survey is in [docs/literature/literature-review.md](docs/literature/literature-review.md).

## Research question and hypotheses

> When a 1 kHz hard real-time control loop shares an ESP32-S3 with bursty INT8 inference and heavy Wi-Fi traffic, how much timing interference reaches the loop, through which channels, and how much of it does each isolation step (core pinning, heap partitioning, internal-memory placement) remove?

| | Hypothesis |
|---|---|
| **H1** | Pinning helps most against network load. Moving the RT task off Core 0 (A to B) removes most Wi-Fi interference and the core-migration jitter of an unpinned task. |
| **H2** | Pinning is not enough under PSRAM load. In B, inference over PSRAM on Core 0 still raises Core 1 jitter and WCET through the shared cache. |
| **H3** | Heap partitioning is necessary but not sufficient. C removes data-side interference, but Core 1 code still runs from Flash through the shared instruction cache. |
| **H4** | Flash writes break everything except ISR-level execution in D. A Core 0 Flash write causes Core 1 deadline misses in A to C, and in D when the loop runs in a task. Only D with the control step inside the IRAM-safe ISR (`exec=isr`) keeps meeting deadlines. |
| **H5** | Isolation costs the AI side little, because inference is already bound by PSRAM bandwidth. |

H4 was revised while building the firmware, after reading the ESP-IDF Flash driver; the reasoning is in [docs/firmware.md](docs/firmware.md#design-findings-from-building-it).

## Configurations A to D

Each configuration is a separate firmware build. They form a ladder: every step keeps the previous one and adds one isolation mechanism, using only standard ESP-IDF and FreeRTOS features.

| | A: Default SMP | B: Core pinning | C: + Heap partitioning | D: + Internal-memory placement |
|---|---|---|---|---|
| App tasks | no affinity | RT on Core 1; AI, telemetry, Flash writer on Core 0 | as B | as B |
| LwIP `tcpip` and MQTT tasks | ESP-IDF default (no affinity) | Core 0 | Core 0 | Core 0 |
| gptimer interrupt | Core 0 | Core 1 | Core 1 | Core 1 |
| RT working set (24 KB) | `malloc()`, lands in PSRAM | same | `MALLOC_CAP_INTERNAL` | same |
| AI arena and FFT buffers | default heap, lands in PSRAM | same | `MALLOC_CAP_SPIRAM` | same |
| Model weights | Flash (XIP) | Flash | copied to PSRAM | PSRAM |
| RT to app channel | FreeRTOS queue | queue | lock-free SPSC ring in internal RAM | SPSC ring |
| RT code and tables | Flash | Flash | Flash | `IRAM_ATTR` / `DRAM_ATTR` |
| IRAM-safe gptimer ISR | no | no | no | yes |

Config D can additionally run the control step **inside** the gptimer ISR (`exec=isr`), the only arm expected to survive Flash writes (H4). The RT task runs at `configMAX_PRIORITIES - 1` (24), above the Wi-Fi task (23). The control workload is fixed-point only (four 6-state Kalman filters with PID, a pass over the 24 KB sensor-history window, and a 32-tap FIR), so the same code runs in task and ISR mode without touching the FPU.

The full per-config table, with the exact sdkconfig differences, is in [docs/firmware.md](docs/firmware.md#what-differs-between-configs).

## Stress levels S0 to S5

Every configuration runs under every stress level, 10 s (10,000 cycles) per run, 5 repeats.

| ID | Stress | Channel it isolates |
|---|---|---|
| S0 | RT loop alone (Wi-Fi associated, idle) | Platform baseline |
| S1 | + INT8 inference on Core 0 (MLPerf Tiny VWW by default) | Shared cache and PSRAM path |
| S2 | + MQTT telemetry, host floods the board (UDP open and closed port, ICMP, MQTT) | Wi-Fi ISRs and network stack |
| S3 | S1 + S2 | Combined mixed-criticality load (main result) |
| **S4** | **Flash writer on Core 0: NVS commit and 4 KB erase + write every 100 ms** | **SPI1 write disables the cache on both cores** |
| S5 | S3 + S4 | Worst realistic case |

S4 writes to a dedicated 1 MB scratch partition that stands in for an OTA slot. Each Flash operation's start and end are logged so stalls on Core 1 can be matched to write windows. Details and the D/ISR arm are in [docs/experiment-plan.md](docs/experiment-plan.md).

## Metrics

Per cycle, the firmware records the ISR entry time, the gptimer's own interrupt-latency count (0.1 µs resolution), and start and end of the control step in both `esp_timer_get_time()` (1 µs) and the CPU cycle counter. Nothing is printed during a run: records go into a lock-free ring in internal RAM, a Core 0 task drains them into a PSRAM array, and the board dumps CSV over UART after the run.

From that, `espedge analyze` computes:

- **Release jitter**: `|(start_i - start_{i-1}) - 1000 µs|`
- **Interrupt latency**, measured by the timer itself
- **Execution time and WCET**, from the cycle counter
- **Response time** (release to end of the control step)
- **Deadline-miss rate**: cycles whose response time exceeds 1000 µs, plus releases that were never served
- **AI side**: inference latency per job, and free internal SRAM vs PSRAM (`heap_caps_get_free_size()`) before and after each run

Exact definitions are in the docstring of [tools/espedge/metrics.py](tools/espedge/metrics.py).

## Hardware

| | |
|---|---|
| Board | Any **ESP32-S3-N16R8** module board (e.g. ESP32-S3-DevKitC-1 N16R8) |
| CPU | Dual-core Xtensa LX7 at 240 MHz |
| Memory | 512 KB internal SRAM, 16 MB Quad-SPI Flash, 8 MB Octal-SPI PSRAM |
| Connection | The board's **UART** USB port (USB-UART bridge), not the native USB port. The console runs at 921600 baud on UART0. |
| Host | Linux, macOS or Windows with Python 3.10+, on the same Wi-Fi network as the board. Flooding from a wired host gives a more stable rate. |
| Optional | An MQTT broker (e.g. Mosquitto) for telemetry and the MQTT flood |

## Quick start (prebuilt firmware)

You do not need ESP-IDF to run the benchmark.

**1. Get the firmware.** Download the `espedge-firmware-all` artifact from the latest successful [build run on `main`](https://github.com/emtypyie/ESP-Edge/actions/workflows/build.yml?query=branch%3Amain), or from a GitHub release once a `v*` tag exists. It contains one single-file image per config (`espedge_config_A.bin` to `espedge_config_D.bin`), the matching ELFs and `SHA256SUMS`.

**2. Install the host tool.**

```bash
git clone https://github.com/emtypyie/ESP-Edge.git
cd ESP-Edge/tools
pip install -r requirements.txt esptool
```

**3. Flash one configuration** (each image is merged, so it goes at offset `0x0`):

```bash
esptool --chip esp32s3 -p /dev/ttyUSB0 -b 921600 write-flash 0x0 espedge_config_D.bin
```

On Windows use the COM port, e.g. `-p COM5`.

**4. Set Wi-Fi once over UART.** The settings are stored in NVS, so prebuilt images need no rebuild. Flashing a merged image can overwrite NVS, so repeat this step after each flash if the board does not print `READY` with an IP:

```bash
python -m espedge wifi --port /dev/ttyUSB0 --ssid "lab-ap" --password "..." --mqtt mqtt://192.168.1.10:1883
```

**5. Run a campaign.** The board prints `READY config=<X> ip=<addr>`; the tool reads both, then runs every stress level, starts the flood before S2, S3 and S5 and stops it before the dump:

```bash
python -m espedge run --port /dev/ttyUSB0 --repeats 5 --secs 10 \
    --flood udp-open,icmp --broker mqtt://192.168.1.10:1883 --out data/D
# Config D only: the ISR arm for the Flash-write stress levels
python -m espedge run --port /dev/ttyUSB0 --stress S4 S5 --exec task isr --out data/D-isr
```

ICMP flooding needs root. Repeat steps 3 and 5 for configs A, B and C.

**6. Analyze.**

```bash
python -m espedge analyze data --out results --png
```

This writes `per_run.csv`, `summary.csv`, a booktabs `summary_table.tex`, and vector PDF figures: release-jitter and ISR-latency box plots, response-time exceedance curves per stress level, the S4 timeline with Flash-write windows, and AI latency per config.

**No board yet?** `python -m espedge simulate --out data/synthetic` writes synthetic runs in the board's exact output format to try the pipeline. Everything made from them is tagged `synthetic=1` and watermarked "SYNTHETIC DATA".

### Host tool commands

| Command | What it does |
|---|---|
| `espedge wifi` | Store Wi-Fi SSID, password and default MQTT broker on the board |
| `espedge run` | Run a campaign on the flashed config: stress levels, repeats, `--exec task isr`, flood profiles, extra keys with `--set ai=kws rt_ws_kb=48` |
| `espedge flood` | Flood a board by hand (`udp-open`, `udp-closed`, `icmp`, `mqtt`) |
| `espedge analyze` | Metrics, LaTeX summary table and IEEE-style figures |
| `espedge simulate` | Synthetic runs for testing the pipeline |
| `espedge qemu` | Functional check of firmware builds in QEMU (no timing) |

Run `python -m espedge <command> -h` for all options. The serial protocol (`RUN id=... stress=S0..S5 secs=10 exec=task|isr ...`) is documented in [docs/firmware.md](docs/firmware.md#run-protocol).

## Building from source

The firmware is pinned to **ESP-IDF v5.5.6**. Components (esp-dsp 1.8.2, esp-tflite-micro 1.4.4, esp-nn 1.6.0) are pinned in `firmware/main/idf_component.yml`.

```bash
. $IDF_PATH/export.sh            # ESP-IDF v5.5.6
cd firmware
idf.py -B build/D -DBENCH=D build flash -p /dev/ttyUSB0
python tools/check_iram.py build/D/esp_edge_bench.elf    # must print OK for D
```

Each config builds into its own directory with its own `sdkconfig`, so switching configs never mixes settings. Shared settings are in `firmware/sdkconfig.defaults`, and the only per-config differences are in `firmware/configs/{A,B,C,D}.defaults` and `firmware/main/bench_config.h`.

`check_iram.py` statically checks the D build: the ISR, RT task, control step and RT-side IPC must be in IRAM and must not load any Flash or PSRAM address. For A to C it checks the opposite (`--expect-cached`).

Wi-Fi can also be baked in at build time with a git-ignored `firmware/sdkconfig.defaults.local` (`CONFIG_BENCH_WIFI_SSID`, `CONFIG_BENCH_WIFI_PASSWORD`, `CONFIG_BENCH_MQTT_URI`). If the component registry is unreachable, `firmware/tools/build_offline.sh` builds with the same pinned components cloned from GitHub.

## Repository layout

```
ESP-Edge/
├── docs/
│   ├── literature/          Literature review, reading notes, references.bib, related-work.tex (IEEE draft)
│   ├── paper/               IEEE paper draft (LaTeX): introduction, design, method
│   ├── experiment-plan.md   Configs, stress matrix S0–S5, measurement rules
│   └── firmware.md          Firmware design, run protocol, host tool, design findings
├── firmware/                ESP-IDF v5.5.6 project, one build per config (-DBENCH=A|B|C|D)
│   ├── configs/             Per-config sdkconfig differences
│   ├── main/
│   │   ├── bench_config.h   Compile-time switches: pinning, heap caps, IRAM/DRAM placement, IPC backend
│   │   ├── rt.c, rt_work.c  gptimer ISR, RT task, fixed-point Kalman + PID workload
│   │   ├── spsc_ring.h, ipc.c  Lock-free SPSC ring and the RT ↔ app channel
│   │   ├── ai.c, ai_tflm.cc AI/DSP workload: TFLite Micro + ESP-NN, esp-dsp FFT, cache sweep
│   │   ├── telemetry.c      Wi-Fi, UDP sink (flood target), MQTT
│   │   ├── flash_stress.c   S4 Flash-write stressor
│   │   ├── main.c           UART console, run orchestration, CSV dump
│   │   └── models/          MLPerf Tiny int8 models (KWS, ResNet-8, VWW)
│   ├── tools/               check_iram.py, build_offline.sh
│   └── partitions.csv       Includes the 1 MB S4 scratch partition
├── tools/
│   ├── espedge/             Host tool: wifi, run, flood, analyze, simulate, qemu
│   └── tests/               Pipeline tests
└── .github/workflows/build.yml
```

## Continuous integration

[`build.yml`](.github/workflows/build.yml) runs on every push:

1. **firmware**: builds configs A to D with ESP-IDF v5.5.6, runs `idf.py size` and `check_iram.py`, and produces a merged single-file image per config.
2. **tools**: `ruff`, `pytest`, and an end-to-end smoke test of `simulate` → `analyze` on synthetic data.
3. **qemu**: boots each build in Espressif's QEMU (`esp32s3`, 8 MB octal PSRAM) and runs ten short scenarios. It checks the config letter, task priorities and cores, IPC backend, memory placement, exactly `secs × 1000` trace rows with no drops, the ISR-mode flag, AI jobs and Flash operations without errors.
4. **release** (on `main` and `v*` tags): collects all images, ELFs and checksums into the `espedge-firmware-all` artifact; a `v*` tag also publishes a GitHub release.

QEMU has no cache, bus or Wi-Fi model and does not reproduce the chip's instruction timing. It validates function only. Runs from QEMU are tagged `simulator=qemu` and watermarked, and none of their numbers are results.

## Status

| Phase | State |
|---|---|
| 1. Literature review | Done: [review](docs/literature/literature-review.md), [reading notes](docs/literature/reading-notes.md), [draft Related Work](docs/literature/related-work.tex) |
| 2. Experiment design | Done: [experiment plan](docs/experiment-plan.md), including the S4 Flash-write stressor and the D/ISR arm |
| 3. Firmware and host tool | Builds and passes CI, including the QEMU functional check |
| 4. Hardware campaign | **Not started.** The firmware has not yet run on a real ESP32-S3; timings, the expected ~100–150 µs control-step cost, and the hypotheses are all unverified. |

Before the first campaign, see the checklist at the end of [docs/firmware.md](docs/firmware.md#before-the-first-campaign). Issues and pull requests with hardware results from other N16R8 boards are welcome once the repository is public.

## Citing

The paper is in preparation. Until it is published, please cite the repository:

```bibtex
@misc{espedge2026,
  title        = {{ESP-Edge}: A Benchmark Suite for Mixed-Criticality Interference on the Dual-Core {ESP32-S3}},
  author       = {TODO},
  year         = {2026},
  howpublished = {\url{https://github.com/emtypyie/ESP-Edge}},
  note         = {Paper in preparation}
}
```

This entry will be replaced with the conference citation once accepted.

## Acknowledgements and third-party material

- MLPerf Tiny int8 reference models in `firmware/main/models/` are copied unchanged from [mlcommons/tiny](https://github.com/mlcommons/tiny) (Apache License 2.0); see [their README](firmware/main/models/README.md).
- Built on [ESP-IDF](https://github.com/espressif/esp-idf), [esp-tflite-micro](https://github.com/espressif/esp-tflite-micro), [esp-nn](https://github.com/espressif/esp-nn) and [esp-dsp](https://github.com/espressif/esp-dsp).

**License:** not yet chosen. A license will be added before the repository is made public.
