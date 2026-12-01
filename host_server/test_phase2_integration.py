"""Integration tests for Phase 2: WebSocket transport and frame alignment."""

import json
import struct
import threading
import time
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

from ws_csi_transport import CSIStreamFrame, FrameAlignmentBuffer


class TestCSIFrameIntegration(unittest.TestCase):
    """Test CSI frame creation and binary format."""
    
    def test_create_frame_from_dict(self):
        """Test creating a CSI frame from dictionary data."""
        frame_dict = {
            "rx_node_id": "wavewatcherhub-node-1",
            "sequence_number": 42,
            "sync_seq": 100,
            "timestamp_us": 1234567890,
            "tx_mac": bytes.fromhex("F45246E492FC"),
            "rssi": -65,
            "noise_floor": -92,
            "variance": 2.5,
            "subcarriers": [1.0, 2.5, 3.5, 0.5, 1.2, 2.3],
        }
        
        frame = CSIStreamFrame()
        frame.rx_node_id = frame_dict["rx_node_id"]
        frame.sequence_number = frame_dict["sequence_number"]
        frame.sync_seq = frame_dict["sync_seq"]
        frame.timestamp_us = frame_dict["timestamp_us"]
        frame.tx_mac = frame_dict["tx_mac"]
        frame.rssi = frame_dict["rssi"]
        frame.noise_floor = frame_dict["noise_floor"]
        frame.variance = frame_dict["variance"]
        frame.subcarriers = frame_dict["subcarriers"]
        
        # Serialize and deserialize
        binary = frame.to_binary()
        self.assertGreater(len(binary), CSIStreamFrame.HEADER_SIZE)
        
        deserialized = CSIStreamFrame.from_binary(binary)
        self.assertIsNotNone(deserialized)
        self.assertEqual(deserialized.rx_node_id, "wavewatcherhub-node-1")
        self.assertEqual(deserialized.sequence_number, 42)
        self.assertEqual(deserialized.sync_seq, 100)


