#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/portmacro.h"
#include "esp_err.h"
#include "esp_log.h"
#include "host/ble_hs.h"
#include "host/ble_uuid.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"
#include "hub_discovery.h"

#define HUB_BLE_SERVICE_UUID 0xFFA0
#define HUB_BLE_STATUS_UUID  0xFFA1
#define HUB_BLE_MODE_UUID    0xFFA2
#define HUB_BLE_MODE_HUB     0x01
#define HUB_BLE_MODE_NODES   0x02
#define HUB_BLE_MODE_BOTH    (HUB_BLE_MODE_HUB | HUB_BLE_MODE_NODES)
#define HUB_BLE_DEVICE_NAME  "WaveWatcherHub Node 1"
#define HUB_BLE_SEEN_LIMIT   HUB_DISCOVERY_MAX_DEVICES

static const char *TAG = "HUB_BLUETOOTH";
static const ble_uuid16_t s_service_uuid = BLE_UUID16_INIT(HUB_BLE_SERVICE_UUID);
static const ble_uuid16_t s_status_uuid = BLE_UUID16_INIT(HUB_BLE_STATUS_UUID);
static const ble_uuid16_t s_mode_uuid = BLE_UUID16_INIT(HUB_BLE_MODE_UUID);
static uint16_t s_status_handle;
static uint16_t s_mode_handle;
static uint8_t s_mode = HUB_BLE_MODE_BOTH;
static uint8_t s_address_type;
static hub_observed_device_t s_seen_devices[HUB_BLE_SEEN_LIMIT];
static size_t s_seen_count;
static bool s_connected;
static portMUX_TYPE s_seen_mux = portMUX_INITIALIZER_UNLOCKED;

static int hub_gap_event(struct ble_gap_event *event, void *arg);
static void apply_mode(void);

static int hub_gatt_access(
    uint16_t connection_handle,
    uint16_t attribute_handle,
    struct ble_gatt_access_ctxt *context,
    void *arg)
{
    if (context->op == BLE_GATT_ACCESS_OP_READ_CHR) {
        if (attribute_handle == s_mode_handle) {
            return os_mbuf_append(context->om, &s_mode, sizeof(s_mode)) == 0
                ? 0
                : BLE_ATT_ERR_INSUFFICIENT_RES;
        }
        if (attribute_handle == s_status_handle) {
            char status[96];
            portENTER_CRITICAL(&s_seen_mux);
            size_t seen_count = s_seen_count;
            portEXIT_CRITICAL(&s_seen_mux);
            int length = snprintf(
                status,
                sizeof(status),
                "WaveWatcherHub Node 1;Wi-Fi CSI active;BLE devices seen: %u",
                (unsigned)seen_count);
            if (length < 0 || (size_t)length >= sizeof(status)) {
                return BLE_ATT_ERR_UNLIKELY;
            }
            return os_mbuf_append(context->om, status, (uint16_t)length) == 0
                ? 0
                : BLE_ATT_ERR_INSUFFICIENT_RES;
        }
    } else if (context->op == BLE_GATT_ACCESS_OP_WRITE_CHR &&
               attribute_handle == s_mode_handle) {
        uint8_t requested_mode = 0;
        uint16_t length = 0;
        int result = ble_hs_mbuf_to_flat(
            context->om, &requested_mode, sizeof(requested_mode), &length);
        if (result != 0 || length != sizeof(requested_mode) ||
            requested_mode < HUB_BLE_MODE_HUB ||
            requested_mode > HUB_BLE_MODE_BOTH) {
            return BLE_ATT_ERR_VALUE_NOT_ALLOWED;
        }
        s_mode = requested_mode;
        ESP_LOGI(TAG, "Bluetooth role changed to mode %u", s_mode);
        apply_mode();
        return 0;
    }

    return BLE_ATT_ERR_READ_NOT_PERMITTED;
}

static const struct ble_gatt_svc_def s_services[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &s_service_uuid.u,
        .characteristics = (struct ble_gatt_chr_def[]) {
            {
                .uuid = &s_status_uuid.u,
                .access_cb = hub_gatt_access,
                .val_handle = &s_status_handle,
                .flags = BLE_GATT_CHR_F_READ,
            },
            {
                .uuid = &s_mode_uuid.u,
                .access_cb = hub_gatt_access,
                .val_handle = &s_mode_handle,
                .flags = BLE_GATT_CHR_F_READ | BLE_GATT_CHR_F_WRITE,
            },
            {0},
        },
    },
    {0},
};

static void start_advertising(void)
{
    struct ble_hs_adv_fields fields = {0};
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.name = (uint8_t *)HUB_BLE_DEVICE_NAME;
    fields.name_len = strlen(HUB_BLE_DEVICE_NAME);
    fields.name_is_complete = 1;
    fields.uuids16 = (ble_uuid16_t *)&s_service_uuid;
    fields.num_uuids16 = 1;
    fields.uuids16_is_complete = 1;

    int result = ble_gap_adv_set_fields(&fields);
    if (result != 0) {
        ESP_LOGE(TAG, "Could not set BLE advertisement fields: %d", result);
        return;
    }

    struct ble_gap_adv_params parameters = {0};
    parameters.conn_mode = BLE_GAP_CONN_MODE_UND;
    parameters.disc_mode = BLE_GAP_DISC_MODE_GEN;
    result = ble_gap_adv_start(
        s_address_type, NULL, BLE_HS_FOREVER, &parameters, hub_gap_event, NULL);
    if (result != 0 && result != BLE_HS_EALREADY) {
        ESP_LOGE(TAG, "Could not start BLE advertising: %d", result);
    }
}

