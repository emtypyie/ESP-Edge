# Experiment plan (living backlog)

Hardware runs come last (phase 3). This file collects what the runs must cover, so the firmware can be designed against it. Rationale for each item is in [literature/literature-review.md](literature/literature-review.md), section 6.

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
| **S4** | **Flash write on Core 0** (periodic NVS commit, plus a dummy OTA partition erase and write) | **SPI1 write disables the cache on both cores** | **A to C show stalls and deadline misses during writes; D keeps running (H4)** |
| S5 | S3 + S4 | Worst realistic case | D is the only config without misses |

### S4 details (Flash-write stressor)

- Run a Core 0 task that writes to NVS at a fixed rate (for example every 100 ms), and separately a run that erases and writes a dummy OTA partition in 4 KB sectors.
- Log each write's start and end time from Core 0 into a PSRAM trace, so stalls on Core 1 can be matched to write windows.
- Config D needs every piece of the RT path in internal memory, including any function the ISR calls and the ring-buffer code. Check with `idf.py size-components` and by reading the map file.
- Optional extra arm: repeat S4 with `CONFIG_SPI_FLASH_AUTO_SUSPEND` enabled if the board's flash chip supports suspend, to see whether it closes the gap for A to C.

## Measurement rules

- Record ISR entry and task start timestamps per cycle (separates interrupt latency from release jitter). Use `esp_timer_get_time()` and also `esp_cpu_get_cycle_count()`.
- Create the gptimer from a task already running on Core 1, so its interrupt is allocated on Core 1.
- Record the RT task's priority relative to the Wi-Fi task in every run.
- Use one firmware build with a run-time config switch where possible, and pin the ESP-IDF version.
- Sweep the AI working-set size (model or FFT buffer) as an independent variable.
- Use an MLPerf Tiny reference model for the AI workload.
