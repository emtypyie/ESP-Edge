// TensorFlow Lite Micro workload: MLPerf Tiny int8 reference models with ESP-NN kernels.
#include "ai.h"
#include "sdkconfig.h"

#if CONFIG_BENCH_ENABLE_TFLM

#include <new>
#include <stdlib.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_memory_utils.h"
#include "tensorflow/lite/micro/micro_interpreter.h"
#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"

static const char *TAG = "tflm";

extern const uint8_t kws_tflite_start[] asm("_binary_kws_tflite_start");
extern const uint8_t kws_tflite_end[] asm("_binary_kws_tflite_end");
extern const uint8_t ic_tflite_start[] asm("_binary_ic_resnet8_tflite_start");
extern const uint8_t ic_tflite_end[] asm("_binary_ic_resnet8_tflite_end");
extern const uint8_t vww_tflite_start[] asm("_binary_vww_tflite_start");
extern const uint8_t vww_tflite_end[] asm("_binary_vww_tflite_end");

static constexpr size_t kArenaBytes = 160 * 1024;

static tflite::MicroMutableOpResolver<10> *s_resolver;
alignas(tflite::MicroInterpreter) static uint8_t s_interp_mem[sizeof(tflite::MicroInterpreter)];
static tflite::MicroInterpreter *s_interp;
static uint8_t *s_arena;
static uint8_t *s_model_copy;
static uint32_t s_lcg = 1;

static void build_resolver()
{
    if (s_resolver) {
        return;
    }
    s_resolver = new tflite::MicroMutableOpResolver<10>();
    s_resolver->AddConv2D();
    s_resolver->AddDepthwiseConv2D();
    s_resolver->AddAveragePool2D();
    s_resolver->AddFullyConnected();
    s_resolver->AddSoftmax();
    s_resolver->AddReshape();
    s_resolver->AddAdd();
    s_resolver->AddQuantize();
    s_resolver->AddDequantize();
}

extern "C" esp_err_t tflm_prepare(ai_kind_t kind, bool partition, ai_footprint_t *fp)
{
    tflm_release();
    build_resolver();

    const uint8_t *start = nullptr;
    const uint8_t *end = nullptr;
    switch (kind) {
    case AI_KWS: start = kws_tflite_start; end = kws_tflite_end; break;
    case AI_IC:  start = ic_tflite_start;  end = ic_tflite_end;  break;
    case AI_VWW: start = vww_tflite_start; end = vww_tflite_end; break;
    default: return ESP_ERR_INVALID_ARG;
    }
    const size_t model_bytes = (size_t)(end - start);
    const uint8_t *model_data = start;
    if (partition) {
        // C/D: weights copied to PSRAM so the AI side never streams from Flash.
        s_model_copy = (uint8_t *)heap_caps_aligned_alloc(16, model_bytes, MALLOC_CAP_SPIRAM);
        if (!s_model_copy) {
            return ESP_ERR_NO_MEM;
        }
        memcpy(s_model_copy, start, model_bytes);
        model_data = s_model_copy;
    }
    s_arena = (uint8_t *)(partition ? heap_caps_aligned_alloc(16, kArenaBytes, MALLOC_CAP_SPIRAM)
                                    : aligned_alloc(16, kArenaBytes));  // same placement rule as malloc()
    if (!s_arena) {
        tflm_release();
        return ESP_ERR_NO_MEM;
    }
    const tflite::Model *model = tflite::GetModel(model_data);
    s_interp = new (s_interp_mem) tflite::MicroInterpreter(model, *s_resolver, s_arena, kArenaBytes);
    if (s_interp->AllocateTensors() != kTfLiteOk) {
        ESP_LOGE(TAG, "AllocateTensors failed");
        tflm_release();
        return ESP_FAIL;
    }
    fp->model_bytes = model_bytes;
    fp->arena_bytes = kArenaBytes;
    fp->arena_used = s_interp->arena_used_bytes();
    fp->model_in_psram = esp_ptr_external_ram(model_data);
    fp->buffers_in_psram = esp_ptr_external_ram(s_arena);
    return ESP_OK;
}

extern "C" int32_t tflm_invoke(void)
{
    if (!s_interp) {
        return 0;
    }
    TfLiteTensor *in = s_interp->input(0);
    int8_t *d = in->data.int8;
    for (size_t i = 0; i < in->bytes; i++) {  // fresh pseudo-random input each job
        s_lcg = s_lcg * 1664525u + 1013904223u;
        d[i] = (int8_t)(s_lcg >> 24);
    }
    if (s_interp->Invoke() != kTfLiteOk) {
        return -1;
    }
    TfLiteTensor *out = s_interp->output(0);
    int best = 0;
    if (out->type == kTfLiteInt8) {
        for (size_t i = 1; i < out->bytes; i++) {
            if (out->data.int8[i] > out->data.int8[best]) {
                best = (int)i;
            }
        }
    }
    return best;
}

extern "C" void tflm_release(void)
{
    if (s_interp) {
        s_interp->~MicroInterpreter();
        s_interp = nullptr;
    }
    if (s_arena) {
        heap_caps_free(s_arena);
        s_arena = nullptr;
    }
    if (s_model_copy) {
        heap_caps_free(s_model_copy);
        s_model_copy = nullptr;
    }
}

#else  // !CONFIG_BENCH_ENABLE_TFLM

extern "C" esp_err_t tflm_prepare(ai_kind_t kind, bool partition, ai_footprint_t *fp)
{
    (void)kind; (void)partition; (void)fp;
    return ESP_ERR_NOT_SUPPORTED;
}
extern "C" int32_t tflm_invoke(void) { return 0; }
extern "C" void tflm_release(void) {}

#endif
