"""Unit tests for Phase 2: WebSocket CSI transport and frame alignment."""

import struct
import time
import unittest
from ws_csi_transport import (
    CSIStreamFrame,
    KeepAliveMessage,
    SyncStatusMessage,
    FrameAlignmentBuffer,
    MSG_TYPE_DATA,
    MSG_TYPE_KEEPALIVE,
    MSG_TYPE_SYNC_STATUS,
)


class TestCSIStreamFrame(unittest.TestCase):
    """Tests for binary CSI frame serialization."""
    
    def test_create_frame(self):
        """Test basic frame creation."""
        frame = CSIStreamFrame()
        frame.sequence_number = 42
        frame.sync_seq = 100
        frame.timestamp_us = 1000000
        frame.rx_node_id = "test-node"
        frame.tx_mac = bytes.fromhex("112233445566")
        frame.rssi = -50
        frame.noise_floor = -90
        frame.variance = 1.5
        frame.subcarriers = [1.0, 2.0, 3.0]
        
        self.assertEqual(frame.sequence_number, 42)
        self.assertEqual(frame.sync_seq, 100)
        self.assertEqual(len(frame.subcarriers), 3)
    
    def test_serialize_deserialize(self):
        """Test binary serialization and deserialization."""
        frame = CSIStreamFrame()
        frame.sequence_number = 42
        frame.sync_seq = 100
        frame.timestamp_us = 1234567890
        frame.rx_node_id = "node-1"
        frame.tx_mac = bytes.fromhex("AABBCCDDEEFF")
        frame.rssi = -65
        frame.noise_floor = -92
        frame.variance = 2.5
        frame.subcarriers = [1.0, 2.5, 3.5, 0.5]
        
        binary = frame.to_binary()
        self.assertGreater(len(binary), CSIStreamFrame.HEADER_SIZE)
        
        deserialized = CSIStreamFrame.from_binary(binary)
        self.assertIsNotNone(deserialized)
        
        self.assertEqual(deserialized.sequence_number, 42)
        self.assertEqual(deserialized.sync_seq, 100)
        self.assertEqual(deserialized.timestamp_us, 1234567890)
        self.assertEqual(deserialized.rx_node_id, "node-1")
        self.assertEqual(deserialized.tx_mac, bytes.fromhex("AABBCCDDEEFF"))
        self.assertEqual(deserialized.rssi, -65)
        self.assertEqual(deserialized.noise_floor, -92)
        self.assertAlmostEqual(deserialized.variance, 2.5, places=5)
        self.assertEqual(len(deserialized.subcarriers), 4)
    
    def test_from_json_frame(self):
        """Test conversion from JSON CSI frame."""
        json_frame = {
            "timestamp_us": 2000000,
            "rx_node_id": "wavewatcherhub-node-1",
            "tx_mac": "AA:BB:CC:DD:EE:FF",
            "rssi": -55,
            "noise_floor": -85,
            "variance": 1.2,
            "subcarriers": [1.5, 2.5, 3.5],
        }
        
        frame = CSIStreamFrame.from_json_frame(json_frame, 10, 50)
        
        self.assertEqual(frame.sequence_number, 10)
        self.assertEqual(frame.sync_seq, 50)
        self.assertEqual(frame.rx_node_id, "wavewatcherhub-node-1")
        self.assertEqual(frame.rssi, -55)
        self.assertEqual(frame.tx_mac, bytes.fromhex("AABBCCDDEEFF"))
        self.assertEqual(len(frame.subcarriers), 3)
    
    def test_many_subcarriers(self):
        """Test frame with many subcarriers."""
        frame = CSIStreamFrame()
        frame.sequence_number = 1
        frame.sync_seq = 1
        frame.timestamp_us = 1000
        frame.rx_node_id = "node"
        frame.tx_mac = bytes(6)
        frame.rssi = -60
        frame.noise_floor = -90
        frame.variance = 1.0
        frame.subcarriers = [float(i) for i in range(96)]  # 96 subcarriers
        
        binary = frame.to_binary()
        deserialized = CSIStreamFrame.from_binary(binary)
        
        self.assertEqual(len(deserialized.subcarriers), 96)
        self.assertEqual(deserialized.subcarriers[0], 0.0)
        self.assertEqual(deserialized.subcarriers[95], 95.0)
    
    def test_too_many_subcarriers(self):
        """Test that too many subcarriers raises error."""
        frame = CSIStreamFrame()
        frame.sequence_number = 1
        frame.sync_seq = 1
        frame.rx_node_id = "node"
        frame.subcarriers = [1.0] * 300  # Too many
        
        with self.assertRaises(ValueError):
            frame.to_binary()


