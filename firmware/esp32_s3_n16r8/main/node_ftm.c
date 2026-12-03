#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#include "cJSON.h"
#include "esp_err.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "csi_radar.h"
#include "hub_config.h"
#include "node_ftm.h"
#include "node_https.h"

#ifndef HUB_NODE_TOKEN
#define HUB_NODE_TOKEN ""
#endif

#ifndef HUB_INGEST_ROOT_CA_PEM
#define HUB_INGEST_ROOT_CA_PEM ""
#endif

static const char *TAG = "NODE_FTM";
static bool s_ftm_active;
static char s_ftm_responder_id[33];
static bool s_ftm_node_registered;

static bool make_endpoint_url(const char *endpoint, char *url, size_t capacity)
{
    const char *marker = strstr(HOST_CSI_INGEST_URL, "/api/ingest/csi");
    if (!marker || strncmp(HOST_CSI_INGEST_URL, "https://", 8) != 0) return false;
    size_t prefix_length = (size_t)(marker - HOST_CSI_INGEST_URL);
    int written = snprintf(url, capacity, "%.*s%s",
                           (int)prefix_length, HOST_CSI_INGEST_URL, endpoint);
    return written > 0 && (size_t)written < capacity;
}

static bool is_mac(const char *value)
{
    if (!value || strlen(value) != 17) return false;
    for (size_t i = 0; i < 17; ++i) {
        if (i % 3 == 2) {
            if (value[i] != ':') return false;
        } else if (!((value[i] >= '0' && value[i] <= '9') ||
                     (value[i] >= 'A' && value[i] <= 'F') ||
                     (value[i] >= 'a' && value[i] <= 'f'))) {
            return false;
        }
    }
    return true;
}

static bool parse_mac(const char *value, uint8_t mac[6])
{
    if (!is_mac(value)) return false;
    for (size_t i = 0; i < 6; ++i) {
        unsigned byte = 0;
        if (sscanf(value + i * 3, "%2x", &byte) != 1) return false;
        mac[i] = (uint8_t)byte;
    }
    return true;
}

static bool post_ftm_report(
    const char *initiator_id,
    const char *responder_id,
    const char *responder_mac,
    double distance_m,
    double std_dev_m,
    uint32_t rtt_est,
    uint32_t sample_count,
    uint8_t channel)
{
    char url[384];
    if (!make_endpoint_url("/api/spatial/ftm-report", url, sizeof(url))) return false;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "initiator_id", initiator_id);
    cJSON_AddStringToObject(root, "responder_id", responder_id);
    cJSON_AddStringToObject(root, "responder_mac", responder_mac);
    cJSON_AddNumberToObject(root, "distance_m", distance_m);
    cJSON_AddNumberToObject(root, "std_dev_m", std_dev_m);
    cJSON_AddNumberToObject(root, "rtt_ns", rtt_est);
    cJSON_AddNumberToObject(root, "sample_count", sample_count);
    cJSON_AddNumberToObject(root, "channel", channel);
    char *body = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!body) return false;

    esp_http_client_config_t config = {
        .url = url,
        .method = HTTP_METHOD_POST,
        .timeout_ms = 5000,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) {
        cJSON_free(body);
        return false;
    }
    char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
    snprintf(authorization, sizeof(authorization), "Bearer %s", HUB_NODE_TOKEN);
    esp_http_client_set_header(client, "Authorization", authorization);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_post_field(client, body, (int)strlen(body));
    node_https_lock();
    esp_err_t result = esp_http_client_perform(client);
    int status = esp_http_client_get_status_code(client);
    node_https_unlock();
    esp_http_client_cleanup(client);
    cJSON_free(body);
    return result == ESP_OK && status == 202;
}

