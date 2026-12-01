# Phase 2b: ESP32 Firmware Sync and Ring Buffer

## Completed

- Replaced CSI callback queue submission with a 256-slot ring buffer.
- Added IRAM-safe spinlock protection around ring-buffer writes and reads.
- Reduced the CSI callback to timestamping and copying raw I/Q bytes.
- Moved amplitude calculation, variance calculation, frame sequencing, and batching
  to the pinned Core 1 telemetry task.
- Removed task-side HTTP frame decimation that previously counted frames as
  rate-limited.
- Added `sequence_number` and `sync_seq` fields to firmware JSON frames.
- Added a Node-1 ESP-NOW master beacon at 10 Hz.
- Added receiver handling for `SYNC` ESP-NOW beacons.
- Added Node-3 watchdog reconnection for weak Wi-Fi or missing sync beacons.
- Added optional synchronization fields to hub JSON frame validation.
- Added HTTP and binary WebSocket frame paths to the alignment pipeline.

## Sync Beacon Format

```text
magic[4]      "SYNC"
sync_seq      uint32, monotonically increasing
timestamp_us  int64, ESP-IDF local timestamp
```

The beacon is 16 bytes and is broadcast as an ESP-NOW broadcast peer.

## Validation

- Hub/dashboard tests: 47 tests passed.
- Phase 2 transport tests: 21 tests passed.
- ESP32-S3 firmware build: successful for ESP32-S3 target.
- Firmware artifact: `firmware/esp32_s3_n16r8/build/WaveWatcherHub.bin`.

## Hardware Deployment

1. Flash `WaveWatcherHub.bin` to Node 1.
2. Flash matching firmware builds to Nodes 2 and 3.
3. Confirm all nodes use the same Wi-Fi channel and ESP-NOW broadcast peer.
4. Verify Node 1 logs show sync beacon broadcasts.
5. Verify Nodes 2 and 3 receive and tag CSI frames with matching `sync_seq`.

## OTA Deployment Status

- Rebuilt image queued successfully for Nodes 1, 2, and 3.
- Node 1 assignment subsequently cleared, but live telemetry has not confirmed
  `sequence_number` or `sync_seq` fields.
- Node 2 and Node 3 assignments remained queued after repeated OTA polling
  windows.
- Node 2 and Node 3 manifest responses are valid and signed for
  `fb1c2f2-dirty`.
- Live frames still lack `sequence_number` and `sync_seq`, so OTA rollout is
  not confirmed complete.
- No ESP32 USB/UART adapter was detected (only Bluetooth COM4/COM5), so serial
  flashing could not be performed in this session.
