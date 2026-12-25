# Benchmark firmware and host tools

Phase 3 implementation of [experiment-plan.md](experiment-plan.md). The firmware is in [`firmware/`](../firmware), the host tools in [`tools/`](../tools).

Status: builds for all four configs with ESP-IDF v5.5.6 (`idf.py build`, checked in CI and in a container). **Not yet run on hardware.**

## Layout

| Path | What it holds |
|---|---|
| `firmware/CMakeLists.txt` | Selects the config: `idf.py -B build/<X> -DBENCH=<X> build` |
| `firmware/sdkconfig.defaults` | Settings shared by every config (board, PSRAM, caches, 1 kHz tick, 921600 baud console) |
| `firmware/configs/{A,B,C,D}.defaults` | The only per-config sdkconfig differences |
| `firmware/main/bench_config.h` | Compile-time flags: task pinning, heap partitioning, IRAM/DRAM placement, IPC backend |
| `firmware/main/rt.c` | gptimer ISR, RT task, per-cycle trace records |
| `firmware/main/rt_work.c` | The control workload (fixed-point Kalman filter + PID + sensor-history window) |
| `firmware/main/spsc_ring.h`, `ipc.c` | Lock-free SPSC ring, and the RT <-> app channel (queue / SPSC / esp_ringbuf) |
| `firmware/main/ai.c`, `ai_tflm.cc` | AI/DSP workload: MLPerf Tiny models on TFLite Micro + ESP-NN, esp-dsp FFT, cache-line sweep |
| `firmware/main/telemetry.c` | Wi-Fi, UDP sink (flood target), MQTT telemetry and subscription |
| `firmware/main/flash_stress.c` | S4 stressor: NVS commits and 4 KB erase/write in a scratch partition |
| `firmware/main/main.c` | UART console, run orchestration, CSV dump |
| `firmware/main/models/` | MLPerf Tiny int8 reference models (Apache-2.0, mlcommons/tiny @ `4addd0f`) |
| `firmware/tools/check_iram.py` | Static check that the RT path is in IRAM and references no Flash/PSRAM |
| `firmware/tools/build_offline.sh` | Build without the component registry (clones the same pinned components from GitHub) |
| `tools/espedge/` | Host tool: campaign runner, network flood, parser, metrics, IEEE figures and tables |

## Build and flash

```bash
. $IDF_PATH/export.sh                 # ESP-IDF v5.5.6
cd firmware
cat > sdkconfig.defaults.local <<EOF  # git-ignored
CONFIG_BENCH_WIFI_SSID="lab-ap"
CONFIG_BENCH_WIFI_PASSWORD="..."
CONFIG_BENCH_MQTT_URI="mqtt://192.168.1.10:1883"
EOF
idf.py -B build/D -DBENCH=D build flash -p /dev/ttyUSB0
python tools/check_iram.py build/D/esp_edge_bench.elf      # must print OK for D
```

**Without installing ESP-IDF:** download `espedge-firmware-all` from the latest CI run on `main` (or a GitHub release, for `v*` tags). It holds one single-file image per config, `espedge_config_<X>.bin`, plus ELFs and SHA256SUMS. Flash and set Wi-Fi over UART. Credentials are stored in NVS, so prebuilt binaries need no rebuild:

```bash
pip install esptool
esptool --chip esp32s3 -p COM5 -b 921600 write-flash 0x0 espedge_config_D.bin      # merged image
python -m espedge wifi --port COM5 --ssid "lab-ap" --password "..." --mqtt mqtt://192.168.1.10:1883
```

Use the board's **UART** port (USB-UART bridge), not the native USB port: the console runs at 921600 baud on UART0. Each config has its own build directory and its own `sdkconfig`, so switching configs never mixes settings. Dependencies (esp-dsp 1.8.2, esp-tflite-micro 1.4.4, esp-nn 1.6.0) are pinned in `main/idf_component.yml`.

## What differs between configs

