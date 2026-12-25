#include "ai.h"
#include "bench_config.h"
#include "ipc.h"
#include "telemetry.h"
#include <stdlib.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_dsp.h"
#include "freertos/task.h"

static const char *TAG = "ai";

#define FFT_N 1024

static TaskHandle_t s_task;
static volatile bool s_enabled;
static volatile bool s_busy;
static volatile uint32_t s_gap_ms = 10;
static ai_kind_t s_kind = AI_NONE;
static evlog_t s_log;
static uint8_t *s_buf;          /* FFT source or sweep buffer */
static uint32_t s_buf_bytes;
static float *s_fft_work;       /* one complex frame */
static bool s_fft_ready;

ai_kind_t ai_kind_from_str(const char *s)
{
    if (!strcmp(s, "kws")) return AI_KWS;
    if (!strcmp(s, "ic")) return AI_IC;
    if (!strcmp(s, "vww")) return AI_VWW;
    if (!strcmp(s, "fft")) return AI_FFT;
    if (!strcmp(s, "sweep")) return AI_SWEEP;
    return AI_NONE;
}

const char *ai_kind_str(ai_kind_t k)
{
    static const char *n[] = {"none", "kws", "ic", "vww", "fft", "sweep"};
    return (unsigned)k < sizeof(n) / sizeof(n[0]) ? n[k] : "?";
}

static void *ai_alloc(size_t sz, bool partition)
{
    /* C/D: explicitly PSRAM. A/B: the default heap. The PSRAM heap is
     * registered ahead of internal RAM for MALLOC_CAP_DEFAULT (esp_psram.c), so
     * these buffers are in PSRAM at any size; the malloc() size threshold does
     * not apply to heap_caps_aligned_alloc(). */
    return partition ? heap_caps_aligned_alloc(16, sz, MALLOC_CAP_SPIRAM) : heap_caps_aligned_alloc(16, sz, MALLOC_CAP_DEFAULT);
}

static int32_t run_fft(void)
{
    const uint32_t frame_bytes = FFT_N * 2 * sizeof(float);
    const uint32_t frames = s_buf_bytes / frame_bytes;
    float peak = 0;
    for (uint32_t f = 0; f < frames; f++) {
        memcpy(s_fft_work, s_buf + f * frame_bytes, frame_bytes);
        dsps_fft2r_fc32(s_fft_work, FFT_N);
        dsps_bit_rev_fc32(s_fft_work, FFT_N);
        for (int i = 1; i < FFT_N / 2; i += 8) {
            const float m = s_fft_work[2 * i] * s_fft_work[2 * i] + s_fft_work[2 * i + 1] * s_fft_work[2 * i + 1];
            if (m > peak) {
                peak = m;
            }
        }
    }
    return (int32_t)peak;
}

static int32_t run_sweep(void)
{
    volatile uint32_t *w = (volatile uint32_t *)s_buf;
    const uint32_t n = s_buf_bytes / 4;
    uint32_t acc = 0;
    for (int pass = 0; pass < 4; pass++) {
        for (uint32_t i = 0; i < n; i += 8) {  /* one word per 32-byte cache line */
            const uint32_t v = w[i] + 1u;
            w[i] = v;
            acc += v;
        }
    }
    return (int32_t)acc;
}

