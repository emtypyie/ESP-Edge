# Reading notes

Per-paper notes for the ESP32-S3 mixed-criticality study. Each entry uses the same template so the notes can be lifted straight into the paper's related-work section.

**Status legend**

- **Read**: full text (or the full PDF) was read for these notes.
- **Abstract+**: abstract, tables, and conclusion were read; deeper sections still to read.
- **Background**: a well-known reference cited from prior knowledge; the BibTeX metadata is checked but the notes are short.
- **To retrieve**: known to exist, but the full text could not be fetched in this pass.

BibTeX keys refer to [`references.bib`](references.bib).

---

## Theme 1: Network and interrupt interference on IoT MCUs

### Behnke et al. 2020, "Interrupting Real-Time IoT Tasks" `behnke2020interrupting`
- **Status:** Read (arXiv 2102.05559). IEEE IPCCC 2020.
- **Platform:** ESP32 (classic, dual-core, run at 160 MHz) with ESP-IDF FreeRTOS, plus a single-core Particle Photon (Cortex-M3).
- **Method:** A periodic critical task runs while the board receives Wi-Fi packets at controlled rates (steps of 10/100/1000 pps, plus 120 kpps bursts). It measures lateness and CPU utilisation loss, with the critical task's priority set above, equal to, or below the Wi-Fi driver task. A pseudo-driver driven by a GPIO interrupt separates the ISR cost from the driver cost.
- **Findings:** Lateness grows linearly with packet rate once deadlines start to slip. On the ESP32, tasks below the driver's priority show about a 50% lateness increase per packet per second. ISR-only cost is about 1% per pps. A task above the driver's priority showed no measurable impact. Utilisation loss was 2 to 7% depending on whether the destination port was open.
- **Limitations:** The authors call it preliminary. The Wi-Fi driver is a closed binary, so the ISR path cannot be fully instrumented. The study looks only at priority, not at core placement or memory placement. No PSRAM, no compute co-runner.
- **Relevance:** This is the closest prior ESP32 measurement and the main paper to position against. It confirms that Wi-Fi load reaches application tasks through priority and ISRs. Our study adds the **spatial** dimensions it leaves out: core affinity, the shared SPI0/1 cache, and PSRAM traffic from an AI co-runner, on the newer ESP32-S3.
- **Design takeaway:** Report the RT task's priority relative to the Wi-Fi task (`CONFIG_ESP_WIFI_TASK_CORE_ID`, Wi-Fi task priority 23 in ESP-IDF) in every config, and include an open-port and a closed-port flood, because they cost differently.

### Behnke et al. 2023, "Towards a real-time IoT: incoming packet processing in CPS" `behnke2023towards`
- **Status:** Abstract+. J. Systems Architecture 140, 102891.
- **Summary:** Journal extension and survey of approaches for handling incoming packets in real-time IoT devices: interrupt mitigation, polling, early demultiplexing, and priority-aware stacks.
- **Relevance:** Gives the taxonomy for the network-interference part of our related work. Our flood script exercises exactly the "unprioritised incoming traffic" case this paper describes.

### Blumschein et al. 2022, "Differentiating Network Flows for Priority-Aware Scheduling of Incoming Packets" `blumschein2022differentiating`
- **Status:** Read (arXiv 2204.08846). IEEE 2022 proceedings (venue to confirm; likely ISORC).
- **Platform:** Zynq-7000, single core, FreeRTOS+TCP (modified).
- **Findings:** Early demultiplexing in the driver ISR plus per-flow budgets cut low-priority packet cost by over 86% (12.1 µs to 1.75 µs per packet) and keep the stack responsive at 7x higher load.
- **Relevance:** Shows a software-only mitigation inside the stack. We cannot modify the closed ESP32 Wi-Fi blob, so our mitigation is spatial (move everything to Core 0 and isolate memory). This is a useful contrast for the discussion section.

---

## Theme 2: Shared memory and Flash contention on multicore MCUs

