"""Binary WebSocket CSI streaming protocol for WaveWatcherHub.

This module handles serialization and deserialization of CSI frames
over binary WebSocket connections, optimized for multi-node RF sensing.
"""

import struct
import time
from collections import deque
from typing import Dict, Any, Optional, List, Iterator


# Message type constants
MSG_TYPE_DATA = 0x01          # CSI data frame
MSG_TYPE_KEEPALIVE = 0x02    # Keep-alive heartbeat
MSG_TYPE_SYNC_STATUS = 0x03  # Sync beacon status update


class CSIStreamFrame:
    """Binary-serializable CSI data frame for WebSocket transport."""
    
    HEADER_FORMAT = "<IIqB64sB6sBfH"  # Little-endian binary layout
    HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
    MAX_SUBCARRIERS = 256
    
    def __init__(self):
        self.sequence_number = 0
        self.sync_seq = 0
        self.timestamp_us = 0
        self.rx_node_id = ""
        self.tx_mac = bytes(6)
        self.rssi = 0
        self.noise_floor = 0
        self.variance = 0.0
        self.subcarriers = []
    
    def to_binary(self) -> bytes:
        """Serialize CSI frame to binary format."""
        node_id_bytes = self.rx_node_id.encode('utf-8')[:64].ljust(64, b'\x00')
        subcarrier_count = len(self.subcarriers)
        
        if subcarrier_count > self.MAX_SUBCARRIERS:
            raise ValueError(f"Too many subcarriers: {subcarrier_count}")
        
        # Pack header: I=uint32, I=uint32, q=int64, B=uint8, 64s=bytes(64), B=uint8, 6s=bytes(6), B=uint8, f=float, H=uint16
        header = struct.pack(
            self.HEADER_FORMAT,
            self.sequence_number,
            self.sync_seq,
            self.timestamp_us,
            len(self.rx_node_id),
            node_id_bytes,
            int(self.rssi) & 0xFF,
            self.tx_mac,
            int(self.noise_floor) & 0xFF,
            self.variance,
            subcarrier_count,
        )
        
        # Pack subcarrier data
        subcarrier_data = b''.join(
            struct.pack('<f', amp) for amp in self.subcarriers
        )
        
        return header + subcarrier_data
    
    @classmethod
    def from_binary(cls, data: bytes) -> Optional['CSIStreamFrame']:
        """Deserialize CSI frame from binary format."""
        if len(data) < cls.HEADER_SIZE:
            return None
        
        frame = cls()
        try:
            (frame.sequence_number, frame.sync_seq, frame.timestamp_us,
             node_id_len, node_id_bytes, rssi_byte, tx_mac_bytes,
             nf_byte, frame.variance, subcarrier_count) = struct.unpack(
                cls.HEADER_FORMAT,
                data[:cls.HEADER_SIZE]
            )
            
            frame.rx_node_id = node_id_bytes[:node_id_len].decode('utf-8')
            frame.tx_mac = tx_mac_bytes
            frame.rssi = int.from_bytes(bytes([rssi_byte]), 'little', signed=False)
            if frame.rssi > 127:  # Convert back to signed if needed
                frame.rssi = frame.rssi - 256
            frame.noise_floor = int.from_bytes(bytes([nf_byte]), 'little', signed=False)
            if frame.noise_floor > 127:
                frame.noise_floor = frame.noise_floor - 256
            
            # Unpack subcarriers
            payload = data[cls.HEADER_SIZE:]
            expected_payload_size = subcarrier_count * 4
            
            if len(payload) < expected_payload_size:
                return None
            
            frame.subcarriers = list(struct.unpack(
                f'<{subcarrier_count}f',
                payload[:expected_payload_size]
            ))
            
            return frame
        except (struct.error, UnicodeDecodeError, ValueError):
            return None
    
    @classmethod
    def from_json_frame(cls, json_frame: Dict[str, Any], 
                        sequence_number: int = 0,
                        sync_seq: int = 0) -> 'CSIStreamFrame':
        """Convert JSON CSI frame to binary format."""
        frame = cls()
        frame.sequence_number = sequence_number
        frame.sync_seq = sync_seq
        frame.timestamp_us = json_frame.get("timestamp_us", 0)
        frame.rx_node_id = json_frame.get("rx_node_id", "")
        
        tx_mac_str = json_frame.get("tx_mac", "00:00:00:00:00:00")
        try:
            frame.tx_mac = bytes.fromhex(tx_mac_str.replace(":", ""))
        except (ValueError, AttributeError):
            frame.tx_mac = bytes(6)
        
        frame.rssi = int(json_frame.get("rssi", -100))
        frame.noise_floor = int(json_frame.get("noise_floor", -100))
        frame.variance = float(json_frame.get("variance", 0.0))
        frame.subcarriers = json_frame.get("subcarriers", [])
        
        return frame


