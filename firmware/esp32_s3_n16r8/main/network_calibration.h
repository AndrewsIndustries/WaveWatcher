#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_now.h"

void network_calibration_init(void);
void network_calibration_start(void);
bool network_calibration_handle_packet(
    const esp_now_recv_info_t *info,
    const uint8_t *data,
    int length);