static void start_scanning(void)
{
    struct ble_gap_disc_params parameters = {0};
    parameters.itvl = 0x40;
    parameters.window = 0x30;
    parameters.passive = 1;
    parameters.filter_duplicates = 1;
    int result = ble_gap_disc(
        s_address_type, BLE_HS_FOREVER, &parameters, hub_gap_event, NULL);
    if (result != 0 && result != BLE_HS_EALREADY) {
        ESP_LOGE(TAG, "Could not start passive BLE discovery: %d", result);
    }
}

static void apply_mode(void)
{
    if ((s_mode & HUB_BLE_MODE_HUB) != 0 && !s_connected) {
        start_advertising();
    } else {
        ble_gap_adv_stop();
    }

    if ((s_mode & HUB_BLE_MODE_NODES) != 0) {
        start_scanning();
    } else {
        ble_gap_disc_cancel();
    }
}

static int hub_gap_event(struct ble_gap_event *event, void *arg)
{
    switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
        s_connected = event->connect.status == 0;
        if (s_connected) {
            ESP_LOGI(TAG, "Dashboard connected over Bluetooth");
        } else {
            apply_mode();
        }
        break;

    case BLE_GAP_EVENT_DISCONNECT:
        s_connected = false;
        apply_mode();
        break;

    case BLE_GAP_EVENT_DISC: {
        const uint8_t *address = event->disc.addr.val;
        const uint8_t *advertisement = event->disc.data;
        size_t advertisement_length = event->disc.length_data;
        char advertised_name[HUB_DISCOVERY_NAME_LENGTH] = {0};
        size_t offset = 0;
        while (offset < advertisement_length) {
            uint8_t field_length = advertisement[offset];
            if (field_length == 0) break;
            if ((size_t)field_length + 1 > advertisement_length - offset) break;
            uint8_t field_type = advertisement[offset + 1];
            if (field_type == 0x08 || field_type == 0x09) {
                size_t name_length = field_length - 1;
                if (name_length >= sizeof(advertised_name)) {
                    name_length = sizeof(advertised_name) - 1;
                }
                for (size_t index = 0; index < name_length; ++index) {
                    unsigned char character = advertisement[offset + 2 + index];
                    advertised_name[index] =
                        character >= 32 && character <= 126
                        ? (char)character
                        : '?';
                }
                advertised_name[name_length] = '\0';
                if (field_type == 0x09) break;
            }
            offset += (size_t)field_length + 1;
        }

        portENTER_CRITICAL(&s_seen_mux);
        size_t existing_index = s_seen_count;
        for (size_t index = 0; index < s_seen_count; ++index) {
            if (memcmp(s_seen_devices[index].address, address, 6) == 0) {
                existing_index = index;
                break;
            }
        }
        if (existing_index < s_seen_count) {
            s_seen_devices[existing_index].rssi = event->disc.rssi;
            if (advertised_name[0] != '\0') {
                memcpy(
                    s_seen_devices[existing_index].name,
                    advertised_name,
                    sizeof(advertised_name));
            }
        } else if (s_seen_count < HUB_BLE_SEEN_LIMIT) {
            hub_observed_device_t *device = &s_seen_devices[s_seen_count++];
            memcpy(device->address, address, sizeof(device->address));
            device->rssi = event->disc.rssi;
            memcpy(device->name, advertised_name, sizeof(device->name));
        }
        portEXIT_CRITICAL(&s_seen_mux);
        break;
    }

    case BLE_GAP_EVENT_DISC_COMPLETE:
        if ((s_mode & HUB_BLE_MODE_NODES) != 0) {
            start_scanning();
        }
        break;

    default:
        break;
    }
    return 0;
}

size_t hub_bluetooth_copy_seen_devices(
    hub_observed_device_t *devices,
    size_t capacity)
{
    if (!devices || capacity == 0) return 0;
    portENTER_CRITICAL(&s_seen_mux);
    size_t copy_count = s_seen_count < capacity ? s_seen_count : capacity;
    memcpy(devices, s_seen_devices, copy_count * sizeof(*devices));
    portEXIT_CRITICAL(&s_seen_mux);
    return copy_count;
}

static void on_host_sync(void)
{
    int result = ble_hs_id_infer_auto(0, &s_address_type);
    if (result != 0) {
        ESP_LOGE(TAG, "Could not determine BLE address type: %d", result);
        return;
    }

    apply_mode();
}

static void host_task(void *argument)
{
    nimble_port_run();
    nimble_port_freertos_deinit();
}

void hub_bluetooth_init(void)
{
    ESP_ERROR_CHECK(nimble_port_init());
    ble_hs_cfg.sync_cb = on_host_sync;
    ble_svc_gap_init();
    ble_svc_gatt_init();
    ESP_ERROR_CHECK(ble_svc_gap_device_name_set(HUB_BLE_DEVICE_NAME));

    int result = ble_gatts_count_cfg(s_services);
    if (result == 0) {
        result = ble_gatts_add_svcs(s_services);
    }
    if (result != 0) {
        ESP_LOGE(TAG, "Could not register Bluetooth control service: %d", result);
        ESP_ERROR_CHECK(ESP_FAIL);
    }

    nimble_port_freertos_init(host_task);
    ESP_LOGI(TAG, "Bluetooth control and passive node discovery initialized");
}
