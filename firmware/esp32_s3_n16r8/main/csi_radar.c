#include <math.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_http_client.h"
#include "hub_config.h"
#include "hub_discovery.h"
#include "hub_espnow_protocol.h"
#include "csi_radar.h"

#ifndef CSI_BATCH_SIZE
#define CSI_BATCH_SIZE 8
#endif

#ifndef HUB_NODE_TOKEN
#define HUB_NODE_TOKEN ""
#endif

#ifndef HUB_INGEST_ROOT_CA_PEM
#define HUB_INGEST_ROOT_CA_PEM ""
#endif

#define CSI_BATCH_JSON_CAPACITY \
    (CSI_BATCH_SIZE * 1800 + \
     HUB_ESPNOW_BATCH_SIZE * (HUB_ESPNOW_MAX_PACKET_LENGTH * 2 + 160) + \
     HUB_DISCOVERY_MAX_DEVICES * 180 + 1024)

static const char *TAG = "CSI_RADAR";

typedef struct {
    int64_t timestamp_us;
    uint8_t tx_mac[6];
    int8_t rssi;
    int8_t noise_floor;
    float amplitudes[CSI_SUBCARRIER_BINS];
    float variance_score;
} csi_frame_t;

typedef struct {
    uint8_t source_mac[6];
    uint16_t length;
    uint8_t packet[HUB_ESPNOW_MAX_PACKET_LENGTH];
} espnow_message_t;

static QueueHandle_t s_csi_queue = NULL;
static QueueHandle_t s_espnow_queue = NULL;
static float s_prev_amps[CSI_SUBCARRIER_BINS] = {0};
static volatile uint32_t s_callbacks;
static volatile uint32_t s_queue_drops;
static volatile uint32_t s_rate_limited;
static volatile uint32_t s_http_attempts;
static volatile uint32_t s_http_failures;
static volatile uint32_t s_http_accepted_frames;
static volatile uint32_t s_espnow_queue_drops;
static uint32_t s_boot_id;

static inline void IRAM_ATTR increment_counter(volatile uint32_t *counter)
{
    __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
}

static uint32_t read_counter(volatile uint32_t *counter)
{
    return __atomic_load_n(counter, __ATOMIC_RELAXED);
}

bool csi_radar_enqueue_espnow_packet(
    const uint8_t source_mac[6],
    const uint8_t *packet,
    size_t packet_length)
{
    if (!source_mac || !packet || packet_length == 0 ||
        packet_length > HUB_ESPNOW_MAX_PACKET_LENGTH || !s_espnow_queue) {
        increment_counter(&s_espnow_queue_drops);
        return false;
    }

    espnow_message_t message = {0};
    memcpy(message.source_mac, source_mac, sizeof(message.source_mac));
    message.length = (uint16_t)packet_length;
    memcpy(message.packet, packet, packet_length);
    if (xQueueSend(s_espnow_queue, &message, 0) != pdTRUE) {
        increment_counter(&s_espnow_queue_drops);
        return false;
    }
    return true;
}

static bool append_json(
    char *buffer,
    size_t capacity,
    size_t *offset,
    const char *format,
    ...)
{
    if (*offset >= capacity) return false;
    va_list arguments;
    va_start(arguments, format);
    int written = vsnprintf(
        buffer + *offset, capacity - *offset, format, arguments);
    va_end(arguments);
    if (written < 0 || (size_t)written >= capacity - *offset) return false;
    *offset += (size_t)written;
    return true;
}

static bool append_json_string(
    char *buffer,
    size_t capacity,
    size_t *offset,
    const char *value)
{
    if (!append_json(buffer, capacity, offset, "\"")) return false;
    for (const unsigned char *character = (const unsigned char *)value;
         *character;
         ++character) {
        if (*character == '"' || *character == '\\') {
            if (!append_json(
                    buffer, capacity, offset, "\\%c", (char)*character)) {
                return false;
            }
        } else if (*character < 32) {
            if (!append_json(
                    buffer, capacity, offset, "\\u%04X", *character)) {
                return false;
            }
        } else if (!append_json(
                       buffer, capacity, offset, "%c", (char)*character)) {
            return false;
        }
    }
    return append_json(buffer, capacity, offset, "\"");
}

