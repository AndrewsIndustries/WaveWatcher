#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "esp_now.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hub_config.h"
#include "hub_espnow_protocol.h"
#include "csi_radar.h"
#include "network_calibration.h"

static const char *TAG = "NODE_COORD";
static volatile int64_t s_last_sync_beacon_us;

static void sync_beacon_broadcast_task(void *arg)
{
    (void)arg;
    uint32_t sync_seq = 0;
    const uint8_t broadcast_mac[6] = {
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF
    };

    while (1) {
        hub_sync_beacon_t beacon = {0};
        memcpy(beacon.magic, HUB_SYNC_BEACON_MAGIC,
               sizeof(beacon.magic));
        beacon.sync_seq = ++sync_seq;
        beacon.timestamp_us = esp_timer_get_time();
        csi_radar_handle_sync_beacon(
            (const uint8_t *)&beacon,
            sizeof(beacon));

        for (int retry = 0;
             retry < HUB_SYNC_BEACON_MAX_RETRIES;
             ++retry) {
            esp_now_send(
                broadcast_mac,
                (const uint8_t *)&beacon,
                sizeof(beacon));
        }
        vTaskDelay(pdMS_TO_TICKS(HUB_SYNC_BEACON_INTERVAL_MS));
    }
}

static void node_health_watchdog_task(void *arg)
{
    (void)arg;
    bool was_beacon_missing = false;
    while (1) {
        if (strcmp(HUB_NODE_ID, "wavewatcherhub-node-3") == 0) {
            wifi_ap_record_t ap_info = {0};
            bool weak_wifi =
                esp_wifi_sta_get_ap_info(&ap_info) == ESP_OK &&
                ap_info.rssi < -70;

            int64_t now = esp_timer_get_time();
            int64_t last_beacon =
                (int64_t)__atomic_load_n(
                    &s_last_sync_beacon_us, __ATOMIC_RELAXED);
            bool beacon_missing =
                last_beacon == 0 ||
                (now - last_beacon) > (5LL * 1000LL * 1000LL);

            if (beacon_missing != was_beacon_missing) {
                ESP_LOGW(TAG, "Node-3 sync beacon %s",
                         beacon_missing ? "missing" : "restored");
                was_beacon_missing = beacon_missing;
            }
            if (weak_wifi) {
                ESP_LOGW(
                    TAG,
                    "Node-3 watchdog reconnect: weak Wi-Fi");
                esp_wifi_disconnect();
            }
        }
        vTaskDelay(pdMS_TO_TICKS(5000));
    }
}

static bool valid_node_id(const char *node_id, size_t length)
{
    if (length == 0 || length > HUB_ESPNOW_NODE_ID_LENGTH) return false;
    for (size_t index = 0; index < length; ++index) {
        char character = node_id[index];
        if (!((character >= 'A' && character <= 'Z') ||
              (character >= 'a' && character <= 'z') ||
              (character >= '0' && character <= '9') ||
              character == '.' || character == '_' || character == '-')) {
            return false;
        }
    }
    return true;
}

static void espnow_recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    if (!info || !info->src_addr || !data || len <= 0) return;
    if (csi_radar_handle_sync_beacon(data, (size_t)len)) {
        __atomic_store_n(
            &s_last_sync_beacon_us,
            esp_timer_get_time(),
            __ATOMIC_RELAXED);
        return;
    }
    if (network_calibration_handle_packet(info, data, len)) return;
    if ((size_t)len < HUB_ESPNOW_HEADER_LENGTH + HUB_ESPNOW_SIGNATURE_LENGTH ||
        (size_t)len > HUB_ESPNOW_MAX_PACKET_LENGTH) {
        ESP_LOGW(TAG, "Rejected ESP-NOW packet with invalid length %d", len);
        return;
    }

    hub_espnow_header_t header;
    memcpy(&header, data, sizeof(header));
    if (memcmp(header.magic, HUB_ESPNOW_MAGIC, sizeof(header.magic)) != 0 ||
        header.version != HUB_ESPNOW_VERSION ||
        header.reading_count == 0 ||
        header.reading_count > HUB_ESPNOW_MAX_READINGS ||
        header.sequence == 0 ||
        !valid_node_id(header.node_id, header.node_id_length)) {
        ESP_LOGW(TAG, "Rejected malformed ESP-NOW sensor packet");
        return;
    }

    for (size_t index = header.node_id_length;
         index < sizeof(header.node_id);
         ++index) {
        if (header.node_id[index] != '\0') {
            ESP_LOGW(TAG, "Rejected ESP-NOW packet with non-zero node ID padding");
            return;
        }
    }

    size_t expected_length = HUB_ESPNOW_HEADER_LENGTH +
        header.reading_count * HUB_ESPNOW_READING_LENGTH +
        HUB_ESPNOW_SIGNATURE_LENGTH;
    if ((size_t)len != expected_length) {
        ESP_LOGW(TAG, "Rejected ESP-NOW packet with inconsistent reading count");
        return;
    }

    size_t offset = HUB_ESPNOW_HEADER_LENGTH;
    for (size_t index = 0; index < header.reading_count; ++index) {
        hub_espnow_reading_t reading;
        memcpy(&reading, data + offset, sizeof(reading));
        if (reading.sensor_type < 1 || reading.sensor_type > 5 ||
            reading.unit > 5 ||
            (reading.unit != 0 && reading.unit != reading.sensor_type)) {
            ESP_LOGW(TAG, "Rejected ESP-NOW packet with unsupported sensor type or unit");
            return;
        }
        offset += HUB_ESPNOW_READING_LENGTH;
    }

    if (!csi_radar_enqueue_espnow_packet(
            info->src_addr, data, (size_t)len)) {
        ESP_LOGW(TAG, "ESP-NOW sensor queue is full or unavailable");
        return;
    }

    char node_id[HUB_ESPNOW_NODE_ID_LENGTH + 1] = {0};
    memcpy(node_id, header.node_id, header.node_id_length);
    ESP_LOGI(
        TAG,
        "Queued ESP-NOW sensor packet from %s "
        "(%02X:%02X:%02X:%02X:%02X:%02X, sequence %lu, %u readings)",
        node_id,
        info->src_addr[0], info->src_addr[1], info->src_addr[2],
        info->src_addr[3], info->src_addr[4], info->src_addr[5],
        (unsigned long)header.sequence,
        (unsigned)header.reading_count);
}

void node_coordinator_init(void)
{
    ESP_ERROR_CHECK(esp_now_init());

    uint8_t broadcast_mac[6] = {
        0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF
    };
    if (!esp_now_is_peer_exist(broadcast_mac)) {
        esp_now_peer_info_t peer = {0};
        memcpy(peer.peer_addr, broadcast_mac, sizeof(peer.peer_addr));
        peer.channel = 0;
        peer.ifidx = WIFI_IF_STA;
        peer.encrypt = false;
        ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    }

    network_calibration_init();
    ESP_ERROR_CHECK(esp_now_register_recv_cb(espnow_recv_cb));
    network_calibration_start();

    if (strcmp(HUB_NODE_ID, "wavewatcherhub-node-1") == 0) {
        xTaskCreatePinnedToCore(
            sync_beacon_broadcast_task,
            "sync_beacon",
            4096,
            NULL,
            4,
            NULL,
            1);
    }
    xTaskCreatePinnedToCore(
        node_health_watchdog_task,
        "node_health",
        4096,
        NULL,
        3,
        NULL,
        1);
    ESP_LOGI(TAG, "WaveWatcherHub %s listening for ESP-NOW frames", HUB_NODE_ID);
}