class TestFrameAlignmentIntegration(unittest.TestCase):
    """Test frame alignment buffer with real CSI data flow."""
    
    def test_dual_node_alignment(self):
        """Test alignment of frames from two nodes."""
        buffer = FrameAlignmentBuffer(
            max_jitter_ms=5.0,
            min_aligned_nodes=2,
            alignment_timeout_ms=50.0,
        )
        
        base_time = int(time.time() * 1_000_000)
        
        # Frame from node-1
        frame1 = {
            "rx_node_id": "wavewatcherhub-node-1",
            "sequence_number": 100,
            "sync_seq": 42,
            "timestamp_us": base_time,
            "tx_mac": "F4:52:46:E4:92:FC",
            "rssi": -65,
            "noise_floor": -92,
            "variance": 2.5,
            "subcarriers": [1.0, 2.5],
        }
        
        # Frame from node-2 at nearly same time
        frame2 = {
            "rx_node_id": "wavewatcherhub-node-2",
            "sequence_number": 101,
            "sync_seq": 42,
            "timestamp_us": base_time + 1000,  # 1ms later
            "tx_mac": "F4:52:46:E4:92:FC",
            "rssi": -67,
            "noise_floor": -92,
            "variance": 2.3,
            "subcarriers": [1.1, 2.6],
        }
        
        # Add first frame - should not emit yet
        groups1 = list(buffer.add_frame(frame1))
        self.assertEqual(len(groups1), 0)
        
        # Add second frame - should emit aligned group
        groups2 = list(buffer.add_frame(frame2))
        self.assertEqual(len(groups2), 1)
        
        group = groups2[0]
        self.assertEqual(group["sync_seq"], 42)
        self.assertEqual(len(group["frames"]), 2)
        self.assertEqual(group["aligned"], True)
        self.assertEqual(group["frames"][0]["rx_node_id"], "wavewatcherhub-node-1")
        self.assertEqual(group["frames"][1]["rx_node_id"], "wavewatcherhub-node-2")
    
    def test_triple_node_alignment(self):
        """Test alignment of frames from three nodes."""
        buffer = FrameAlignmentBuffer(
            max_jitter_ms=5.0,
            min_aligned_nodes=2,
            alignment_timeout_ms=50.0,
        )
        
        base_time = int(time.time() * 1_000_000)
        sync_seq = 123
        
        frames = [
            {
                "rx_node_id": f"wavewatcherhub-node-{i+1}",
                "sequence_number": 100 + i,
                "sync_seq": sync_seq,
                "timestamp_us": base_time + i * 500,  # 0, 0.5ms, 1ms
                "tx_mac": "F4:52:46:E4:92:FC",
                "rssi": -65 - i,
                "noise_floor": -92,
                "variance": 2.5 - i * 0.1,
                "subcarriers": [1.0 + i * 0.1, 2.5],
            }
            for i in range(3)
        ]
        
        # Add frames 0 and 1
        groups1 = list(buffer.add_frame(frames[0]))
        self.assertEqual(len(groups1), 0)
        
        groups2 = list(buffer.add_frame(frames[1]))
        self.assertEqual(len(groups2), 1)  # Should emit with 2 nodes
        
        # Verify group 1
        group1 = groups2[0]
        self.assertEqual(len(group1["frames"]), 2)
        self.assertEqual(group1["aligned"], True)
        
        # Add frame 2 for new sync_seq group
        groups3 = list(buffer.add_frame(frames[2]))
        self.assertEqual(len(groups3), 0)  # Waiting for alignment
    
    def test_unsync_frame_immediate_emit(self):
        """Test that frames with sync_seq=0 emit immediately."""
        buffer = FrameAlignmentBuffer()
        
        frame = {
            "rx_node_id": "wavewatcherhub-node-1",
            "sequence_number": 1,
            "sync_seq": 0,  # No sync beacon
            "timestamp_us": int(time.time() * 1_000_000),
            "tx_mac": "F4:52:46:E4:92:FC",
            "rssi": -65,
            "noise_floor": -92,
            "variance": 2.5,
            "subcarriers": [1.0],
        }
        
        groups = list(buffer.add_frame(frame))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["sync_seq"], None)
        self.assertEqual(groups[0]["aligned"], False)
        self.assertEqual(len(groups[0]["frames"]), 1)


class TestFrameAlignmentStatistics(unittest.TestCase):
    """Test statistics collection from frame alignment buffer."""
    
    def test_buffer_statistics(self):
        """Test that buffer tracks alignment statistics."""
        buffer = FrameAlignmentBuffer()
        
        base_time = int(time.time() * 1_000_000)
        
        # Add unsync frame
        unsync_frame = {
            "rx_node_id": "node-1",
            "sequence_number": 1,
            "sync_seq": 0,
            "timestamp_us": base_time,
            "tx_mac": "AA:BB:CC:DD:EE:FF",
            "rssi": -65,
            "noise_floor": -92,
            "variance": 1.0,
            "subcarriers": [],
        }
        
        list(buffer.add_frame(unsync_frame))
        self.assertEqual(buffer.stats_unsync_frames, 1)
        
        # Add aligned frames
        frame1 = {
            "rx_node_id": "node-1",
            "sequence_number": 2,
            "sync_seq": 10,
            "timestamp_us": base_time + 1000,
            "tx_mac": "AA:BB:CC:DD:EE:FF",
            "rssi": -65,
            "noise_floor": -92,
            "variance": 1.0,
            "subcarriers": [],
        }
        
        frame2 = {
            "rx_node_id": "node-2",
            "sequence_number": 3,
            "sync_seq": 10,
            "timestamp_us": base_time + 1500,
            "tx_mac": "AA:BB:CC:DD:EE:FF",
            "rssi": -67,
            "noise_floor": -92,
            "variance": 1.1,
            "subcarriers": [],
        }
        
        list(buffer.add_frame(frame1))
        groups = list(buffer.add_frame(frame2))
        
        self.assertEqual(len(groups), 1)
        self.assertEqual(buffer.stats_total_groups, 1)
        self.assertEqual(buffer.stats_unsync_frames, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