### Oliveira, Chen, Pinto, Mancuso 2023, "Investigating and Mitigating Contention on Low-End Multi-Core Microcontrollers" `oliveira2023contention`
- **Status:** Read. CPS-IoT Week 2023 workshops (ACM), RAGE workshop.
- **Platform:** Arm Musca-A1: two Cortex-M33 cores, 2 KiB I-cache per core, on-chip iSRAM, eSRAM, off-chip QSPI Flash, AHB5 interconnect.
- **Method:** Embench kernels (`statemate`, `edn`) on one core, synthetic interferers on the other, timed with the DWT cycle counter over 1,000 runs. Four contention targets: eSRAM, Flash, iSRAM, and the bus matrix.
- **Findings:** Flash contention reached about 15x slowdown. Bus-matrix contention reached about 34x in one layout and only 1.2x when the cores used separate memory blocks. Enabling the small caches sometimes helped by up to 35% and sometimes increased variability. Some effects were blamed on undocumented bus arbitration.
- **Limitations:** One platform, two benchmarks, synthetic interferers. The proposed run-time mitigation (milestone monitor that throttles the interfering core) was not evaluated.
- **Relevance:** **This is the closest work on the memory side.** It proves that low-end dual-core MCUs suffer order-of-magnitude slowdowns from shared Flash and bus paths, and that keeping each core in separate memory removes most of it. That is exactly the hypothesis behind our Config C and D. Our differences: (a) ESP32-S3, whose cores share one cache controller and one SPI0 path to both Flash and Octal PSRAM; (b) a realistic workload mix (control loop, INT8 inference, Wi-Fi) instead of synthetic kernels; (c) end-to-end RT metrics (period jitter, deadline misses) rather than slowdown ratios; (d) an evaluated, incremental mitigation ladder.

### Oliveira, Chen, Pinto, Mancuso 2024, "Shared Resource Contention in MCUs: A Reality Check and the Quest for Timeliness" `oliveira2024reality`
- **Status:** Read. ECRTS 2024, LIPIcs 298, 5:1-5:25.
- **Platforms:** NXP LPC55S69 (dual Cortex-M33), Infineon CY8C63x6 (Cortex-M4 + M0+), STM32L4 (single Cortex-M4 with DMA).
- **Method:** Embench victim on one core, memory-intensive co-runner on the other, in "common" and "catastrophic" setups (adding DMA and bus-priority changes). Proposes µTPArtc: offline milestone graph from the unmodified binary, online checks via hardware breakpoints and the DWT cycle counter, pausing the co-runner when the victim falls behind.
- **Findings:** Worst-case slowdown about 3,800x on the dual-M33 board (victim nearly stalled), 4.67x on the Infineon part, about 1,390x on the STM32L4 under DMA. Flash and its controller (and cache size) are the main sources. µTPArtc holds the victim near a 1.3x slowdown set-point with about 1% average overhead and 1.3 KiB of code.
- **Relevance:** **The strongest prior work on MCU contention and the paper most likely to be cited by reviewers against us.** It is the journal-quality follow-up to `oliveira2023contention`. Our differences: (a) ESP32-S3 (Xtensa LX7, shared cache in front of XIP Flash and Octal PSRAM, Wi-Fi on-chip), not Cortex-M; (b) a realistic workload mix with a periodic hard real-time loop instead of Embench throughput; (c) static, toolchain-only isolation (A to D) rather than run-time co-runner throttling. µTPArtc is a natural "Config E" to discuss as future work, since ESP32-S3 also has a cycle counter and debug breakpoints.

### Díaz et al. 2018, "Modelling Multicore Contention on the AURIX TC27x" `diaz2018aurix`
- **Status:** Abstract+. DAC 2018.
- **Summary:** Contention model for the Infineon AURIX automotive MCU that uses performance-monitor counters and the task's access profile to give tighter WCET bounds than fully time-composable worst-case assumptions.
- **Relevance:** Shows that the multicore-MCU contention problem is taken seriously in automotive safety. AURIX has a documented crossbar and per-core scratchpads; ESP32-S3 has neither a documented contention model nor such counters, which is part of why an empirical study is needed.

