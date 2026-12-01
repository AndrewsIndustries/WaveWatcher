#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hub_config.h"
#include "node_https.h"
#include "psa/crypto.h"

#ifndef HUB_NODE_TOKEN
#define HUB_NODE_TOKEN ""
#endif

#ifndef HUB_INGEST_ROOT_CA_PEM
#define HUB_INGEST_ROOT_CA_PEM ""
#endif

#define NODE_OTA_POLL_INTERVAL_MS 15000
#define NODE_OTA_HTTP_TIMEOUT_MS 10000
#define NODE_OTA_MANIFEST_SIZE 2048
#define NODE_OTA_DOWNLOAD_CHUNK_SIZE 4096
#define NODE_OTA_TASK_STACK_SIZE 16384
#define NODE_OTA_SHA256_SIZE 32
#define NODE_OTA_SHA256_HEX_SIZE (NODE_OTA_SHA256_SIZE * 2)
#define NODE_OTA_HTTP_STATUS_OK 200
#define NODE_OTA_HTTP_STATUS_NO_CONTENT 204

static const char *TAG = "NODE_OTA";

typedef struct {
    char data[NODE_OTA_MANIFEST_SIZE];
    size_t length;
    bool overflow;
} manifest_response_t;

typedef struct {
    char version[65];
    char sha256[NODE_OTA_SHA256_HEX_SIZE + 1];
    char signature[NODE_OTA_SHA256_HEX_SIZE + 1];
    size_t image_size;
} ota_manifest_t;

static bool verify_manifest_signature(const ota_manifest_t *manifest);

static bool is_safe_identifier(const char *value, size_t max_length)
{
    size_t length = strnlen(value, max_length + 1);
    if (length == 0 || length > max_length) return false;
    for (size_t index = 0; index < length; ++index) {
        char character = value[index];
        if (!((character >= 'A' && character <= 'Z') ||
              (character >= 'a' && character <= 'z') ||
              (character >= '0' && character <= '9') ||
              character == '.' || character == '_' || character == '-')) {
            return false;
        }
    }
    return true;
}

static bool make_endpoint_url(
    const char *endpoint,
    char *url,
    size_t capacity)
{
    const char *marker = strstr(HOST_CSI_INGEST_URL, "/api/ingest/csi");
    if (!marker || strncmp(HOST_CSI_INGEST_URL, "https://", 8) != 0) {
        return false;
    }
    size_t prefix_length = (size_t)(marker - HOST_CSI_INGEST_URL);
    int written = snprintf(
        url,
        capacity,
        "%.*s%s",
        (int)prefix_length,
        HOST_CSI_INGEST_URL,
        endpoint);
    return written > 0 && (size_t)written < capacity;
}

static esp_err_t collect_manifest_data(esp_http_client_event_t *event)
{
    manifest_response_t *response = event->user_data;
    if (!response || event->event_id != HTTP_EVENT_ON_DATA || event->data_len <= 0) {
        return ESP_OK;
    }
    size_t length = (size_t)event->data_len;
    if (response->length + length >= sizeof(response->data)) {
        response->overflow = true;
        return ESP_FAIL;
    }
    memcpy(response->data + response->length, event->data, length);
    response->length += length;
    response->data[response->length] = '\0';
    return ESP_OK;
}

static bool set_node_authorization(esp_http_client_handle_t client)
{
    if (strlen(HUB_NODE_TOKEN) < 32 ||
        strstr(HUB_INGEST_ROOT_CA_PEM, "-----BEGIN CERTIFICATE-----") == NULL) {
        return false;
    }
    char authorization[sizeof("Bearer ") + sizeof(HUB_NODE_TOKEN)];
    int written = snprintf(
        authorization,
        sizeof(authorization),
        "Bearer %s",
        HUB_NODE_TOKEN);
    return written > 0 &&
        (size_t)written < sizeof(authorization) &&
        esp_http_client_set_header(client, "Authorization", authorization) == ESP_OK;
}

