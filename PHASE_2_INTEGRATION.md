# Phase 2: WebSocket Transport & Sync Beacon Integration

## Objective
Replace HTTP REST polling (3.6-5.2 fps, 88% rate-limited) with persistent binary WebSocket/UDP transport and implement `sync_seq` frame alignment across 3 nodes.

## Implementation Status

### ✓ Completed
- **ws_csi_transport.py** (294 lines)
  - Binary WebSocket protocol definitions
  - CSIStreamFrame class for binary serialization
  - KeepAliveMessage and SyncStatusMessage types
  - FrameAlignmentBuffer for multi-node frame grouping
  - **All 16 unit tests passing**

### In Progress: Dashboard Server Integration
- Integrate `FrameAlignmentBuffer` into `dashboard_server.py`
- Add binary WebSocket CSI ingest endpoint (`/ws/csi-ingest`)
- Upgrade HTTP `/api/ingest/csi` to also feed FrameAlignmentBuffer
- Add aligned frame broadcasting to WebSocket clients

### Deferred: Firmware Implementation
- ESP32 ring buffer for CSI callback (Core 0, ISR-safe)
- Dedicated processing task on Core 1
- ESP-NOW sync beacon broadcast (node-1 as master)
- Sync beacon receive handler on all nodes
- Node-3 watchdog/reconnect logic
- Firmware recompilation and OTA deployment

## Architecture

### WebSocket Transport Flow
```
ESP32 Node (HTTP or WebSocket)
    ↓
dashboard_server.py:
  - Binary frame deserialization
  - Rate limiting & authentication
  - Forward to FrameAlignmentBuffer
  ↓
FrameAlignmentBuffer (5ms jitter window):
  - Group frames by sync_seq
  - Hold for 50ms max (incomplete groups)
  - Emit aligned groups → WebSocket broadcast
  ↓
Connected WebSocket clients:
  - Receive aligned frame groups
  - Render spatial RTI heatmap
  - Display Doppler motion vectors
```

### Endpoints
- **HTTP (existing):**
  - `/api/ingest/csi` (single frame, JSON)
  - `/api/ingest/csi/batch` (multiple frames, JSON)
  
- **WebSocket (new):**
  - `/ws/csi-ingest` (binary CSI stream, frames aligned by sync_seq)
  - `/ws/telemetry` (existing JSON telemetry broadcast)

### Message Formats

#### Binary CSI Frame Header (32 bytes)
```
Field              Type       Bytes  Offset
sequence_number    uint32     4      0
sync_seq           uint32     4      4
timestamp_us       int64      8      8
node_id_len        uint8      1      16
node_id            bytes[64]  64     17
rssi               uint8      1      81
tx_mac             bytes[6]   6      82
noise_floor        uint8      1      88
variance           float      4      89
subcarrier_count   uint16     2      93

Total header: 95 bytes
Subcarrier data: 8 bytes per subcarrier (I/Q amplitude float pairs)
```

#### FrameAlignmentBuffer Output
```json
{
  "sync_seq": 42,
  "jitter_us": 1234,
  "frames": [
    {
      "node_id": "wavewatcherhub-node-1",
      "sequence": 100,
      "timestamp_us": 1234567890,
      "rssi": -65,
      "tx_mac": "F4:52:46:E4:92:FC",
      "subcarriers": [1.0, 2.5, 3.5, ...]
    },
    ...
  ]
}
```

## Implementation Steps

### Step 1: Import and Initialize FrameAlignmentBuffer
- Add import in dashboard_server.py
- Instantiate in DashboardServer.__init__
- Configure 5ms jitter threshold, 50ms max wait

### Step 2: Add Binary WebSocket CSI Ingest Handler
- Create `/ws/csi-ingest` GET endpoint for upgrade
- Implement binary frame parsing loop (similar to `/ws/telemetry`)
- Deserialize CSIStreamFrame.from_binary()
- Forward to FrameAlignmentBuffer

### Step 3: Modify HTTP CSI Endpoints
- Keep existing `/api/ingest/csi` and `/api/ingest/csi/batch` unchanged
- After storing in frame_store, also forward to FrameAlignmentBuffer
- This allows dual-mode operation during firmware transition

### Step 4: Broadcast Aligned Frames
- FrameAlignmentBuffer emits aligned groups via iterator/callback
- Convert to JSON and broadcast to WebSocket clients
- Track broadcast statistics (groups per second, alignment ratio)

### Step 5: Update Dashboard UI
- Display sync alignment health indicator
- Show real-time frame groups and jitter statistics
- Render spatial field based on aligned CSI data

## Testing Strategy

### Unit Tests (Complete)
- ✓ Binary serialization/deserialization
- ✓ Multi-node frame alignment
- ✓ Jitter threshold enforcement
- ✓ Timeout-based group emission
- ✓ Unsynchronized frame handling

### Integration Tests (Needed)
- Dual-mode operation: HTTP + WebSocket simultaneously
- Rate limiting per node across both transports
- WebSocket connection lifecycle
- Binary frame parsing with malformed data
- Broadcast delivery to multiple WebSocket clients

### System Tests (Needed)
- 3-node synchronization with sync_seq beacons
- Empty-room baseline calibration
- Spatial RTI reconstruction accuracy
- Dashboard responsiveness with high frame rates

## Notes
- FrameAlignmentBuffer uses wall-clock time (Python time.time() * 1_000_000)
- Node-3 watchdog logic deferred to firmware Phase 2
- CSI Ratio computation (H_A / H_B) deferred to Phase 3
- Phase 2 preserves backward compatibility with existing HTTP endpoints