### Espressif, "Concurrency Constraints for Flash on SPI0/1" (ESP-IDF docs) `espidf_flashconcurrency`
- **Status:** Read (ESP-IDF latest, ESP32-S3).
- **Key facts:**
  - By default, during any SPI1 Flash erase or write, the caches are **disabled on both cores**. The other core spins in a busy loop and only IRAM-safe interrupts (`ESP_INTR_FLAG_IRAM`) may run. Tasks on both cores are suspended.
  - Code and data that must keep running in that window have to be in IRAM/DRAM, including every function an IRAM ISR calls.
  - Non-IRAM interrupts are deferred and their hardware events can be lost during that window.
  - `CONFIG_SPI_FLASH_AUTO_SUSPEND` (off by default, needs a suspend-capable flash) and `CONFIG_SPIRAM_XIP_FROM_PSRAM` keep the cache on during writes.
- **Relevance:** **A first-order effect that our matrix must cover.** A Core 0 NVS write, OTA write, or file-system write stalls Core 1 in Configs A to C, no matter how the heap is partitioned. Only Config D (IRAM ISR, IRAM task code, DRAM data) can keep running. Hypothesis H4 in the review tests this directly.

### Espressif, ESP32-S3 Technical Reference Manual and Speed Optimization guide `esp32s3trm`, `espidf_speed`
- **Status:** Background.
- **Key facts to cite:** Both cores share the instruction and data caches in front of the SPI0 path to Flash and PSRAM. The cache is carved out of internal SRAM. External memory is several times slower than internal SRAM, and the speed guide recommends placing hot code in IRAM and hot data in internal RAM.
- **To do:** Pull exact cache sizes, line size, and associativity from the TRM for the paper's hardware section.

---

## Theme 3: Interference mitigation on COTS multicore (application-class)

### Lugo et al. 2022, "A Survey of Techniques for Reducing Interference in Real-Time Applications on Multicore Platforms" `lugo2022survey`
- **Status:** Abstract+. IEEE Access 10.
- **Summary:** Survey of 2015 to 2020 work, organised by shared resource: main memory, cache, memory bus, and interference-aware schedulability analysis.
- **Relevance:** The standard survey to cite for the taxonomy. Nearly all surveyed work targets processors with a DRAM controller and last-level cache, not MCUs with XIP Flash and a shared PSRAM cache. This supports our gap statement.

### Pellizzoni et al. 2011, PREM `pellizzoni2011prem`
- **Status:** Background. RTAS 2011.
- **Summary:** Split each task into a memory phase (prefetch into local memory) and an execution phase (local only), and schedule memory phases so they never overlap.
- **Relevance:** Config D is a static, degenerate PREM: the critical task's entire footprint is preloaded into internal SRAM at boot, so its execution phase never touches the shared path. RT-MDM (below) applies the same idea to DNN weights.

### Yun et al. 2013, MemGuard `yun2013memguard`
- **Status:** Background. RTAS 2013.
- **Summary:** Per-core memory bandwidth budgets enforced with PMU overflow interrupts.
- **Relevance:** The obvious "Config E" for future work: throttle Core 0's PSRAM traffic. ESP32-S3 has no per-core cache-miss counter exposed to software, so a direct port is not possible. Worth a sentence in the discussion.

### Yun et al. 2014, PALLOC `yun2014palloc`
- **Status:** Background. RTAS 2014.
- **Summary:** DRAM-bank-aware page allocator to remove bank conflicts between cores.
- **Relevance:** The OS-level ancestor of our heap partitioning (Config C). We partition by memory **type** (`MALLOC_CAP_INTERNAL` vs `MALLOC_CAP_SPIRAM`) rather than by bank.

### Kim et al. 2014, "Bounding Memory Interference Delay in COTS-based Multi-core Systems" `kim2014bounding`
- **Status:** Background. RTAS 2014.
- **Relevance:** Analytical bounds on DRAM interference. Contrast for our purely empirical method; a future paper could build a similar bound for the SPI0 arbiter.

