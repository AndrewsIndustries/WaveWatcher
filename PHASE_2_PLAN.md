# Phase 2: WebSocket Transport, Ring Buffer Streaming, and Sync Beacon

## Overview

Phase 2 replaces HTTP polling with persistent binary WebSocket streaming and adds ESP-NOW master sync beacon infrastructure for phase-synchronized multi-node CSI capture.

## Implementation Plan

### Part 2A: Python Hub WebSocket Endpoint

#### 1. Binary WebSocket Protocol Definition

**Endpoint:** `ws://127.0.0.1:3443/ws/csi-stream` or `wss://` over TLS

**Frame Format (binary):**
```c
struct csi_stream_frame {
  uint32_t sequence_number;        // Frame counter for ordering
  uint32_t sync_seq;               // Sync beacon ID (0 if unsync'd)
  int64_t timestamp_us;            // Microsecond timestamp
  uint8_t rx_node_id_length;       // Length of node ID string
  char rx_node_id[64];             // Node ID (not null-terminated in binary)
  uint8_t tx_mac[6];               // Transmitter MAC address
  int8_t rssi;                     // RSSI in dBm
  int8_t noise_floor;              // Noise floor in dBm
  float variance;                  // CSI variance score
  uint16_t subcarrier_count;       // Number of subcarriers (96 for 802.11n)
  float subcarriers[256];          // Raw amplitudes (I/Q magnitude)
}
```

**Message Types:**
1. **Data Frame** (type=0x01): CSI data as above
2. **Keep-Alive** (type=0x02): `{type: 0x02, timestamp_us: int64}`
3. **Sync Status** (type=0x03): `{type: 0x03, sync_seq: uint32, nodes_in_sync: [node_id, ...]}`

#### 2. WebSocketManager Extension

```python
class WebSocketManager:
    def broadcast_csi_frame(self, frame_data):
        """Send binary CSI frame to all connected clients"""
        # Serialize frame to binary format
        # Send over all active WebSocket connections
    
    def broadcast_sync_status(self, sync_seq, synchronized_nodes):
        """Notify clients of current sync status"""
        # Send periodic status updates
```

#### 3. Telemetry Ingestion Integration

Modify `handle_post_csi` to:
1. Store frame in memory buffer (current behavior)
2. Forward to WebSocket clients immediately (new)
3. Rate limiting applies to both HTTP and WebSocket (shared token bucket)

### Part 2B: ESP32 Firmware Enhancements

#### 1. Ring Buffer Architecture (esp32 firmware side)

**On each receiver node (node-1, node-2, node-3):**

```c
#define CSI_RING_BUFFER_SIZE 256  // Ring buffer slots
#define CSI_MAX_SUBCARRIERS 96

typedef struct {
    int64_t timestamp_us;
    uint32_t sync_seq;              // NEW: Sync beacon ID
    uint8_t tx_mac[6];
    int8_t rssi;
    int8_t noise_floor;
    float subcarriers[CSI_MAX_SUBCARRIERS];
    float variance;
} csi_capture_t;

typedef struct {
    csi_capture_t frames[CSI_RING_BUFFER_SIZE];
    volatile uint32_t write_index;
    volatile uint32_t read_index;
    portMUX_TYPE spinlock;
} csi_ring_buffer_t;
```

**CSI Callback (ISR):**
```c
static void IRAM_ATTR wifi_csi_cb(void *ctx, wifi_csi_info_t *csi_info)
{
    if (!csi_info) return;
    
    // Ring buffer write - no queuing, no processing
    csi_ring_buffer_t *ring = (csi_ring_buffer_t *)ctx;
    uint32_t next_index = (ring->write_index + 1) % CSI_RING_BUFFER_SIZE;
    
    if (next_index == ring->read_index) {
        // Buffer full - drop oldest
        ring->read_index = (ring->read_index + 1) % CSI_RING_BUFFER_SIZE;
    }
    
    csi_capture_t *slot = &ring->frames[ring->write_index];
    slot->timestamp_us = esp_timer_get_time();
    slot->sync_seq = g_last_sync_seq;  // Set by sync beacon handler
    // Copy CSI data...
    
    ring->write_index = next_index;
}
```

