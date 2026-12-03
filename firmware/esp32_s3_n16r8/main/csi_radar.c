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
#include "esp_random.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_app_desc.h"
#include "hub_config.h"
#include "hub_discovery.h"
#include "hub_espnow_protocol.h"
#include "csi_radar.h"
#include "node_https.h"

#ifndef CSI_BATCH_SIZE
#define CSI_BATCH_SIZE 8
#endif

#ifndef CSI_RING_BUFFER_SIZE
#define CSI_RING_BUFFER_SIZE 256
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
    uint32_t sequence_number;
    uint32_t sync_seq;
    uint8_t tx_mac[6];
    int8_t rssi;
    int8_t noise_floor;
    float amplitudes[CSI_SUBCARRIER_BINS];
    float variance_score;
} csi_frame_t;

typedef struct {
    int64_t timestamp_us;
    uint8_t tx_mac[6];
    int8_t rssi;
    int8_t noise_floor;
    int8_t iq[CSI_SUBCARRIER_BINS * 2];
} csi_capture_t;

typedef struct {
    csi_capture_t frames[CSI_RING_BUFFER_SIZE];
    volatile uint32_t write_index;
    volatile uint32_t read_index;
    portMUX_TYPE spinlock;
} csi_ring_buffer_t;

typedef struct {
    uint8_t source_mac[6];
    uint16_t length;
    uint8_t packet[HUB_ESPNOW_MAX_PACKET_LENGTH];
} espnow_message_t;

static QueueHandle_t s_espnow_queue = NULL;
static float s_prev_amps[CSI_SUBCARRIER_BINS] = {0};
static csi_ring_buffer_t s_csi_ring;
static volatile uint32_t s_sequence_number;
static volatile uint32_t s_sync_sequence;
static volatile uint32_t s_callbacks;
static volatile uint32_t s_queue_drops;
static volatile uint32_t s_rate_limited;
static volatile uint32_t s_http_attempts;
static volatile uint32_t s_http_failures;
static volatile uint32_t s_http_accepted_frames;
static volatile uint32_t s_espnow_queue_drops;
static uint32_t s_boot_id;
static volatile bool s_ftm_active;

static inline void IRAM_ATTR increment_counter(volatile uint32_t *counter)
{
    __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
}

static uint32_t read_counter(volatile uint32_t *counter)
{
    return __atomic_load_n(counter, __ATOMIC_RELAXED);
}

uint32_t csi_radar_sync_sequence(void)
{
    return __atomic_load_n(&s_sync_sequence, __ATOMIC_RELAXED);
}

