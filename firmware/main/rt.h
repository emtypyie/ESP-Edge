/*
 * The hard real-time path: gptimer alarm every RT_PERIOD_US -> ISR ->
 * (task notification -> RT task) or (control step directly in the ISR).
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "rt_work.h"

/* One record per recorded cycle: 32 bytes. */
typedef struct {
    uint32_t seq;        /* ISR sequence number of the release this cycle served */
    uint32_t isr_us;     /* esp_timer_get_time() at ISR entry (low 32 bits) */
    uint32_t isr_lat;    /* gptimer ticks (0.1 us) from alarm to ISR read: interrupt latency */
    uint32_t start_us;   /* control step start */
    uint32_t end_us;     /* control step end */
    uint32_t start_cyc;  /* CCOUNT at start (per-core counter) */
    uint32_t end_cyc;    /* CCOUNT at end */
    uint8_t  core_s;     /* core at start */
    uint8_t  core_e;     /* core at end */
    uint8_t  flags;      /* RT_F_* */
    uint8_t  pending;    /* releases consumed by this cycle (1 = normal, >1 = overrun) */
} rt_rec_t;

#define RT_F_MISS     0x01  /* response time > period, or overrun */
#define RT_F_OVERRUN  0x02  /* more than one release pending */
#define RT_F_IN_ISR   0x04  /* control step executed in the ISR */
#define RT_F_SETPOINT 0x08  /* a set-point message was consumed this cycle */

typedef struct {
    uint32_t isr_count;
    uint32_t staging_drops;
    uint32_t ipc_drops;
} rt_stats_t;

esp_err_t rt_init(void);
/* Starts the timer. Records `rec_cycles` cycles after `warm_cycles` warm-up cycles. */
esp_err_t rt_start(rt_ctx_t *ctx, bool exec_in_isr, uint32_t warm_cycles, uint32_t rec_cycles);
bool rt_done(void);
void rt_stop(void);
bool rt_pop_record(rt_rec_t *out);   /* consumer side of the staging ring (drain task) */
void rt_get_stats(rt_stats_t *s);
int rt_timer_core(void);
