/*
 * Lock-free single-producer / single-consumer ring.
 *
 * Why not the ESP-IDF ring buffer or a FreeRTOS stream buffer: both take a
 * critical section on every call, and on the dual-core ESP32-S3 a critical
 * section is a spinlock shared between the cores. A Core 0 holder can then
 * delay the Core 1 RT loop. This ring needs no lock: the producer only writes
 * `head`, the consumer only writes `tail`, and both indices are 32-bit words
 * accessed with acquire/release ordering (on Xtensa these compile to plain
 * loads/stores with MEMW barriers).
 *
 * Every function is static inline + always_inline so it is compiled into the
 * caller. In config D the callers are IRAM functions, so the ring code is in
 * IRAM too. Put the storage in internal RAM for C and D. elem_size must be a multiple of 4
 * and items must be 4-byte aligned.
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

typedef struct {
    volatile uint32_t head;   /* written by producer only */
    uint32_t _pad0[7];        /* keep head and tail on separate 32-byte lines */
    volatile uint32_t tail;   /* written by consumer only */
    uint32_t _pad1[7];
    uint32_t mask;            /* capacity - 1 (capacity is a power of two) */
    uint32_t elem_size;
    uint8_t *buf;
} spsc_ring_t;

#define SPSC_INLINE static inline __attribute__((always_inline))

SPSC_INLINE void spsc_init(spsc_ring_t *r, void *storage, uint32_t capacity_pow2, uint32_t elem_size)
{
    r->head = 0;
    r->tail = 0;
    r->mask = capacity_pow2 - 1u;
    r->elem_size = elem_size;
    r->buf = (uint8_t *)storage;
}

/* Producer side. Returns false if the ring is full (the item is dropped). */
SPSC_INLINE bool spsc_push(spsc_ring_t *r, const void *item)
{
    const uint32_t head = r->head;  /* only we write head */
    const uint32_t tail = __atomic_load_n(&r->tail, __ATOMIC_ACQUIRE);
    if ((head - tail) > r->mask) {
        return false;
    }
    /* Byte copy loop instead of memcpy(): memcpy may live in Flash or ROM. */
    /* volatile stops GCC from turning the loop back into a memcpy() call. */
    volatile uint32_t *dst = (volatile uint32_t *)(r->buf + (head & r->mask) * r->elem_size);
    const uint32_t *src = (const uint32_t *)item;
    for (uint32_t i = 0; i < r->elem_size / 4u; i++) {
        dst[i] = src[i];
    }
    __atomic_store_n(&r->head, head + 1u, __ATOMIC_RELEASE);
    return true;
}

/* Consumer side. Returns false if the ring is empty. */
SPSC_INLINE bool spsc_pop(spsc_ring_t *r, void *item)
{
    const uint32_t tail = r->tail;  /* only we write tail */
    const uint32_t head = __atomic_load_n(&r->head, __ATOMIC_ACQUIRE);
    if (head == tail) {
        return false;
    }
    const volatile uint32_t *src = (const volatile uint32_t *)(r->buf + (tail & r->mask) * r->elem_size);
    uint32_t *dst = (uint32_t *)item;
    for (uint32_t i = 0; i < r->elem_size / 4u; i++) {
        dst[i] = src[i];
    }
    __atomic_store_n(&r->tail, tail + 1u, __ATOMIC_RELEASE);
    return true;
}

SPSC_INLINE uint32_t spsc_count(const spsc_ring_t *r)
{
    return __atomic_load_n(&r->head, __ATOMIC_ACQUIRE) - __atomic_load_n(&r->tail, __ATOMIC_ACQUIRE);
}