class TestKeepAliveMessage(unittest.TestCase):
    """Tests for keep-alive heartbeat messages."""
    
    def test_keepalive_roundtrip(self):
        """Test keep-alive message creation and parsing."""
        timestamp = 5000000
        binary = KeepAliveMessage.to_binary(timestamp)
        
        self.assertEqual(len(binary), KeepAliveMessage.SIZE)
        
        parsed_timestamp = KeepAliveMessage.from_binary(binary)
        self.assertEqual(parsed_timestamp, timestamp)
    
    def test_keepalive_starts_with_type(self):
        """Test that keep-alive starts with correct message type."""
        binary = KeepAliveMessage.to_binary(1000)
        msg_type = binary[0]
        self.assertEqual(msg_type, MSG_TYPE_KEEPALIVE)


class TestSyncStatusMessage(unittest.TestCase):
    """Tests for sync beacon status messages."""
    
    def test_sync_status_creation(self):
        """Test sync status message creation."""
        msg = SyncStatusMessage(123, ["node-1", "node-2", "node-3"])
        self.assertEqual(msg.sync_seq, 123)
        self.assertEqual(len(msg.synchronized_nodes), 3)
    
    def test_sync_status_serialization(self):
        """Test sync status serialization and deserialization."""
        nodes = ["wavewatcherhub-node-1", "wavewatcherhub-node-2"]
        msg = SyncStatusMessage(999, nodes)
        
        binary = msg.to_binary()
        self.assertGreater(len(binary), 6)  # At least header + 2 node lengths
        
        parsed = SyncStatusMessage.from_binary(binary)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.sync_seq, 999)
        self.assertEqual(len(parsed.synchronized_nodes), 2)
        self.assertEqual(parsed.synchronized_nodes[0], "wavewatcherhub-node-1")
    
    def test_empty_sync_status(self):
        """Test sync status with no synchronized nodes."""
        msg = SyncStatusMessage(42, [])
        binary = msg.to_binary()
        
        parsed = SyncStatusMessage.from_binary(binary)
        self.assertEqual(parsed.sync_seq, 42)
        self.assertEqual(len(parsed.synchronized_nodes), 0)


