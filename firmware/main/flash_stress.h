/*
 * S4 stressor: Flash writes from the application core. Any SPI1 erase/write
 * disables the shared cache and parks the other core in an IRAM busy-wait
 * with its scheduler suspended; only IRAM-safe ISRs keep running.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"
#include "evlog.h"

#define FLASH_MODE_NVS 0x1  /* nvs_set_blob + nvs_commit */
#define FLASH_MODE_OTA 0x2  /* erase + write a 4 KB sector of the scratch partition */

#define FLASH_OP_NVS   1
#define FLASH_OP_ERASE 2
#define FLASH_OP_WRITE 3

typedef struct {
    uint32_t op;       /* FLASH_OP_* */
    uint32_t start_us;
    uint32_t end_us;
    int32_t  err;
} flash_ev_t;

esp_err_t flash_stress_init(void);
void flash_stress_enable(bool on, uint32_t mode, uint32_t period_ms);
void flash_stress_wait_idle(void);
evlog_t *flash_stress_log(void);
