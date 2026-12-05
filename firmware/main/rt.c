#include "rt.h"
#include "bench_config.h"
#include "ipc.h"
#include "spsc_ring.h"
#include "driver/gptimer.h"
#include "esp_cpu.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

static const char *TAG = "rt";

#define TELE_DIV 10  /* send one control sample to the app side every 10 cycles */

/* ---- State shared by ISR and RT task: internal DRAM in every config ---- */
static DRAM_ATTR TaskHandle_t s_rt_task;
static DRAM_ATTR gptimer_handle_t s_timer;
static DRAM_ATTR rt_ctx_t *volatile s_ctx;
static DRAM_ATTR volatile bool s_exec_isr;
static DRAM_ATTR volatile uint32_t s_isr_seq;
/* Per-release ISR timestamps, indexed by release number. The task computes
 * which release it serves from the notification count, so a release that
 * fires between ulTaskNotifyTake() returning and the task reading these
 * values cannot be mistaken for the one being served. */
#define REL_RING 64u
static DRAM_ATTR volatile uint32_t s_rel_us[REL_RING];
static DRAM_ATTR volatile uint32_t s_rel_lat[REL_RING];
static DRAM_ATTR uint32_t s_served;
static DRAM_ATTR volatile uint32_t s_warm_left;
static DRAM_ATTR volatile uint32_t s_rec_left;
static DRAM_ATTR volatile bool s_done;
static DRAM_ATTR uint32_t s_tele_div;
static DRAM_ATTR uint32_t s_staging_drops;
static DRAM_ATTR spsc_ring_t s_staging;
static int s_timer_core = -1;

static RT_CODE void rt_cycle(bool in_isr, uint32_t pending, uint32_t seq, uint32_t isr_us, uint32_t isr_lat)
{
    rt_ctx_t *c = s_ctx;
    const uint32_t start_us = (uint32_t)esp_timer_get_time();
    const uint32_t start_cyc = esp_cpu_get_cycle_count();
    const uint8_t core_s = (uint8_t)esp_cpu_get_core_id();
    uint8_t flags = in_isr ? RT_F_IN_ISR : 0;

    ipc_msg_t m;
    if (ipc_rt_try_recv(&m, in_isr)) {
        c->setpoint = m.a;
        flags |= RT_F_SETPOINT;
    }

    rt_work_step(c);

    if (++s_tele_div >= TELE_DIV) {
        s_tele_div = 0;
        m.seq = seq;
        m.a = c->u_out;
        m.b = c->f[0].x[0];
        m.c = c->fir_out;
        ipc_rt_send(&m, in_isr);
    }

    const uint32_t end_cyc = esp_cpu_get_cycle_count();
    const uint32_t end_us = (uint32_t)esp_timer_get_time();

    if (s_warm_left) {
        s_warm_left--;
        return;
    }
    if (!s_rec_left) {
        return;
    }
    const uint32_t release_us = isr_us - isr_lat / RT_TICKS_PER_US;
    if (pending > 1) {
        flags |= RT_F_OVERRUN | RT_F_MISS;
    }
    if (end_us - release_us > RT_PERIOD_US) {
        flags |= RT_F_MISS;
    }
    rt_rec_t r = {
        .seq = seq,
        .isr_us = isr_us,
        .isr_lat = isr_lat,
        .start_us = start_us,
        .end_us = end_us,
        .start_cyc = start_cyc,
        .end_cyc = end_cyc,
        .core_s = core_s,
        .core_e = (uint8_t)esp_cpu_get_core_id(),
        .flags = flags,
        .pending = (uint8_t)(pending > 255 ? 255 : pending),
    };
    if (!spsc_push(&s_staging, &r)) {
        s_staging_drops++;
    }
    if (--s_rec_left == 0) {
        s_done = true;
    }
}

static RT_CODE bool rt_timer_isr(gptimer_handle_t timer, const gptimer_alarm_event_data_t *ev, void *arg)
{
    (void)timer;
    (void)arg;
    const uint32_t now = (uint32_t)esp_timer_get_time();
    /* Auto-reload resets the counter to 0 at the alarm, so the counter value
     * read by the driver on ISR entry is the hardware-measured latency. */
    const uint32_t lat = (uint32_t)ev->count_value;
    const uint32_t seq = s_isr_seq + 1;
    s_rel_us[seq & (REL_RING - 1)] = now;
    s_rel_lat[seq & (REL_RING - 1)] = lat;
    s_isr_seq = seq;
    if (s_exec_isr) {
        if (s_ctx) {
            rt_cycle(true, 1, seq, now, lat);
        }
        return false;
    }
    BaseType_t hp = pdFALSE;
    vTaskNotifyGiveFromISR(s_rt_task, &hp);
    return hp == pdTRUE;
}