static bool parse_manifest(const char *json, ota_manifest_t *manifest)
{
    cJSON *root = cJSON_Parse(json);
    if (!root) return false;

    cJSON *version = cJSON_GetObjectItemCaseSensitive(root, "version");
    cJSON *sha256 = cJSON_GetObjectItemCaseSensitive(root, "sha256");
    cJSON *signature = cJSON_GetObjectItemCaseSensitive(root, "signature");
    cJSON *image_size = cJSON_GetObjectItemCaseSensitive(root, "size");
    bool valid = cJSON_IsString(version) &&
        cJSON_IsString(sha256) &&
        cJSON_IsString(signature) &&
        cJSON_IsNumber(image_size) &&
        is_safe_identifier(version->valuestring, 64) &&
        strlen(sha256->valuestring) == NODE_OTA_SHA256_HEX_SIZE &&
        strlen(signature->valuestring) == NODE_OTA_SHA256_HEX_SIZE &&
        image_size->valuedouble >= 1 &&
        image_size->valuedouble == image_size->valueint &&
        image_size->valuedouble <= 1700 * 1024;
    if (valid) {
        for (size_t index = 0; index < NODE_OTA_SHA256_HEX_SIZE; ++index) {
            char character = sha256->valuestring[index];
            if (!((character >= '0' && character <= '9') ||
                  (character >= 'a' && character <= 'f'))) {
                valid = false;
                break;
            }
            character = signature->valuestring[index];
            if (!((character >= '0' && character <= '9') ||
                  (character >= 'a' && character <= 'f'))) {
                valid = false;
                break;
            }
        }
    }
    if (valid) {
        snprintf(manifest->version, sizeof(manifest->version), "%s", version->valuestring);
        snprintf(manifest->sha256, sizeof(manifest->sha256), "%s", sha256->valuestring);
        snprintf(manifest->signature, sizeof(manifest->signature), "%s",
                 signature->valuestring);
        manifest->image_size = (size_t)image_size->valuedouble;
    }
    cJSON_Delete(root);
    return valid;
}

static bool fetch_manifest(ota_manifest_t *manifest)
{
    const esp_app_desc_t *app = esp_app_get_description();
    if (!app || !is_safe_identifier(HUB_NODE_ID, 64) ||
        !is_safe_identifier(app->version, 64)) {
        return false;
    }

    char endpoint[192];
    int endpoint_length = snprintf(
        endpoint,
        sizeof(endpoint),
        "/api/firmware/node?node_id=%s&version=%s",
        HUB_NODE_ID,
        app->version);
    if (endpoint_length <= 0 || (size_t)endpoint_length >= sizeof(endpoint)) {
        return false;
    }

    char url[384];
    if (!make_endpoint_url(endpoint, url, sizeof(url))) return false;
    manifest_response_t response = {0};
    esp_http_client_config_t config = {
        .url = url,
        .timeout_ms = NODE_OTA_HTTP_TIMEOUT_MS,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
        .event_handler = collect_manifest_data,
        .user_data = &response,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) return false;
    bool authorized = set_node_authorization(client) &&
        esp_http_client_set_header(client, "Accept", "application/json") == ESP_OK;
    if (!authorized) {
        esp_http_client_cleanup(client);
        return false;
    }

    node_https_lock();
    esp_err_t result = esp_http_client_perform(client);
    node_https_unlock();
    int status_code = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);
    if (result != ESP_OK || response.overflow) {
        ESP_LOGW(TAG, "Manifest request failed: %s", esp_err_to_name(result));
        return false;
    }
    if (status_code == NODE_OTA_HTTP_STATUS_NO_CONTENT) return false;
    if (status_code != NODE_OTA_HTTP_STATUS_OK ||
        !parse_manifest(response.data, manifest) ||
        !verify_manifest_signature(manifest)) {
        ESP_LOGW(TAG, "Manifest rejected (HTTP %d)", status_code);
        return false;
    }
    return true;
}

static bool decode_sha256(const char *hex, uint8_t digest[NODE_OTA_SHA256_SIZE])
{
    for (size_t index = 0; index < NODE_OTA_SHA256_SIZE; ++index) {
        unsigned value = 0;
        if (sscanf(hex + index * 2, "%2x", &value) != 1) return false;
        digest[index] = (uint8_t)value;
    }
    return true;
}