static bool append_device_address(
    char *buffer,
    size_t capacity,
    size_t *offset,
    const hub_observed_device_t *device)
{
    return append_json(
        buffer, capacity, offset, "\"%02X:%02X:%02X:%02X:%02X:%02X\"",
        device->address[0], device->address[1], device->address[2],
        device->address[3], device->address[4], device->address[5]);
}

static bool append_mac_address(
    char *buffer,
    size_t capacity,
    size_t *offset,
    const uint8_t address[6])
{
    return append_json(
        buffer, capacity, offset, "\"%02X:%02X:%02X:%02X:%02X:%02X\"",
        address[0], address[1], address[2],
        address[3], address[4], address[5]);
}

static bool telemetry_configured(void)
{
    return strncmp(HOST_CSI_INGEST_URL, "https://", 8) == 0 &&
           strlen(HUB_NODE_TOKEN) >= 32 &&
           strstr(HUB_INGEST_ROOT_CA_PEM, "-----BEGIN CERTIFICATE-----") != NULL;
}

static bool encode_batch(
    char *buffer,
    size_t capacity,
    size_t *length,
    const csi_frame_t *frames,
    size_t frame_count,
    const espnow_message_t *sensor_messages,
    size_t sensor_count)
{
    size_t offset = 0;
    if (!append_json(
            buffer, capacity, &offset,
            "{\"gateway_node_id\":\"%s\",\"frames\":[",
            HUB_NODE_ID)) {
        return false;
    }

    for (size_t frame_index = 0; frame_index < frame_count; ++frame_index) {
        const csi_frame_t *frame = &frames[frame_index];
        if (!append_json(
                buffer, capacity, &offset,
                "%s{\"rx_node_id\":\"%s\",\"tx_mac\":\"%02X:%02X:%02X:%02X:%02X:%02X\","
                "\"timestamp_us\":%lld,\"rssi\":%d,\"noise_floor\":%d,\"variance\":%.3f,\"subcarriers\":[",
                frame_index ? "," : "",
                HUB_NODE_ID,
                frame->tx_mac[0], frame->tx_mac[1], frame->tx_mac[2],
                frame->tx_mac[3], frame->tx_mac[4], frame->tx_mac[5],
                (long long)frame->timestamp_us,
                frame->rssi, frame->noise_floor, frame->variance_score)) {
            return false;
        }

        for (int index = 0; index < CSI_SUBCARRIER_BINS; ++index) {
            if (!append_json(
                    buffer, capacity, &offset, "%s%.2f",
                    index ? "," : "", frame->amplitudes[index])) {
                return false;
            }
        }
        if (!append_json(buffer, capacity, &offset, "]}")) return false;
    }

    if (!append_json(
            buffer, capacity, &offset,
            "],\"capture_stats\":{\"boot_id\":\"%08lX\","
            "\"callbacks\":%lu,\"queue_drops\":%lu,\"rate_limited\":%lu,"
            "\"http_attempts\":%lu,\"http_failures\":%lu,"
            "\"http_accepted_frames\":%lu,\"espnow_queue_drops\":%lu},"
            "\"discovery\":{\"ble_devices\":[",
            (unsigned long)s_boot_id,
            (unsigned long)read_counter(&s_callbacks),
            (unsigned long)read_counter(&s_queue_drops),
            (unsigned long)read_counter(&s_rate_limited),
            (unsigned long)read_counter(&s_http_attempts),
            (unsigned long)read_counter(&s_http_failures),
            (unsigned long)read_counter(&s_http_accepted_frames),
            (unsigned long)read_counter(&s_espnow_queue_drops))) {
        return false;
    }

    hub_observed_device_t ble_devices[HUB_DISCOVERY_MAX_DEVICES] = {0};
    size_t ble_count = hub_bluetooth_copy_seen_devices(
        ble_devices, HUB_DISCOVERY_MAX_DEVICES);
    for (size_t index = 0; index < ble_count; ++index) {
        if (!append_json(
                buffer, capacity, &offset, "%s{\"address\":",
                index ? "," : "") ||
            !append_device_address(buffer, capacity, &offset, &ble_devices[index]) ||
            !append_json(buffer, capacity, &offset, ",\"name\":") ||
            !append_json_string(
                buffer, capacity, &offset, ble_devices[index].name) ||
            !append_json(
                buffer, capacity, &offset, ",\"rssi\":%d}",
                ble_devices[index].rssi)) {
            return false;
        }
    }

    hub_observed_device_t ap_clients[HUB_DISCOVERY_MAX_DEVICES] = {0};
    size_t ap_count = wifi_bridge_copy_ap_clients(
        ap_clients, HUB_DISCOVERY_MAX_DEVICES);
    if (!append_json(buffer, capacity, &offset, "],\"ap_clients\":[")) {
        return false;
    }
    for (size_t index = 0; index < ap_count; ++index) {
        if (!append_json(
                buffer, capacity, &offset, "%s{\"address\":",
                index ? "," : "") ||
            !append_device_address(buffer, capacity, &offset, &ap_clients[index]) ||
            !append_json(
                buffer, capacity, &offset, ",\"rssi\":%d}",
                ap_clients[index].rssi)) {
            return false;
        }
    }
    if (!append_json(
            buffer, capacity, &offset, "]},\"espnow_packets\":[")) {
        return false;
    }
    static const char hex[] = "0123456789abcdef";
    for (size_t message_index = 0;
         message_index < sensor_count;
         ++message_index) {
        const espnow_message_t *message = &sensor_messages[message_index];
        if (!append_json(
                buffer, capacity, &offset, "%s{\"source_mac\":",
                message_index ? "," : "") ||
            !append_mac_address(
                buffer, capacity, &offset, message->source_mac)) {
            return false;
        }
        if (!append_json(buffer, capacity, &offset, ",\"packet_hex\":\"")) {
            return false;
        }
        for (size_t byte = 0; byte < message->length; ++byte) {
            if (!append_json(
                    buffer, capacity, &offset, "%c%c",
                    hex[message->packet[byte] >> 4],
                    hex[message->packet[byte] & 0x0F])) {
                return false;
            }
        }
        if (!append_json(buffer, capacity, &offset, "\"}")) return false;
    }
    if (!append_json(buffer, capacity, &offset, "]}")) return false;
    *length = offset;
    return true;
}