### Mancuso et al. 2013, "Real-time cache management framework for multi-core architectures" `mancuso2013colored`
- **Status:** Background. RTAS 2013.
- **Relevance:** Cache colouring and locking for critical tasks. ESP32-S3 cannot colour its shared cache, so placing code in IRAM is the MCU equivalent of locking it.

### Costa et al. 2025, SP-IMPact `costa2025spimpact`
- **Status:** Read (Dagstuhl HTML). NG-RES 2025.
- **Platform:** ZCU104 (4x Cortex-A53) with the Bao hypervisor.
- **Findings:** Interference grows with the interferer's buffer size (susan-c-small 4.37 ms to 9.83 ms under a 1 MiB writer). Cache colouring lowers the slowdown (2.25x to 1.80x with 4 colours) but costs performance even without interference. They plan to extend the framework to FreeRTOS and Zephyr.
- **Relevance:** A model for an open, automated benchmark framework, which our suite aims to be at MCU scale. Also motivates sweeping the AI buffer size as an independent variable.

### Oliveira et al. 2025, H-MBR `oliveira2025hmbr`
- **Status:** Read (Dagstuhl HTML). NG-RES 2025.
- **Findings:** Hypervisor-level bandwidth reservation adds about 2% overhead on the regulated VM at 2 µs periods. Longer periods and smaller budgets bring the critical VM close to solo performance.
- **Relevance:** Same as MemGuard; a direction ESP32-S3 cannot follow without PMU support.

### Costa & Pinto 2026, DAAT-MCS `costa2026daat`
- **Status:** Abstract+. ECRTS 2026.
- **Findings:** 1,848 automated setups. More cache colours did not always help the critical workload, and PMU refill counts alone were misleading. For 84.5% of consolidations no partition met every core's tolerance.
- **Relevance:** Very recent (2026) evidence that isolation is still unsolved even on platforms with hardware support. Use it to argue that a simple, measurable, no-hypervisor recipe for MCUs is valuable.

### Deng et al. 2024, "Interference-free Operating System" `deng2024interference`
- **Status:** Abstract+. arXiv 2412.18104 (RTSS-reviewed).
- **Findings:** Six years of fixing 34 cross-core interference bugs in Linux reduced worst-case cyclictest latency from 104 µs to 12 µs.
- **Relevance:** Shows that OS-level cross-core coupling (IPIs, shared locks) matters as much as hardware. In ESP-IDF, the analogues are cross-core spinlocks (`portMUX`), the IPC task, and `esp_ipc` calls. The review flags these as hidden coupling paths.

---

## Theme 4: Mixed-criticality foundations

### Vestal 2007 `vestal2007mc`
- **Status:** Background. RTSS 2007. The origin of the mixed-criticality task model.

### Burns & Davis 2017, "A Survey of Research into Mixed Criticality Systems" `burns2017survey`
- **Status:** Background. ACM CSUR 50(6).
- **Relevance:** Standard citation for the MC model. Most MC theory assumes known WCETs per criticality level; our measured WCET distributions per config feed that model directly.

### FAA CAST-32A 2016 `cast32a`
- **Status:** Background.
- **Relevance:** Certification guidance that names "interference channels" (shared cache, memory, interconnect) that must be identified and mitigated on multicore processors. Our A to D ladder is a small, measurable case study of the CAST-32A process on a low-cost MCU.

---

## Theme 5: TinyML on MCUs and its timing

### David et al. 2021, TensorFlow Lite Micro `david2021tflm`
- **Status:** Background. MLSys 2021.
- **Relevance:** The inference runtime for the AI workload. Its arena allocator makes PSRAM vs SRAM placement a single pointer choice, which is how Config C's `MALLOC_CAP_SPIRAM` arena will be set.