class KeepAliveMessage:
    """Binary keep-alive heartbeat for WebSocket connection health."""
    
    FORMAT = "<Bq"  # Type byte + 8-byte timestamp
    SIZE = struct.calcsize(FORMAT)
    
    @staticmethod
    def to_binary(timestamp_us: int) -> bytes:
        """Create keep-alive message."""
        return struct.pack(KeepAliveMessage.FORMAT, MSG_TYPE_KEEPALIVE, timestamp_us)
    
    @staticmethod
    def from_binary(data: bytes) -> Optional[int]:
        """Extract timestamp from keep-alive message."""
        if len(data) < KeepAliveMessage.SIZE:
            return None
        try:
            msg_type, timestamp = struct.unpack(KeepAliveMessage.FORMAT, data[:KeepAliveMessage.SIZE])
            if msg_type == MSG_TYPE_KEEPALIVE:
                return timestamp
        except struct.error:
            pass
        return None


class SyncStatusMessage:
    """Binary sync beacon status update."""
    
    def __init__(self, sync_seq: int = 0, synchronized_nodes: list = None):
        self.sync_seq = sync_seq
        self.synchronized_nodes = synchronized_nodes or []
    
    def to_binary(self) -> bytes:
        """Serialize sync status to binary."""
        # Fixed-size header: type (1) + sync_seq (4) + node_count (1) = 6 bytes
        # Then: node_id lengths and node_ids packed sequentially
        
        node_data = b""
        for node_id in self.synchronized_nodes:
            node_bytes = node_id.encode('utf-8')[:32]
            node_data += struct.pack('B', len(node_bytes)) + node_bytes
        
        header = struct.pack(
            "<BIB",
            MSG_TYPE_SYNC_STATUS,
            self.sync_seq,
            len(self.synchronized_nodes)
        )
        
        return header + node_data
    
    @classmethod
    def from_binary(cls, data: bytes) -> Optional['SyncStatusMessage']:
        """Deserialize sync status from binary."""
        if len(data) < 6:
            return None
        
        try:
            msg_type, sync_seq, node_count = struct.unpack("<BIB", data[:6])
            if msg_type != MSG_TYPE_SYNC_STATUS:
                return None
            
            synchronized_nodes = []
            offset = 6
            for _ in range(node_count):
                if offset >= len(data):
                    break
                node_len = data[offset]
                offset += 1
                if offset + node_len > len(data):
                    break
                node_id = data[offset:offset+node_len].decode('utf-8')
                synchronized_nodes.append(node_id)
                offset += node_len
            
            return cls(sync_seq, synchronized_nodes)
        except (struct.error, UnicodeDecodeError):
            return None


