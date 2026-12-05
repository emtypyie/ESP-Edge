# Literature review: mixed-criticality interference on the dual-core ESP32-S3

Draft, phase 1 of the project. Per-paper details are in [reading-notes.md](reading-notes.md); citations use the keys in [references.bib](references.bib).

## 1. Scope and search method

The question is: when a 1 kHz hard real-time control loop shares an ESP32-S3 with bursty INT8 inference and heavy Wi-Fi traffic, how much timing interference reaches the loop, through which channels, and how much of it each isolation step (core pinning, heap partitioning, internal-memory placement) removes?

The search covered six themes: (1) network and interrupt interference on IoT MCUs, (2) shared memory and Flash contention on multicore MCUs, (3) interference mitigation on COTS multicore processors, (4) mixed-criticality foundations, (5) TinyML timing on MCUs, and (6) ESP32 and FreeRTOS SMP behaviour. Sources were web and arXiv searches, Dagstuhl (ECRTS, NG-RES) proceedings, Espressif documentation, and Crossref for metadata. IEEE Xplore and ACM DL full texts were not directly accessible, so a few entries are marked "to retrieve" in the notes. The search is not yet exhaustive (see section 7).

## 2. Theme-by-theme synthesis

### 2.1 Network interference reaches real-time tasks through priority and interrupts

Behnke et al. [`behnke2020interrupting`] measured this on the original ESP32. Lateness of a periodic task grows linearly with incoming packet rate when the task's priority is below the Wi-Fi driver's, and Wi-Fi ISRs alone cost about 1% of CPU per packet per second. A task above the driver's priority was barely affected. Their follow-ups [`behnke2023towards`, `blumschein2022differentiating`] propose fixing this inside the network stack (early demultiplexing, per-flow budgets).

**What is missing:** these studies vary priority, not placement. They do not pin tasks to cores, do not include a compute co-runner, and do not consider memory. The ESP32 Wi-Fi driver is a closed binary, so stack-level fixes are not available to ESP-IDF users. Spatial isolation (put the Wi-Fi stack and its ISRs on Core 0) is the practical option, and its effectiveness has not been measured.

### 2.2 Shared Flash and memory paths cause order-of-magnitude slowdowns on dual-core MCUs

Oliveira et al. [`oliveira2023contention`] showed on a dual Cortex-M33 MCU (Musca-A1) that contention on QSPI Flash causes up to about 15x slowdown and bus-matrix contention up to about 34x, while giving each core its own memory removes most of it. Their ECRTS 2024 follow-up [`oliveira2024reality`] extended this to three commercial MCUs (NXP LPC55S69, Infineon PSoC 6, STM32L4), found worst-case slowdowns in the thousands when DMA and bus priorities are added, named Flash and its controller as the main source, and proposed µTPArtc, a run-time monitor that pauses the co-runner when the critical task falls behind. Díaz et al. [`diaz2018aurix`] model the same problem for the AURIX automotive MCU. Two 2026 ESP32-S3 papers give indirect evidence for our platform: Varela Sánchez and Martín-Coello Juárez [`varela2026oido`] measured about 3,800 MB/s from internal SRAM against 89 MB/s from PSRAM and 32 MB/s from Flash, with PSRAM and Flash sharing one 64 KB data cache, and found that splitting an inference across both cores gave no speed-up because the cores contend for memory. Yadav [`yadav2026synthetic`] reports about 150 ms MobileNetV2 inference on the same N16R8 board, with the tensor arena placed in either SRAM or PSRAM.

Espressif's own documentation [`espidf_flashconcurrency`] adds a channel that is easy to miss: any SPI1 Flash erase or write **disables the cache on both cores**, suspends tasks on both cores, and lets only IRAM-safe ISRs run. So a single NVS write on Core 0 can stall a Core 1 control loop for milliseconds unless the loop's ISR, code, and data are all in internal memory.

**What is missing:** no study measures how this contention affects a periodic real-time task's jitter and deadline misses on the ESP32-S3, and none separates the effects of Flash instruction fetches, PSRAM data traffic, and Flash write cache-disable.

### 2.3 Mitigation on application-class multicores relies on hardware the ESP32-S3 lacks