**Processing Task (Core 1, 10 Hz):**
```c
static void csi_processing_task(void *arg)
{
    csi_ring_buffer_t *ring = (csi_ring_buffer_t *)arg;
    
    while (1) {
        // Batch read from ring buffer
        csi_frame_t batch[16];
        int batch_count = 0;
        
        while (ring->read_index != ring->write_index && batch_count < 16) {
            csi_capture_t *src = &ring->frames[ring->read_index];
            batch[batch_count] = convert_to_frame(src);
            ring->read_index = (ring->read_index + 1) % CSI_RING_BUFFER_SIZE;
            batch_count++;
        }
        
        if (batch_count > 0) {
            // Process, filter, rate limit, POST to hub
            post_to_hub_websocket(batch, batch_count);
        }
        
        vTaskDelay(100 / portTICK_PERIOD_MS);  // 10 Hz
    }
}
```

#### 2. ESP-NOW Master Sync Beacon (Hub broadcast)

**On hub (node-1 or dedicated radio):**

```c
#define SYNC_BEACON_INTERVAL_MS 100  // 10 Hz
#define SYNC_BEACON_MAX_RETRIES 3

typedef struct {
    uint8_t magic[4];        // "SYNC"
    uint32_t sync_seq;       // Monotonically increasing ID
    int64_t timestamp_us;    // Hub's microsecond timer
} sync_beacon_t;

static volatile uint32_t s_next_sync_seq = 1;

void sync_beacon_broadcast_task(void *arg)
{
    uint8_t broadcast_mac[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    
    while (1) {
        sync_beacon_t beacon = {
            .magic = {'S', 'Y', 'N', 'C'},
            .sync_seq = s_next_sync_seq++,
            .timestamp_us = esp_timer_get_time(),
        };
        
        for (int retry = 0; retry < SYNC_BEACON_MAX_RETRIES; retry++) {
            esp_now_send(broadcast_mac, (uint8_t *)&beacon, sizeof(beacon));
        }
        
        vTaskDelay(SYNC_BEACON_INTERVAL_MS / portTICK_PERIOD_MS);
    }
}
```

**On each receiver node (node-1, node-2, node-3):**

```c
static volatile uint32_t g_last_sync_seq = 0;

static void espnow_recv_cb(const esp_now_recv_info_t *recv_info, 
                           const uint8_t *data, int data_len)
{
    if (data_len >= sizeof(sync_beacon_t)) {
        sync_beacon_t *beacon = (sync_beacon_t *)data;
        if (beacon->magic[0] == 'S' && beacon->magic[1] == 'Y' &&
            beacon->magic[2] == 'N' && beacon->magic[3] == 'C') {
            g_last_sync_seq = beacon->sync_seq;  // Atomic update
        }
    }
}
```

#### 3. Node Watchdog / Reconnect Logic (node-3)

**On node-3 (or any unstable node):**

```c
#define NODE3_WIFI_RECONNECT_TIMEOUT_MS 30000
#define NODE3_ESPNOW_HEALTH_CHECK_MS 5000

static int64_t s_last_sync_beacon_us = 0;

void node3_health_check_task(void *arg)
{
    while (1) {
        int64_t now = esp_timer_get_time();
        
        // Check RSSI - if below threshold, reconnect Wi-Fi
        wifi_ap_record_t info;
        if (esp_wifi_sta_get_ap_info(&info) == ESP_OK) {
            if (info.rssi < -70) {  // Very weak signal
                ESP_LOGW(TAG, "Node-3: Weak RSSI (%d dBm), reconnecting...", info.rssi);
                esp_wifi_disconnect();
                vTaskDelay(1000 / portTICK_PERIOD_MS);
                esp_wifi_connect();
            }
        }
        
        // Check sync beacon health
        if ((now - s_last_sync_beacon_us) > NODE3_ESPNOW_HEALTH_CHECK_MS * 1000) {
            ESP_LOGW(TAG, "Node-3: No sync beacons received, may be out of range");
            // Optionally trigger channel hop or restart
        }
        
        vTaskDelay(5000 / portTICK_PERIOD_MS);
    }
}
```