static void ftm_event_handler(void *arg, esp_event_base_t base,
                              int32_t event_id, void *event_data)
{
    if (base != WIFI_EVENT || event_id != WIFI_EVENT_FTM_REPORT) return;
    wifi_event_ftm_report_t *event = event_data;
    if (!event) return;
    s_ftm_active = false;
    csi_radar_resume();

    if (event->status != FTM_STATUS_SUCCESS || event->dist_est == 0 ||
        event->ftm_report_num_entries == 0) {
        ESP_LOGW(TAG, "FTM report failed or contained no valid distance");
        return;
    }

    uint8_t count = event->ftm_report_num_entries;
    wifi_ftm_report_entry_t *entries = calloc(count, sizeof(wifi_ftm_report_entry_t));
    if (!entries) return;
    if (esp_wifi_ftm_get_report(entries, count) != ESP_OK) {
        free(entries);
        return;
    }

    uint32_t valid_rtt[count];
    size_t valid_count = 0;
    for (size_t i = 0; i < count; ++i) {
        if (entries[i].rtt != 0) valid_rtt[valid_count++] = entries[i].rtt;
    }
    free(entries);
    if (valid_count < 3) return;

    for (size_t i = 0; i < valid_count; ++i) {
        for (size_t j = i + 1; j < valid_count; ++j) {
            if (valid_rtt[j] < valid_rtt[i]) {
                uint32_t tmp = valid_rtt[i];
                valid_rtt[i] = valid_rtt[j];
                valid_rtt[j] = tmp;
            }
        }
    }
    size_t trim = valid_count / 10;
    if (trim == 0 && valid_count >= 8) trim = 1;
    size_t start = trim;
    size_t end = valid_count - trim;
    if (end <= start) start = 0, end = valid_count;
    uint64_t sum = 0;
    for (size_t i = start; i < end; ++i) sum += valid_rtt[i];
    uint32_t mean_rtt = (uint32_t)(sum / (end - start));
    uint32_t median_rtt = valid_rtt[start + (end - start) / 2];

    uint64_t sq_sum = 0;
    for (size_t i = start; i < end; ++i) {
        int64_t delta = (int64_t)valid_rtt[i] - (int64_t)median_rtt;
        sq_sum += (uint64_t)(delta * delta);
    }
    double std_dev_ns = 0;
    if (end > start) {
        std_dev_ns = sqrt((double)sq_sum / (double)(end - start));
    }
    double distance_m = event->dist_est / 100.0;
    double std_dev_m = std_dev_ns / 1e9 * 0.5;

    char responder_mac[18];
    snprintf(responder_mac, sizeof(responder_mac), "%02x:%02x:%02x:%02x:%02x:%02x",
             event->peer_mac[0], event->peer_mac[1], event->peer_mac[2],
             event->peer_mac[3], event->peer_mac[4], event->peer_mac[5]);

    post_ftm_report(HUB_NODE_ID,
                    s_ftm_responder_id[0] ? s_ftm_responder_id : "ftm-responder",
                    responder_mac,
                    distance_m, std_dev_m, mean_rtt,
                    (uint32_t)(end - start), 6);
}

static bool post_ftm_node_macs(void)
{
    uint8_t ap_mac[6] = {0};
    uint8_t sta_mac[6] = {0};
    uint8_t primary = 0;
    wifi_second_chan_t secondary = WIFI_SECOND_CHAN_NONE;
    if (esp_wifi_get_mac(WIFI_IF_AP, ap_mac) != ESP_OK ||
        esp_wifi_get_mac(WIFI_IF_STA, sta_mac) != ESP_OK ||
        esp_wifi_get_channel(&primary, &secondary) != ESP_OK) {
        return false;
    }
    char ap_mac_text[18];
    char sta_mac_text[18];
    snprintf(ap_mac_text, sizeof(ap_mac_text), "%02x:%02x:%02x:%02x:%02x:%02x",
             ap_mac[0], ap_mac[1], ap_mac[2], ap_mac[3], ap_mac[4], ap_mac[5]);
    snprintf(sta_mac_text, sizeof(sta_mac_text), "%02x:%02x:%02x:%02x:%02x:%02x",
             sta_mac[0], sta_mac[1], sta_mac[2], sta_mac[3], sta_mac[4], sta_mac[5]);

    char url[384];
    if (!make_endpoint_url("/api/spatial/ftm-node", url, sizeof(url))) return false;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "node_id", HUB_NODE_ID);
    cJSON_AddStringToObject(root, "ap_mac", ap_mac_text);
    cJSON_AddStringToObject(root, "sta_mac", sta_mac_text);
    cJSON_AddNumberToObject(root, "channel", primary);
    char *body = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!body) return false;
    esp_http_client_config_t config = {
        .url = url,
        .method = HTTP_METHOD_POST,
        .timeout_ms = 5000,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) {
        cJSON_free(body);
        return false;
    }
    char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
    snprintf(authorization, sizeof(authorization), "Bearer %s", HUB_NODE_TOKEN);
    esp_http_client_set_header(client, "Authorization", authorization);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_post_field(client, body, (int)strlen(body));
    node_https_lock();
    esp_err_t result = esp_http_client_perform(client);
    int status = esp_http_client_get_status_code(client);
    node_https_unlock();
    esp_http_client_cleanup(client);
    cJSON_free(body);
    return result == ESP_OK && status == 202;
}

