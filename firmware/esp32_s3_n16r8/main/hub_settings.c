#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "hub_config.h"
#include "hub_settings.h"

#ifndef WIFI_UPLINK_SSID
#define WIFI_UPLINK_SSID ""
#endif

#ifndef WIFI_UPLINK_PASS
#define WIFI_UPLINK_PASS ""
#endif

#ifndef BRIDGE_AP_SSID
#define BRIDGE_AP_SSID "WaveWatcherHub-Setup"
#endif

#ifndef BRIDGE_AP_PASS
#define BRIDGE_AP_PASS ""
#endif

static const char *TAG = "HUB_SETTINGS";
static hub_settings_t s_settings;
static bool s_setup_password_generated;

static bool copy_default(char *destination, size_t capacity, const char *value)
{
    size_t length = strlen(value);
    if (length >= capacity) {
        return false;
    }

    memcpy(destination, value, length + 1);
    return true;
}

static esp_err_t read_string(
    nvs_handle_t handle,
    const char *key,
    char *destination,
    size_t capacity,
    const char *default_value,
    bool *missing)
{
    size_t required_size = 0;
    esp_err_t err = nvs_get_str(handle, key, NULL, &required_size);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        *missing = true;
        return copy_default(destination, capacity, default_value)
            ? ESP_OK
            : ESP_ERR_INVALID_SIZE;
    }
    if (err != ESP_OK) {
        return err;
    }
    if (required_size == 0 || required_size > capacity) {
        return ESP_ERR_INVALID_SIZE;
    }

    return nvs_get_str(handle, key, destination, &required_size);
}

static void generate_ap_password(char *password, size_t capacity)
{
    static const char alphabet[] =
        "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
    const size_t alphabet_size = sizeof(alphabet) - 1;
    const size_t password_length = 16;

    if (capacity <= password_length) {
        abort();
    }

    for (size_t i = 0; i < password_length; ++i) {
        password[i] = alphabet[esp_random() % alphabet_size];
    }
    password[password_length] = '\0';
}

static bool settings_are_valid(const hub_settings_t *settings)
{
    size_t uplink_ssid_length = strlen(settings->uplink_ssid);
    size_t uplink_password_length = strlen(settings->uplink_password);
    size_t ap_ssid_length = strlen(settings->ap_ssid);
    size_t ap_password_length = strlen(settings->ap_password);

    return uplink_ssid_length <= 32 &&
        uplink_password_length <= 63 &&
        (uplink_ssid_length != 0 || uplink_password_length == 0) &&
        (uplink_password_length == 0 || uplink_password_length >= 8) &&
        ap_ssid_length != 0 &&
        ap_ssid_length <= 32 &&
        ap_password_length >= 8 &&
        ap_password_length <= 63;
}

esp_err_t hub_settings_save(const hub_settings_t *settings)
{
    if (!settings || !settings_are_valid(settings)) {
        return ESP_ERR_INVALID_ARG;
    }

    nvs_handle_t handle;
    esp_err_t err = nvs_open("wavewatcher", NVS_READWRITE, &handle);
    if (err != ESP_OK) {
        return err;
    }

    err = nvs_set_str(handle, "uplink_ssid", settings->uplink_ssid);
    if (err == ESP_OK) {
        err = nvs_set_str(handle, "uplink_pass", settings->uplink_password);
    }
    if (err == ESP_OK) {
        err = nvs_set_str(handle, "ap_ssid", settings->ap_ssid);
    }
    if (err == ESP_OK) {
        err = nvs_set_str(handle, "ap_pass", settings->ap_password);
    }
    if (err == ESP_OK) {
        err = nvs_commit(handle);
    }

    nvs_close(handle);
    return err;
}

esp_err_t hub_settings_load(void)
{
    hub_settings_t loaded = {0};
    bool missing_value = false;
    esp_err_t err;
    nvs_handle_t handle;

    err = nvs_open("wavewatcher", NVS_READWRITE, &handle);
    if (err != ESP_OK) {
        return err;
    }

    err = read_string(handle, "uplink_ssid", loaded.uplink_ssid,
                      sizeof(loaded.uplink_ssid), WIFI_UPLINK_SSID, &missing_value);
    if (err == ESP_OK) {
        err = read_string(handle, "uplink_pass", loaded.uplink_password,
                          sizeof(loaded.uplink_password), WIFI_UPLINK_PASS, &missing_value);
    }
    if (err == ESP_OK) {
        err = read_string(handle, "ap_ssid", loaded.ap_ssid,
                          sizeof(loaded.ap_ssid), BRIDGE_AP_SSID, &missing_value);
    }
    if (err == ESP_OK) {
        err = read_string(handle, "ap_pass", loaded.ap_password,
                          sizeof(loaded.ap_password), BRIDGE_AP_PASS, &missing_value);
    }

    if (err == ESP_OK && (loaded.ap_ssid[0] == '\0' ||
                          strlen(loaded.ap_password) < 8 ||
                          strlen(loaded.ap_password) > 63)) {
        ESP_LOGW(TAG, "No valid setup AP password found; generating one");
        if (loaded.ap_ssid[0] == '\0') {
            if (!copy_default(loaded.ap_ssid, sizeof(loaded.ap_ssid),
                              "WaveWatcherHub-Setup")) {
                err = ESP_ERR_INVALID_SIZE;
            } else {
                missing_value = true;
            }
        }
        if (err == ESP_OK && (strlen(loaded.ap_password) < 8 ||
                              strlen(loaded.ap_password) > 63)) {
            generate_ap_password(loaded.ap_password, sizeof(loaded.ap_password));
            s_setup_password_generated = true;
            missing_value = true;
        }
    }

    if (err == ESP_OK && !settings_are_valid(&loaded)) {
        err = ESP_ERR_INVALID_STATE;
    }

    nvs_close(handle);
    if (err != ESP_OK) {
        return err;
    }

    if (missing_value) {
        err = hub_settings_save(&loaded);
        if (err != ESP_OK) {
            return err;
        }
    }

    s_settings = loaded;
    return ESP_OK;
}

const hub_settings_t *hub_settings_get(void)
{
    return &s_settings;
}

bool hub_settings_setup_password_generated(void)
{
    return s_setup_password_generated;
}