### Lin et al. 2020, MCUNet `lin2020mcunet`; Banbury et al. 2021, MLPerf Tiny `banbury2021mlperftiny`; Lai et al. 2018, CMSIS-NN `lai2018cmsisnn`
- **Status:** Background.
- **Relevance:** MLPerf Tiny gives standard reference models (e.g. visual wake words, keyword spotting) so our AI workload is reproducible and comparable. All three measure latency and memory in isolation; none measures the effect of inference on a co-located real-time task.

### Kang et al. 2024, RT-MDM `kang2024rtmdm`
- **Status:** Read. DAC 2024.
- **Platform:** Arduino Nano 33 BLE Sense (Cortex-M4F, single core), SD card as external memory.
- **Method:** Splits each DNN into segments; DMA loads the next segment from external memory while the CPU runs the current one; fixed-priority non-preemptive scheduling with a response-time test.
- **Findings:** 32 to 60% more schedulable task sets than baselines.
- **Relevance:** **The closest "DNN plus real-time on an MCU with external memory" paper.** It schedules DNN tasks against each other on one core. It does not consider a hard real-time control task on another core, nor cache interference from the external-memory traffic. Its segment prefetching is a PREM-style idea that could be a future mitigation for Core 0.

### Yadav 2026, synthetic pre-training on MCUs `yadav2026synthetic`
- **Status:** Abstract+. arXiv 2611.19931.
- **Platform:** The **same board class** (ESP32-S3-N16R8, 240 MHz) and RP2040.
- **Findings:** MobileNetV2-0.35 at 96 px takes about 153 ms on the ESP32-S3. The author placed tensor arenas in both SRAM and PSRAM, and saw that firmware changes unrelated to the model moved medians by 48 to 159 µs.
- **Relevance:** Gives a realistic latency anchor for our AI workload. The build-to-build drift result is a warning for us: compare configs only within one build, or use the same binary with a run-time switch where possible.

### Varela Sánchez & Martín-Coello Juárez 2026, "Oído" `varela2026oido`
- **Status:** Abstract+. arXiv 2610.13447.
- **Platform:** ESP32-S3-WROOM-1-N16R8 (same module family), ESP-IDF 5.5.1.
- **Findings:** Measured sequential read bandwidth of about 3,800 MB/s (internal SRAM), 89 MB/s (PSRAM), 32 MB/s (Flash). PSRAM and Flash share one 64 KB data cache. The workload was memory-bound, not compute-bound. Running the model on **both** cores gave 0.78x speed-up at best (and incorrect results at 240 MHz) because the cores contend for memory.
- **Relevance:** **Independent evidence from 2026 that the two ESP32-S3 cores interfere through the shared external memory path**, which is our core hypothesis. It is about throughput, not real-time behaviour, so it does not answer our question. The 40x SRAM/PSRAM bandwidth ratio is a useful number for the hardware section.

---

## Theme 6: ESP32 multicore and FreeRTOS SMP

### ESP-IDF FreeRTOS (SMP) documentation `espidf_freertos`
- **Status:** Background.
- **Key facts:** Tasks can be pinned or left unpinned (`tskNO_AFFINITY`). Interrupts are allocated on the core that calls `esp_intr_alloc`. The scheduler and critical sections use cross-core spinlocks.
- **Design takeaway:** The `gptimer` must be created from a task running on Core 1, or its ISR will land on Core 0. Use `CONFIG_GPTIMER_ISR_IRAM_SAFE` and `ESP_INTR_FLAG_IRAM` for Config D.

