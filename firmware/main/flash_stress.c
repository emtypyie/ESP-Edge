#include "flash_stress.h"
#include "bench_config.h"
#include <string.h>
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "freertos/task.h"
#include "nvs.h"

static const char *TAG = "flash";

static const esp_partition_t *s_part;
static TaskHandle_t s_task;
static volatile bool s_on;
static volatile bool s_busy;
static volatile uint32_t s_mode = FLASH_MODE_NVS;
static volatile uint32_t s_period_ms = 100;
static evlog_t s_log;
static uint8_t s_sector[4096];

static void log_op(uint32_t op, uint32_t t0, uint32_t t1, esp_err_t err)
{
    flash_ev_t *e = evlog_slot(&s_log);
    if (e) {
        e->op = op;
        e->start_us = t0;
        e->end_us = t1;
        e->err = err;
        evlog_commit(&s_log);
    }
}

static void flash_task(void *arg)
{
    (void)arg;
    nvs_handle_t nvs = 0;
    nvs_open("stress", NVS_READWRITE, &nvs);
    uint32_t counter = 0;
    uint32_t sector = 0;
    for (;;) {
        if (!s_on) {
            s_busy = false;
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(50));
            continue;
        }
        s_busy = true;
        counter++;
        if ((s_mode & FLASH_MODE_NVS) && nvs) {
            uint8_t blob[64];
            memset(blob, (int)counter, sizeof(blob));
            const uint32_t t0 = (uint32_t)esp_timer_get_time();
            esp_err_t err = nvs_set_blob(nvs, "blob", blob, sizeof(blob));
            if (err == ESP_OK) {
                err = nvs_commit(nvs);
            }
            log_op(FLASH_OP_NVS, t0, (uint32_t)esp_timer_get_time(), err);
        }
        if ((s_mode & FLASH_MODE_OTA) && s_part) {
            const uint32_t off = (sector * 4096u) % s_part->size;
            sector++;
            uint32_t t0 = (uint32_t)esp_timer_get_time();
            esp_err_t err = esp_partition_erase_range(s_part, off, 4096);
            uint32_t t1 = (uint32_t)esp_timer_get_time();
            log_op(FLASH_OP_ERASE, t0, t1, err);
            memset(s_sector, (int)counter, sizeof(s_sector));
            t0 = (uint32_t)esp_timer_get_time();
            err = esp_partition_write(s_part, off, s_sector, sizeof(s_sector));
            log_op(FLASH_OP_WRITE, t0, (uint32_t)esp_timer_get_time(), err);
        }
        vTaskDelay(pdMS_TO_TICKS(s_period_ms) ? pdMS_TO_TICKS(s_period_ms) : 1);
    }
}

esp_err_t flash_stress_init(void)
{
    s_part = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, 0x40, "flashstress");
    if (!s_part) {
        ESP_LOGW(TAG, "partition 'flashstress' not found: OTA-style writes disabled");
    }
    if (!evlog_alloc(&s_log, 4096, sizeof(flash_ev_t))) {
        return ESP_ERR_NO_MEM;
    }
    return xTaskCreatePinnedToCore(flash_task, "flash_wr", 4096, NULL, PRIO_FLASH, &s_task, APP_CORE) == pdPASS
               ? ESP_OK
               : ESP_ERR_NO_MEM;
}

void flash_stress_enable(bool on, uint32_t mode, uint32_t period_ms)
{
    if (on) {
        evlog_reset(&s_log);
        s_mode = mode;
        s_period_ms = period_ms;
    }
    s_on = on;
    if (on) {
        xTaskNotifyGive(s_task);
    }
}

void flash_stress_wait_idle(void)
{
    for (int i = 0; i < 200 && s_busy; i++) {
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}

evlog_t *flash_stress_log(void)
{
    return &s_log;
}
