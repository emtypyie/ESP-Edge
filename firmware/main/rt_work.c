#include "rt_work.h"
#include "rt_tables.h"
#include "bench_config.h"
#include <stdlib.h>
#include "esp_heap_caps.h"

#define Q16(x) ((int32_t)((x) * 65536.0))
#define RT_INLINE static inline __attribute__((always_inline))

static const RT_RODATA int16_t s_sin_lut[256] = RT_SIN_LUT_INIT;
static const RT_RODATA int16_t s_fir[32] = RT_FIR_COEFF_INIT;

/* Constant-acceleration model per axis with dt = 1 (time unit = one period). */
static const RT_RODATA int32_t s_F[KF_N][KF_N] = {
    {Q16(1), Q16(1), Q16(0.5), 0, 0, 0},
    {0, Q16(1), Q16(1), 0, 0, 0},
    {0, 0, Q16(1), 0, 0, 0},
    {0, 0, 0, Q16(1), Q16(1), Q16(0.5)},
    {0, 0, 0, 0, Q16(1), Q16(1)},
    {0, 0, 0, 0, 0, Q16(1)},
};
static const RT_RODATA int32_t s_Qdiag[KF_N] = {Q16(0.001), Q16(0.001), Q16(0.01), Q16(0.001), Q16(0.001), Q16(0.01)};
static const RT_RODATA int32_t s_R = Q16(4.0);
static const RT_RODATA int32_t s_pid[3] = {Q16(0.8), Q16(0.05), Q16(0.2)};

RT_INLINE int32_t qmul(int32_t a, int32_t b)
{
    return (int32_t)(((int64_t)a * (int64_t)b) >> 16);
}

/* p / s in Q16 for s > 0, using only the 32-bit hardware divider. */
RT_INLINE int32_t qdiv(int32_t p, int32_t s)
{
    uint32_t ap = (uint32_t)(p < 0 ? -p : p);
    uint32_t as = (uint32_t)s;
    while (as > 0x7FFFu || ap > 0x7FFFu) {
        as >>= 1;
        ap >>= 1;
    }
    if (as == 0) {
        return 0;
    }
    int32_t q = (int32_t)((ap << 16) / as);
    return p < 0 ? -q : q;
}

RT_INLINE int32_t clamp(int32_t v, int32_t lim)
{
    return v > lim ? lim : (v < -lim ? -lim : v);
}

static RT_CODE void kf_predict(rt_filter_t *f)
{
    int32_t x[KF_N];
    int32_t FP[KF_N][KF_N];
    for (int i = 0; i < KF_N; i++) {
        int32_t acc = 0;
        for (int k = 0; k < KF_N; k++) {
            acc += qmul(s_F[i][k], f->x[k]);
        }
        x[i] = acc;
    }
    for (int i = 0; i < KF_N; i++) {
        f->x[i] = x[i];
        for (int j = 0; j < KF_N; j++) {
            int32_t acc = 0;
            for (int k = 0; k < KF_N; k++) {
                acc += qmul(s_F[i][k], f->P[k][j]);
            }
            FP[i][j] = acc;
        }
    }
    for (int i = 0; i < KF_N; i++) {
        for (int j = 0; j < KF_N; j++) {
            int32_t acc = 0;
            for (int k = 0; k < KF_N; k++) {
                acc += qmul(FP[i][k], s_F[j][k]);
            }
            f->P[i][j] = acc + (i == j ? s_Qdiag[i] : 0);
        }
    }
}

static RT_CODE void kf_update(rt_filter_t *f, int m, int32_t z)
{
    int32_t K[KF_N];
    int32_t Pm[KF_N];
    const int32_t S = f->P[m][m] + s_R;
    for (int j = 0; j < KF_N; j++) {
        K[j] = qdiv(f->P[j][m], S);
        Pm[j] = f->P[m][j];
    }
    const int32_t y = z - f->x[m];
    for (int j = 0; j < KF_N; j++) {
        f->x[j] += qmul(K[j], y);
        for (int k = 0; k < KF_N; k++) {
            f->P[j][k] -= qmul(K[j], Pm[k]);
        }
    }
}