static void IRAM_ATTR wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || info->len < CSI_SUBCARRIER_BINS * 2) {
        return;
    }
    increment_counter(&s_callbacks);

    csi_frame_t frame = {0};
    frame.timestamp_us = esp_timer_get_time();
    memcpy(frame.tx_mac, info->mac, 6);
    frame.rssi = info->rx_ctrl.rssi;
    frame.noise_floor = info->rx_ctrl.noise_floor;

    float diff_sum = 0.0f;
    const int8_t *iq = (const int8_t *)info->buf;
    for (int i = 0; i < CSI_SUBCARRIER_BINS; i++) {
        float imag = (float)iq[2 * i];
        float real = (float)iq[2 * i + 1];
        float mag = sqrtf(real * real + imag * imag);
        frame.amplitudes[i] = mag;
        float delta = fabsf(mag - s_prev_amps[i]);
        diff_sum += delta;
        s_prev_amps[i] = (s_prev_amps[i] * 0.85f) + (mag * 0.15f);
    }

    frame.variance_score = diff_sum / (float)CSI_SUBCARRIER_BINS;
    if (xQueueSendFromISR(s_csi_queue, &frame, NULL) != pdTRUE) {
        increment_counter(&s_queue_drops);
    }
}

static void csi_tx_task(void *arg)
{
    csi_frame_t frames[CSI_BATCH_SIZE];
    espnow_message_t sensor_messages[HUB_ESPNOW_BATCH_SIZE];
    char *json_buf = malloc(CSI_BATCH_JSON_CAPACITY);
    if (!json_buf) {
        ESP_LOGE(TAG, "Could not allocate telemetry batch buffer");
        vTaskDelete(NULL);
        return;
    }
    if (!telemetry_configured()) {
        ESP_LOGE(
            TAG,
            "Telemetry disabled: configure an HTTPS ingest URL, a 32+ character node token, and the dashboard CA certificate");
        while (1) {
            csi_frame_t discarded;
            xQueueReceive(s_csi_queue, &discarded, portMAX_DELAY);
        }
    }

    esp_http_client_config_t config = {
        .url = HOST_CSI_INGEST_URL,
        .method = HTTP_METHOD_POST,
        .timeout_ms = 1500,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
        .keep_alive_enable = true,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) {
        ESP_LOGE(TAG, "Could not initialize authenticated telemetry client");
        free(json_buf);
        vTaskDelete(NULL);
        return;
    }
    char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
    snprintf(authorization, sizeof(authorization), "Bearer %s", HUB_NODE_TOKEN);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_header(client, "Authorization", authorization);

    TickType_t min_interval = pdMS_TO_TICKS(1000 / CSI_SAMPLE_HZ);
    TickType_t last_sent = 0;

    while (1) {
        size_t frame_count = 0;
        size_t sensor_count = 0;
        csi_frame_t first_frame;
        if (xQueueReceive(
                s_csi_queue, &first_frame, pdMS_TO_TICKS(100)) == pdTRUE) {
            TickType_t now = xTaskGetTickCount();
            if ((now - last_sent) < min_interval) {
                increment_counter(&s_rate_limited);
            } else {
                last_sent = now;
                frames[frame_count++] = first_frame;
            }
        }

        while (frame_count < CSI_BATCH_SIZE) {
            csi_frame_t frame;
            if (xQueueReceive(
                    s_csi_queue, &frame, pdMS_TO_TICKS(40)) != pdTRUE) {
                break;
            }
            TickType_t now = xTaskGetTickCount();
            if ((now - last_sent) < min_interval) {
                increment_counter(&s_rate_limited);
                continue;
            }
            last_sent = now;
            frames[frame_count++] = frame;
        }
        while (sensor_count < HUB_ESPNOW_BATCH_SIZE &&
               xQueueReceive(
                   s_espnow_queue, &sensor_messages[sensor_count], 0) == pdTRUE) {
            ++sensor_count;
        }
        if (frame_count == 0 && sensor_count == 0) continue;

        bool encoded = false;
        size_t json_length = 0;
        for (int attempt = 0; attempt < 3; ++attempt) {
            increment_counter(&s_http_attempts);
            if (!encoded) {
                encoded = encode_batch(
                    json_buf, CSI_BATCH_JSON_CAPACITY, &json_length,
                    frames, frame_count, sensor_messages, sensor_count);
            }
            if (!encoded) {
                ESP_LOGE(TAG, "Telemetry batch exceeded its bounded buffer");
                break;
            }

            esp_http_client_set_post_field(client, json_buf, (int)json_length);
            esp_err_t result = esp_http_client_perform(client);
            if (result == ESP_OK &&
                esp_http_client_get_status_code(client) == 202) {
                __atomic_add_fetch(
                    &s_http_accepted_frames, (uint32_t)frame_count, __ATOMIC_RELAXED);
                break;
            }
            increment_counter(&s_http_failures);
            ESP_LOGW(TAG, "Telemetry batch attempt %d failed: %s, HTTP %d",
                     attempt + 1, esp_err_to_name(result),
                     esp_http_client_get_status_code(client));
            if (attempt < 2) {
                vTaskDelay(pdMS_TO_TICKS(100U << attempt));
            }
        }
    }
}

void csi_radar_init(void)
{
    s_boot_id = esp_random();
    s_csi_queue = xQueueCreate(32, sizeof(csi_frame_t));
    if (!s_csi_queue) {
        ESP_LOGE(TAG, "Could not allocate CSI frame queue");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_espnow_queue = xQueueCreate(
        HUB_ESPNOW_SENSOR_QUEUE_LENGTH, sizeof(espnow_message_t));
    if (!s_espnow_queue) {
        ESP_LOGE(TAG, "Could not allocate ESP-NOW sensor queue");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }

    wifi_csi_config_t csi_config = {
        .lltf_en = true,
        .htltf_en = true,
        .stbc_htltf2_en = true,
        .ltf_merge_en = true,
        .channel_filter_en = true,
        .manu_scale = false,
        .shift = false,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_config));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(wifi_csi_rx_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    xTaskCreatePinnedToCore(csi_tx_task, "csi_tx_task", 12288, NULL, 5, NULL, 1);
    ESP_LOGI(TAG, "Wi-Fi CSI capture active at %d Hz", CSI_SAMPLE_HZ);
}