static void ai_task(void *arg)
{
    (void)arg;
    uint32_t job = 0;
    for (;;) {
        if (!s_enabled) {
            s_busy = false;
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(50));
            continue;
        }
        s_busy = true;
        const uint32_t t0 = (uint32_t)esp_timer_get_time();
        int32_t result = 0;
        switch (s_kind) {
        case AI_KWS:
        case AI_IC:
        case AI_VWW:
            result = tflm_invoke();
            break;
        case AI_FFT:
            result = run_fft();
            break;
        case AI_SWEEP:
            result = run_sweep();
            break;
        default:
            break;
        }
        const uint32_t t1 = (uint32_t)esp_timer_get_time();
        ai_ev_t *ev = evlog_slot(&s_log);
        if (ev) {
            ev->job = job;
            ev->start_us = t0;
            ev->end_us = t1;
            ev->result = result;
            evlog_commit(&s_log);
        }
        job++;
        /* Feed the control loop a new set-point derived from the result. */
        ipc_msg_t m = {.seq = job, .a = (result & 0x3FF) << 10, .b = 0, .c = 0};
        ipc_app_send(&m);
        /* ...then transmit telemetry (MQTT) if enabled for this run. */
        telemetry_kick((int32_t)job, t1 - t0, result);
        /* Bursty: idle gap between jobs (at least one tick so Core 0 idle runs). */
        vTaskDelay(pdMS_TO_TICKS(s_gap_ms) ? pdMS_TO_TICKS(s_gap_ms) : 1);
    }
}

esp_err_t ai_init(void)
{
    if (!evlog_alloc(&s_log, 8192, sizeof(ai_ev_t))) {
        return ESP_ERR_NO_MEM;
    }
    if (dsps_fft2r_init_fc32(NULL, FFT_N) != ESP_OK) {
        ESP_LOGW(TAG, "esp-dsp FFT init failed");
    } else {
        s_fft_ready = true;
    }
    return xTaskCreatePinnedToCore(ai_task, "ai", 8192, NULL, PRIO_AI, &s_task, APP_CORE) == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}

esp_err_t ai_prepare(ai_kind_t kind, uint32_t ws_kb, bool partition, ai_footprint_t *fp)
{
    ai_release();
    memset(fp, 0, sizeof(*fp));
    evlog_reset(&s_log);
    s_kind = kind;
    switch (kind) {
    case AI_NONE:
        return ESP_OK;
    case AI_KWS:
    case AI_IC:
    case AI_VWW:
        return tflm_prepare(kind, partition, fp);
    case AI_FFT:
    case AI_SWEEP: {
        if (kind == AI_FFT && !s_fft_ready) {
            return ESP_ERR_INVALID_STATE;
        }
        s_buf_bytes = (ws_kb ? ws_kb : 256) * 1024u;
        s_buf = ai_alloc(s_buf_bytes, partition);
        if (kind == AI_FFT) {
            s_fft_work = ai_alloc(FFT_N * 2 * sizeof(float), partition);
        }
        if (!s_buf || (kind == AI_FFT && !s_fft_work)) {
            ai_release();
            return ESP_ERR_NO_MEM;
        }
        uint32_t lcg = 1;
        if (kind == AI_FFT) {
            float *f = (float *)s_buf;
            for (uint32_t i = 0; i < s_buf_bytes / 4; i++) {
                lcg = lcg * 1664525u + 1013904223u;
                f[i] = (float)(int32_t)(lcg >> 8) / 8388608.0f;
            }
        } else {
            memset(s_buf, 0, s_buf_bytes);
        }
        fp->buffer_bytes = s_buf_bytes;
        fp->buffers_in_psram = esp_ptr_external_ram(s_buf);
        return ESP_OK;
    }
    }
    return ESP_ERR_INVALID_ARG;
}

void ai_enable(bool on, uint32_t gap_ms)
{
    s_gap_ms = gap_ms;
    s_enabled = on && s_kind != AI_NONE;
    if (s_enabled) {
        xTaskNotifyGive(s_task);
    }
}

void ai_wait_idle(void)
{
    for (int i = 0; i < 400 && s_busy; i++) {  /* VWW can take a few hundred ms */
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}

void ai_release(void)
{
    s_enabled = false;
    ai_wait_idle();
    tflm_release();
    if (s_buf) {
        heap_caps_free(s_buf);
        s_buf = NULL;
    }
    if (s_fft_work) {
        heap_caps_free(s_fft_work);
        s_fft_work = NULL;
    }
    s_buf_bytes = 0;
    s_kind = AI_NONE;
}

evlog_t *ai_log(void)
{
    return &s_log;
}
