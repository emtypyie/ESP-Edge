/*
 * Bursty compute workload on the application core: INT8 inference (TFLite
 * Micro + ESP-NN, MLPerf Tiny models), FFT over a PSRAM buffer (esp-dsp), or a
 * synthetic cache-line sweep over a buffer of chosen size.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "esp_err.h"
#include "evlog.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    AI_NONE = 0,
    AI_KWS,    /* MLPerf Tiny keyword spotting, DS-CNN, ~54 KB int8 */
    AI_IC,     /* MLPerf Tiny image classification, ResNet-8, ~98 KB int8 */
    AI_VWW,    /* MLPerf Tiny visual wake words, MobileNetV1 0.25, ~333 KB int8 */
    AI_FFT,    /* 1024-point complex FFTs over a ws_kb buffer */
    AI_SWEEP,  /* read-modify-write every 32-byte line of a ws_kb buffer, 4 passes */
} ai_kind_t;

typedef struct {
    uint32_t job;
    uint32_t start_us;
    uint32_t end_us;
    int32_t  result;
} ai_ev_t;

typedef struct {
    uint32_t model_bytes;
    uint32_t arena_bytes;     /* allocated */
    uint32_t arena_used;      /* reported by TFLM after AllocateTensors */
    uint32_t buffer_bytes;    /* FFT / sweep buffer */
    bool     model_in_psram;  /* false: weights read from Flash (XIP rodata) */
    bool     buffers_in_psram;
} ai_footprint_t;

ai_kind_t ai_kind_from_str(const char *s);
const char *ai_kind_str(ai_kind_t k);

esp_err_t ai_init(void);
esp_err_t ai_prepare(ai_kind_t kind, uint32_t ws_kb, bool partition, ai_footprint_t *fp);
void ai_enable(bool on, uint32_t gap_ms);
void ai_wait_idle(void);
void ai_release(void);
evlog_t *ai_log(void);

/* TFLM glue (ai_tflm.cc). */
esp_err_t tflm_prepare(ai_kind_t kind, bool partition, ai_footprint_t *fp);
int32_t tflm_invoke(void);
void tflm_release(void);

#ifdef __cplusplus
}
#endif
