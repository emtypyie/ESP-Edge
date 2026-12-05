#include "telemetry.h"
#include "bench_config.h"
#include "ipc.h"
#include <stdio.h>
#include <string.h>
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mqtt_client.h"
#include "nvs.h"

static const char *TAG = "net";

#define WIFI_UP_BIT BIT0

static EventGroupHandle_t s_ev;
static char s_ip[16] = "0.0.0.0";
static esp_mqtt_client_handle_t s_mqtt;
static char s_mqtt_uri[128];
static volatile bool s_mqtt_connected;
static volatile bool s_tele_on;
static volatile uint32_t s_tele_period_ms = 20;
static TaskHandle_t s_tele_task;
static net_stats_t s_st;
static volatile int32_t s_kick_job = -1;
static volatile uint32_t s_kick_lat;
static volatile int32_t s_kick_result;

/* ---------------- Wi-Fi ---------------- */

static void wifi_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_ev, WIFI_UP_BIT);
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *e = (const ip_event_got_ip_t *)data;
        snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&e->ip_info.ip));
        xEventGroupSetBits(s_ev, WIFI_UP_BIT);
    }
}

/* Credentials: NVS (set over UART with SSID/PASS/SAVE) first, else Kconfig. */
static void load_str(nvs_handle_t h, const char *key, char *out, size_t n, const char *fallback)
{
    size_t len = n;
    if (!h || nvs_get_str(h, key, out, &len) != ESP_OK || !out[0]) {
        strlcpy(out, fallback, n);
    }
}

esp_err_t net_save_credentials(const char *ssid, const char *pass, const char *mqtt)
{
    nvs_handle_t h;
    esp_err_t err = nvs_open("bench", NVS_READWRITE, &h);
    if (err != ESP_OK) {
        return err;
    }
    if (ssid) err |= nvs_set_str(h, "ssid", ssid);
    if (pass) err |= nvs_set_str(h, "pass", pass);
    if (mqtt) err |= nvs_set_str(h, "mqtt", mqtt);
    err |= nvs_commit(h);
    nvs_close(h);
    return err;
}

static char s_ssid[33], s_pass[65], s_mqtt_default[128];

const char *net_default_mqtt(void)
{
    return s_mqtt_default;
}

static esp_err_t wifi_start(void)
{
    nvs_handle_t h = 0;
    if (nvs_open("bench", NVS_READONLY, &h) != ESP_OK) {
        h = 0;
    }
    load_str(h, "ssid", s_ssid, sizeof(s_ssid), CONFIG_BENCH_WIFI_SSID);
    load_str(h, "pass", s_pass, sizeof(s_pass), CONFIG_BENCH_WIFI_PASSWORD);
    load_str(h, "mqtt", s_mqtt_default, sizeof(s_mqtt_default), CONFIG_BENCH_MQTT_URI);
    if (h) {
        nvs_close(h);
    }
    if (strlen(s_ssid) == 0) {
        ESP_LOGW(TAG, "no SSID configured (send SSID/PASS/SAVE over UART): running without Wi-Fi");
        return ESP_ERR_NOT_FOUND;
    }
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_handler, NULL));
    wifi_config_t wc = {0};
    strlcpy((char *)wc.sta.ssid, s_ssid, sizeof(wc.sta.ssid));
    strlcpy((char *)wc.sta.password, s_pass, sizeof(wc.sta.password));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_ERROR_CHECK(esp_wifi_start());
    const EventBits_t b = xEventGroupWaitBits(s_ev, WIFI_UP_BIT, pdFALSE, pdTRUE, pdMS_TO_TICKS(20000));
    return (b & WIFI_UP_BIT) ? ESP_OK : ESP_ERR_TIMEOUT;
}

bool net_wifi_up(void)
{
    return s_ev && (xEventGroupGetBits(s_ev) & WIFI_UP_BIT);
}

const char *net_ip_str(void)
{
    return s_ip;
}

int net_rssi(void)
{
    wifi_ap_record_t ap;
    return (net_wifi_up() && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) ? ap.rssi : 0;
}

/* ---------------- UDP sink: the open-port flood target ---------------- */

static void udp_sink_task(void *arg)
{
    (void)arg;
    int s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(CONFIG_BENCH_UDP_SINK_PORT),
                            .sin_addr.s_addr = htonl(INADDR_ANY)};
    if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof(a)) < 0) {
        ESP_LOGE(TAG, "udp sink bind failed");
        vTaskDelete(NULL);
        return;
    }
    static uint8_t buf[1500];
    for (;;) {
        const int n = recv(s, buf, sizeof(buf), 0);
        if (n > 0) {
            s_st.udp_rx_pkts++;
            s_st.udp_rx_bytes += (uint32_t)n;
        }
    }
}

/* ---------------- MQTT ---------------- */

