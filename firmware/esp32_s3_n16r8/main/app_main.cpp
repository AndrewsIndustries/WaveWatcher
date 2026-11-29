#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_event.h"
#include "nvs_flash.h"
#include "hub_config.h"

extern "C" {
    void wifi_bridge_init(void);
    void csi_radar_init(void);
    void node_coordinator_init(void);
    void node_coordinator_scan_all(void);
}

static const char *TAG = "ESP32_S3_HUB";

extern "C" void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    ESP_LOGI(TAG, "Booting %s (%s) on ESP32-S3-N16R8", HUB_NODE_NAME, HUB_NODE_ID);

    // 1. Bring up Wi-Fi STA uplink + SoftAP NAPT bridge
    wifi_bridge_init();

    // 2. Register Wi-Fi CSI callback & start host 3D telemetry streamer
    csi_radar_init();

    // 3. Start Wi-Fi and ESP-NOW discovery
    node_coordinator_init();

    while (true) {
        if (AUTO_SCAN_SOURCES) {
            node_coordinator_scan_all();
        }
        vTaskDelay(pdMS_TO_TICKS(15000));
    }
}
