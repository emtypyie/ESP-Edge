/*
 * Deterministic control workload executed once per 1 kHz cycle.
 *
 * All integer / fixed-point (Q16.16) so that it can run inside an ISR: on the
 * ESP32-S3 the FPU must not be used from interrupt context. Per cycle:
 *   1. synthesise two noisy sensor channels (sine LUT + LCG noise),
 *   2. for each of n_filters instances: a 6-state constant-acceleration
 *      Kalman filter (predict + two sequential scalar updates) and a PID,
 *   3. append the sample to a sensor-history window and compute its sum,
 *      sum of squares and a 32-tap FIR over the newest samples.
 * Step 3 reads the whole window, so the window size (rt_ws_kb) sets how much
 * memory traffic the RT task generates, and the heap policy decides whether
 * that traffic hits internal SRAM or PSRAM.
 */
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#define KF_N 6
#define RT_MAX_FILTERS 16

typedef struct {
    int32_t x[KF_N];
    int32_t P[KF_N][KF_N];
    int32_t integ;
    int32_t prev_err;
} rt_filter_t;

typedef struct {
    uint32_t n_filters;
    uint32_t win_words;      /* number of int32 samples in window[] */
    uint32_t win_idx;
    uint32_t phase;
    uint32_t lcg;
    int32_t  setpoint;       /* Q16, updated from the app side */
    int32_t  u_out;          /* Q16, sum of PID outputs (the "actuator") */
    int32_t  fir_out;
    int64_t  win_sum;
    uint64_t win_sumsq;
    rt_filter_t f[RT_MAX_FILTERS];
    int32_t  window[];       /* flexible array: the RT working set */
} rt_ctx_t;

/* Allocate the context + window in one block.
 * partition=false: plain malloc() (default heap; blocks above
 *   CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL land in PSRAM).
 * partition=true : heap_caps_malloc(MALLOC_CAP_INTERNAL). */
rt_ctx_t *rt_ctx_alloc(uint32_t ws_bytes, uint32_t n_filters, bool partition);
void rt_ctx_free(rt_ctx_t *c);

/* One control step. Runs in the RT task or in the gptimer ISR. */
void rt_work_step(rt_ctx_t *c);