static void mqtt_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;
    switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED:
        s_mqtt_connected = true;
        esp_mqtt_client_subscribe(e->client, "espedge/flood", 0);
        break;
    case MQTT_EVENT_DISCONNECTED:
        s_mqtt_connected = false;
        break;
    case MQTT_EVENT_DATA:
        s_st.mqtt_rx_msgs++;
        break;
    default:
        break;
    }
}

esp_err_t net_mqtt_use(const char *uri)
{
    if (!uri || !uri[0]) {
        return ESP_OK;  /* keep whatever is connected; telemetry simply won't publish */
    }
    if (s_mqtt && !strcmp(uri, s_mqtt_uri)) {
        return ESP_OK;
    }
    if (!net_wifi_up()) {
        return ESP_ERR_INVALID_STATE;
    }
    if (s_mqtt) {
        esp_mqtt_client_stop(s_mqtt);
        esp_mqtt_client_destroy(s_mqtt);
        s_mqtt = NULL;
        s_mqtt_connected = false;
    }
    strlcpy(s_mqtt_uri, uri, sizeof(s_mqtt_uri));
    esp_mqtt_client_config_t cfg = {.broker.address.uri = s_mqtt_uri};
    s_mqtt = esp_mqtt_client_init(&cfg);
    if (!s_mqtt) {
        return ESP_FAIL;
    }
    esp_mqtt_client_register_event(s_mqtt, ESP_EVENT_ANY_ID, mqtt_handler, NULL);
    esp_err_t err = esp_mqtt_client_start(s_mqtt);
    for (int i = 0; i < 100 && !s_mqtt_connected; i++) {
        vTaskDelay(pdMS_TO_TICKS(50));
    }
    return err == ESP_OK && s_mqtt_connected ? ESP_OK : ESP_ERR_TIMEOUT;
}

bool net_mqtt_connected(void)
{
    return s_mqtt_connected;
}

/* ---------------- Telemetry task ---------------- */

static void publish(int32_t job, uint32_t lat, int32_t result)
{
    if (!s_mqtt || !s_mqtt_connected) {
        return;
    }
    char msg[160];
    const int n = snprintf(msg, sizeof(msg),
                           "{\"t\":%lu,\"job\":%ld,\"lat_us\":%lu,\"res\":%ld,\"u\":%ld,\"n_rt\":%lu}",
                           (unsigned long)esp_timer_get_time(), (long)job, (unsigned long)lat, (long)result,
                           (long)s_st.rt_last_u, (unsigned long)s_st.rt_samples);
    if (esp_mqtt_client_publish(s_mqtt, "espedge/telemetry", msg, n, 0, 0) >= 0) {
        s_st.mqtt_tx_msgs++;
    } else {
        s_st.mqtt_tx_fail++;
    }
}

static void telemetry_task(void *arg)
{
    (void)arg;
    TickType_t last = xTaskGetTickCount();
    for (;;) {
        /* Always drain the RT -> app channel so the RT side never sees a full ring. */
        ipc_msg_t m;
        while (ipc_app_recv(&m, pdMS_TO_TICKS(2))) {
            s_st.rt_samples++;
            s_st.rt_last_u = m.a;
        }
        if (!s_tele_on) {
            continue;
        }
        const int32_t job = s_kick_job;
        if (job >= 0) {
            /* AI job finished: transmit its result. */
            s_kick_job = -1;
            publish(job, s_kick_lat, s_kick_result);
            last = xTaskGetTickCount();
        } else if (xTaskGetTickCount() - last >= pdMS_TO_TICKS(s_tele_period_ms)) {
            /* No AI in this run (S2): periodic telemetry. */
            publish(-1, 0, 0);
            last = xTaskGetTickCount();
        }
    }
}

void telemetry_enable(bool on, uint32_t period_ms)
{
    s_tele_period_ms = period_ms ? period_ms : 20;
    s_kick_job = -1;
    s_tele_on = on;
}

void telemetry_kick(int32_t job, uint32_t latency_us, int32_t result)
{
    s_kick_lat = latency_us;
    s_kick_result = result;
    s_kick_job = job;
}

void net_get_stats(net_stats_t *s)
{
    *s = s_st;
}

void net_reset_stats(void)
{
    memset(&s_st, 0, sizeof(s_st));
}

esp_err_t net_init(void)
{
    s_ev = xEventGroupCreate();
    esp_err_t err = wifi_start();
    if (err == ESP_OK) {
        xTaskCreatePinnedToCore(udp_sink_task, "udp_sink", 4096, NULL, PRIO_UDP_SINK, NULL, APP_CORE);
        if (s_mqtt_default[0]) {
            net_mqtt_use(s_mqtt_default);
        }
    }
    xTaskCreatePinnedToCore(telemetry_task, "telemetry", 4096, NULL, PRIO_TELEMETRY, &s_tele_task, APP_CORE);
    return err;
}