The survey by Lugo et al. [`lugo2022survey`] groups mitigation by resource: memory (PALLOC [`yun2014palloc`]), bandwidth (MemGuard [`yun2013memguard`], H-MBR [`oliveira2025hmbr`]), cache (colouring and locking [`mancuso2013colored`], SP-IMPact [`costa2025spimpact`]), execution models (PREM [`pellizzoni2011prem`]), and analysis [`kim2014bounding`]. These need a DRAM controller with banks, a last-level cache that can be coloured through page tables, PMU counters per core, or a hypervisor. The ESP32-S3 has none of them that software can use for this. Even with these tools, isolation is not solved: DAAT-MCS [`costa2026daat`] found no acceptable cache partition in 84.5% of tested consolidations, and Deng et al. [`deng2024interference`] needed six years of kernel fixes to remove OS-level cross-core coupling in Linux.

**What this means for us:** the MCU-level options are coarser but simple. Our configs map onto the known techniques as follows:

| Config | Closest technique in the literature | MCU form |
|---|---|---|
| A | No isolation (baseline) | SMP, unpinned, default heap |
| B | Core partitioning (static partitioning hypervisors such as Bao) | `xTaskCreatePinnedToCore` |
| C | Memory partitioning (PALLOC) | `MALLOC_CAP_INTERNAL` vs `MALLOC_CAP_SPIRAM` heaps |
| D | Cache locking and PREM-style local execution | `IRAM_ATTR`, `DRAM_ATTR`, IRAM-safe ISR |
| (future) | Bandwidth regulation (MemGuard) | Not directly possible; could approximate by duty-cycling the AI task |
| (future) | Run-time co-runner throttling (µTPArtc [`oliveira2024reality`]) | Core 1 milestone checks with the cycle counter that suspend the Core 0 AI task when slack runs out |

### 2.4 Mixed-criticality theory needs per-mode WCETs that MCUs rarely report

The mixed-criticality model [`vestal2007mc`, `burns2017survey`] assumes per-criticality WCET estimates, and certification guidance such as CAST-32A [`cast32a`] requires every interference channel on a multicore to be identified and mitigated. For low-cost MCUs, there is little published data on which channels exist and how large they are. Our matrix is a small, reproducible case study of that process on a widely used MCU.

### 2.5 TinyML timing is studied in isolation, not next to control loops

TFLM [`david2021tflm`], CMSIS-NN [`lai2018cmsisnn`], MCUNet [`lin2020mcunet`], and MLPerf Tiny [`banbury2021mlperftiny`] report inference latency and memory on an otherwise idle MCU. RT-MDM [`kang2024rtmdm`] is the only work found that gives real-time guarantees for DNN tasks that stream weights from external memory, and it targets a single-core Cortex-M4 with several DNN tasks, not a DNN next to a hard real-time controller on a separate core.

### 2.6 ESP32 core partitioning is common practice but unmeasured

Arm et al. [`arm2022freertos`] measured FreeRTOS on the classic ESP32 and found that forcing a task to migrate between cores gives unexpectedly high context-switch time and period jitter. That is direct evidence that an unpinned task (our Config A) pays a migration cost on top of any interference. CHRONOS [`heider2025chronos`] shows that tick-interrupt overhead on the ESP32-S3 is large enough to optimise, which supports driving the loop from a dedicated `gptimer`. ESP-IDF pins the Wi-Fi and LwIP tasks to Core 0 by default, and practitioners already put acquisition or flight control on one core and networking or video on the other ([`yordanov2025wheel`], [`mahbub2026uav`]), claiming this "minimizes interference" without measuring it. One open-source repository reports sub-microsecond cycle-to-cycle jitter on a Core 1 task under network load, but without full distributions or a memory dimension. We found no peer-reviewed measurement of whether pinning alone is enough.

## 3. The gap

Putting the themes together:

1. **Platform gap.** MCU contention studies cover Cortex-M parts (Musca-A1, LPC55S69, PSoC 6, STM32L4) and AURIX. The only ESP32 multicore paper we found [`arm2022freertos`] benchmarks the OS on the classic ESP32. None covers the ESP32-S3, whose two cores share one cache in front of both XIP Flash and Octal PSRAM, and where Flash writes disable that cache for both cores.
2. **Workload gap.** Prior work studies one interference source at a time: network (Behnke), synthetic memory interferers (Oliveira), or DNN-to-DNN scheduling (RT-MDM). None combines a 1 kHz control loop, INT8 inference over PSRAM, and Wi-Fi flooding on the same chip.
3. **Mitigation gap.** Mitigation research targets hardware features (PMUs, coloured caches, hypervisors) that MCUs lack. There is no evaluated, incremental, toolchain-only isolation recipe for a commodity dual-core MCU, with the contribution of each step quantified.
4. **Metric gap.** MCU contention papers, including [`oliveira2024reality`], report slowdown ratios of benchmarks; network papers report lateness. None reports the full set that a control engineer needs: period jitter distribution, WCET, deadline-miss rate, and the throughput cost to the non-critical side.

