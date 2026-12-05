/*
 * Compile-time switches for the four isolation configurations.
 *
 *            pin tasks   heap partition   IRAM/DRAM placement   IPC (auto)
 *   A        no          no               no                    FreeRTOS queue
 *   B        yes         no               no                    FreeRTOS queue
 *   C        yes         yes              no                    SPSC ring
 *   D        yes         yes              yes                   SPSC ring
 *
 * Everything else (workloads, stressors, sdkconfig) is shared.
 */
#pragma once

#include "sdkconfig.h"
#include "esp_attr.h"
#include "freertos/FreeRTOS.h"

#if CONFIG_BENCH_CONFIG_A
#define BENCH_CFG_NAME       "A"
#define BENCH_PIN_TASKS      0
#define BENCH_HEAP_PARTITION 0
#define BENCH_RT_IN_IRAM     0
#elif CONFIG_BENCH_CONFIG_B
#define BENCH_CFG_NAME       "B"
#define BENCH_PIN_TASKS      1
#define BENCH_HEAP_PARTITION 0
#define BENCH_RT_IN_IRAM     0
#elif CONFIG_BENCH_CONFIG_C
#define BENCH_CFG_NAME       "C"
#define BENCH_PIN_TASKS      1
#define BENCH_HEAP_PARTITION 1
#define BENCH_RT_IN_IRAM     0
#elif CONFIG_BENCH_CONFIG_D
#define BENCH_CFG_NAME       "D"
#define BENCH_PIN_TASKS      1
#define BENCH_HEAP_PARTITION 1
#define BENCH_RT_IN_IRAM     1
#else
#error "Select a benchmark configuration (CONFIG_BENCH_CONFIG_A..D)"
#endif

/* ---- Code and data placement for the RT path ---- */
#if BENCH_RT_IN_IRAM
#define RT_CODE   IRAM_ATTR      /* functions on the RT path: internal IRAM   */
#define RT_RODATA DRAM_ATTR      /* constant tables: internal DRAM, not Flash */
#else
#define RT_CODE   __attribute__((noinline))  /* Flash XIP; noinline keeps the symbol visible */
#define RT_RODATA                             /* const data stays in Flash .rodata           */
#endif
/* Mutable RT state is always in internal .bss/.data (static variables never go to PSRAM
 * unless EXT_RAM_BSS_ATTR is used). The large RT working set is heap-allocated and is
 * what heap partitioning moves (see rt_alloc_ctx()). */

/* ---- Core affinity ---- */
#if BENCH_PIN_TASKS
#define RT_CORE  1
#define APP_CORE 0
#else
#define RT_CORE  tskNO_AFFINITY
#define APP_CORE tskNO_AFFINITY
#endif
/* Measurement infrastructure (console, trace drain) is identical in every config. */
#define INFRA_CORE 0

/* ---- Priorities ---- */
#define PRIO_RT        (configMAX_PRIORITIES - 1)
#define PRIO_DRAIN     10
#define PRIO_UDP_SINK  7
#define PRIO_TELEMETRY 6
#define PRIO_AI        5
#define PRIO_FLASH     4
#define PRIO_CONSOLE   3

/* ---- RT <-> app channel ---- */
#define IPC_QUEUE   0
#define IPC_SPSC    1
#define IPC_RINGBUF 2
#if CONFIG_BENCH_IPC_QUEUE
#define BENCH_IPC IPC_QUEUE
#elif CONFIG_BENCH_IPC_SPSC
#define BENCH_IPC IPC_SPSC
#elif CONFIG_BENCH_IPC_RINGBUF
#define BENCH_IPC IPC_RINGBUF
#else
#define BENCH_IPC (BENCH_HEAP_PARTITION ? IPC_SPSC : IPC_QUEUE)
#endif

/* gptimer resolution: 10 MHz gives 0.1 us interrupt-latency resolution. */
#define RT_TIMER_HZ        10000000u
#define RT_TICKS_PER_US    (RT_TIMER_HZ / 1000000u)
#define RT_PERIOD_US       CONFIG_BENCH_RT_PERIOD_US