static RT_CODE int32_t pid_step(rt_filter_t *f, int32_t setpoint)
{
    const int32_t err = setpoint - f->x[0];
    f->integ = clamp(f->integ + (err >> 4), Q16(1000));
    const int32_t deriv = err - f->prev_err;
    f->prev_err = err;
    return clamp(qmul(s_pid[0], err) + qmul(s_pid[1], f->integ) + qmul(s_pid[2], deriv), Q16(100));
}

RT_CODE void rt_work_step(rt_ctx_t *c)
{
    /* 1. Sensor synthesis: two sines (different rates) + uniform noise. */
    c->phase += 0x00A3D70Au;  /* ~0.16 cycles/ms of the 256-entry LUT index */
    c->lcg = c->lcg * 1664525u + 1013904223u;
    const int32_t noise0 = ((int32_t)(c->lcg >> 16) & 0xFFFF) - 0x8000;   /* +-0.5 */
    c->lcg = c->lcg * 1664525u + 1013904223u;
    const int32_t noise1 = ((int32_t)(c->lcg >> 16) & 0xFFFF) - 0x8000;
    const int32_t z0 = s_sin_lut[(c->phase >> 24) & 0xFF] * 100 + noise0;          /* ~ +-50.0 */
    const int32_t z1 = s_sin_lut[((c->phase >> 23) + 64) & 0xFF] * 100 + noise1;

    /* 2. Kalman filter + PID per instance. */
    int32_t u = 0;
    for (uint32_t i = 0; i < c->n_filters; i++) {
        rt_filter_t *f = &c->f[i];
        kf_predict(f);
        kf_update(f, 0, z0);
        kf_update(f, 3, z1);
        u += pid_step(f, c->setpoint);
    }
    c->u_out = u;

    /* 3. Sensor-history window: append, then full pass + FIR on newest 32. */
    const uint32_t n = c->win_words;
    c->window[c->win_idx] = z0;
    int64_t sum = 0;
    uint64_t sumsq = 0;
    volatile const int32_t *w = c->window;  /* volatile: every word is really read */
    for (uint32_t k = 0; k < n; k++) {
        const int32_t v = w[k] >> 8;
        sum += v;
        sumsq += (uint64_t)((int64_t)v * v);
    }
    int32_t fir = 0;
    uint32_t idx = c->win_idx;
    for (int t = 0; t < 32; t++) {
        fir += (int32_t)(((int64_t)c->window[idx] * s_fir[t]) >> 15);
        idx = (idx == 0) ? n - 1 : idx - 1;
    }
    c->win_idx = (c->win_idx + 1 == n) ? 0 : c->win_idx + 1;
    c->win_sum = sum;
    c->win_sumsq = sumsq;
    c->fir_out = fir;
}

rt_ctx_t *rt_ctx_alloc(uint32_t ws_bytes, uint32_t n_filters, bool partition)
{
    if (n_filters > RT_MAX_FILTERS) {
        n_filters = RT_MAX_FILTERS;
    }
    uint32_t words = ws_bytes / 4u;
    if (words < 64) {
        words = 64;
    }
    const size_t sz = sizeof(rt_ctx_t) + words * sizeof(int32_t);
    rt_ctx_t *c = partition ? heap_caps_malloc(sz, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) : malloc(sz);
    if (!c) {
        return NULL;
    }
    c->n_filters = n_filters;
    c->win_words = words;
    c->win_idx = 0;
    c->phase = 0;
    c->lcg = 12345u;
    c->setpoint = 0;
    c->u_out = 0;
    c->fir_out = 0;
    c->win_sum = 0;
    c->win_sumsq = 0;
    for (uint32_t i = 0; i < RT_MAX_FILTERS; i++) {
        rt_filter_t *f = &c->f[i];
        for (int a = 0; a < KF_N; a++) {
            f->x[a] = 0;
            for (int b = 0; b < KF_N; b++) {
                f->P[a][b] = (a == b) ? Q16(1.0) : 0;
            }
        }
        f->integ = 0;
        f->prev_err = 0;
    }
    for (uint32_t k = 0; k < words; k++) {
        c->window[k] = 0;
    }
    return c;
}

void rt_ctx_free(rt_ctx_t *c)
{
    free(c);
}
