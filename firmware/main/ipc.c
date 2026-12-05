#include "ipc.h"
#include "bench_config.h"
#include "spsc_ring.h"
#include "esp_heap_caps.h"
#include "freertos/queue.h"
#include "freertos/ringbuf.h"

#define IPC_DEPTH 64

static DRAM_ATTR uint32_t s_rt_send_drops;

#if BENCH_IPC == IPC_SPSC
static DRAM_ATTR spsc_ring_t s_to_app;
static DRAM_ATTR spsc_ring_t s_to_rt;
#elif BENCH_IPC == IPC_QUEUE
static DRAM_ATTR QueueHandle_t s_to_app;
static DRAM_ATTR QueueHandle_t s_to_rt;
#else
static DRAM_ATTR RingbufHandle_t s_to_app;
static DRAM_ATTR RingbufHandle_t s_to_rt;
#endif

const char *ipc_backend_name(void)
{
#if BENCH_IPC == IPC_SPSC
    return "spsc";
#elif BENCH_IPC == IPC_QUEUE
    return "queue";
#else
    return "esp_ringbuf";
#endif
}

esp_err_t ipc_init(void)
{
#if BENCH_IPC == IPC_SPSC
    /* Storage in internal RAM: the RT side must never touch PSRAM in C/D. */
    void *a = heap_caps_malloc(IPC_DEPTH * sizeof(ipc_msg_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    void *b = heap_caps_malloc(IPC_DEPTH * sizeof(ipc_msg_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!a || !b) {
        return ESP_ERR_NO_MEM;
    }
    spsc_init(&s_to_app, a, IPC_DEPTH, sizeof(ipc_msg_t));
    spsc_init(&s_to_rt, b, IPC_DEPTH, sizeof(ipc_msg_t));
#elif BENCH_IPC == IPC_QUEUE
    s_to_app = xQueueCreate(IPC_DEPTH, sizeof(ipc_msg_t));
    s_to_rt = xQueueCreate(IPC_DEPTH, sizeof(ipc_msg_t));
    if (!s_to_app || !s_to_rt) {
        return ESP_ERR_NO_MEM;
    }
#else
    s_to_app = xRingbufferCreateNoSplit(sizeof(ipc_msg_t), IPC_DEPTH);
    s_to_rt = xRingbufferCreateNoSplit(sizeof(ipc_msg_t), IPC_DEPTH);
    if (!s_to_app || !s_to_rt) {
        return ESP_ERR_NO_MEM;
    }
#endif
    return ESP_OK;
}

RT_CODE bool ipc_rt_send(const ipc_msg_t *m, bool in_isr)
{
    bool ok;
#if BENCH_IPC == IPC_SPSC
    (void)in_isr;
    ok = spsc_push(&s_to_app, m);
#elif BENCH_IPC == IPC_QUEUE
    if (in_isr) {
        BaseType_t hp = pdFALSE;
        ok = xQueueSendFromISR(s_to_app, m, &hp) == pdTRUE;
    } else {
        ok = xQueueSend(s_to_app, m, 0) == pdTRUE;
    }
#else
    if (in_isr) {
        BaseType_t hp = pdFALSE;
        ok = xRingbufferSendFromISR(s_to_app, m, sizeof(*m), &hp) == pdTRUE;
    } else {
        ok = xRingbufferSend(s_to_app, m, sizeof(*m), 0) == pdTRUE;
    }
#endif
    if (!ok) {
        s_rt_send_drops++;
    }
    return ok;
}

RT_CODE bool ipc_rt_try_recv(ipc_msg_t *m, bool in_isr)
{
#if BENCH_IPC == IPC_SPSC
    (void)in_isr;
    return spsc_pop(&s_to_rt, m);
#elif BENCH_IPC == IPC_QUEUE
    if (in_isr) {
        BaseType_t hp = pdFALSE;
        return xQueueReceiveFromISR(s_to_rt, m, &hp) == pdTRUE;
    }
    return xQueueReceive(s_to_rt, m, 0) == pdTRUE;
#else
    size_t sz = 0;
    void *item = in_isr ? xRingbufferReceiveFromISR(s_to_rt, &sz) : xRingbufferReceive(s_to_rt, &sz, 0);
    if (!item) {
        return false;
    }
    const uint32_t *src = (const uint32_t *)item;
    uint32_t *dst = (uint32_t *)m;
    for (unsigned i = 0; i < sizeof(*m) / 4; i++) {
        dst[i] = src[i];
    }
    if (in_isr) {
        BaseType_t hp = pdFALSE;
        vRingbufferReturnItemFromISR(s_to_rt, item, &hp);
    } else {
        vRingbufferReturnItem(s_to_rt, item);
    }
    return true;
#endif
}

bool ipc_app_recv(ipc_msg_t *m, TickType_t wait)
{
#if BENCH_IPC == IPC_SPSC
    if (spsc_pop(&s_to_app, m)) {
        return true;
    }
    if (wait) {
        vTaskDelay(wait);  /* polled consumer: no cross-core signalling at all */
        return spsc_pop(&s_to_app, m);
    }
    return false;
#elif BENCH_IPC == IPC_QUEUE
    return xQueueReceive(s_to_app, m, wait) == pdTRUE;
#else
    size_t sz = 0;
    ipc_msg_t *item = (ipc_msg_t *)xRingbufferReceive(s_to_app, &sz, wait);
    if (!item) {
        return false;
    }
    *m = *item;
    vRingbufferReturnItem(s_to_app, item);
    return true;
#endif
}

bool ipc_app_send(const ipc_msg_t *m)
{
#if BENCH_IPC == IPC_SPSC
    return spsc_push(&s_to_rt, m);
#elif BENCH_IPC == IPC_QUEUE
    return xQueueSend(s_to_rt, m, 0) == pdTRUE;
#else
    return xRingbufferSend(s_to_rt, m, sizeof(*m), 0) == pdTRUE;
#endif
}

uint32_t ipc_rt_send_drops(void)
{
    return s_rt_send_drops;
}

void ipc_reset_counters(void)
{
    s_rt_send_drops = 0;
}