bool csi_radar_handle_sync_beacon(
    const uint8_t *packet,
    size_t packet_length)
{
    if (!packet || packet_length != sizeof(hub_sync_beacon_t)) {
        return false;
    }

    hub_sync_beacon_t beacon;
    memcpy(&beacon, packet, sizeof(beacon));
    if (memcmp(beacon.magic, HUB_SYNC_BEACON_MAGIC,
               sizeof(beacon.magic)) != 0) {
        return false;
    }
    if (beacon.sync_seq == 0) {
        return true;
    }
    __atomic_store_n(
        &s_sync_sequence, beacon.sync_seq, __ATOMIC_RELAXED);
    return true;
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
    const esp_app_desc_t *app_desc = esp_app_get_description();
    const char *firmware_version = app_desc ? app_desc->version : "unknown";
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
                "\"sequence_number\":%lu,\"sync_seq\":%lu,"
                "\"timestamp_us\":%lld,\"rssi\":%d,\"noise_floor\":%d,\"variance\":%.3f,\"subcarriers\":[",
                frame_index ? "," : "",
                HUB_NODE_ID,
                frame->tx_mac[0], frame->tx_mac[1], frame->tx_mac[2],
                frame->tx_mac[3], frame->tx_mac[4], frame->tx_mac[5],
                (unsigned long)frame->sequence_number,
                (unsigned long)frame->sync_seq,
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
            "\"firmware_version\":\"%s\","
            "\"callbacks\":%lu,\"queue_drops\":%lu,\"rate_limited\":%lu,"
            "\"http_attempts\":%lu,\"http_failures\":%lu,"
            "\"http_accepted_frames\":%lu,\"espnow_queue_drops\":%lu,"
            "\"free_heap\":%lu,\"free_internal_heap\":%lu},"
            "\"discovery\":{\"ble_devices\":[",
            (unsigned long)s_boot_id,
            firmware_version,
            (unsigned long)read_counter(&s_callbacks),
            (unsigned long)read_counter(&s_queue_drops),
            (unsigned long)read_counter(&s_rate_limited),
            (unsigned long)read_counter(&s_http_attempts),
            (unsigned long)read_counter(&s_http_failures),
            (unsigned long)read_counter(&s_http_accepted_frames),
            (unsigned long)read_counter(&s_espnow_queue_drops),
            (unsigned long)esp_get_free_heap_size(),
            (unsigned long)heap_caps_get_free_size(MALLOC_CAP_INTERNAL))) {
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
    if (__atomic_load_n(&s_ftm_active, __ATOMIC_RELAXED)) return;
    if (!info || !info->buf || info->len < CSI_SUBCARRIER_BINS * 2) {
        return;
    }
    increment_counter(&s_callbacks);

    csi_ring_buffer_t *ring = &s_csi_ring;
    portENTER_CRITICAL_ISR(&ring->spinlock);
    uint32_t next_index =
        (ring->write_index + 1U) % CSI_RING_BUFFER_SIZE;
    if (next_index == ring->read_index) {
        ring->read_index =
            (ring->read_index + 1U) % CSI_RING_BUFFER_SIZE;
        increment_counter(&s_queue_drops);
    }

    csi_capture_t *capture = &ring->frames[ring->write_index];
    capture->timestamp_us = esp_timer_get_time();
    memcpy(capture->tx_mac, info->mac, 6);
    capture->rssi = info->rx_ctrl.rssi;
    capture->noise_floor = info->rx_ctrl.noise_floor;
    memcpy(capture->iq, info->buf, CSI_SUBCARRIER_BINS * 2);
    ring->write_index = next_index;
    portEXIT_CRITICAL_ISR(&ring->spinlock);
}

static bool pop_csi_capture(csi_capture_t *capture)
{
    csi_ring_buffer_t *ring = &s_csi_ring;
    portENTER_CRITICAL(&ring->spinlock);
    if (ring->read_index == ring->write_index) {
        portEXIT_CRITICAL(&ring->spinlock);
        return false;
    }

    memcpy(capture, &ring->frames[ring->read_index], sizeof(*capture));
    ring->read_index =
        (ring->read_index + 1U) % CSI_RING_BUFFER_SIZE;
    portEXIT_CRITICAL(&ring->spinlock);
    return true;
}

void csi_radar_pause(void)
{
    __atomic_store_n(&s_ftm_active, true, __ATOMIC_RELAXED);
}

void csi_radar_resume(void)
{
    __atomic_store_n(&s_ftm_active, false, __ATOMIC_RELAXED);
}