static bool verify_manifest_signature(const ota_manifest_t *manifest)
{
    uint8_t signature[NODE_OTA_SHA256_SIZE];
    if (!decode_sha256(manifest->signature, signature)) return false;

    char message[256];
    int message_length = snprintf(
        message,
        sizeof(message),
        "WaveWatcherOTA/1\n%s\n%s\n%s\n%u",
        HUB_NODE_ID,
        manifest->version,
        manifest->sha256,
        (unsigned)manifest->image_size);
    if (message_length <= 0 || (size_t)message_length >= sizeof(message)) {
        return false;
    }

    size_t token_length = strlen(HUB_NODE_TOKEN);
    if (token_length < 32 || token_length > 128) return false;
    psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attributes, PSA_KEY_TYPE_HMAC);
    psa_set_key_bits(&attributes, (uint32_t)(token_length * 8));
    psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_VERIFY_MESSAGE);
    psa_set_key_algorithm(&attributes, PSA_ALG_HMAC(PSA_ALG_SHA_256));

    psa_key_id_t key_id = 0;
    psa_status_t result = psa_import_key(
        &attributes,
        (const uint8_t *)HUB_NODE_TOKEN,
        token_length,
        &key_id);
    psa_reset_key_attributes(&attributes);
    if (result != PSA_SUCCESS) return false;

    result = psa_mac_verify(
        key_id,
        PSA_ALG_HMAC(PSA_ALG_SHA_256),
        (const uint8_t *)message,
        (size_t)message_length,
        signature,
        sizeof(signature));
    psa_status_t destroy_result = psa_destroy_key(key_id);
    return result == PSA_SUCCESS && destroy_result == PSA_SUCCESS;
}

