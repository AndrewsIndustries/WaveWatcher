#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "hub_config.h"
#include "hub_espnow_protocol.h"
#include "node_https.h"
#include "network_calibration.h"
#include "psa/crypto.h"

#ifndef HUB_NODE_TOKEN
#define HUB_NODE_TOKEN ""
#endif

#ifndef HUB_INGEST_ROOT_CA_PEM
#define HUB_INGEST_ROOT_CA_PEM ""
#endif

#define CALIBRATION_MAGIC "WWC1"
#define CALIBRATION_VERSION 1
#define CALIBRATION_PROBE 1
#define CALIBRATION_ACK 2
#define CALIBRATION_SESSION_ID_LENGTH 16
#define CALIBRATION_KEY_LENGTH 32
#define CALIBRATION_KEY_HEX_LENGTH (CALIBRATION_KEY_LENGTH * 2)
#define CALIBRATION_MAX_PARTICIPANTS 16
#define CALIBRATION_RX_QUEUE_LENGTH 32
#define CALIBRATION_SENT_HISTORY 128
#define CALIBRATION_HTTP_RESPONSE_SIZE 4096
#define CALIBRATION_HTTP_TIMEOUT_MS 2500
#define CALIBRATION_DEFAULT_PROBE_INTERVAL_MS 250
#define CALIBRATION_CONTROL_POLL_MS 2000
#define CALIBRATION_RETRY_MS 5000
#define CALIBRATION_PROBE_INTERVAL_MIN_MS 100
#define CALIBRATION_PROBE_INTERVAL_MAX_MS 1000

static const char *TAG = "NODE_CALIBRATION";
static const uint8_t s_broadcast_address[6] = {
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff
};

#pragma pack(push, 1)
typedef struct {
    uint8_t magic[4];
    uint8_t version;
    uint8_t kind;
    uint8_t node_id_length;
    uint8_t reserved;
    char session_id[CALIBRATION_SESSION_ID_LENGTH];
    char node_id[HUB_ESPNOW_NODE_ID_LENGTH];
    uint32_t sequence;
    uint8_t signature[HUB_ESPNOW_SIGNATURE_LENGTH];
} calibration_packet_t;
#pragma pack(pop)

typedef struct {
    uint8_t source_mac[6];
    int8_t rssi;
    calibration_packet_t packet;
} calibration_rx_message_t;

typedef struct {
    bool valid;
    bool active;
    bool report_pending;
    char session_id[CALIBRATION_SESSION_ID_LENGTH + 1];
    uint8_t session_key[CALIBRATION_KEY_LENGTH];
    char participants[CALIBRATION_MAX_PARTICIPANTS]
                     [HUB_ESPNOW_NODE_ID_LENGTH + 1];
    uint8_t participant_count;
    int64_t ends_at_us;
    uint16_t probe_interval_ms;
} calibration_session_t;

typedef struct {
    char node_id[HUB_ESPNOW_NODE_ID_LENGTH + 1];
    uint32_t probes_received;
    int32_t probe_rssi_sum;
    uint32_t probe_rssi_samples;
    uint32_t acks_sent;
    uint32_t acks_received;
    int32_t ack_rssi_sum;
    uint32_t ack_rssi_samples;
    uint32_t rtt_samples;
    uint64_t rtt_total_us;
} calibration_peer_stats_t;

typedef struct {
    uint32_t sequence;
    int64_t sent_at_us;
} sent_probe_t;

typedef struct {
    char data[CALIBRATION_HTTP_RESPONSE_SIZE];
    size_t length;
    bool overflow;
} calibration_http_response_t;

static QueueHandle_t s_rx_queue;
static portMUX_TYPE s_session_lock = portMUX_INITIALIZER_UNLOCKED;
static portMUX_TYPE s_stats_lock = portMUX_INITIALIZER_UNLOCKED;
static calibration_session_t s_session;
static calibration_peer_stats_t s_peer_stats[CALIBRATION_MAX_PARTICIPANTS];
static uint32_t s_probes_sent;
static sent_probe_t s_sent_probes[CALIBRATION_SENT_HISTORY];
static size_t s_sent_probe_cursor;
static char s_completed_session_id[CALIBRATION_SESSION_ID_LENGTH + 1];
static uint32_t s_sequence;
static bool s_crypto_ready;

