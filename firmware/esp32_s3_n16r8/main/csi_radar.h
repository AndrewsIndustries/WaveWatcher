#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

bool csi_radar_enqueue_espnow_packet(
    const uint8_t source_mac[6],
    const uint8_t *packet,
    size_t packet_length);

bool csi_radar_handle_sync_beacon(
    const uint8_t *packet,
    size_t packet_length);

uint32_t csi_radar_sync_sequence(void);
void csi_radar_pause(void);
void csi_radar_resume(void);