class FrameAlignmentBuffer:
    """Buffer and correlate CSI frames by sync_seq across multiple receiver nodes.
    
    Waits for frames from multiple nodes that share the same sync_seq (emitted by
    the same ESP-NOW master sync beacon), then emits them as a group for coherent
    phase analysis.
    """
    
    def __init__(self, 
                 max_jitter_ms: float = 5.0,
                 min_aligned_nodes: int = 2,
                 alignment_timeout_ms: float = 50.0):
        """Initialize frame alignment buffer.
        
        Args:
            max_jitter_ms: Maximum time (ms) between first and last frame in a group
            min_aligned_nodes: Minimum nodes required to emit an alignment group
            alignment_timeout_ms: Maximum wait time before emitting incomplete group
        """
        self.max_jitter_us = max_jitter_ms * 1000
        self.min_aligned_nodes = min_aligned_nodes
        self.alignment_timeout_us = alignment_timeout_ms * 1000
        
        # Pending frames by sync_seq: {sync_seq -> [frame, ...]}
        self.pending_frames = {}
        # Timestamps of group creation for timeout tracking
        self.group_created_at = {}
        
        # Statistics
        self.alignment_window = deque(maxlen=100)  # Recent sync groups
        self.stats_total_groups = 0
        self.stats_unsync_frames = 0
    
    def add_frame(self, frame: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        """Add a frame and yield completed alignment groups.
        
        Frames are grouped by sync_seq. When a group has:
        - At least min_aligned_nodes frames, OR
        - Reached alignment_timeout
        
        The group is yielded and cleared.
        
        Args:
            frame: JSON CSI frame with keys: rx_node_id, timestamp_us, sync_seq, ...
        
        Yields:
            Alignment group dicts: {"frames": [...], "sync_seq": uint or None}
        """
        sync_seq = frame.get("sync_seq", 0)
        frame_time = frame.get("timestamp_us", 0)
        
        if sync_seq == 0:
            # Unsynchronized frame - no beacon tag, emit immediately
            self.stats_unsync_frames += 1
            yield {
                "frames": [frame],
                "sync_seq": None,
                "aligned": False,
            }
            return
        
        now = time.time() * 1_000_000  # Current time in microseconds
        
        # Initialize group if first frame
        if sync_seq not in self.pending_frames:
            self.pending_frames[sync_seq] = []
            self.group_created_at[sync_seq] = now
        
        self.pending_frames[sync_seq].append(frame)
        
        # Check emit criteria
        group_size = len(self.pending_frames[sync_seq])
        group_age = now - self.group_created_at[sync_seq]
        
        # Calculate jitter within group
        frame_times = [f.get("timestamp_us", 0) for f in self.pending_frames[sync_seq]]
        jitter = max(frame_times) - min(frame_times) if frame_times else 0
        
        should_emit = False
        reason = ""
        
        if group_size >= self.min_aligned_nodes and jitter < self.max_jitter_us:
            should_emit = True
            reason = "sufficient_nodes_low_jitter"
        elif group_age >= self.alignment_timeout_us:
            should_emit = True
            reason = "timeout"
        
        if should_emit:
            group = self.pending_frames.pop(sync_seq)
            self.group_created_at.pop(sync_seq, None)
            self.alignment_window.append(group)
            self.stats_total_groups += 1
            
            yield {
                "frames": group,
                "sync_seq": sync_seq,
                "aligned": (reason == "sufficient_nodes_low_jitter"),
                "group_size": group_size,
                "jitter_us": jitter,
                "age_us": group_age,
            }
    
    def flush_pending(self) -> Iterator[Dict[str, Any]]:
        """Emit all pending groups regardless of completeness.
        
        Used during shutdown or diagnostics to emit partial groups.
        
        Yields:
            Remaining incomplete alignment groups
        """
        for sync_seq in list(self.pending_frames.keys()):
            group = self.pending_frames.pop(sync_seq)
            self.group_created_at.pop(sync_seq, None)
            self.alignment_window.append(group)
            
            frame_times = [f.get("timestamp_us", 0) for f in group]
            jitter = max(frame_times) - min(frame_times) if frame_times else 0
            
            yield {
                "frames": group,
                "sync_seq": sync_seq,
                "aligned": False,
                "group_size": len(group),
                "jitter_us": jitter,
            }
    
    def get_stats(self) -> Dict[str, Any]:
        """Get alignment buffer statistics."""
        pending_groups = len(self.pending_frames)
        pending_frames = sum(len(frames) for frames in self.pending_frames.values())
        
        window_groups = list(self.alignment_window)
        avg_group_size = (
            sum(len(g) for g in window_groups) / len(window_groups)
            if window_groups else 0
        )
        
        return {
            "pending_sync_groups": pending_groups,
            "pending_frames_total": pending_frames,
            "total_groups_emitted": self.stats_total_groups,
            "total_unsync_frames": self.stats_unsync_frames,
            "avg_group_size_recent": round(avg_group_size, 2),
            "alignment_window_size": len(self.alignment_window),
        }