| | A | B | C | D |
|---|---|---|---|---|
| App tasks (RT, AI, telemetry, UDP sink, flash writer) | no affinity | RT on Core 1, rest on Core 0 | as B | as B |
| gptimer interrupt allocated on | Core 0 (created from Core 0, as app_main would) | Core 1 | Core 1 | Core 1 |
| LwIP `tcpip` task, MQTT task | ESP-IDF default (**no affinity**) | Core 0 | Core 0 | Core 0 |
| RT working set (`rt_ws_kb`, default 24 KB) | `malloc()` -> PSRAM (above the 16 KB `SPIRAM_MALLOC_ALWAYSINTERNAL` threshold) | same | `MALLOC_CAP_INTERNAL` | same |
| AI arena, FFT and sweep buffers | default heap (`MALLOC_CAP_DEFAULT`) -> PSRAM at any size | same | `MALLOC_CAP_SPIRAM` | same |
| AI model weights | read from Flash (XIP rodata) | same | copied to PSRAM | same |
| RT <-> app channel | FreeRTOS queue | queue | SPSC ring (internal RAM) | SPSC ring |
| RT code / constant tables | Flash | Flash | Flash | IRAM / DRAM (`IRAM_ATTR`, `DRAM_ATTR`) |
| `CONFIG_GPTIMER_ISR_CACHE_SAFE` | n | n | n | y |

Measurement infrastructure is the same in every config: the console and trace-drain tasks are on Core 0, and the trace path is identical (see below). The RT task runs at `configMAX_PRIORITIES - 1` (24), above the Wi-Fi task (23); every dump lists all tasks with priority and affinity so this is recorded per run.

## Per-cycle measurement path

1. gptimer at 10 MHz, alarm every 10,000 ticks with auto-reload. The ISR reads the counter on entry, which after auto-reload is the **interrupt latency in 0.1 µs** measured by the timer itself. It also stores `esp_timer_get_time()`.
2. Task mode: `vTaskNotifyGiveFromISR` -> RT task (`ulTaskNotifyTake` returns the number of pending releases; >1 means overrun). ISR mode (`exec=isr`): the control step runs inside the ISR.
3. The control step records start/end `esp_timer_get_time()` and `CCOUNT`, then pushes a 32-byte record into a 1024-entry **SPSC staging ring in internal RAM**. Nothing is printed.
4. A Core 0 drain task (priority 10, every 5 ms) moves records into a PSRAM array sized for the run. The RT side never touches PSRAM for logging, in any config.
5. After the run, the board prints the CSV over UART (~8 s for 10,000 rows at 921600 baud).

The control workload is **integer/fixed-point only**, because the ESP32-S3 FPU must not be used in interrupt context. One build therefore runs the same arithmetic in task and ISR mode. Per cycle (defaults): 4 instances of a 6-state Kalman filter (predict + 2 scalar updates, divisions on the 32-bit hardware divider) with PID, plus a full pass over the 24 KB sensor-history window and a 32-tap FIR. Expected cost is roughly 100-150 µs at 240 MHz; check it with an S0 run before the campaign.

## Run protocol

The board prints `READY config=<X> ip=<addr>` and waits for a line on UART0:

```
RUN id=<name> stress=S0..S5 secs=10 exec=task|isr [rt_ws_kb=24 rt_filters=4 ai=vww ws_kb=256 gap_ms=10 flash=nvs|ota|both flash_ms=100 mqtt=<uri> tele_ms=20 warm_ms=1000]
```

| Stress | On the board | From the host |
|---|---|---|
| S0 | RT loop only (Wi-Fi associated, idle) | - |
| S1 | + AI task (default `vww`, 10 ms gap between jobs) | - |
| S2 | + MQTT telemetry every 20 ms | UDP/ICMP/MQTT flood |
| S3 | + AI, telemetry after each job | flood |
| S4 | + Flash writer: NVS commit and 4 KB erase+write every 100 ms | - |
| S5 | S3 + S4 | flood |

The dump contains `#META` lines (config, versions, ELF SHA, cache sizes, task table, heap before/after, where each buffer ended up, packet counters, drop counters) and the tables `tasks`, `heap`, `rt`, `ai`, `flash`.

## Host tool

```bash
cd tools && pip install -r requirements.txt
python -m espedge run --port /dev/ttyUSB0 --repeats 5 --secs 10 \
    --flood udp-open,icmp --broker mqtt://192.168.1.10:1883 --out data/D      # one config per flash
python -m espedge run --port /dev/ttyUSB0 --stress S4 S5 --exec task isr --out data/D-isr
python -m espedge analyze data --out results --png
```

