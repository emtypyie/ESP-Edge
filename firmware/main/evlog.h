/*
 * Fixed-size event logs in PSRAM, filled during a run and dumped afterwards.
 * Each log has exactly one writer task (all on the application side), so no
 * locking is needed. Nothing here runs on the RT path.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t *buf;
    uint32_t cap;
    uint32_t elem;
    volatile uint32_t n;
    volatile uint32_t dropped;
} evlog_t;

bool evlog_alloc(evlog_t *l, uint32_t cap, uint32_t elem);
void evlog_free(evlog_t *l);
void evlog_reset(evlog_t *l);
void *evlog_slot(evlog_t *l);  /* next free slot or NULL (counts a drop); call evlog_commit after filling */
void evlog_commit(evlog_t *l);
const void *evlog_at(const evlog_t *l, uint32_t i);

#ifdef __cplusplus
}
#endif
