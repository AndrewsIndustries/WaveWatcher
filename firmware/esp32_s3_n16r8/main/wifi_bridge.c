#include <string.h>
#include "esp_wifi.h"
#include "esp_netif.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_system.h"
#include "lwip/lwip_napt.h"
#include "lwip/ip4_addr.h"
#include "hub_config.h"
#include "hub_settings.h"
#include "setup_portal.h"
#include "hub_discovery.h"

static const char *TAG = "WIFI_BRIDGE";
static const hub_settings_t *s_settings;

static uint8_t repeater_subnet_number(void)
{
    if (strcmp(HUB_NODE_ID, "wavewatcherhub-node-2") == 0) return 12;
    if (strcmp(HUB_NODE_ID, "wavewatcherhub-node-3") == 0) return 13;
    return 11;
}

static void configure_repeater_ap_subnet(esp_netif_t *ap_netif)
{
    if (!ap_netif) return;
    esp_netif_ip_info_t ip_info = {0};
    ip_info.ip.addr = ESP_IP4TOADDR(192, 168, repeater_subnet_number(), 1);
    ip_info.gw.addr = ESP_IP4TOADDR(192, 168, repeater_subnet_number(), 1);
    ip_info.netmask.addr = ESP_IP4TOADDR(255, 255, 255, 0);

    esp_netif_dhcps_stop(ap_netif);
    if (esp_netif_set_ip_info(ap_netif, &ip_info) != ESP_OK) {
        ESP_LOGE(TAG, "Could not configure repeater AP subnet");
        return;
    }

    esp_netif_dhcps_start(ap_netif);
    ESP_LOGI(TAG, "Repeater AP subnet configured as 192.168.%u.1/24",
             repeater_subnet_number());
}

static void synchronize_ap_to_upstream_channel(void)
{
    uint8_t primary_channel = 0;
    wifi_second_chan_t second_channel = WIFI_SECOND_CHAN_NONE;
    if (esp_wifi_get_channel(&primary_channel, &second_channel) == ESP_OK &&
        primary_channel >= 1) {
        if (esp_wifi_set_channel(primary_channel, second_channel) == ESP_OK) {
            ESP_LOGI(TAG, "Repeater SoftAP synchronized to upstream channel %u",
                     primary_channel);
        }
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *)data;
        ESP_LOGI(TAG, "Uplink IP acquired: " IPSTR, IP2STR(&event->ip_info.ip));
#if BRIDGE_AP_ENABLED && IP_NAPT
        esp_netif_t *ap_netif = esp_netif_get_handle_from_ifkey("WIFI_AP_DEF");
        if (ap_netif) {
            synchronize_ap_to_upstream_channel();
            configure_repeater_ap_subnet(ap_netif);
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
    char ftm_ssid[33];
    int ftm_ssid_length = snprintf(
        ftm_ssid,
        sizeof(ftm_ssid),
        "WWH_FTM_%s",
        HUB_NODE_ID);
    const char *ap_ssid = s_settings->ap_ssid;
    if (ftm_ssid_length > 0 &&
        (size_t)ftm_ssid_length < sizeof(ftm_ssid)) {
        ap_ssid = ftm_ssid;
    }
    memcpy(ap_cfg.ap.ssid, ap_ssid, strlen(ap_ssid));
    ap_cfg.ap.ssid_len = (uint8_t)strlen(s_settings->ap_ssid);
    memcpy(ap_cfg.ap.password, s_settings->ap_password, strlen(s_settings->ap_password));
    ap_cfg.ap.channel = BRIDGE_AP_CHANNEL;
    ap_cfg.ap.max_connection = BRIDGE_AP_MAX_CLIENTS > 3
        ? 3
        : BRIDGE_AP_MAX_CLIENTS;
    ap_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;
    ap_cfg.ap.ftm_responder = true;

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

size_t wifi_bridge_copy_ap_clients(
    hub_observed_device_t *devices,
    size_t capacity)
{
    if (!devices || capacity == 0) return 0;
    wifi_sta_list_t stations = {0};
    if (esp_wifi_ap_get_sta_list(&stations) != ESP_OK) return 0;

    size_t station_count = stations.num > 0 ? (size_t)stations.num : 0;
    size_t copy_count = station_count < capacity ? station_count : capacity;
    for (size_t index = 0; index < copy_count; ++index) {
        memset(&devices[index], 0, sizeof(devices[index]));
        memcpy(devices[index].address, stations.sta[index].mac, 6);
        devices[index].rssi = stations.sta[index].rssi;
    }
    return copy_count;
}