static bool download_firmware(const ota_manifest_t *manifest)
{
    const esp_partition_t *partition = esp_ota_get_next_update_partition(NULL);
    if (!partition || manifest->image_size > partition->size) {
        ESP_LOGE(TAG, "OTA image exceeds available application partition");
        return false;
    }

    char endpoint[224];
    int endpoint_length = snprintf(
        endpoint,
        sizeof(endpoint),
        "/api/firmware/node/image?node_id=%s&sha256=%s",
        HUB_NODE_ID,
        manifest->sha256);
    if (endpoint_length <= 0 || (size_t)endpoint_length >= sizeof(endpoint)) {
        return false;
    }

    char url[416];
    if (!make_endpoint_url(endpoint, url, sizeof(url))) return false;
    esp_http_client_config_t config = {
        .url = url,
        .timeout_ms = NODE_OTA_HTTP_TIMEOUT_MS,
        .cert_pem = HUB_INGEST_ROOT_CA_PEM,
        .buffer_size = NODE_OTA_DOWNLOAD_CHUNK_SIZE,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) return false;
    node_https_lock();
    if (!set_node_authorization(client) ||
        esp_http_client_open(client, 0) != ESP_OK) {
        node_https_unlock();
        esp_http_client_cleanup(client);
        ESP_LOGW(TAG, "Could not open authenticated firmware connection");
        return false;
    }

    int content_length = esp_http_client_fetch_headers(client);
    int status_code = esp_http_client_get_status_code(client);
    if (status_code != NODE_OTA_HTTP_STATUS_OK ||
        content_length < 0 ||
        (size_t)content_length != manifest->image_size) {
        ESP_LOGW(TAG, "Firmware response rejected (HTTP %d, bytes %d)",
                 status_code, content_length);
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }

    esp_ota_handle_t ota_handle = 0;
    esp_err_t result = esp_ota_begin(
        partition,
        manifest->image_size,
        &ota_handle);
    if (result != ESP_OK) {
        ESP_LOGE(TAG, "Could not begin OTA: %s", esp_err_to_name(result));
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }

    psa_hash_operation_t hash_operation = PSA_HASH_OPERATION_INIT;
    psa_status_t hash_status = psa_hash_setup(&hash_operation, PSA_ALG_SHA_256);
    if (hash_status != PSA_SUCCESS) {
        ESP_LOGE(TAG, "Could not initialize OTA image digest: %d", (int)hash_status);
        esp_ota_abort(ota_handle);
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }

    static uint8_t buffer[NODE_OTA_DOWNLOAD_CHUNK_SIZE];
    size_t received = 0;
    bool success = true;
    while (received < manifest->image_size) {
        int read_size = esp_http_client_read(
            client,
            (char *)buffer,
            sizeof(buffer));
        if (read_size <= 0) {
            success = false;
            break;
        }
        size_t chunk_size = (size_t)read_size;
        if (chunk_size > manifest->image_size - received ||
            psa_hash_update(&hash_operation, buffer, chunk_size) != PSA_SUCCESS ||
            esp_ota_write(ota_handle, buffer, chunk_size) != ESP_OK) {
            success = false;
            break;
        }
        received += chunk_size;
    }

    uint8_t actual_digest[NODE_OTA_SHA256_SIZE];
    size_t actual_digest_length = 0;
    uint8_t expected_digest[NODE_OTA_SHA256_SIZE];
    if (!success || received != manifest->image_size ||
        !esp_http_client_is_complete_data_received(client) ||
        !decode_sha256(manifest->sha256, expected_digest) ||
        psa_hash_finish(
            &hash_operation,
            actual_digest,
            sizeof(actual_digest),
            &actual_digest_length) != PSA_SUCCESS ||
        actual_digest_length != sizeof(actual_digest) ||
        memcmp(actual_digest, expected_digest, sizeof(actual_digest)) != 0) {
        ESP_LOGE(TAG, "OTA image transfer or SHA-256 verification failed");
        psa_hash_abort(&hash_operation);
        esp_ota_abort(ota_handle);
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }
    psa_hash_abort(&hash_operation);

    result = esp_ota_end(ota_handle);
    if (result != ESP_OK) {
        ESP_LOGE(TAG, "OTA image validation failed: %s", esp_err_to_name(result));
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }
    esp_app_desc_t downloaded_description = {0};
    result = esp_ota_get_partition_description(partition, &downloaded_description);
    if (result != ESP_OK ||
        strcmp(downloaded_description.version, manifest->version) != 0) {
        ESP_LOGE(TAG, "Embedded firmware version does not match the manifest");
        esp_http_client_close(client);
        esp_http_client_cleanup(client);
        node_https_unlock();
        return false;
    }
    result = esp_ota_set_boot_partition(partition);
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
    node_https_unlock();
    if (result != ESP_OK) {
        ESP_LOGE(TAG, "Could not select OTA image: %s", esp_err_to_name(result));
        return false;
    }

    ESP_LOGI(TAG, "Verified firmware %s; rebooting into update", manifest->version);
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_restart();
    return true;
}

static void ota_task(void *arg)
{
    while (true) {
        ota_manifest_t manifest = {0};
        if (fetch_manifest(&manifest)) {
            ESP_LOGI(TAG, "Downloading firmware release %s", manifest.version);
            download_firmware(&manifest);
            ESP_LOGI(TAG, "OTA task minimum free stack: %u bytes",
                     (unsigned)uxTaskGetStackHighWaterMark(NULL));
        }
        vTaskDelay(pdMS_TO_TICKS(NODE_OTA_POLL_INTERVAL_MS));
    }
}

void node_ota_start(void)
{
    if (strlen(HUB_NODE_TOKEN) < 32 ||
        strstr(HUB_INGEST_ROOT_CA_PEM, "-----BEGIN CERTIFICATE-----") == NULL ||
        strncmp(HOST_CSI_INGEST_URL, "https://", 8) != 0) {
        ESP_LOGW(TAG, "OTA disabled: authenticated HTTPS configuration is missing");
        return;
    }
    psa_status_t crypto_status = psa_crypto_init();
    if (crypto_status != PSA_SUCCESS) {
        ESP_LOGE(TAG, "Could not initialize PSA Crypto: %d", (int)crypto_status);
        return;
    }

    BaseType_t result = xTaskCreate(
        ota_task, "node_ota", NODE_OTA_TASK_STACK_SIZE, NULL, 3, NULL);
    if (result != pdPASS) {
        ESP_LOGE(TAG, "Could not create OTA task");
    }
}
