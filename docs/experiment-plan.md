# Experiment plan (living backlog)

Hardware runs come last (phase 3). This file collects what the runs must cover, so the firmware can be designed against it. The firmware and host tools that implement it are described in [firmware.md](firmware.md). Rationale for each item is in [literature/literature-review.md](literature/literature-review.md), section 6.

## Configurations

| Config | Core affinity | Heap | Code and data placement |
|---|---|---|---|
| A | Unpinned (`tskNO_AFFINITY`) | Default (PSRAM enabled; note the `CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL` threshold) | Flash XIP |
| B | RT on Core 1; AI, DSP, Wi-Fi on Core 0 | Default | Flash XIP |
| C | As B | RT `MALLOC_CAP_INTERNAL`; AI `MALLOC_CAP_SPIRAM`; SPSC ring between cores | Flash XIP |
| D | As C | As C | RT ISR and loop in `IRAM_ATTR`, state in `DRAM_ATTR`, IRAM-safe gptimer ISR |

## Stress conditions

Each configuration runs under every stress condition below, at least 10,000 cycles (10 s at 1 kHz) per run, with repeated runs.

| ID | Stress | What it isolates | Expected result (hypothesis) |
|---|---|---|---|
| S0 | None (RT loop alone) | Baseline jitter of the platform | Same across A to D |
| S1 | AI/DSP over PSRAM on Core 0 | Shared cache and SPI0 data path | B worse than C and D (H2, H3) |
| S2 | Wi-Fi flood (UDP, ICMP, MQTT), open and closed port | Wi-Fi ISRs and driver | A worst; B to D close (H1) |
| S3 | S1 + S2 together | Combined mixed-criticality load | Main result figure |
| **S4** | **Flash write on Core 0** (periodic NVS commit, plus a dummy OTA partition erase and write) | **SPI1 write disables the cache on both cores** | **A to C, and D with the loop in a task, miss deadlines during writes; D with the loop in the IRAM-safe ISR (`exec=isr`) keeps running (H4, revised)** |
| S5 | S3 + S4 | Worst realistic case | D/ISR is the only arm without misses |

### S4 details (Flash-write stressor)

- Run a Core 0 task that writes to NVS at a fixed rate (for example every 100 ms), and separately a run that erases and writes a dummy OTA partition in 4 KB sectors.
- Log each write's start and end time from Core 0 into a PSRAM trace, so stalls on Core 1 can be matched to write windows.
- Config D needs every piece of the RT path in internal memory, including any function the ISR calls and the ring-buffer code. Check with `idf.py size-components` and by reading the map file.
- **D/ISR arm (added in phase 3).** ESP-IDF suspends the other core's scheduler for the whole Flash operation (it parks that core in an IRAM busy-wait through an IPC call), so a Core 1 *task* cannot run during a write even when all its code is in IRAM. Only IRAM-safe ISRs run. Run S4 and S5 in config D twice: `exec=task` and `exec=isr` (control step inside the gptimer ISR). The control workload is fixed-point so the same code runs in both, since the FPU cannot be used in an ISR.
- Erases are split by `SPI_FLASH_YIELD_DURING_ERASE` (default on, 20 ms chunks), so one 4 KB erase appears as several stall windows.
- Optional extra arm: repeat S4 with `CONFIG_SPI_FLASH_AUTO_SUSPEND` enabled if the board's flash chip supports suspend, to see whether it closes the gap for A to C.

## Run matrix per config

6 stress conditions x 5 repeats x 10 s, plus the D/ISR arm (S0, S4, S5 at least). With the dump this is about 30 s per run, so one config takes roughly 15 minutes.

## Measurement rules

- Record ISR entry and task start timestamps per cycle (separates interrupt latency from release jitter). Use `esp_timer_get_time()` and also `esp_cpu_get_cycle_count()`.
- Create the gptimer from a task already running on Core 1, so its interrupt is allocated on Core 1.
- Record the RT task's priority relative to the Wi-Fi task in every run.
- Use one firmware build with a run-time config switch where possible, and pin the ESP-IDF version.
- Sweep the AI working-set size (model or FFT buffer) as an independent variable.
- Use an MLPerf Tiny reference model for the AI workload.
- Record whether LwIP and MQTT are pinned. ESP-IDF pins only the Wi-Fi driver task to Core 0 by default; LwIP's `tcpip` task has no affinity unless `CONFIG_LWIP_TCPIP_TASK_AFFINITY_CPU0` is set (B to D set it, A keeps the default).
