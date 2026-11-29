#include <string.h>
#include "esp_wifi.h"
#include "esp_netif.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_system.h"
#include "lwip/lwip_napt.h"
#include "hub_config.h"
#include "hub_settings.h"
#include "setup_portal.h"

static const char *TAG = "WIFI_BRIDGE";
static const hub_settings_t *s_settings;

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *)data;
        ESP_LOGI(TAG, "Uplink IP acquired: " IPSTR, IP2STR(&event->ip_info.ip));
#if BRIDGE_AP_ENABLED && IP_NAPT
        esp_netif_t *ap_netif = esp_netif_get_handle_from_ifkey("WIFI_AP_DEF");
        if (ap_netif) {
            esp_netif_ip_info_t ap_ip;
            esp_netif_get_ip_info(ap_netif, &ap_ip);
            ip_napt_enable(ap_ip.ip.addr, 1);
            ESP_LOGI(TAG, "IPv4 NAPT Wi-Fi Bridge enabled on SoftAP %s",
                     s_settings->ap_ssid);
        }
#endif
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        if (s_settings && s_settings->uplink_ssid[0] != '\0') {
            esp_wifi_connect();
        }
    }
}

void wifi_bridge_init(void)
{
    ESP_ERROR_CHECK(hub_settings_load());
    s_settings = hub_settings_get();

    ESP_ERROR_CHECK(esp_netif_init());
    esp_netif_create_default_wifi_sta();
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, NULL));

    wifi_config_t sta_cfg = {0};
    memcpy(sta_cfg.sta.ssid, s_settings->uplink_ssid, strlen(s_settings->uplink_ssid));
    memcpy(sta_cfg.sta.password, s_settings->uplink_password,
           strlen(s_settings->uplink_password));

    wifi_config_t ap_cfg = {0};
    memcpy(ap_cfg.ap.ssid, s_settings->ap_ssid, strlen(s_settings->ap_ssid));
    ap_cfg.ap.ssid_len = (uint8_t)strlen(s_settings->ap_ssid);
    memcpy(ap_cfg.ap.password, s_settings->ap_password, strlen(s_settings->ap_password));
    ap_cfg.ap.channel = BRIDGE_AP_CHANNEL;
    ap_cfg.ap.max_connection = BRIDGE_AP_MAX_CLIENTS;
    ap_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_APSTA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_cfg));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap_cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    if (s_settings->uplink_ssid[0] != '\0') {
        ESP_ERROR_CHECK(esp_wifi_connect());
    }
    if (hub_settings_setup_password_generated()) {
        ESP_LOGI(TAG, "New setup network: %s (password: %s)",
                 s_settings->ap_ssid, s_settings->ap_password);
    } else {
        ESP_LOGI(TAG, "Setup network: %s", s_settings->ap_ssid);
    }
    ESP_ERROR_CHECK(setup_portal_start());
}