static bool is_hex_string(const char *value, size_t expected_length)
{
    if (!value || strlen(value) != expected_length) return false;
    for (size_t index = 0; index < expected_length; ++index) {
        char character = value[index];
        if (!((character >= '0' && character <= '9') ||
              (character >= 'a' && character <= 'f'))) {
            return false;
        }
    }
    return true;
}

static bool decode_hex(
    const char *source,
    size_t source_length,
    uint8_t *destination,
    size_t destination_length)
{
    if (!source || source_length != destination_length * 2) return false;
    for (size_t index = 0; index < destination_length; ++index) {
        unsigned value = 0;
        if (sscanf(source + index * 2, "%2x", &value) != 1) return false;
        destination[index] = (uint8_t)value;
    }
    return true;
}

static bool sign_packet(
    calibration_packet_t *packet,
    const uint8_t key[CALIBRATION_KEY_LENGTH])
{
    if (!s_crypto_ready) return false;

    uint8_t signature[CALIBRATION_KEY_LENGTH];
    psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attributes, PSA_KEY_TYPE_HMAC);
    psa_set_key_bits(&attributes, CALIBRATION_KEY_LENGTH * 8);
    psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_SIGN_MESSAGE);
    psa_set_key_algorithm(&attributes, PSA_ALG_HMAC(PSA_ALG_SHA_256));

    psa_key_id_t key_id = 0;
    psa_status_t result = psa_import_key(
        &attributes,
        key,
        CALIBRATION_KEY_LENGTH,
        &key_id);
    psa_reset_key_attributes(&attributes);
    if (result != PSA_SUCCESS) return false;

    size_t signature_length = 0;
    result = psa_mac_compute(
        key_id,
        PSA_ALG_HMAC(PSA_ALG_SHA_256),
        (const uint8_t *)packet,
        offsetof(calibration_packet_t, signature),
        signature,
        sizeof(signature),
        &signature_length);
    psa_status_t destroy_result = psa_destroy_key(key_id);
    if (result != PSA_SUCCESS ||
        destroy_result != PSA_SUCCESS ||
        signature_length != sizeof(signature)) {
        return false;
    }
    memcpy(packet->signature, signature, HUB_ESPNOW_SIGNATURE_LENGTH);
    return true;
}

static bool verify_packet(
    const calibration_packet_t *packet,
    const uint8_t key[CALIBRATION_KEY_LENGTH])
{
    calibration_packet_t expected = *packet;
    if (!sign_packet(&expected, key)) return false;
    uint8_t difference = 0;
    for (size_t index = 0; index < HUB_ESPNOW_SIGNATURE_LENGTH; ++index) {
        difference |= expected.signature[index] ^ packet->signature[index];
    }
    return difference == 0;
}

static bool make_endpoint_url(
    const char *endpoint,
    char *url,
    size_t capacity)
{
    const char *marker = strstr(HOST_CSI_INGEST_URL, "/api/ingest/csi");
    if (!marker) return false;
    size_t prefix_length = (size_t)(marker - HOST_CSI_INGEST_URL);
    int length = snprintf(
        url,
        capacity,
        "%.*s%s",
        (int)prefix_length,
        HOST_CSI_INGEST_URL,
        endpoint);
    return length > 0 && (size_t)length < capacity;
}

static esp_err_t collect_http_response(esp_http_client_event_t *event)
{
    calibration_http_response_t *response = event->user_data;
    if (!response || event->event_id != HTTP_EVENT_ON_DATA || event->data_len <= 0) {
        return ESP_OK;
    }
    size_t data_length = (size_t)event->data_len;
    if (response->length + data_length >= sizeof(response->data)) {
        response->overflow = true;
        return ESP_FAIL;
    }
    memcpy(response->data + response->length, event->data, data_length);
    response->length += data_length;
    response->data[response->length] = '\0';
    return ESP_OK;
}