### Arm, Baštán, Mihálik, Bradáč 2022, "Measuring the Performance of FreeRTOS on ESP32 Multi-Core" `arm2022freertos`
- **Status:** Abstract+ (abstract and keywords from the Brno University of Technology record; full text still to read). IFAC-PapersOnLine 55(4), 292-297, PDeS 2022.
- **Platform:** ESP32-WROOM-32 (classic ESP32, dual Xtensa LX6), ESP-IDF FreeRTOS.
- **Method:** Compares RTOS measurement techniques (non-invasive through to instrumented), defines performance parameters for an RTOS on multicore, and measures semaphore acquisition time and task period jitter.
- **Findings (from the abstract):** When a task is forced to reschedule onto the other core, context-switch time and period jitter are "unexpectedly high" compared with single-core behaviour. The authors attribute the extra execution time to these core migrations.
- **Limitations:** No network load, no PSRAM or Flash contention, no co-located compute workload; classic ESP32, not ESP32-S3.
- **Relevance:** **Direct prior evidence for our Config A vs B comparison.** An unpinned (`tskNO_AFFINITY`) RT task can migrate between cores, and this paper shows migration itself adds jitter. So part of the A-to-B improvement should come from removing migration, separately from moving away from Wi-Fi. Our study extends their single-factor OS measurement to the full interference picture on the S3. Cite it in the introduction and when explaining Config A.
- **Cited by:** Wang et al. 2026 (Sensors, ESP32 fertigation controller), which cites it only for background and does not discuss its results.

### Heider, Hakert, Chen, Chen 2025, CHRONOS `heider2025chronos`
- **Status:** Abstract+. arXiv 2503.01444.
- **Platform:** ESP32-S3-DevKitC, single-core FreeRTOS 10.5.1 from ESP-IDF 5.2.1, using the chip's four hardware timers.
- **Findings:** Spreading tasks across several hardware timers (each set to the GCD of its tasks' periods) instead of one tick cuts timer-interrupt overhead by up to about 10x for non-harmonic task sets.
- **Relevance:** Shows that RTOS tick overhead on the ESP32-S3 is measurable and worth optimising, and supports our choice to drive the 1 kHz loop from a dedicated `gptimer` rather than the FreeRTOS tick. It is single-core, so it says nothing about cross-core interference.

### ESP-IDF issue #19358, cross-core cache freeze hang on ESP32-S3 `espidf_issue19358`
- **Status:** Read (GitHub issue, open, ESP-IDF v5.5.6).
- **Summary:** When one core maps or unmaps Flash (which freezes the external-memory cache) while the other core calls `esp_cache_msync()` on a PSRAM buffer, the first core hits an interrupt watchdog timeout. A proposed fix (hold the cache-sync lock across the freeze) is not merged.
- **Relevance:** Live evidence that the shared cache is a cross-core coupling point in ESP-IDF, beyond plain Flash writes. Supports adding `esp_partition_mmap` and cache-sync operations to the S4 stress family, and pinning the ESP-IDF version in the paper.

### Yordanov et al. 2025, wheel sensor on ESP32 `yordanov2025wheel`
- **Status:** Abstract+. IEEE ITSC 2025.
- **Findings:** Wi-Fi on one core and data acquisition on the other; message gaps for a 7 ms sensor ranged from 5.0 to 9.0 ms at the receiver.
- **Relevance:** An example of practitioners already using core partitioning on ESP32 without isolating memory or measuring on-chip jitter. Useful as motivation ("this pattern is common in practice, but nobody has measured whether it is enough").

### Mahbub, Roy, Prince 2026, DIY UAV firmware on ESP32-S3 `mahbub2026uav`
- **Status:** Abstract+. arXiv 2607.23220.
- **Summary:** A 400 Hz flight-control loop on one ESP32-S3 core with telemetry and camera streaming (PSRAM buffering, UDP) on the other. The paper claims the dual-core split "minimizes interference" but reports no jitter numbers.
- **Relevance:** A second practitioner example (with `yordanov2025wheel`) of exactly our Config B pattern, adopted without measurement. Good motivation sentence: "core partitioning is widely assumed to isolate control from networking on the ESP32-S3, but this assumption has not been tested."

### Open-source and grey literature
- `Goncalvs98/rtos-telemetry-benchmarks` (GitHub): ESP32 Core 1 1 kHz task, reports 0.38 µs cycle-to-cycle jitter and 264 ns SPSC IPC latency under Core 0 network load. Work in progress, no full distributions or memory dimension. Cite as related artefact only, not as evidence.
- Practitioner posts on ESP32 ISR jitter with lock-free ring buffers. Not citable, but they show community interest.
