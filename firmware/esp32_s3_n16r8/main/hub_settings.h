#pragma once

#include <stdbool.h>

#include "esp_err.h"

#define HUB_WIFI_SSID_SIZE 33
#define HUB_WIFI_PASSWORD_SIZE 65

typedef struct {
    char uplink_ssid[HUB_WIFI_SSID_SIZE];
    char uplink_password[HUB_WIFI_PASSWORD_SIZE];
    char ap_ssid[HUB_WIFI_SSID_SIZE];
    char ap_password[HUB_WIFI_PASSWORD_SIZE];
} hub_settings_t;

esp_err_t hub_settings_load(void);
esp_err_t hub_settings_save(const hub_settings_t *settings);
const hub_settings_t *hub_settings_get(void);
bool hub_settings_setup_password_generated(void);