static esp_err_t perform_http_request(
    const char *endpoint,
    esp_http_client_method_t method,
    const char *body,
    calibration_http_response_t *response,
    int *status_code)
{
    char url[256];
    if (!make_endpoint_url(endpoint, url, sizeof(url))) {
        return ESP_ERR_INVALID_ARG;
    }
    if (strncmp(HOST_CSI_INGEST_URL, "https://", 8) != 0 ||
        strlen(HUB_NODE_TOKEN) < 32 ||
        strstr(HUB_INGEST_ROOT_CA_PEM, "-----BEGIN CERTIFICATE-----") == NULL) {
        return ESP_ERR_INVALID_STATE;
    }

    esp_http_client_config_t config = {
        .url = url,
        .method = method,
        .timeout_ms = CALIBRATION_HTTP_TIMEOUT_MS,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
        .event_handler = collect_http_response,
        .user_data = response,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) return ESP_ERR_NO_MEM;

    char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
    snprintf(authorization, sizeof(authorization), "Bearer %s", HUB_NODE_TOKEN);
    esp_http_client_set_header(client, "Authorization", authorization);
    esp_http_client_set_header(client, "Accept", "application/json");
    if (body) {
        esp_http_client_set_header(client, "Content-Type", "application/json");
        esp_http_client_set_post_field(client, body, (int)strlen(body));
    }

    node_https_lock();
    esp_err_t result = esp_http_client_perform(client);
    node_https_unlock();
    if (result == ESP_OK && status_code) {
        *status_code = esp_http_client_get_status_code(client);
    }
    if (response && response->overflow) result = ESP_ERR_INVALID_SIZE;
    esp_http_client_cleanup(client);
    return result;
}

static bool add_peer_if_missing(const uint8_t address[6])
{
    if (esp_now_is_peer_exist(address)) return true;
    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, address, sizeof(peer.peer_addr));
    peer.channel = 0;
    peer.ifidx = WIFI_IF_STA;
    peer.encrypt = false;
    esp_err_t result = esp_now_add_peer(&peer);
    return result == ESP_OK || result == ESP_ERR_ESPNOW_EXIST;
}

static int participant_index(
    const calibration_session_t *session,
    const char *node_id)
{
    for (uint8_t index = 0; index < session->participant_count; ++index) {
        if (strcmp(session->participants[index], node_id) == 0) {
            return (int)index;
        }
    }
    return -1;
}

static void reset_measurements(const calibration_session_t *session)
{
    portENTER_CRITICAL(&s_stats_lock);
    memset(s_peer_stats, 0, sizeof(s_peer_stats));
    s_probes_sent = 0;
    s_sequence = 0;
    memset(s_sent_probes, 0, sizeof(s_sent_probes));
    s_sent_probe_cursor = 0;
    for (uint8_t index = 0; index < session->participant_count; ++index) {
        if (strcmp(session->participants[index], HUB_NODE_ID) != 0) {
            strlcpy(
                s_peer_stats[index].node_id,
                session->participants[index],
                sizeof(s_peer_stats[index].node_id));
        }
    }
    portEXIT_CRITICAL(&s_stats_lock);
}

