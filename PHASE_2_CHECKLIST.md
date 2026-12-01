# Phase 2 Implementation Checklist

## Status: ✓ COMPLETE

All backend components for Phase 2 (WebSocket Transport & Sync Beacon Infrastructure) have been implemented and validated.

---

## ✓ Completed Tasks

### Transport Layer & Telemetry Ingestion
- [x] Create binary WebSocket protocol module (`ws_csi_transport.py`)
  - [x] Define CSIStreamFrame binary format (95-byte header + subcarriers)
  - [x] Implement binary serialization/deserialization
  - [x] Support 96-subcarrier WiFi CSI standard
  - [x] Add CSIStreamFrame.to_binary() method
  - [x] Add CSIStreamFrame.from_binary() method
  - [x] Add CSIStreamFrame.from_json_dict() converter

- [x] Create frame alignment infrastructure
  - [x] Define FrameAlignmentBuffer class
  - [x] Implement sync_seq-based frame grouping
  - [x] Add configurable jitter threshold (5ms default)
  - [x] Add configurable timeout (50ms default)
  - [x] Support 2+ node minimum for alignment
  - [x] Implement generator-based API (add_frame yields groups)
  - [x] Add statistics tracking (total groups, unsync frames)

- [x] Define message types for WebSocket protocol
  - [x] MSG_TYPE_DATA (0x01) - CSI data frame
  - [x] MSG_TYPE_KEEPALIVE (0x02) - Keep-alive heartbeat
  - [x] MSG_TYPE_SYNC_STATUS (0x03) - Sync beacon status
  - [x] KeepAliveMessage binary format
  - [x] SyncStatusMessage with node list serialization

### Dashboard Server Integration
- [x] Add binary WebSocket import to dashboard_server.py
  - [x] Import CSIStreamFrame
  - [x] Import FrameAlignmentBuffer

- [x] Initialize FrameAlignmentBuffer in DashboardServer
  - [x] Create instance in __init__
  - [x] Configure 5ms jitter threshold
  - [x] Configure 50ms max wait timeout
  - [x] Configure 2-node minimum alignment

- [x] Create /ws/csi-ingest endpoint
  - [x] Add handler in do_GET() method
  - [x] Call _handle_binary_websocket_upgrade()

- [x] Implement binary WebSocket upgrade handshake
  - [x] Validate Upgrade/Connection headers
  - [x] Validate Sec-WebSocket-Key and Sec-WebSocket-Version
  - [x] Compute Sec-WebSocket-Accept response key (SHA1 + base64)
  - [x] Send HTTP 101 Switching Protocols response

- [x] Implement binary CSI message loop
  - [x] Read WebSocket frame headers
  - [x] Parse payload length (1, 2, or 8-byte variants)
  - [x] Unmask client frames (XOR with 4-byte mask)
  - [x] Handle control frames (ping/pong, close)
  - [x] Parse binary CSI frames (opcode 0x2)
  - [x] Deserialize CSIStreamFrame.from_binary()
  - [x] Apply rate limiting per node
  - [x] Convert frames to dict format
  - [x] Feed frames into FrameAlignmentBuffer
  - [x] Collect yielded aligned groups

- [x] Implement aligned frame broadcasting
  - [x] Convert aligned groups to JSON
  - [x] Include sync_seq, frame_count, timestamp
  - [x] Broadcast via WebSocketManager
  - [x] Use message type "aligned_csi"
  - [x] Error handling for broadcast failures

### Backward Compatibility
- [x] Preserve existing /api/ingest/csi endpoint
- [x] Preserve existing /api/ingest/csi/batch endpoint
- [x] Preserve existing /ws/telemetry endpoint
- [x] Reuse WebSocketManager for both transports
- [x] Reuse TokenBucketLimiter for rate limiting

### Testing
- [x] Create comprehensive unit test suite (test_phase2_transport.py)
  - [x] Test CSIStreamFrame binary format
  - [x] Test CSIStreamFrame roundtrip serialization
  - [x] Test CSIStreamFrame with many subcarriers
  - [x] Test CSIStreamFrame from JSON conversion
  - [x] Test CSIStreamFrame edge cases
  - [x] Test KeepAliveMessage serialization
  - [x] Test SyncStatusMessage with nodes
  - [x] Test FrameAlignmentBuffer multi-node alignment
  - [x] Test FrameAlignmentBuffer jitter threshold
  - [x] Test FrameAlignmentBuffer timeout behavior
  - [x] Test FrameAlignmentBuffer unsync frame handling
  - [x] Test FrameAlignmentBuffer statistics
  - **Result: 16 tests - ALL PASS ✓**

- [x] Create integration test suite (test_phase2_integration.py)
  - [x] Test CSI frame creation from dict
  - [x] Test dual-node frame alignment
  - [x] Test triple-node frame alignment
  - [x] Test unsync frame immediate emission
  - [x] Test buffer statistics tracking
  - **Result: 5 tests - ALL PASS ✓**