static RT_CODE void rt_task(void *arg)
{
    (void)arg;
    for (;;) {
        const uint32_t pending = ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        /* Serve the newest of the `pending` releases counted by this take. */
        const uint32_t seq = s_served + pending;
        s_served = seq;
        const uint32_t isr_us = s_rel_us[seq & (REL_RING - 1)];
        const uint32_t lat = s_rel_lat[seq & (REL_RING - 1)];
        if (s_ctx && !s_exec_isr) {
            rt_cycle(false, pending, seq, isr_us, lat);
        }
    }
}

/* ---- Timer setup, run from a task pinned to the core that must own the ISR ---- */
typedef struct {
    SemaphoreHandle_t done;
    esp_err_t err;
} timer_setup_t;

static void timer_setup_task(void *arg)
{
    timer_setup_t *ts = (timer_setup_t *)arg;
    gptimer_config_t cfg = {
        .clk_src = GPTIMER_CLK_SRC_DEFAULT,
        .direction = GPTIMER_COUNT_UP,
        .resolution_hz = RT_TIMER_HZ,
        .intr_priority = CONFIG_BENCH_TIMER_INTR_PRIORITY,
    };
    esp_err_t err = gptimer_new_timer(&cfg, &s_timer);
    if (err == ESP_OK) {
        gptimer_event_callbacks_t cbs = {.on_alarm = rt_timer_isr};
        err = gptimer_register_event_callbacks(s_timer, &cbs, NULL);
    }
    if (err == ESP_OK) {
        gptimer_alarm_config_t alarm = {
            .alarm_count = (uint64_t)RT_PERIOD_US * RT_TICKS_PER_US,
            .reload_count = 0,
            .flags.auto_reload_on_alarm = true,
        };
        err = gptimer_set_alarm_action(s_timer, &alarm);
    }
    if (err == ESP_OK) {
        err = gptimer_enable(s_timer);  /* interrupt is allocated on this core */
    }
    s_timer_core = xPortGetCoreID();
    ts->err = err;
    xSemaphoreGive(ts->done);
    vTaskDelete(NULL);
}

esp_err_t rt_init(void)
{
    const uint32_t cap = CONFIG_BENCH_TRACE_STAGING_RECORDS;
    if (cap & (cap - 1)) {
        ESP_LOGE(TAG, "staging size must be a power of two");
        return ESP_ERR_INVALID_ARG;
    }
    void *st = heap_caps_malloc(cap * sizeof(rt_rec_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!st) {
        return ESP_ERR_NO_MEM;
    }
    spsc_init(&s_staging, st, cap, sizeof(rt_rec_t));

    if (xTaskCreatePinnedToCore(rt_task, "rt", 4096, NULL, PRIO_RT, &s_rt_task, RT_CORE) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    timer_setup_t ts = {.done = xSemaphoreCreateBinary(), .err = ESP_FAIL};
    if (xTaskCreatePinnedToCore(timer_setup_task, "rt_tmr", 3072, &ts, PRIO_RT - 1, NULL,
                                CONFIG_BENCH_TIMER_CORE) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    xSemaphoreTake(ts.done, portMAX_DELAY);
    vSemaphoreDelete(ts.done);
    ESP_LOGI(TAG, "gptimer created on core %d (%s)", s_timer_core, esp_err_to_name(ts.err));
    return ts.err;
}

esp_err_t rt_start(rt_ctx_t *ctx, bool exec_in_isr, uint32_t warm_cycles, uint32_t rec_cycles)
{
    rt_rec_t dummy;
    while (spsc_pop(&s_staging, &dummy)) {
    }
    s_staging_drops = 0;
    ipc_reset_counters();
    s_warm_left = warm_cycles;
    s_rec_left = rec_cycles;
    s_done = (rec_cycles == 0);
    s_exec_isr = exec_in_isr;
    s_tele_div = 0;
    s_ctx = ctx;
    s_isr_seq = 0;
    s_served = 0;
    return gptimer_start(s_timer);
}

bool rt_done(void)
{
    return s_done;
}

void rt_stop(void)
{
    gptimer_stop(s_timer);
    vTaskDelay(pdMS_TO_TICKS(5));  /* let a cycle in flight finish */
    s_ctx = NULL;
    gptimer_set_raw_count(s_timer, 0);
}

bool rt_pop_record(rt_rec_t *out)
{
    return spsc_pop(&s_staging, out);
}

void rt_get_stats(rt_stats_t *s)
{
    s->isr_count = s_isr_seq;
    s->staging_drops = s_staging_drops;
    s->ipc_drops = ipc_rt_send_drops();
}

int rt_timer_core(void)
{
    return s_timer_core;
}
