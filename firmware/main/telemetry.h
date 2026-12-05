/*
 * Network side: Wi-Fi station, UDP sink (open-port flood target), MQTT
 * telemetry publisher/subscriber, and the consumer of RT control samples.
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "esp_err.h"

typedef struct {
    uint32_t udp_rx_pkts;
    uint32_t udp_rx_bytes;
    uint32_t mqtt_rx_msgs;
    uint32_t mqtt_tx_msgs;
    uint32_t mqtt_tx_fail;
    uint32_t rt_samples;     /* control samples received from the RT side */
    int32_t  rt_last_u;
} net_stats_t;

esp_err_t net_init(void);                 /* Wi-Fi + UDP sink + telemetry task */
bool net_wifi_up(void);
const char *net_ip_str(void);
int net_rssi(void);
esp_err_t net_mqtt_use(const char *uri);  /* (re)connect if uri differs; "" disables */
bool net_mqtt_connected(void);
void telemetry_enable(bool on, uint32_t period_ms);
void telemetry_kick(int32_t job, uint32_t latency_us, int32_t result);
void net_get_stats(net_stats_t *s);
/* Store Wi-Fi/MQTT settings in NVS (NULL = leave unchanged). Applied at next boot. */
esp_err_t net_save_credentials(const char *ssid, const char *pass, const char *mqtt);
const char *net_default_mqtt(void);
void net_reset_stats(void);
