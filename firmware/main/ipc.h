/*
 * Channel between the RT loop (Core 1) and the application side (Core 0).
 *   rt -> app : decimated control samples, consumed by the telemetry task
 *   app -> rt : set-point updates, produced by the AI task after each job
 * Backend is fixed at compile time (BENCH_IPC): FreeRTOS queue, custom SPSC
 * ring, or ESP-IDF ring buffer.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "freertos/FreeRTOS.h"

typedef struct {
    uint32_t seq;
    int32_t  a;
    int32_t  b;
    int32_t  c;
} ipc_msg_t;

esp_err_t ipc_init(void);
const char *ipc_backend_name(void);

/* RT side (task or ISR context). Never block. */
bool ipc_rt_send(const ipc_msg_t *m, bool in_isr);
bool ipc_rt_try_recv(ipc_msg_t *m, bool in_isr);

/* App side (task context). */
bool ipc_app_recv(ipc_msg_t *m, TickType_t wait);
bool ipc_app_send(const ipc_msg_t *m);

/* Counters for the run metadata. */
uint32_t ipc_rt_send_drops(void);
void ipc_reset_counters(void);