static bool parse_command(const char *body)
{
    cJSON *root = cJSON_Parse(body);
    if (!root) return false;
    const cJSON *session_id = cJSON_GetObjectItemCaseSensitive(root, "session_id");
    const cJSON *session_key = cJSON_GetObjectItemCaseSensitive(root, "session_key");
    const cJSON *participants = cJSON_GetObjectItemCaseSensitive(root, "participants");
    const cJSON *remaining_ms = cJSON_GetObjectItemCaseSensitive(root, "remaining_ms");
    const cJSON *probe_interval_ms =
        cJSON_GetObjectItemCaseSensitive(root, "probe_interval_ms");

    bool valid = cJSON_IsString(session_id) &&
        is_hex_string(session_id->valuestring, CALIBRATION_SESSION_ID_LENGTH) &&
        cJSON_IsString(session_key) &&
        is_hex_string(session_key->valuestring, CALIBRATION_KEY_HEX_LENGTH) &&
        cJSON_IsArray(participants) &&
        cJSON_GetArraySize(participants) >= 2 &&
        cJSON_GetArraySize(participants) <= CALIBRATION_MAX_PARTICIPANTS &&
        cJSON_IsNumber(remaining_ms) && remaining_ms->valuedouble >= 0 &&
        remaining_ms->valuedouble <= 30000;
    if (!valid) {
        cJSON_Delete(root);
        return false;
    }

    calibration_session_t parsed = {0};
    strlcpy(parsed.session_id, session_id->valuestring, sizeof(parsed.session_id));
    if (!decode_hex(
            session_key->valuestring,
            strlen(session_key->valuestring),
            parsed.session_key,
            sizeof(parsed.session_key))) {
        cJSON_Delete(root);
        return false;
    }
    bool self_is_participant = false;
    const cJSON *participant = NULL;
    cJSON_ArrayForEach(participant, participants) {
        if (!cJSON_IsString(participant) || !participant->valuestring) {
            cJSON_Delete(root);
            return false;
        }
        size_t length = strlen(participant->valuestring);
        if (length == 0 || length > HUB_ESPNOW_NODE_ID_LENGTH ||
            parsed.participant_count >= CALIBRATION_MAX_PARTICIPANTS ||
            participant_index(&parsed, participant->valuestring) >= 0) {
            cJSON_Delete(root);
            return false;
        }
        strlcpy(
            parsed.participants[parsed.participant_count],
            participant->valuestring,
            sizeof(parsed.participants[parsed.participant_count]));
        if (strcmp(participant->valuestring, HUB_NODE_ID) == 0) {
            self_is_participant = true;
        }
        ++parsed.participant_count;
    }
    if (!self_is_participant) {
        cJSON_Delete(root);
        return false;
    }

    uint16_t interval_ms = CALIBRATION_DEFAULT_PROBE_INTERVAL_MS;
    if (cJSON_IsNumber(probe_interval_ms)) {
        if (probe_interval_ms->valuedouble < CALIBRATION_PROBE_INTERVAL_MIN_MS ||
            probe_interval_ms->valuedouble > CALIBRATION_PROBE_INTERVAL_MAX_MS) {
            cJSON_Delete(root);
            return false;
        }
        interval_ms = (uint16_t)probe_interval_ms->valueint;
    }

    portENTER_CRITICAL(&s_session_lock);
    if (strcmp(s_completed_session_id, parsed.session_id) == 0) {
        portEXIT_CRITICAL(&s_session_lock);
        cJSON_Delete(root);
        return true;
    }
    bool new_session = !s_session.valid ||
        strcmp(s_session.session_id, parsed.session_id) != 0;
    parsed.valid = true;
    parsed.active = remaining_ms->valuedouble > 0;
    parsed.probe_interval_ms = interval_ms;
    parsed.ends_at_us = esp_timer_get_time() +
        (int64_t)remaining_ms->valueint * 1000;
    if (!new_session) {
        parsed.report_pending = s_session.report_pending;
    }
    s_session = parsed;
    portEXIT_CRITICAL(&s_session_lock);

    if (new_session) reset_measurements(&parsed);
    cJSON_Delete(root);
    return true;
}

static void poll_for_calibration(void)
{
    char endpoint[128];
    int endpoint_length = snprintf(
        endpoint,
        sizeof(endpoint),
        "/api/network-calibration/node?node_id=%s",
        HUB_NODE_ID);
    if (endpoint_length <= 0 || (size_t)endpoint_length >= sizeof(endpoint)) {
        return;
    }
    calibration_http_response_t response = {0};
    int status_code = 0;
    esp_err_t result = perform_http_request(
        endpoint,
        HTTP_METHOD_GET,
        NULL,
        &response,
        &status_code);
    if (result != ESP_OK) {
        ESP_LOGW(TAG, "Calibration command poll failed: %s", esp_err_to_name(result));
        return;
    }
    if (status_code == 204) return;
    if (status_code != 200 || !parse_command(response.data)) {
        ESP_LOGW(TAG, "Calibration command response was rejected (HTTP %d)", status_code);
    }
}

static int peer_stats_index(const calibration_session_t *session, const char *node_id)
{
    int index = participant_index(session, node_id);
    return index >= 0 && strcmp(node_id, HUB_NODE_ID) != 0 ? index : -1;
}