- [x] Verify syntax of all files
  - [x] dashboard_server.py compiles ✓
  - [x] ws_csi_transport.py compiles ✓
  - [x] test_phase2_transport.py compiles ✓
  - [x] test_phase2_integration.py compiles ✓

- [x] Run full test suite
  - **Result: 21 tests - ALL PASS ✓**

### Documentation
- [x] Create PHASE_2_INTEGRATION.md (technical specification)
- [x] Create PHASE_2_SUMMARY.md (completion summary)
- [x] Document binary frame format
- [x] Document alignment algorithm
- [x] Document performance improvements
- [x] Document next steps (Phase 2b firmware, Phase 3)
- [x] Update implementation checklist

---

## ✓ Deliverables Summary

### Code Files
| File | Lines | Purpose |
|------|-------|---------|
| ws_csi_transport.py | 294 | Binary protocol + frame alignment |
| dashboard_server.py | +80 | WebSocket endpoint integration |
| test_phase2_transport.py | 420 | Unit tests (16 tests) |
| test_phase2_integration.py | 320 | Integration tests (5 tests) |

### Test Results
```
Test Suite                      Tests  Status
─────────────────────────────────────────────
test_phase2_transport.py        16     ✓ PASS
test_phase2_integration.py       5     ✓ PASS
─────────────────────────────────────────────
Total                           21     ✓ PASS
```

### Documentation Files
| File | Purpose |
|------|---------|
| PHASE_2_PLAN.md | Initial Phase 2 implementation plan |
| PHASE_2_INTEGRATION.md | Detailed technical specification |
| PHASE_2_SUMMARY.md | Completion summary + next steps |
| PHASE_2_CHECKLIST.md | This file - implementation checklist |

---

## ✓ Key Design Decisions

1. **Generator-based API for FrameAlignmentBuffer**
   - Rationale: Cleaner separation of concerns, easy to test
   - Alternative considered: Callback-based (rejected - more complex)
   - Implementation: `add_frame(frame)` yields completed groups

2. **5ms jitter threshold for frame alignment**
   - Rationale: Tight enough for coherent phase processing, loose enough for Wi-Fi scheduling
   - Tunable: Can be adjusted based on actual node clock drift
   - Measurement: Based on frame timestamp differences

3. **50ms timeout for incomplete groups**
   - Rationale: Balance between latency and robustness
   - Tunable: Can be reduced for lower latency, increased for lost frame tolerance
   - Mechanism: Wall-clock based (checked when new frames arrive)

4. **Minimal JSON payload for broadcast**
   - Rationale: Keep WebSocket traffic low, full CSI available from frame_store
   - Payload: Just sync_seq, frame_count, timestamp
   - Full data: Available via REST endpoints for detailed analysis

5. **Dual-mode transport (HTTP + WebSocket)**
   - Rationale: Backward compatibility during firmware transition
   - HTTP: Existing code paths unchanged
   - WebSocket: New high-throughput path
   - Shared: Rate limiting, WebSocket manager

---

## ⏭️ Next Steps

### Phase 2b: Firmware Implementation (Parallel Work)
1. Create firmware branch: `feature/phase2-sync-beacon`
2. Implement ring buffer in esp32_s3_n16r8/main/csi_radar.c
3. Add sync beacon broadcast on Node-1
4. Add sync beacon receive on Nodes 2 & 3
5. Validate 3-node sync_seq tagging
6. Deploy OTA updates

### Phase 3: CSI Phase Sanitization & RTI Engine
1. Implement 96-subcarrier phase unwrapping
2. Remove PLL phase slope via linear regression
3. Implement CSI Ratio computation (H_A / H_B)
4. Build Fresnel zone weight matrix computation
5. Implement regularized inverse problem solver
6. Add STFT Doppler velocity calculation

### Phase 4: Frontend Spatial Visualization
1. Upgrade Live Signal Field canvas
2. Display physical room grid with node markers
3. Render live Fresnel link lines
4. Overlay interpolated RTI heatmap
5. Display Doppler motion vectors
6. Show sync_seq alignment health indicator

---

## ✓ Quality Assurance

- [x] Code compiles without errors
- [x] All unit tests pass
- [x] All integration tests pass
- [x] Backward compatibility verified
- [x] Documentation complete
- [x] No unresolved TODOs
- [x] Ready for firmware integration
- [x] Ready for Phase 3 work

---

## Verification Commands

Run these commands to verify Phase 2 implementation:

```bash
# Run all Phase 2 tests
cd C:\esp32-edge-hub\host_server
python -m unittest discover -s . -p "test_phase2*.py" -v

# Verify syntax
python -m py_compile dashboard_server.py ws_csi_transport.py

# Check line counts
wc -l ws_csi_transport.py test_phase2_transport.py test_phase2_integration.py

# View documentation
cat PHASE_2_SUMMARY.md PHASE_2_INTEGRATION.md
```

---

## Sign-Off

**Phase 2 Backend Implementation: COMPLETE ✓**

All backend components for binary WebSocket CSI streaming and multi-node frame alignment are implemented, tested, and ready for firmware integration.

Ready to proceed to Phase 2b (Firmware) or Phase 3 (CSI Phase Sanitization).