### Part 2C: Frame Alignment Buffer (Python Hub)

**Purpose:** Correlate frames from multiple nodes by `sync_seq` within a time window.

```python
class FrameAlignmentBuffer:
    def __init__(self, max_jitter_ms=5):
        self.max_jitter_us = max_jitter_ms * 1000
        self.pending_frames = {}  # sync_seq -> [frames...]
        self.alignment_window = deque(maxlen=100)  # Recent sync groups
    
    def add_frame(self, frame):
        """Add frame to alignment buffer and emit groups when complete"""
        sync_seq = frame.get("sync_seq", 0)
        
        if sync_seq == 0:
            # Unsynchronized frame - emit immediately
            yield {"frames": [frame], "sync_seq": None}
            return
        
        if sync_seq not in self.pending_frames:
            self.pending_frames[sync_seq] = []
        
        self.pending_frames[sync_seq].append(frame)
        
        # Emit group if:
        # 1. We have >= 3 nodes (or configurable threshold)
        # 2. Timeout has expired
        
        if len(self.pending_frames[sync_seq]) >= 3 or \
           time.time() - self.pending_frames[sync_seq][0]["_added_at"] > 0.010:
            group = self.pending_frames.pop(sync_seq)
            self.alignment_window.append(group)
            yield {"frames": group, "sync_seq": sync_seq}
```

## Implementation Steps

1. **Backend (Python Hub):**
   - Add binary WebSocket message serialization
   - Extend WebSocketManager with CSI frame broadcasting
   - Integrate FrameAlignmentBuffer into ingest pipeline
   - Add `/ws/csi-stream` endpoint

2. **Firmware (ESP32 Nodes):**
   - Implement ring buffer in `csi_radar.c`
   - Add sync beacon broadcast task on hub
   - Add sync beacon receive handler on nodes
   - Add node-3 watchdog/reconnect logic
   - Modify CSI callback to tag frames with `sync_seq`

3. **Testing:**
   - Unit tests for FrameAlignmentBuffer (Python)
   - Integration test: 3 nodes broadcasting for 30s, verify sync_seq alignment
   - Verify zero HTTP errors vs. current ~200+ per boot

## Backward Compatibility

✅ HTTP REST endpoints remain unchanged
✅ Existing clients can continue using polling
✅ WebSocket is optional acceleration path
❌ Firmware must be redeployed (new ring buffer architecture)

## Success Metrics

- **Transport:** WebSocket handles 50 fps / node (vs. 3.6-5.2 currently)
- **Drops:** Ring buffer eliminates queue drops, <1% packet loss
- **Sync:** ≥95% of frames within 5ms jitter across 3 nodes
- **Node-3:** ≥99% CSI capture success rate after watchdog logic
- **Latency:** <100ms end-to-end from capture to hub ingestion

## Files to Create/Modify

**Firmware:**
- `firmware/esp32_s3_n16r8/main/csi_radar.c` - Ring buffer, sync beacon
- `firmware/esp32_s3_n16r8/main/hub_espnow_protocol.h` - Extend for sync_seq
- `firmware/esp32_s3_n16r8/main/csi_radar.h` - New ring buffer structures

**Backend:**
- `host_server/dashboard_server.py` - WebSocket binary framing, alignment buffer
- `host_server/ws_csi_transport.py` (new) - Binary protocol helpers

**Tests:**
- `host_server/test_frame_alignment.py` (new) - Alignment buffer unit tests

## Next Phase (Phase 3)

Phase 3 will process the synchronized frames:
- Linear CSI phase sanitization (96 subcarriers)
- Removal of PLL/detection phase slopes
- CSI Ratio computation (H_A / H_B cross-node ratios)
- Fresnel zone weight matrix computation
- RTI inverse problem solver
