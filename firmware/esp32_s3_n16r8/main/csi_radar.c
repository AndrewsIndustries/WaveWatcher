#include <math.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_http_client.h"
#include "hub_config.h"

static const char *TAG = "CSI_RADAR";

typedef struct {
    int64_t timestamp_us;
    uint8_t tx_mac[6];
    int8_t rssi;
    int8_t noise_floor;
    float amplitudes[CSI_SUBCARRIER_BINS];
    float variance_score;
} csi_frame_t;

static QueueHandle_t s_csi_queue = NULL;
static float s_prev_amps[CSI_SUBCARRIER_BINS] = {0};

static void IRAM_ATTR wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || info->len < CSI_SUBCARRIER_BINS * 2) {
        return;
    }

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
    xQueueSendFromISR(s_csi_queue, &frame, NULL);
}

static void csi_tx_task(void *arg)
{
    csi_frame_t frame;
    char json_buf[1400];
    TickType_t min_interval = pdMS_TO_TICKS(1000 / CSI_SAMPLE_HZ);
    TickType_t last_sent = 0;

    while (1) {
        if (xQueueReceive(s_csi_queue, &frame, portMAX_DELAY) == pdTRUE) {
            TickType_t now = xTaskGetTickCount();
            if ((now - last_sent) < min_interval) {
                continue;
            }
            last_sent = now;

            int offset = snprintf(
                json_buf, sizeof(json_buf),
                "{\"rx_node_id\":\"%s\",\"tx_mac\":\"%02X:%02X:%02X:%02X:%02X:%02X\","
                "\"timestamp_us\":%lld,\"rssi\":%d,\"noise_floor\":%d,\"variance\":%.3f,\"subcarriers\":[",
                HUB_NODE_ID,
                frame.tx_mac[0], frame.tx_mac[1], frame.tx_mac[2],
                frame.tx_mac[3], frame.tx_mac[4], frame.tx_mac[5],
                (long long)frame.timestamp_us, frame.rssi, frame.noise_floor, frame.variance_score
            );

            for (int i = 0; i < CSI_SUBCARRIER_BINS && offset < (int)sizeof(json_buf) - 16; i++) {
                offset += snprintf(json_buf + offset, sizeof(json_buf) - offset, "%s%.2f",
                                   i == 0 ? "" : ",", frame.amplitudes[i]);
            }
            snprintf(json_buf + offset, sizeof(json_buf) - offset, "]}");

            esp_http_client_config_t cfg = {
                .url = HOST_CSI_INGEST_URL,
                .method = HTTP_METHOD_POST,
                .timeout_ms = 500,
            };
            esp_http_client_handle_t client = esp_http_client_init(&cfg);
            if (client) {
                esp_http_client_set_header(client, "Content-Type", "application/json");
                esp_http_client_set_post_field(client, json_buf, strlen(json_buf));
                esp_http_client_perform(client);
                esp_http_client_cleanup(client);
            }
        }
    }
}

void csi_radar_init(void)
{
    s_csi_queue = xQueueCreate(32, sizeof(csi_frame_t));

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

    xTaskCreatePinnedToCore(csi_tx_task, "csi_tx_task", 6144, NULL, 5, NULL, 1);
    ESP_LOGI(TAG, "Wi-Fi CSI capture active at %d Hz", CSI_SAMPLE_HZ);
}