## 4. Draft novelty statement

> To our knowledge, this is the first empirical study of mixed-criticality interference on the ESP32-S3 that combines a 1 kHz hard real-time control loop with concurrent INT8 inference over Octal PSRAM and saturating Wi-Fi traffic. We evaluate an incremental isolation ladder that uses only standard ESP-IDF and FreeRTOS mechanisms (core affinity, capability-based heap partitioning, and internal-memory placement of code, data, and ISRs), and quantify the share of jitter, worst-case execution time, and deadline misses that each step removes, including the effect of Flash-write cache disabling. We release the firmware, traffic generator, and analysis pipeline as an open benchmark suite.

The "to our knowledge" claim must be rechecked against the items in section 7 before submission.

## 5. Hypotheses suggested by the literature

- **H1 (pinning helps most against network load).** Moving the RT task off Core 0 (A to B) removes most Wi-Fi ISR and driver interference, following Behnke et al., and also removes the core-migration jitter reported by Arm et al. Running A with and without Wi-Fi load separates the two effects.
- **H2 (pinning is not enough under PSRAM load).** In B, Core 0 inference over PSRAM still raises Core 1 jitter and WCET through the shared cache and SPI0 path, following Oliveira et al. and the Oído dual-core result.
- **H3 (heap partitioning is necessary but not sufficient).** C reduces data-side interference, but Core 1 still misses in the shared instruction cache because its code runs from Flash.
- **H4 (Flash writes break everything except ISR-level execution in D).** A Core 0 Flash write (NVS, OTA) causes Core 1 deadline misses in A to C, following the ESP-IDF concurrency rules. Revised in phase 3: ESP-IDF also suspends the Core 1 scheduler for the duration of the write, so D only avoids misses when the control step runs inside the IRAM-safe gptimer ISR, not in a task (see [../firmware.md](../firmware.md)).
- **H5 (isolation costs the AI side little).** D's cost to inference latency is small, because the AI workload is already memory-bound on PSRAM.

## 6. Implications for the experiment design (for phase 3)

These come directly from the reviewed work and should be settled before firmware is written.

1. **Add a Flash-write stressor (approved, see [../experiment-plan.md](../experiment-plan.md), S4)** (periodic NVS commit or a dummy OTA partition write on Core 0) as a separate stress condition. It is the sharpest test that separates C from D (H4).
2. **Create the `gptimer` from a Core 1 task**, because ESP-IDF allocates an interrupt on the calling core. In D, also enable `CONFIG_GPTIMER_ISR_IRAM_SAFE` and keep the ISR and everything it calls in IRAM.
3. **"Lock-free FreeRTOS ring buffers" needs care.** ESP-IDF's `ringbuf` and FreeRTOS stream and message buffers use critical sections, which on ESP32-S3 are cross-core spinlocks. That is a hidden coupling channel of the kind Deng et al. describe. For C and D, use a custom single-producer single-consumer ring in DRAM with atomic head and tail indices, and treat the ESP-IDF ring buffer as a separate variant if desired.
4. **Record two timestamps per cycle** (ISR entry and task start) so that interrupt latency and task-release jitter can be separated, and consider `esp_cpu_get_cycle_count()` for sub-microsecond resolution alongside `esp_timer_get_time()`.
5. **Report the RT task's priority relative to the Wi-Fi task** in every config, and flood both an open and a closed port, since Behnke et al. found the costs differ.
6. **Sweep the AI buffer size or model size** as an independent variable, since interference grows with the interferer's footprint (SP-IMPact).
7. **Use one firmware build with a run-time config switch where possible**, or pin the toolchain and ESP-IDF version, because Yadav found that unrelated firmware changes move latency medians by tens of microseconds.
8. **Use MLPerf Tiny reference models** for the AI workload so others can reproduce it.
9. **Note in Config A that `malloc` only goes to PSRAM above a size threshold** (`CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL`), so "default heap" must be defined precisely in the paper.

## 7. Open items before submission

- Read the full text of [`arm2022freertos`] for its exact jitter numbers and measurement method (only the abstract was available here). Use its numbers as the "migration only" reference point for Config A.
- Before submission, rerun a Google Scholar search for ESP32-S3 timing papers from late 2026, since the field moves fast.
- Pull exact ESP32-S3 cache geometry from the TRM for the hardware section.
- All BibTeX entries now have verified metadata except the ESP32-S3 TRM (cite the exact version used) and Deng et al. (check for a published version of the arXiv paper).