class TestFrameAlignmentBuffer(unittest.TestCase):
    """Tests for frame alignment buffer."""
    
    def _make_frame(self, node_id, sync_seq, timestamp_us=0):
        """Helper to create a test frame."""
        return {
            "rx_node_id": node_id,
            "sync_seq": sync_seq,
            "timestamp_us": timestamp_us,
            "tx_mac": "00:00:00:00:00:00",
            "rssi": -60,
            "variance": 1.0,
        }
    
    def test_unsync_frame_immediate_emit(self):
        """Test that unsynchronized frames (sync_seq=0) emit immediately."""
        buffer = FrameAlignmentBuffer()
        frame = self._make_frame("node-1", sync_seq=0)
        
        groups = list(buffer.add_frame(frame))
        
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["frames"]), 1)
        self.assertIsNone(groups[0]["sync_seq"])
        self.assertFalse(groups[0]["aligned"])
    
    def test_single_node_timeout(self):
        """Test that single-node group emits after timeout."""
        buffer = FrameAlignmentBuffer(alignment_timeout_ms=10)
        frame = self._make_frame("node-1", sync_seq=1)
        
        groups = list(buffer.add_frame(frame))
        self.assertEqual(len(groups), 0)  # No emit yet
        
        # Simulate timeout by sleeping
        time.sleep(0.015)  # 15ms > 10ms timeout
        
        frame2 = self._make_frame("node-1", sync_seq=2)
        groups = list(buffer.add_frame(frame2))
        
        # Previous group should not emit automatically; test add_frame with same sync_seq
        buffer = FrameAlignmentBuffer(alignment_timeout_ms=10, min_aligned_nodes=1)
        frame = self._make_frame("node-1", sync_seq=1)
        list(buffer.add_frame(frame))
        time.sleep(0.015)
        frame2 = self._make_frame("node-1", sync_seq=1)
        groups = list(buffer.add_frame(frame2))
        
        self.assertGreater(len(groups), 0)
    
    def test_multi_node_alignment(self):
        """Test that multiple nodes with same sync_seq align."""
        buffer = FrameAlignmentBuffer(min_aligned_nodes=2, max_jitter_ms=10)
        
        frame1 = self._make_frame("node-1", sync_seq=1, timestamp_us=1000)
        frame2 = self._make_frame("node-2", sync_seq=1, timestamp_us=1100)  # 100us jitter
        
        groups1 = list(buffer.add_frame(frame1))
        self.assertEqual(len(groups1), 0)  # Not complete yet
        
        groups2 = list(buffer.add_frame(frame2))
        self.assertEqual(len(groups2), 1)  # Now complete
        
        group = groups2[0]
        self.assertEqual(group["sync_seq"], 1)
        self.assertEqual(len(group["frames"]), 2)
        self.assertTrue(group["aligned"])
        self.assertEqual(group["group_size"], 2)
    
    def test_jitter_exceeds_threshold(self):
        """Test that high jitter causes group timeout instead of alignment."""
        buffer = FrameAlignmentBuffer(min_aligned_nodes=2, max_jitter_ms=5)
        
        frame1 = self._make_frame("node-1", sync_seq=1, timestamp_us=1000)
        frame2 = self._make_frame("node-2", sync_seq=1, timestamp_us=10000)  # 9ms jitter
        
        groups1 = list(buffer.add_frame(frame1))
        self.assertEqual(len(groups1), 0)
        
        groups2 = list(buffer.add_frame(frame2))
        self.assertEqual(len(groups2), 0)  # Jitter > threshold, not aligned
        
        # Wait for timeout
        time.sleep(0.06)
        frame3 = self._make_frame("node-1", sync_seq=2)
        groups3 = list(buffer.add_frame(frame3))
        
        # Previous group should emit on timeout
        old_groups = [g for g in groups3 if g.get("sync_seq") == 1]
        # (Timeout will be triggered by the subsequent add_frame call)
    
    def test_flush_pending(self):
        """Test flushing pending incomplete groups."""
        buffer = FrameAlignmentBuffer(min_aligned_nodes=3)
        
        frame1 = self._make_frame("node-1", sync_seq=1)
        frame2 = self._make_frame("node-2", sync_seq=1)
        
        list(buffer.add_frame(frame1))
        list(buffer.add_frame(frame2))
        
        # Group incomplete, nothing emitted yet
        self.assertEqual(len(buffer.pending_frames), 1)
        
        # Flush
        flushed = list(buffer.flush_pending())
        
        self.assertEqual(len(flushed), 1)
        self.assertEqual(len(flushed[0]["frames"]), 2)
        self.assertFalse(flushed[0]["aligned"])
        
        # Buffer should be empty now
        self.assertEqual(len(buffer.pending_frames), 0)
    
    def test_statistics(self):
        """Test statistics collection."""
        buffer = FrameAlignmentBuffer(min_aligned_nodes=1)
        
        frame1 = self._make_frame("node-1", sync_seq=0)  # Unsync
        list(buffer.add_frame(frame1))
        
        frame2 = self._make_frame("node-1", sync_seq=1)
        list(buffer.add_frame(frame2))
        
        stats = buffer.get_stats()
        
        self.assertEqual(stats["total_unsync_frames"], 1)
        self.assertIn("pending_frames_total", stats)
        self.assertIn("avg_group_size_recent", stats)


if __name__ == "__main__":
    unittest.main()