static bool build_packet(
    calibration_packet_t *packet,
    const calibration_session_t *session,
    uint8_t kind,
    uint32_t sequence)
{
    memset(packet, 0, sizeof(*packet));
    memcpy(packet->magic, CALIBRATION_MAGIC, sizeof(packet->magic));
    packet->version = CALIBRATION_VERSION;
    packet->kind = kind;
    size_t node_id_length = strlen(HUB_NODE_ID);
    if (node_id_length == 0 || node_id_length > sizeof(packet->node_id)) {
        return false;
    }
    packet->node_id_length = (uint8_t)node_id_length;
    memcpy(packet->session_id, session->session_id, sizeof(packet->session_id));
    memcpy(packet->node_id, HUB_NODE_ID, node_id_length);
    packet->sequence = sequence;
    return sign_packet(packet, session->session_key);
}

static sent_probe_t *find_sent_probe(uint32_t sequence)
{
    for (size_t index = 0; index < CALIBRATION_SENT_HISTORY; ++index) {
        if (s_sent_probes[index].sequence == sequence) {
            return &s_sent_probes[index];
        }
    }
    return NULL;
}

static void process_received_packet(const calibration_rx_message_t *message)
{
    calibration_session_t session;
    portENTER_CRITICAL(&s_session_lock);
    session = s_session;
    portEXIT_CRITICAL(&s_session_lock);
    if (!session.valid || !session.active) return;

    calibration_packet_t packet = message->packet;
    if (packet.version != CALIBRATION_VERSION ||
        packet.reserved != 0 ||
        packet.sequence == 0 ||
        packet.node_id_length == 0 ||
        packet.node_id_length > sizeof(packet.node_id) ||
        memcmp(packet.session_id, session.session_id, sizeof(packet.session_id)) != 0) {
        return;
    }
    for (size_t index = packet.node_id_length; index < sizeof(packet.node_id); ++index) {
        if (packet.node_id[index] != '\0') return;
    }
    char peer_id[HUB_ESPNOW_NODE_ID_LENGTH + 1] = {0};
    memcpy(peer_id, packet.node_id, packet.node_id_length);
    int peer_index = peer_stats_index(&session, peer_id);
    if (peer_index < 0 ||
        strcmp(s_peer_stats[peer_index].node_id, peer_id) != 0 ||
        !verify_packet(&packet, session.session_key)) {
        return;
    }

    portENTER_CRITICAL(&s_stats_lock);
    if (packet.kind == CALIBRATION_PROBE) {
        ++s_peer_stats[peer_index].probes_received;
        s_peer_stats[peer_index].probe_rssi_sum += message->rssi;
        ++s_peer_stats[peer_index].probe_rssi_samples;
    } else if (packet.kind == CALIBRATION_ACK) {
        ++s_peer_stats[peer_index].acks_received;
        s_peer_stats[peer_index].ack_rssi_sum += message->rssi;
        ++s_peer_stats[peer_index].ack_rssi_samples;
        sent_probe_t *sent = find_sent_probe(packet.sequence);
        if (sent && sent->sent_at_us > 0) {
            int64_t round_trip_us = esp_timer_get_time() - sent->sent_at_us;
            if (round_trip_us >= 0 && round_trip_us <= 10000000) {
                s_peer_stats[peer_index].rtt_total_us += (uint64_t)round_trip_us;
                ++s_peer_stats[peer_index].rtt_samples;
            }
        }
    }
    portEXIT_CRITICAL(&s_stats_lock);

    if (packet.kind != CALIBRATION_PROBE ||
        !add_peer_if_missing(message->source_mac)) {
        return;
    }
    calibration_packet_t acknowledgement;
    if (!build_packet(
            &acknowledgement,
            &session,
            CALIBRATION_ACK,
            packet.sequence)) {
        return;
    }
    if (esp_now_send(
            message->source_mac,
            (const uint8_t *)&acknowledgement,
            sizeof(acknowledgement)) == ESP_OK) {
        portENTER_CRITICAL(&s_stats_lock);
        ++s_peer_stats[peer_index].acks_sent;
        portEXIT_CRITICAL(&s_stats_lock);
    }
}