`run` reads the config and IP from the board, starts the flood before each S2/S3/S5 run and stops it when the dump begins, and saves each run under `data/.../config_<X>/<id>/` (raw text, `meta.json`, one CSV per table). ICMP flooding needs root (Linux) or an Administrator terminal (Windows). After each run the tool checks the capture and the setup (row count, dropped trace records, buffer placement, Flash errors, flood and MQTT traffic) and prints a `CHECK:` line for anything wrong; the same text is stored as `problems` in `meta.json`. A run that fails is logged in `campaign.jsonl` and the campaign goes on. `analyze` writes `per_run.csv`, `summary.csv`, `summary_table.tex` (booktabs) and vector PDFs: release-jitter and ISR-latency box plots, response-time exceedance curves per stress, the S4 timeline with Flash-write windows, and AI latency per config. Metric definitions are in the docstring of `tools/espedge/metrics.py`.

`python -m espedge simulate` writes synthetic runs in the board's exact output format, to test the pipeline without hardware. Anything made from them is tagged `synthetic=1` and every figure is watermarked "SYNTHETIC DATA".

## Design findings from building it

These change or sharpen the plan, and should go into the paper's method section.

1. **A Flash write stops the Core 1 RT *task* even in Config D.** In ESP-IDF v5.5 `spi_flash_disable_interrupts_caches_and_other_cpu()` sends an IPC to the other core that suspends its scheduler and spins in IRAM until the write ends (`components/spi_flash/cache_utils.c`). Only IRAM-safe ISRs run in that window. So H4 as written ("D keeps running") only holds if the control step runs in the ISR. The firmware therefore has `exec=isr`, and the plan adds a D/ISR arm. Expect D/task to miss deadlines during S4 like A to C, and D/ISR not to.
2. **ESP-IDF does not pin LwIP to Core 0 by default.** `CONFIG_LWIP_TCPIP_TASK_AFFINITY` defaults to no affinity; only the Wi-Fi driver task is pinned to Core 0. Configs B to D pin LwIP and MQTT to Core 0 explicitly; A keeps the defaults. The paper's description of the baseline should say this.
3. **Flash erase yields every 20 ms.** With the default `SPI_FLASH_YIELD_DURING_ERASE`, a 4 KB erase re-enables the cache between chunks, so one erase shows up as several stall windows of up to ~20 ms. The flash log records each operation's start and end so stalls can be matched to them.
4. **"Default heap" needs a number.** With `SPIRAM_MALLOC_ALWAYSINTERNAL=16384`, `malloc()` puts blocks above 16 KB in PSRAM. The 24 KB RT working set is sized to land in PSRAM under A/B. Each dump records where the RT working set, model and buffers ended up (`rt_ws_mem`, `model_mem`, `buffers_mem`).
5. **The task watchdog is off** (`CONFIG_ESP_TASK_WDT_EN=n`). Its idle checks and log output would themselves be interference, and an overloaded run must not reset the chip.
6. `check_iram.py` confirms for D that the ISR, RT task, control step and RT-side IPC are in IRAM and load no Flash/PSRAM addresses (the 32-bit divide compiles to the `quou` instruction, not a libgcc call). In A to C the same functions are in Flash, as intended.

## Simulator check (QEMU)

`python -m espedge qemu ../firmware/build/<X>` boots a build in Espressif's QEMU (`esp32s3` machine, 8 MB octal PSRAM) and drives it over a TCP serial port. It runs ten short scenarios (S0; S1 with kws, ic, vww, fft and sweep; S4 task and ISR mode; S5) and checks: config letter, RT task priority and core, timer core, IPC backend, where the RT working set, model and AI buffers ended up, exactly `secs x 1000` trace rows with no drops, release numbers strictly increasing, the ISR-mode flag, AI jobs logged without errors, and Flash operations logged with `err=0`. CI runs it for every config after the build.

It **cannot** validate timing. QEMU has no cache, SPI0/1 bus or contention model, its instruction timing is not the chip's, and it has no Wi-Fi. Runs from QEMU are tagged `simulator=qemu`, `analyze` prints a warning and watermarks every figure, and none of those numbers may appear as results.

The QEMU check found one real bug, now fixed: the RT task read the latest ISR timestamp after waking, so a release that fired between the wake-up and the read was logged twice and the stalled one was lost. The task now works out which release it serves from the notification count and reads that release's timestamp from a 64-entry ring the ISR fills.

## Before the first campaign

- Run `INFO` and an S0 run per config: check `exec_mean_us`, `rt_ws_mem`, `staging_drops=0`, `trace_drops=0`, and that the RT task shows priority 24 on core 1 (B to D).
- Check the S4 flash log has operations, and that NVS writes succeed (`err=0`).
- Measure the flood rate the board actually receives (`udp_rx_pkts` in the dump) and fix it across configs.
- Note the flash chip ID, ambient temperature and AP channel per session.