static csi_frame_t process_csi_capture(const csi_capture_t *capture)
{
    csi_frame_t frame = {0};
    frame.timestamp_us = capture->timestamp_us;
    frame.sequence_number =
        __atomic_add_fetch(&s_sequence_number, 1U, __ATOMIC_RELAXED);
    frame.sync_seq = csi_radar_sync_sequence();
    memcpy(frame.tx_mac, capture->tx_mac, sizeof(frame.tx_mac));
    frame.rssi = capture->rssi;
    frame.noise_floor = capture->noise_floor;

    float diff_sum = 0.0f;
    for (int i = 0; i < CSI_SUBCARRIER_BINS; ++i) {
        float imag = (float)capture->iq[2 * i];
        float real = (float)capture->iq[2 * i + 1];
        float magnitude = sqrtf(real * real + imag * imag);
        frame.amplitudes[i] = magnitude;
        float delta = fabsf(magnitude - s_prev_amps[i]);
        diff_sum += delta;
        s_prev_amps[i] =
            (s_prev_amps[i] * 0.85f) + (magnitude * 0.15f);
    }
    frame.variance_score =
        diff_sum / (float)CSI_SUBCARRIER_BINS;
    return frame;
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
            csi_capture_t discarded;
            if (!pop_csi_capture(&discarded)) {
                vTaskDelay(pdMS_TO_TICKS(10));
            }
        }
    }

    esp_http_client_config_t config = {
        .url = HOST_CSI_INGEST_URL,
        .method = HTTP_METHOD_POST,
        .timeout_ms = 10000,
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

    while (1) {
        size_t frame_count = 0;
        size_t sensor_count = 0;
        csi_capture_t capture;
        while (frame_count < CSI_BATCH_SIZE &&
               pop_csi_capture(&capture)) {
            frames[frame_count++] = process_csi_capture(&capture);
        }
        if (frame_count == 0) {
            sensor_count = 0;
            while (sensor_count < HUB_ESPNOW_BATCH_SIZE &&
                   xQueueReceive(
                       s_espnow_queue,
                       &sensor_messages[sensor_count],
                       0) == pdTRUE) {
                ++sensor_count;
            }
            if (sensor_count == 0) {
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }
        } else {
            while (sensor_count < HUB_ESPNOW_BATCH_SIZE &&
                   xQueueReceive(
                       s_espnow_queue,
                       &sensor_messages[sensor_count],
                       0) == pdTRUE) {
                ++sensor_count;
            }
        }
        if (frame_count == 0 && sensor_count == 0) continue;

        bool encoded = false;
        size_t json_length = 0;
        bool batch_failed = true;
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
            node_https_lock();
            esp_err_t result = esp_http_client_perform(client);
            node_https_unlock();
            if (result == ESP_OK &&
                esp_http_client_get_status_code(client) == 202) {
                __atomic_add_fetch(
                    &s_http_accepted_frames, (uint32_t)frame_count, __ATOMIC_RELAXED);
                batch_failed = false;
                break;
            }
            if (attempt == 2) {
                increment_counter(&s_http_failures);
            }
            ESP_LOGW(TAG, "Telemetry batch attempt %d failed: %s, HTTP %d",
                     attempt + 1, esp_err_to_name(result),
                     esp_http_client_get_status_code(client));
            esp_err_t close_result = esp_http_client_close(client);
            if (close_result != ESP_OK) {
                ESP_LOGW(TAG, "Could not close telemetry connection: %s",
                         esp_err_to_name(close_result));
            }
            if (attempt < 2) {
                uint32_t jitter_ms = esp_random() % 100U;
                vTaskDelay(pdMS_TO_TICKS((100U << attempt) + jitter_ms));
            } else {
                vTaskDelay(pdMS_TO_TICKS(1000));
            }
        }
        if (batch_failed) {
            // Recreate the HTTP/TLS handle after an exhausted retry set.
            esp_http_client_cleanup(client);
            client = esp_http_client_init(&config);
            if (client) {
                esp_http_client_set_header(client, "Content-Type", "application/json");
                esp_http_client_set_header(client, "Authorization", authorization);
            } else {
                ESP_LOGE(TAG, "Could not recreate authenticated telemetry client");
                break;
            }
        }
    }
}

void csi_radar_init(void)
{
    s_boot_id = esp_random();
    memset(&s_csi_ring, 0, sizeof(s_csi_ring));
    portMUX_INITIALIZE(&s_csi_ring.spinlock);
    s_sequence_number = 0;
    s_sync_sequence = 0;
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
