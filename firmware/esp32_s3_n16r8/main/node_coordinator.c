#include <string.h>
#include "esp_now.h"
#include "esp_wifi.h"
#include "esp_log.h"
#include "hub_config.h"

static const char *TAG = "NODE_COORD";

static void espnow_recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    if (!info || !data || len <= 0) return;
    ESP_LOGI(TAG, "ESP-NOW frame from %02X:%02X:%02X:%02X:%02X:%02X (%d bytes)",
             info->src_addr[0], info->src_addr[1], info->src_addr[2],
             info->src_addr[3], info->src_addr[4], info->src_addr[5], len);
}

void node_coordinator_init(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_recv_cb(espnow_recv_cb));
    ESP_LOGI(TAG, "Primary coordinator listening for ESP-NOW frames");
}

void node_coordinator_scan_all(void)
{
    wifi_scan_config_t scan_cfg = {
        .show_hidden = true,
        .scan_type = WIFI_SCAN_TYPE_ACTIVE,
    };
    if (esp_wifi_scan_start(&scan_cfg, false) == ESP_OK) {
        ESP_LOGI(TAG, "Triggered active Wi-Fi scan");
    }
}
