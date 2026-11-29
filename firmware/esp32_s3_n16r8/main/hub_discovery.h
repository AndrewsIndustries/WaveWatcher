#pragma once

#include <stddef.h>
#include <stdint.h>

#define HUB_DISCOVERY_MAX_DEVICES 32
#define HUB_DISCOVERY_NAME_LENGTH 33

typedef struct {
    uint8_t address[6];
    int8_t rssi;
    char name[HUB_DISCOVERY_NAME_LENGTH];
} hub_observed_device_t;

size_t hub_bluetooth_copy_seen_devices(
    hub_observed_device_t *devices,
    size_t capacity);
size_t wifi_bridge_copy_ap_clients(
    hub_observed_device_t *devices,
    size_t capacity);
