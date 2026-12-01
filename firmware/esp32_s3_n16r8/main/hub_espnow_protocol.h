#pragma once

#include <stddef.h>
#include <stdint.h>

#define HUB_ESPNOW_MAGIC "WWH1"
#define HUB_ESPNOW_VERSION 1
#define HUB_ESPNOW_NODE_ID_LENGTH 32
#define HUB_ESPNOW_MAX_READINGS 8
#define HUB_ESPNOW_SIGNATURE_LENGTH 16
#define HUB_ESPNOW_MAX_PACKET_LENGTH 250
#define HUB_ESPNOW_SENSOR_QUEUE_LENGTH 16
#define HUB_ESPNOW_BATCH_SIZE 4

#define HUB_SYNC_BEACON_MAGIC "SYNC"
#define HUB_SYNC_BEACON_INTERVAL_MS 100
#define HUB_SYNC_BEACON_MAX_RETRIES 3

#pragma pack(push, 1)
typedef struct {
    uint8_t magic[4];
    uint8_t version;
    uint8_t node_id_length;
    char node_id[HUB_ESPNOW_NODE_ID_LENGTH];
    uint32_t sequence;
    uint8_t reading_count;
} hub_espnow_header_t;

typedef struct {
    uint8_t sensor_type;
    uint8_t unit;
    int32_t value_milli;
} hub_espnow_reading_t;
#pragma pack(pop)

#pragma pack(push, 1)
typedef struct {
    uint8_t magic[4];
    uint32_t sync_seq;
    int64_t timestamp_us;
} hub_sync_beacon_t;
#pragma pack(pop)

#define HUB_ESPNOW_HEADER_LENGTH ((size_t)sizeof(hub_espnow_header_t))
#define HUB_ESPNOW_READING_LENGTH ((size_t)sizeof(hub_espnow_reading_t))
