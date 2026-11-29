#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "hub_settings.h"
#include "setup_portal.h"

#define FORM_BODY_MAX 768

static const char *TAG = "SETUP_PORTAL";
static httpd_handle_t s_server;
static uint64_t s_form_token;

static int hex_value(char value)
{
    if (value >= '0' && value <= '9') {
        return value - '0';
    }
    if (value >= 'a' && value <= 'f') {
        return value - 'a' + 10;
    }
    if (value >= 'A' && value <= 'F') {
        return value - 'A' + 10;
    }
    return -1;
}

static bool decode_form_value(const char *source, char *destination, size_t capacity)
{
    size_t output_length = 0;

    while (*source != '\0') {
        unsigned char value;
        if (*source == '+') {
            value = ' ';
            ++source;
        } else if (*source == '%') {
            int high = hex_value(source[1]);
            int low = source[1] == '\0' ? -1 : hex_value(source[2]);
            if (high < 0 || low < 0) {
                return false;
            }
            value = (unsigned char)((high << 4) | low);
            source += 3;
        } else {
            value = (unsigned char)*source++;
        }

        if (value == '\0' || value < 0x20 || value == 0x7f ||
            output_length + 1 >= capacity) {
            return false;
        }
        destination[output_length++] = (char)value;
    }

    destination[output_length] = '\0';
    return true;
}

static bool parse_form(char *body, hub_settings_t *settings, char token[17])
{
    enum {
        FIELD_UPLINK_SSID = 1 << 0,
        FIELD_UPLINK_PASSWORD = 1 << 1,
        FIELD_AP_SSID = 1 << 2,
        FIELD_AP_PASSWORD = 1 << 3,
        FIELD_TOKEN = 1 << 4,
        ALL_FIELDS = (1 << 5) - 1,
    };
    unsigned int seen = 0;
    char *cursor = body;

    while (cursor && *cursor != '\0') {
        char *pair = cursor;
        char *next = strchr(pair, '&');
        if (next) {
            *next++ = '\0';
        }

        char *equals = strchr(pair, '=');
        if (!equals) {
            return false;
        }
        *equals++ = '\0';

        unsigned int field;
        char *destination;
        size_t destination_size;
        if (strcmp(pair, "uplink_ssid") == 0) {
            field = FIELD_UPLINK_SSID;
            destination = settings->uplink_ssid;
            destination_size = sizeof(settings->uplink_ssid);
        } else if (strcmp(pair, "uplink_password") == 0) {
            field = FIELD_UPLINK_PASSWORD;
            destination = settings->uplink_password;
            destination_size = sizeof(settings->uplink_password);
        } else if (strcmp(pair, "ap_ssid") == 0) {
            field = FIELD_AP_SSID;
            destination = settings->ap_ssid;
            destination_size = sizeof(settings->ap_ssid);
        } else if (strcmp(pair, "ap_password") == 0) {
            field = FIELD_AP_PASSWORD;
            destination = settings->ap_password;
            destination_size = sizeof(settings->ap_password);
        } else if (strcmp(pair, "token") == 0) {
            field = FIELD_TOKEN;
            destination = token;
            destination_size = 17;
        } else {
            return false;
        }

        if ((seen & field) != 0 ||
            !decode_form_value(equals, destination, destination_size)) {
            return false;
        }
        seen |= field;
        cursor = next;
    }

    return seen == ALL_FIELDS;
}

