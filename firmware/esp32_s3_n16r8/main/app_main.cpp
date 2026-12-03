#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_event.h"
#include "nvs_flash.h"
#include "esp_ota_ops.h"
#include "hub_config.h"

extern "C" {
    void wifi_bridge_init(void);
    void csi_radar_init(void);
    void node_coordinator_init(void);
    void hub_bluetooth_init(void);
    void node_ota_start(void);
    void node_ftm_init(void);
}

static const char *TAG = "WAVEWATCHER_HUB";

static void confirm_running_image(void)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(running, &state) == ESP_OK &&
        state == ESP_OTA_IMG_PENDING_VERIFY) {
        ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
        ESP_LOGI(TAG, "OTA image passed startup checks");
    }
}

extern "C" void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    ESP_LOGI(TAG, "Booting WaveWatcherHub %s (%s) on ESP32-S3-N16R8",
             HUB_NODE_NAME, HUB_NODE_ID);

    // 1. Bring up Wi-Fi STA uplink + SoftAP NAPT bridge
    wifi_bridge_init();

    // 2. Capture ambient Wi-Fi CSI and stream telemetry to the host dashboard
    csi_radar_init();

    // 3. Start ESP-NOW discovery and Bluetooth control
    node_coordinator_init();
    hub_bluetooth_init();
    node_ftm_init();

    confirm_running_image();
    node_ota_start();

    while (true) {
        vTaskDelay(pdMS_TO_TICKS(15000));
    }
}