static void send_probe(const calibration_session_t *session)
{
    calibration_packet_t packet;
    if (!build_packet(&packet, session, CALIBRATION_PROBE, ++s_sequence)) {
        return;
    }
    if (esp_now_send(
            s_broadcast_address,
            (const uint8_t *)&packet,
            sizeof(packet)) != ESP_OK) {
        return;
    }
    int64_t sent_at_us = esp_timer_get_time();
    portENTER_CRITICAL(&s_stats_lock);
    ++s_probes_sent;
    s_sent_probes[s_sent_probe_cursor] = (sent_probe_t) {
        .sequence = s_sequence,
        .sent_at_us = sent_at_us,
    };
    s_sent_probe_cursor = (s_sent_probe_cursor + 1) % CALIBRATION_SENT_HISTORY;
    portEXIT_CRITICAL(&s_stats_lock);
}

static void calibration_radio_task(void *arg)
{
    TickType_t next_probe = 0;
    while (true) {
        calibration_rx_message_t message;
        while (xQueueReceive(s_rx_queue, &message, 0) == pdTRUE) {
            process_received_packet(&message);
        }

        calibration_session_t session;
        portENTER_CRITICAL(&s_session_lock);
        if (s_session.valid && s_session.active &&
            esp_timer_get_time() >= s_session.ends_at_us) {
            s_session.active = false;
            s_session.report_pending = true;
        }
        session = s_session;
        portEXIT_CRITICAL(&s_session_lock);

        TickType_t now = xTaskGetTickCount();
        if (session.valid && session.active && now >= next_probe) {
            send_probe(&session);
            next_probe = now + pdMS_TO_TICKS(session.probe_interval_ms);
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

static bool post_results(void)
{
    calibration_session_t session;
    portENTER_CRITICAL(&s_session_lock);
    session = s_session;
    portEXIT_CRITICAL(&s_session_lock);
    if (!session.valid || !session.report_pending) return false;

    cJSON *root = cJSON_CreateObject();
    cJSON *links = cJSON_CreateArray();
    if (!root || !links) {
        cJSON_Delete(root);
        cJSON_Delete(links);
        return false;
    }
    cJSON_AddStringToObject(root, "session_id", session.session_id);
    cJSON_AddStringToObject(root, "node_id", HUB_NODE_ID);

    portENTER_CRITICAL(&s_stats_lock);
    uint32_t probes_sent = s_probes_sent;
    calibration_peer_stats_t peer_stats[CALIBRATION_MAX_PARTICIPANTS];
    memcpy(peer_stats, s_peer_stats, sizeof(peer_stats));
    portEXIT_CRITICAL(&s_stats_lock);
    cJSON_AddNumberToObject(root, "probes_sent", probes_sent);

    for (uint8_t index = 0; index < session.participant_count; ++index) {
        if (strcmp(session.participants[index], HUB_NODE_ID) == 0) continue;
        cJSON *link = cJSON_CreateObject();
        if (!link) {
            cJSON_Delete(root);
            cJSON_Delete(links);
            return false;
        }
        cJSON_AddStringToObject(
            link,
            "peer_node_id",
            session.participants[index]);
        cJSON_AddNumberToObject(
            link,
            "probes_received",
            peer_stats[index].probes_received);
        cJSON_AddNumberToObject(
            link,
            "probe_rssi_sum",
            peer_stats[index].probe_rssi_sum);
        cJSON_AddNumberToObject(
            link,
            "probe_rssi_samples",
            peer_stats[index].probe_rssi_samples);
        cJSON_AddNumberToObject(
            link,
            "acks_sent",
            peer_stats[index].acks_sent);
        cJSON_AddNumberToObject(
            link,
            "acks_received",
            peer_stats[index].acks_received);
        cJSON_AddNumberToObject(
            link,
            "ack_rssi_sum",
            peer_stats[index].ack_rssi_sum);
        cJSON_AddNumberToObject(
            link,
            "ack_rssi_samples",
            peer_stats[index].ack_rssi_samples);
        cJSON_AddNumberToObject(
            link,
            "rtt_samples",
            peer_stats[index].rtt_samples);
        cJSON_AddNumberToObject(
            link,
            "rtt_total_us",
            (double)peer_stats[index].rtt_total_us);
        cJSON_AddItemToArray(links, link);
    }
    cJSON_AddItemToObject(root, "links", links);

    char *body = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!body) return false;

    calibration_http_response_t response = {0};
    int status_code = 0;
    esp_err_t result = perform_http_request(
        "/api/network-calibration/node/results",
        HTTP_METHOD_POST,
        body,
        &response,
        &status_code);
    cJSON_free(body);
    if (result != ESP_OK || status_code != 202) {
        ESP_LOGW(
            TAG,
            "Could not upload calibration report: %s, HTTP %d",
            esp_err_to_name(result),
            status_code);
        return false;
    }

    portENTER_CRITICAL(&s_session_lock);
    if (strcmp(s_session.session_id, session.session_id) == 0) {
        strlcpy(
            s_completed_session_id,
            s_session.session_id,
            sizeof(s_completed_session_id));
        s_session.valid = false;
        s_session.report_pending = false;
    }
    portEXIT_CRITICAL(&s_session_lock);
    ESP_LOGI(TAG, "Uploaded authenticated radio calibration report");
    return true;
}

static void calibration_control_task(void *arg)
{
    TickType_t last_poll = 0;
    TickType_t retry_report_at = 0;
    while (true) {
        TickType_t now = xTaskGetTickCount();
        calibration_session_t session;
        portENTER_CRITICAL(&s_session_lock);
        session = s_session;
        portEXIT_CRITICAL(&s_session_lock);

        if (session.valid && session.report_pending && now >= retry_report_at) {
            if (!post_results()) {
                retry_report_at = now + pdMS_TO_TICKS(CALIBRATION_RETRY_MS);
            }
        }
        if ((now - last_poll) >= pdMS_TO_TICKS(CALIBRATION_CONTROL_POLL_MS)) {
            poll_for_calibration();
            last_poll = now;
        }
        vTaskDelay(pdMS_TO_TICKS(250));
    }
}

void network_calibration_init(void)
{
    psa_status_t crypto_result = psa_crypto_init();
    if (crypto_result != PSA_SUCCESS) {
        ESP_LOGE(TAG, "PSA crypto initialization failed: %d", (int)crypto_result);
        return;
    }
    s_crypto_ready = true;

    s_rx_queue = xQueueCreate(
        CALIBRATION_RX_QUEUE_LENGTH,
        sizeof(calibration_rx_message_t));
    if (!s_rx_queue) {
        ESP_LOGE(TAG, "Could not allocate calibration receive queue");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    if (!add_peer_if_missing(s_broadcast_address)) {
        ESP_LOGE(TAG, "Could not register ESP-NOW broadcast peer");
    }
}

void network_calibration_start(void)
{
    if (!s_crypto_ready || !s_rx_queue) {
        ESP_LOGE(TAG, "Calibration not started: required resources are unavailable");
        return;
    }

    BaseType_t radio_result = xTaskCreate(
        calibration_radio_task,
        "node_cal_radio",
        6144,
        NULL,
        5,
        NULL);
    BaseType_t control_result = xTaskCreate(
        calibration_control_task,
        "node_cal_control",
        16384,
        NULL,
        4,
        NULL);
    if (radio_result != pdPASS || control_result != pdPASS) {
        ESP_LOGE(TAG, "Could not create calibration tasks");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
}

bool network_calibration_handle_packet(
    const esp_now_recv_info_t *info,
    const uint8_t *data,
    int length)
{
    if (!data || length < (int)sizeof(CALIBRATION_MAGIC) - 1 ||
        memcmp(data, CALIBRATION_MAGIC, sizeof(CALIBRATION_MAGIC) - 1) != 0) {
        return false;
    }
    if (!info || !info->src_addr ||
        length != (int)sizeof(calibration_packet_t) ||
        !s_rx_queue) {
        return true;
    }

    calibration_rx_message_t message = {0};
    memcpy(message.source_mac, info->src_addr, sizeof(message.source_mac));
    message.rssi = info->rx_ctrl ? info->rx_ctrl->rssi : 0;
    memcpy(&message.packet, data, sizeof(message.packet));
    if (xQueueSend(s_rx_queue, &message, 0) != pdTRUE) {
        ESP_LOGW(TAG, "Calibration packet queue is full");
    }
    return true;
}