static esp_err_t index_handler(httpd_req_t *request)
{
    wifi_ap_record_t access_point;
    const char *uplink_status =
        esp_wifi_sta_get_ap_info(&access_point) == ESP_OK ? "Connected" : "Not connected";
    char page[2048];

    int page_length = snprintf(
        page, sizeof(page),
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>WaveWatcher setup</title><style>"
        "body{font:16px system-ui;max-width:38rem;margin:2rem auto;padding:0 1rem;"
        "background:#101820;color:#eef4f7}h1{color:#7ee0c3}label{display:block;"
        "margin:1rem 0 .3rem}input{box-sizing:border-box;width:100%%;padding:.7rem;"
        "border-radius:.4rem;border:1px solid #72818b}button{margin-top:1.2rem;"
        "padding:.8rem 1rem;background:#7ee0c3;border:0;border-radius:.4rem;"
        "font-weight:bold}small{color:#c6d0d5}</style><body>"
        "<h1>WaveWatcher setup</h1><p>Uplink status: %s</p>"
        "<form method=\"post\" action=\"/save\">"
        "<input type=\"hidden\" name=\"token\" value=\"%016llx\">"
        "<label for=\"uplink_ssid\">Home Wi-Fi name (SSID)</label>"
        "<input id=\"uplink_ssid\" name=\"uplink_ssid\" maxlength=\"32\" autocomplete=\"off\">"
        "<label for=\"uplink_password\">Home Wi-Fi password</label>"
        "<input id=\"uplink_password\" name=\"uplink_password\" type=\"password\" "
        "maxlength=\"63\" autocomplete=\"new-password\">"
        "<small>These values replace the saved settings. Leave both home Wi-Fi "
        "fields blank for setup-AP-only mode; an open Wi-Fi network may use a "
        "blank password.</small>"
        "<label for=\"ap_ssid\">WaveWatcher setup network name</label>"
        "<input id=\"ap_ssid\" name=\"ap_ssid\" maxlength=\"32\" required>"
        "<label for=\"ap_password\">Setup network password (8-63 characters)</label>"
        "<input id=\"ap_password\" name=\"ap_password\" type=\"password\" "
        "minlength=\"8\" maxlength=\"63\" autocomplete=\"new-password\" required>"
        "<button type=\"submit\">Save and restart</button></form></body></html>",
        uplink_status,
        (unsigned long long)s_form_token);

    if (page_length < 0 || (size_t)page_length >= sizeof(page)) {
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR,
                                   "Could not render setup page");
    }

    httpd_resp_set_type(request, "text/html; charset=utf-8");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    httpd_resp_set_hdr(request, "X-Content-Type-Options", "nosniff");
    httpd_resp_set_hdr(request, "X-Frame-Options", "DENY");
    httpd_resp_set_hdr(request, "Content-Security-Policy",
                       "default-src 'none'; style-src 'unsafe-inline'; "
                       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'");
    return httpd_resp_send(request, page, page_length);
}

static esp_err_t save_handler(httpd_req_t *request)
{
    if (request->content_len == 0 || request->content_len > FORM_BODY_MAX) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid form size");
    }

    char body[FORM_BODY_MAX + 1];
    size_t received = 0;
    while (received < request->content_len) {
        int result = httpd_req_recv(
            request, body + received, (int)(request->content_len - received));
        if (result <= 0) {
            return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST,
                                       "Could not read form");
        }
        received += (size_t)result;
    }
    body[received] = '\0';

    hub_settings_t settings = *hub_settings_get();
    char token[17] = {0};
    if (!parse_form(body, &settings, token)) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid form");
    }

    char expected_token[17];
    snprintf(expected_token, sizeof(expected_token), "%016llx",
             (unsigned long long)s_form_token);
    if (strcmp(token, expected_token) != 0) {
        return httpd_resp_send_err(request, HTTPD_403_FORBIDDEN, "Refresh the setup page");
    }

    size_t uplink_ssid_length = strlen(settings.uplink_ssid);
    size_t uplink_password_length = strlen(settings.uplink_password);
    size_t ap_ssid_length = strlen(settings.ap_ssid);
    size_t ap_password_length = strlen(settings.ap_password);
    if (uplink_ssid_length > 32 ||
        uplink_password_length > 63 ||
        (uplink_ssid_length == 0 && uplink_password_length != 0) ||
        (uplink_password_length != 0 && uplink_password_length < 8) ||
        ap_ssid_length == 0 ||
        ap_ssid_length > 32 ||
        ap_password_length < 8 ||
        ap_password_length > 63) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST,
                                   "Check SSIDs and password lengths");
    }

    esp_err_t err = hub_settings_save(&settings);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Could not save settings: %s", esp_err_to_name(err));
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR,
                                   "Could not save settings");
    }

    httpd_resp_set_type(request, "text/html; charset=utf-8");
    httpd_resp_set_hdr(request, "Cache-Control", "no-store");
    err = httpd_resp_sendstr(
        request,
        "<!doctype html><html><meta charset=\"utf-8\"><title>Saved</title>"
        "<p>Settings saved. WaveWatcher is restarting; reconnect to its setup "
        "network in a few seconds.</p></html>");
    if (err == ESP_OK) {
        vTaskDelay(pdMS_TO_TICKS(400));
        esp_restart();
    }
    return err;
}

esp_err_t setup_portal_start(void)
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.server_port = 80;
    config.max_uri_handlers = 4;

    esp_err_t err = httpd_start(&s_server, &config);
    if (err != ESP_OK) {
        return err;
    }

    httpd_uri_t index_uri = {
        .uri = "/",
        .method = HTTP_GET,
        .handler = index_handler,
        .user_ctx = NULL,
    };
    httpd_uri_t save_uri = {
        .uri = "/save",
        .method = HTTP_POST,
        .handler = save_handler,
        .user_ctx = NULL,
    };

    err = httpd_register_uri_handler(s_server, &index_uri);
    if (err == ESP_OK) {
        err = httpd_register_uri_handler(s_server, &save_uri);
    }
    if (err != ESP_OK) {
        httpd_stop(s_server);
        s_server = NULL;
        return err;
    }

    s_form_token = esp_random();
    ESP_LOGI(TAG, "Setup portal available at http://192.168.4.1/");
    return ESP_OK;
}