static void ftm_task(void *arg)
{
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(2000));
        if (!s_ftm_node_registered) {
            s_ftm_node_registered = post_ftm_node_macs();
        }
        char url[384];
        if (!make_endpoint_url(
                "/api/spatial/ftm-sweep/node?node_id=", url, sizeof(url))) {
            continue;
        }
        char endpoint[384];
        int endpoint_length = snprintf(
            endpoint,
            sizeof(endpoint),
            "%.*s%s",
            (int)strlen(url),
            url,
            HUB_NODE_ID);
        if (endpoint_length <= 0 ||
            (size_t)endpoint_length >= sizeof(endpoint)) {
            continue;
        }
        esp_http_client_config_t config = {
            .url = endpoint,
            .timeout_ms = 3000,
            .cert_pem = HUB_INGEST_ROOT_CA_PEM,
        };
        esp_http_client_handle_t client = esp_http_client_init(&config);
        if (!client) continue;
        char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
        snprintf(authorization, sizeof(authorization), "Bearer %s", HUB_NODE_TOKEN);
        esp_http_client_set_header(client, "Authorization", authorization);
        node_https_lock();
        esp_err_t result = esp_http_client_perform(client);
        int status = esp_http_client_get_status_code(client);
        node_https_unlock();
        if (result == ESP_OK && status == 200) {
            int length = esp_http_client_fetch_headers(client);
            if (length > 0) {
                char *body = calloc(1, length + 1);
                if (body) {
                    esp_http_client_read(client, body, length);
                    cJSON *root = cJSON_Parse(body);
                    cJSON *target = cJSON_GetObjectItem(root, "target_mac");
                    cJSON *channel = cJSON_GetObjectItem(root, "channel");
                    cJSON *initiator = cJSON_GetObjectItem(root, "initiator");
                    cJSON *responder = cJSON_GetObjectItem(root, "responder_id");
                    if (cJSON_IsString(responder)) {
                        snprintf(s_ftm_responder_id, sizeof(s_ftm_responder_id),
                                 "%s", responder->valuestring);
                    }
                    if (cJSON_IsTrue(initiator) &&
                        cJSON_IsString(target) && cJSON_IsNumber(channel)) {
                        uint8_t mac[6];
                        if (parse_mac(target->valuestring, mac)) {
                            wifi_ftm_initiator_cfg_t ftm_cfg = {
                                .channel = (uint8_t)channel->valuedouble,
                                .frm_count = 32,
                                .burst_period = 2,
                            };
                            memcpy(ftm_cfg.resp_mac, mac, 6);
                            s_ftm_active = true;
                            csi_radar_pause();
                            esp_wifi_ftm_initiate_session(&ftm_cfg);
                        }
                    }
                    cJSON_Delete(root);
                    free(body);
                }
            }
        }
        esp_http_client_cleanup(client);
    }
}

void node_ftm_init(void)
{
    if (strlen(HUB_NODE_TOKEN) < 32 ||
        strstr(HUB_INGEST_ROOT_CA_PEM, "-----BEGIN CERTIFICATE-----") == NULL) return;
    esp_event_handler_instance_register(WIFI_EVENT, WIFI_EVENT_FTM_REPORT,
                                        ftm_event_handler, NULL, NULL);
    xTaskCreate(ftm_task, "node_ftm", 8192, NULL, 4, NULL);
}
