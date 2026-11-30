#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "esp_now.h"
#include "esp_log.h"
#include "hub_config.h"
#include "hub_espnow_protocol.h"
#include "csi_radar.h"
#include "network_calibration.h"

static const char *TAG = "NODE_COORD";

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
    network_calibration_init();
    ESP_ERROR_CHECK(esp_now_register_recv_cb(espnow_recv_cb));
    network_calibration_start();
    ESP_LOGI(TAG, "WaveWatcherHub %s listening for ESP-NOW frames", HUB_NODE_ID);
}
