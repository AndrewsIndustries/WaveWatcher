import json
import hmac
import hashlib
import ipaddress
import math
import os
import re
import secrets
import sqlite3
import statistics
import ssl
import struct
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from base64 import b64encode, b64decode
import hashlib
import uuid

from ws_csi_transport import CSIStreamFrame, FrameAlignmentBuffer


MAX_BODY_SIZE = 64 * 1024
MAX_SUBCARRIERS = 256
MAX_BATCH_FRAMES = 16
MAX_BATCH_ESPNOW_PACKETS = 4
MAX_ESPNOW_PACKET_BYTES = 250
MAX_SENSOR_READINGS = 8
MAX_STORED_FRAMES = 1200
MAX_STORED_SENSOR_READINGS = 2000
MAX_WATERFALL_FRAMES = 120
MAX_TREND_POINTS = 180
MAX_PENDING_NODE_REQUESTS = 64
MAX_NODE_REQUESTS_PER_MINUTE = 5
MAX_MAC_ALIASES = 512
MAX_FIRMWARE_IMAGE_BYTES = 1700 * 1024
ESP_APP_DESC_VERSION_OFFSET = 48
ESP_APP_DESC_VERSION_SIZE = 32
BASELINE_MIN_FRAMES = 8
BASELINE_WINDOW_FRAMES = 30
LIVE_WINDOW_SECONDS = 5.0
ONLINE_TIMEOUT_SECONDS = 5.0
SQLITE_BATCH_INTERVAL_SECONDS = 0.150
SQLITE_BATCH_MAX_FRAMES = 64
MOTION_CONSENSUS_FRAMES = 5
MOTION_CONSENSUS_REQUIRED = 3
MOTION_COOLDOWN_SECONDS = 2.0
NETWORK_CALIBRATION_SECONDS = 30
NETWORK_CALIBRATION_RESULT_GRACE_SECONDS = 60
MAX_NETWORK_CALIBRATION_PARTICIPANTS = 16
MAX_NETWORK_CALIBRATION_PROBES = 10000
MIN_NETWORK_CALIBRATION_FRAMES = 8
PER_NODE_RATE_LIMIT_FRAMES_PER_SECOND = 100
PER_NODE_RATE_LIMIT_BURST_SIZE = 64
DASHBOARD_PATH = Path(__file__).with_name("dashboard.html")
STATIC_ASSETS = {
    "/dashboard.css": (Path(__file__).with_name("dashboard.css"), "text/css; charset=utf-8"),
    "/dashboard.js": (Path(__file__).with_name("dashboard.js"), "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": (
        Path(__file__).with_name("manifest.webmanifest"),
        "application/manifest+json; charset=utf-8",
    ),
    "/service-worker.js": (
        Path(__file__).with_name("service-worker.js"),
        "text/javascript; charset=utf-8",
    ),
    "/icons/apple-touch-icon.png": (
        Path(__file__).with_name("icons") / "apple-touch-icon.png",
        "image/png",
    ),
    "/icons/wavewatcher-192.png": (
        Path(__file__).with_name("icons") / "wavewatcher-192.png",
        "image/png",
    ),
    "/icons/wavewatcher-512.png": (
        Path(__file__).with_name("icons") / "wavewatcher-512.png",
        "image/png",
    ),
}
NODE_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
FIRMWARE_VERSION_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
MAC_PATTERN = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z")
CAPTURE_COUNTERS = (
    "callbacks",
    "queue_drops",
    "rate_limited",
    "http_attempts",
    "http_failures",
    "http_accepted_frames",
    "espnow_queue_drops",
    "free_heap",
    "free_internal_heap",
)
SENSOR_TYPES = {
    1: "temperature",
    2: "humidity",
    3: "pressure",
    4: "illuminance",
    5: "motion",
}
SENSOR_UNITS = {
    0: "raw",
    1: "C",
    2: "%RH",
    3: "hPa",
    4: "lux",
    5: "bool",
}


def default_firmware_directory():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "WaveWatcher" / "firmware"
    state_home = os.environ.get("XDG_STATE_HOME")
    if state_home:
        return Path(state_home) / "WaveWatcher" / "firmware"
    return Path.home() / ".local" / "state" / "WaveWatcher" / "firmware"


def firmware_manifest_message(node_id, metadata):
    return (
        "WaveWatcherOTA/1\n"
        f"{node_id}\n"
        f"{metadata['version']}\n"
        f"{metadata['sha256']}\n"
        f"{metadata['size']}"
    ).encode("ascii")


def extract_esp_firmware_version(image):
    if (
        not isinstance(image, bytes)
        or len(image) < ESP_APP_DESC_VERSION_OFFSET + ESP_APP_DESC_VERSION_SIZE
        or image[0] != 0xE9
        or image[32:36] != b"\x32\x54\xcd\xab"
    ):
        raise ValueError("Firmware image has no valid ESP application descriptor")
    raw_version = image[
        ESP_APP_DESC_VERSION_OFFSET:
        ESP_APP_DESC_VERSION_OFFSET + ESP_APP_DESC_VERSION_SIZE
    ].split(b"\0", 1)[0]
    try:
        version = raw_version.decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError("Firmware image version is not valid ASCII") from error
    if not FIRMWARE_VERSION_PATTERN.fullmatch(version):
        raise ValueError("Firmware image contains an invalid version")
    return version


def _solve_ftm_triangle(node_ids, distances):
    if len(node_ids) != 3:
        return None
    node_ids = sorted(node_ids)
    first, second, third = node_ids
    d12 = distances.get(tuple(sorted((first, second))))
    d13 = distances.get(tuple(sorted((first, third))))
    d23 = distances.get(tuple(sorted((second, third))))
    if d12 is None or d13 is None or d23 is None:
        return None
    d12 = d12["distance_m"]
    d13 = d13["distance_m"]
    d23 = d23["distance_m"]
    if d12 <= 0 or d13 <= 0 or d23 <= 0:
        return None
    x_third = (d13 * d13 - d23 * d23 + d12 * d12) / (2 * d12)
    y_squared = d13 * d13 - x_third * x_third
    y_third = math.sqrt(max(0.0, y_squared))
    return {
        first: (0.0, 0.0, 0.0),
        second: (d12, 0.0, 0.0),
        third: (x_third, y_third, 0.0),
    }


def _finite_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_frame(payload):
    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object")

    node_id = payload.get("rx_node_id")
    tx_mac = payload.get("tx_mac")
    tx_name = payload.get("tx_name")
    timestamp_us = payload.get("timestamp_us")
    sequence_number = payload.get("sequence_number", 0)
    sync_seq = payload.get("sync_seq", 0)
    rssi = payload.get("rssi")
    noise_floor = payload.get("noise_floor")
    variance = payload.get("variance")
    subcarriers = payload.get("subcarriers")

    if not isinstance(node_id, str) or not NODE_ID_PATTERN.fullmatch(node_id):
        raise ValueError("rx_node_id is invalid")
    if not isinstance(tx_mac, str) or not MAC_PATTERN.fullmatch(tx_mac):
        raise ValueError("tx_mac is invalid")
    if tx_name is not None and (
        not isinstance(tx_name, str)
        or len(tx_name) > 64
        or any(ord(character) < 32 or ord(character) == 127 for character in tx_name)
    ):
        raise ValueError("tx_name is invalid")
    if (
        type(timestamp_us) is not int
        or not 0 <= timestamp_us <= 9_223_372_036_854_775_807
    ):
        raise ValueError("timestamp_us is invalid")
    if (
        type(sequence_number) is not int
        or not 0 <= sequence_number <= 0xFFFFFFFF
    ):
        raise ValueError("sequence_number is invalid")
    if type(sync_seq) is not int or not 0 <= sync_seq <= 0xFFFFFFFF:
        raise ValueError("sync_seq is invalid")
    if type(rssi) is not int or not -127 <= rssi <= 0:
        raise ValueError("rssi is invalid")
    if type(noise_floor) is not int or not -127 <= noise_floor <= 0:
        raise ValueError("noise_floor is invalid")
    if not _finite_number(variance) or variance < 0:
        raise ValueError("variance is invalid")
    if (
        not isinstance(subcarriers, list)
        or not subcarriers
        or len(subcarriers) > MAX_SUBCARRIERS
        or any(not _finite_number(value) for value in subcarriers)
    ):
        raise ValueError("subcarriers is invalid")

    sanitized_subcarriers = []
    median_value = statistics.median(subcarriers)
    for value in subcarriers:
        if not math.isfinite(value) or value < 0:
            sanitized_subcarriers.append(median_value)
        elif value > 10000:
            sanitized_subcarriers.append(median_value)
        else:
            sanitized_subcarriers.append(float(value))

    frame = {
        "rx_node_id": node_id,
        "tx_mac": tx_mac.upper(),
        "sequence_number": sequence_number,
        "sync_seq": sync_seq,
        "timestamp_us": timestamp_us,
        "rssi": rssi,
        "noise_floor": noise_floor,
        "variance": float(variance),
        "subcarriers": sanitized_subcarriers,
    }
    if isinstance(tx_name, str) and tx_name.strip():
        frame["tx_name"] = tx_name.strip()
    return frame


def validate_capture_stats(payload):
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError("capture_stats is invalid")
    stats = {}
    for key in CAPTURE_COUNTERS:
        value = payload.get(key)
        if key in ("espnow_queue_drops", "free_heap", "free_internal_heap") and value is None:
            stats[key] = None
            continue
        if type(value) is not int or value < 0:
            raise ValueError(f"capture_stats.{key} is invalid")
        stats[key] = value
    boot_id = payload.get("boot_id")
    if not isinstance(boot_id, str) or not re.fullmatch(r"[0-9A-Fa-f]{8}", boot_id):
        raise ValueError("capture_stats.boot_id is invalid")
    stats["boot_id"] = boot_id.upper()
    firmware_version = payload.get("firmware_version")
    if firmware_version is not None:
        if not isinstance(firmware_version, str) or not FIRMWARE_VERSION_PATTERN.fullmatch(firmware_version):
            raise ValueError("capture_stats.firmware_version is invalid")
        stats["firmware_version"] = firmware_version
    return stats


def validate_discovery_devices(payload):
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError("discovery is invalid")

    def validate_list(key, include_name):
        devices = payload.get(key, [])
        if not isinstance(devices, list) or len(devices) > 32:
            raise ValueError(f"discovery.{key} is invalid")
        validated = []
        seen_addresses = set()
        for device in devices:
            if not isinstance(device, dict):
                raise ValueError(f"discovery.{key} entry is invalid")
            address = device.get("address")
            rssi = device.get("rssi")
            if not isinstance(address, str) or not MAC_PATTERN.fullmatch(address):
                raise ValueError(f"discovery.{key} address is invalid")
            address = address.upper()
            if address in seen_addresses:
                raise ValueError(f"discovery.{key} contains a duplicate address")
            seen_addresses.add(address)
            if type(rssi) is not int or not -127 <= rssi <= 0:
                raise ValueError(f"discovery.{key} RSSI is invalid")
            entry = {"address": address, "rssi": rssi}
            if include_name:
                name = device.get("name")
                if name is not None and (
                    not isinstance(name, str)
                    or len(name) > 32
                    or any(ord(character) < 32 or ord(character) == 127 for character in name)
                ):
                    raise ValueError(f"discovery.{key} name is invalid")
                if isinstance(name, str) and name.strip():
                    entry["name"] = name.strip()
            validated.append(entry)
        return validated

    return {
        "ble_devices": validate_list("ble_devices", include_name=True),
        "ap_clients": validate_list("ap_clients", include_name=False),
    }


def validate_espnow_packets(payload, node_tokens):
    if payload is None:
        return []
    if not isinstance(payload, list) or len(payload) > MAX_BATCH_ESPNOW_PACKETS:
        raise ValueError("espnow_packets is invalid")

    validated_packets = []
    header_format = "<4sBB32sIB"
    reading_format = "<BBi"
    header_size = struct.calcsize(header_format)
    reading_size = struct.calcsize(reading_format)
    for envelope in payload:
        if not isinstance(envelope, dict):
            raise ValueError("ESP-NOW packet envelope is invalid")
        source_mac = envelope.get("source_mac")
        packet_hex = envelope.get("packet_hex")
        if not isinstance(source_mac, str) or not MAC_PATTERN.fullmatch(source_mac):
            raise ValueError("ESP-NOW source MAC is invalid")
        if (
            not isinstance(packet_hex, str)
            or len(packet_hex) > MAX_ESPNOW_PACKET_BYTES * 2
            or len(packet_hex) % 2
        ):
            raise ValueError("ESP-NOW packet data is invalid")
        try:
            packet = bytes.fromhex(packet_hex)
        except ValueError as error:
            raise ValueError("ESP-NOW packet data is not hexadecimal") from error
        if (
            len(packet) < header_size + 1 + 16
            or len(packet) > MAX_ESPNOW_PACKET_BYTES
        ):
            raise ValueError("ESP-NOW packet length is invalid")

        magic, version, node_id_length, node_id_bytes, sequence, reading_count = (
            struct.unpack_from(header_format, packet)
        )
        if magic != b"WWH1" or version != 1:
            raise ValueError("ESP-NOW packet version is unsupported")
        if not 1 <= node_id_length <= 32 or not 1 <= reading_count <= MAX_SENSOR_READINGS:
            raise ValueError("ESP-NOW packet header is invalid")
        if any(node_id_bytes[node_id_length:]):
            raise ValueError("ESP-NOW node ID padding must be zero")
        try:
            node_id = node_id_bytes[:node_id_length].decode("ascii")
        except UnicodeDecodeError as error:
            raise ValueError("ESP-NOW node ID is invalid") from error
        if not NODE_ID_PATTERN.fullmatch(node_id) or sequence == 0:
            raise ValueError("ESP-NOW node ID or sequence is invalid")

        expected_length = header_size + reading_count * reading_size + 16
        if len(packet) != expected_length:
            raise ValueError("ESP-NOW packet length does not match reading count")

        token = node_tokens.get(node_id)
        if not token:
            raise ValueError("ESP-NOW sender is not paired")
        signed_message = bytes.fromhex(source_mac.replace(":", "")) + packet[:-16]
        expected_signature = hmac.new(
            token.encode("utf-8"), signed_message, "sha256"
        ).digest()[:16]
        if not hmac.compare_digest(packet[-16:], expected_signature):
            raise ValueError("ESP-NOW packet authentication failed")

        readings = []
        offset = header_size
        for _ in range(reading_count):
            sensor_type, unit, value_milli = struct.unpack_from(
                reading_format, packet, offset
            )
            if sensor_type not in SENSOR_TYPES or unit not in SENSOR_UNITS:
                raise ValueError("ESP-NOW sensor type or unit is unsupported")
            if unit not in (0, sensor_type):
                raise ValueError("ESP-NOW sensor type and unit do not match")
            readings.append(
                {
                    "sensor_type": SENSOR_TYPES[sensor_type],
                    "unit": SENSOR_UNITS[unit],
                    "value_milli": value_milli,
                }
            )
            offset += reading_size

        validated_packets.append(
            {
                "node_id": node_id,
                "source_mac": source_mac.upper(),
                "sequence": sequence,
                "readings": readings,
            }
        )
    return validated_packets


def parse_node_tokens(raw_value):
    if not raw_value:
        raise ValueError("WAVEWATCHER_NODE_TOKENS must contain paired node credentials")
    try:
        tokens = json.loads(raw_value)
    except json.JSONDecodeError as error:
        raise ValueError("WAVEWATCHER_NODE_TOKENS must be a JSON object") from error
    if not isinstance(tokens, dict) or not tokens:
        raise ValueError("WAVEWATCHER_NODE_TOKENS must be a non-empty JSON object")
    if len(set(tokens.values())) != len(tokens):
        raise ValueError("Each node must have a unique token")
    for node_id, token in tokens.items():
        if not isinstance(node_id, str) or not NODE_ID_PATTERN.fullmatch(node_id):
            raise ValueError("WAVEWATCHER_NODE_TOKENS contains an invalid node ID")
        if not isinstance(token, str) or len(token) < 32:
            raise ValueError("Each node token must contain at least 32 characters")
    return tokens


def _source_insight(history, latest):
    baseline = history[-BASELINE_WINDOW_FRAMES - 1:-1]
    confidence = min(1.0, len(baseline) / BASELINE_WINDOW_FRAMES)
    if len(baseline) < BASELINE_MIN_FRAMES:
        return {
            "status": "learning",
            "baseline_frames": len(baseline),
            "confidence": round(confidence, 2),
            "recommendation": (
                f"Learning this source's signal baseline "
                f"({len(baseline)}/{BASELINE_MIN_FRAMES} samples)."
            ),
        }

    values = [frame["variance"] for frame in baseline]
    center = statistics.median(values)
    deviations = [abs(value - center) for value in values]
    spread = statistics.median(deviations) * 1.4826
    unusual = latest["variance"] > center + max(5.0, spread * 3.0)
    if unusual:
        return {
            "status": "change",
            "baseline_frames": len(baseline),
            "confidence": round(confidence, 2),
            "recommendation": (
                "Signal variation is above this source's recent baseline. "
                "Check for movement or changing radio conditions."
            ),
        }
    return {
        "status": "typical",
        "baseline_frames": len(baseline),
        "confidence": round(confidence, 2),
        "recommendation": "No unusual signal variation versus the recent baseline.",
    }


def _cross_node_signal_summary(frames, now=None):
    now = time.time() if now is None else now
    bucket_seconds = 0.5
    samples_by_node = {}
    for frame in frames:
        try:
            received_at_text = frame["received_at"]
            if received_at_text.endswith("Z"):
                received_at_text = received_at_text[:-1] + "+00:00"
            received_at = datetime.fromisoformat(received_at_text).timestamp()
            variance = float(frame["variance"])
            node_id = frame["rx_node_id"]
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        age = now - received_at
        if (
            age < 0
            or age > 30
            or not math.isfinite(variance)
            or not isinstance(node_id, str)
        ):
            continue
        bucket = int(received_at / bucket_seconds)
        node_samples = samples_by_node.setdefault(node_id, {})
        node_samples.setdefault(bucket, []).append(variance)

    streams = {
        node_id: {
            bucket: sum(values) / len(values)
            for bucket, values in buckets.items()
        }
        for node_id, buckets in samples_by_node.items()
        if buckets and now - max(
            bucket * bucket_seconds + bucket_seconds / 2
            for bucket in buckets
        ) <= ONLINE_TIMEOUT_SECONDS
    }
    active_nodes = sorted(streams)
    if len(active_nodes) < 2:
        return {
            "status": "insufficient_nodes",
            "active_nodes": active_nodes,
            "spike_nodes": [],
            "correlation_matrix": {},
        }

    bucket_nodes = {}
    for node_id, buckets in streams.items():
        for bucket, value in buckets.items():
            bucket_nodes.setdefault(bucket, {})[node_id] = value
    shared_buckets = [
        bucket for bucket, values in bucket_nodes.items() if len(values) >= 2
    ]
    if not shared_buckets:
        return {
            "status": "warming_up",
            "active_nodes": active_nodes,
            "spike_nodes": [],
            "correlation_matrix": {
                node_id: {other_id: None for other_id in active_nodes}
                for node_id in active_nodes
            },
        }
    latest_bucket = max(shared_buckets)
    persistent_spike_nodes = []
    spike_nodes = []
    if len(active_nodes) >= 3:
        for node_id, buckets in streams.items():
            if latest_bucket not in buckets:
                continue
            recent_buckets = sorted(
                bucket for bucket in buckets if bucket <= latest_bucket
            )[-MOTION_CONSENSUS_FRAMES:]
            if len(recent_buckets) < MOTION_CONSENSUS_FRAMES:
                continue
            persistent_hits = 0
            for bucket_index, bucket in enumerate(recent_buckets):
                preceding = [
                    buckets[value_bucket]
                    for value_bucket in recent_buckets[:bucket_index]
                    if value_bucket in buckets
                ][-15:]
                if len(preceding) < 5:
                    continue
                center = sum(preceding) / len(preceding)
                spread = statistics.pstdev(preceding)
                if buckets[bucket] > center + 3 * max(spread, 0.05):
                    persistent_hits += 1
            if persistent_hits >= MOTION_CONSENSUS_REQUIRED:
                persistent_spike_nodes.append(node_id)
        spike_nodes = persistent_spike_nodes
    else:
        for node_id, buckets in streams.items():
            if latest_bucket not in buckets:
                continue
            ordered_values = [
                value for bucket, value in sorted(buckets.items())
                if bucket < latest_bucket
            ][-30:]
            if len(ordered_values) < 8:
                continue
            center = sum(ordered_values) / len(ordered_values)
            spread = statistics.pstdev(ordered_values)
            if buckets[latest_bucket] > center + 3 * spread:
                spike_nodes.append(node_id)

    correlation_matrix = {node_id: {} for node_id in active_nodes}
    for left_index, left_id in enumerate(active_nodes):
        for right_id in active_nodes[left_index:]:
            common_buckets = sorted(
                set(streams[left_id]).intersection(streams[right_id])
            )[-60:]
            correlation = None
            if len(common_buckets) >= 8:
                left_values = [streams[left_id][bucket] for bucket in common_buckets]
                right_values = [streams[right_id][bucket] for bucket in common_buckets]
                left_center = sum(left_values) / len(left_values)
                right_center = sum(right_values) / len(right_values)
                left_offsets = [value - left_center for value in left_values]
                right_offsets = [value - right_center for value in right_values]
                denominator = math.sqrt(
                    sum(value * value for value in left_offsets)
                    * sum(value * value for value in right_offsets)
                )
                if denominator:
                    correlation = round(
                        sum(
                            left * right
                            for left, right in zip(left_offsets, right_offsets)
                        ) / denominator,
                        4,
                    )
            correlation_matrix[left_id][right_id] = correlation
            correlation_matrix[right_id][left_id] = correlation

    status = (
        "global_rf_interference" if len(spike_nodes) >= 2 else
        "localized_motion" if spike_nodes else
        "no_anomaly"
    )
    return {
        "status": status,
        "active_nodes": active_nodes,
        "spike_nodes": sorted(spike_nodes),
        "correlation_matrix": correlation_matrix,
    }


class TokenBucketLimiter:
    """Per-node token bucket rate limiter for fair ingestion."""
    def __init__(self, frames_per_second=PER_NODE_RATE_LIMIT_FRAMES_PER_SECOND,
                 burst_size=PER_NODE_RATE_LIMIT_BURST_SIZE):
        self._frames_per_second = frames_per_second
        self._burst_size = burst_size
        self._buckets = {}
        self._lock = threading.Lock()

    def try_consume(self, node_id, frame_count):
        """
        Attempt to consume frame_count tokens for node_id.
        Returns (allowed: bool, seconds_until_retry: float | None)
        """
        now = time.time()
        with self._lock:
            if node_id not in self._buckets:
                self._buckets[node_id] = {
                    'tokens': self._burst_size,
                    'last_refill': now,
                }
            bucket = self._buckets[node_id]
            
            time_passed = now - bucket['last_refill']
            tokens_to_add = time_passed * self._frames_per_second
            bucket['tokens'] = min(self._burst_size, bucket['tokens'] + tokens_to_add)
            bucket['last_refill'] = now
            
            if bucket['tokens'] >= frame_count:
                bucket['tokens'] -= frame_count
                return True, None
            else:
                tokens_needed = frame_count - bucket['tokens']
                seconds_until_retry = tokens_needed / self._frames_per_second
                return False, seconds_until_retry


class FrameStore:
    def __init__(self, database_path=None, retention_days=30):
        self._frames = deque(maxlen=MAX_STORED_FRAMES)
        self._lock = threading.Lock()
        self._total_frames = 0
        self._stored_count = 0
        self._node_stats = {}
        self._node_discovery = {}
        self._node_requests = []
        self._mac_aliases = {}
        self._sensor_sequences = {}
        self._sensor_readings = deque(maxlen=MAX_STORED_SENSOR_READINGS)
        self._network_calibration_capture = None
        self._database = None
        self._retention_days = retention_days
        self._last_retention_check = 0
        self._write_pending = False
        self._write_last_commit_monotonic = time.monotonic()
        self._pending_write_count = 0
        if database_path:
            database_path = Path(database_path)
            database_path.parent.mkdir(parents=True, exist_ok=True)
            self._database = sqlite3.connect(database_path, check_same_thread=False)
            self._database.execute("PRAGMA journal_mode=WAL")
            self._database.execute("PRAGMA synchronous=NORMAL")
            self._database.execute("PRAGMA busy_timeout=5000")
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS telemetry_frames ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "received_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS node_capture_stats ("
                "node_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, "
                "callbacks INTEGER, "
                "queue_drops INTEGER, rate_limited INTEGER, "
                "http_attempts INTEGER, http_failures INTEGER, "
                "http_accepted_frames INTEGER, "
                "espnow_queue_drops INTEGER, "
                "free_heap INTEGER, free_internal_heap INTEGER, "
                "server_accepted INTEGER NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS node_discovery ("
                "node_id TEXT PRIMARY KEY, ble_devices TEXT NOT NULL, "
                "ap_clients TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS node_access_requests ("
                "request_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, "
                "display_name TEXT NOT NULL, status TEXT NOT NULL, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE INDEX IF NOT EXISTS node_access_requests_created_at "
                "ON node_access_requests(created_at)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS mac_aliases ("
                "mac TEXT PRIMARY KEY, alias TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS sensor_node_sequences ("
                "node_id TEXT NOT NULL, source_mac TEXT NOT NULL, "
                "sequence INTEGER NOT NULL, PRIMARY KEY(node_id, source_mac))"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS sensor_readings ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, node_id TEXT NOT NULL, "
                "source_mac TEXT NOT NULL, sequence INTEGER NOT NULL, "
                "sensor_type TEXT NOT NULL, unit TEXT NOT NULL, "
                "value_milli INTEGER NOT NULL, received_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE INDEX IF NOT EXISTS telemetry_frames_received_at "
                "ON telemetry_frames(received_at)"
            )
            self._database.execute(
                "CREATE INDEX IF NOT EXISTS sensor_readings_received_at "
                "ON sensor_readings(received_at)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS room_config ("
                "room_id INTEGER PRIMARY KEY, "
                "width_m REAL NOT NULL, depth_m REAL NOT NULL, height_m REAL NOT NULL, "
                "updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS node_geometry ("
                "node_id TEXT PRIMARY KEY, x_m REAL NOT NULL, y_m REAL NOT NULL, "
                "z_m REAL NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS node_phase_calibration ("
                "node_id TEXT PRIMARY KEY, baseline_subcarrier_amplitudes TEXT, "
                "baseline_subcarrier_phases TEXT, baseline_variance REAL, "
                "updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS ftm_node_macs ("
                "node_id TEXT PRIMARY KEY, ap_mac TEXT NOT NULL, "
                "sta_mac TEXT NOT NULL, channel INTEGER NOT NULL, "
                "updated_at TEXT NOT NULL)"
            )
            self._database.execute(
                "CREATE TABLE IF NOT EXISTS ftm_distances ("
                "initiator_id TEXT NOT NULL, responder_id TEXT NOT NULL, "
                "responder_mac TEXT NOT NULL, distance_m REAL NOT NULL, "
                "std_dev_m REAL NOT NULL, rtt_ns INTEGER NOT NULL, "
                "sample_count INTEGER NOT NULL, channel INTEGER NOT NULL, "
                "updated_at TEXT NOT NULL, "
                "PRIMARY KEY(initiator_id, responder_id))"
            )
            capture_columns = {
                row[1]
                for row in self._database.execute(
                    "PRAGMA table_info(node_capture_stats)"
                ).fetchall()
            }
            if "espnow_queue_drops" not in capture_columns:
                self._database.execute(
                    "ALTER TABLE node_capture_stats "
                    "ADD COLUMN espnow_queue_drops INTEGER"
                )
            if "free_heap" not in capture_columns:
                self._database.execute(
                    "ALTER TABLE node_capture_stats "
                    "ADD COLUMN free_heap INTEGER"
                )
            if "free_internal_heap" not in capture_columns:
                self._database.execute(
                    "ALTER TABLE node_capture_stats "
                    "ADD COLUMN free_internal_heap INTEGER"
                )
            self._database.commit()
            self._prune_expired_frames()
            self._restore_frames()
            self._restore_node_stats()
            self._restore_discovery()
            self._restore_sensor_state()

    def _prune_expired_frames(self):
        if not self._database:
            return
        cutoff = datetime.now(timezone.utc).timestamp() - self._retention_days * 86400
        cutoff_text = datetime.fromtimestamp(cutoff, timezone.utc).isoformat(
            timespec="milliseconds"
        )
        cursor = self._database.execute(
            "DELETE FROM telemetry_frames WHERE received_at < ?",
            (cutoff_text,),
        )
        self._database.execute(
            "DELETE FROM node_capture_stats WHERE updated_at < ?",
            (cutoff_text,),
        )
        self._database.execute(
            "DELETE FROM node_discovery WHERE updated_at < ?",
            (cutoff_text,),
        )
        self._database.execute(
            "DELETE FROM sensor_readings WHERE received_at < ?",
            (cutoff_text,),
        )
        self._database.execute(
            "DELETE FROM node_access_requests WHERE created_at < ?",
            (cutoff_text,),
        )
        self._database.commit()
        self._stored_count = max(0, self._stored_count - cursor.rowcount)
        self._node_stats = {
            node_id: stats
            for node_id, stats in self._node_stats.items()
            if stats.get("updated_at", "") >= cutoff_text
        }
        self._node_discovery = {
            node_id: state
            for node_id, state in self._node_discovery.items()
            if state["updated_at"] >= cutoff_text
        }
        self._last_retention_check = time.monotonic()

    def _restore_frames(self):
        if not self._database:
            return
        row = self._database.execute(
            "SELECT COALESCE(MAX(id), 0) FROM telemetry_frames"
        ).fetchone()
        self._total_frames = row[0]
        self._stored_count = self._database.execute(
            "SELECT COUNT(*) FROM telemetry_frames"
        ).fetchone()[0]
        rows = self._database.execute(
            "SELECT id, received_at, payload FROM telemetry_frames "
            "ORDER BY id DESC LIMIT ?",
            (MAX_STORED_FRAMES,),
        ).fetchall()
        now = time.monotonic()
        restored = []
        for sequence, received_at, payload in reversed(rows):
            frame = json.loads(payload)
            parsed_at = datetime.fromisoformat(received_at)
            age = max(0.0, (datetime.now(timezone.utc) - parsed_at).total_seconds())
            age = max(age, ONLINE_TIMEOUT_SECONDS + 1)
            restored.append(
                {
                    **frame,
                    "sequence": sequence,
                    "received_at": received_at,
                    "_received_monotonic": now - age,
                }
            )
        self._frames.extend(restored)

    def _restore_node_stats(self):
        if not self._database:
            return
        rows = self._database.execute(
            "SELECT node_id, boot_id, callbacks, queue_drops, rate_limited, "
            "http_attempts, http_failures, http_accepted_frames, "
            "espnow_queue_drops, free_heap, free_internal_heap, "
            "server_accepted, updated_at "
            "FROM node_capture_stats"
        ).fetchall()
        for row in rows:
            self._node_stats[row[0]] = {
                "node_id": row[0],
                "boot_id": row[1],
                "callbacks": row[2],
                "queue_drops": row[3],
                "rate_limited": row[4],
                "http_attempts": row[5],
                "http_failures": row[6],
                "http_accepted_frames": row[7],
                "espnow_queue_drops": row[8],
                "free_heap": row[9],
                "free_internal_heap": row[10],
                "server_accepted": row[11],
                "updated_at": row[12],
                "firmware_version": None,
            }

    def _restore_discovery(self):
        if not self._database:
            return
        rows = self._database.execute(
            "SELECT node_id, ble_devices, ap_clients, updated_at FROM node_discovery"
        ).fetchall()
        for node_id, ble_devices, ap_clients, updated_at in rows:
            self._node_discovery[node_id] = {
                "updated_at": updated_at,
                "ble_devices": json.loads(ble_devices),
                "ap_clients": json.loads(ap_clients),
            }

    def _restore_sensor_state(self):
        if not self._database:
            return
        rows = self._database.execute(
            "SELECT node_id, source_mac, sequence FROM sensor_node_sequences"
        ).fetchall()
        for node_id, source_mac, sequence in rows:
            self._sensor_sequences[(node_id, source_mac)] = sequence
        rows = self._database.execute(
            "SELECT node_id, source_mac, sequence, sensor_type, unit, "
            "value_milli, received_at FROM sensor_readings "
            "ORDER BY id DESC LIMIT ?",
            (MAX_STORED_SENSOR_READINGS,),
        ).fetchall()
        for row in reversed(rows):
            self._sensor_readings.append(
                {
                    "node_id": row[0],
                    "source_mac": row[1],
                    "sequence": row[2],
                    "sensor_type": row[3],
                    "unit": row[4],
                    "value_milli": row[5],
                    "received_at": row[6],
                }
            )

    @staticmethod
    def _sequence_is_newer(candidate, previous):
        difference = (candidate - previous) & 0xFFFFFFFF
        return 0 < difference < 0x80000000

    def add(self, frame):
        sequences, _, _ = self.add_many([frame])
        return sequences[0]

    def add_many(
        self,
        frames,
        capture_stats=None,
        discovery=None,
        sensor_packets=None,
        gateway_node_id=None,
    ):
        sensor_packets = sensor_packets or []
        node_id = gateway_node_id or (
            frames[0]["rx_node_id"] if frames else None
        )
        received_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with self._lock:
            sequences = []
            for frame in frames:
                payload = json.dumps(frame, separators=(",", ":"), allow_nan=False)
                if self._database:
                    cursor = self._database.execute(
                        "INSERT INTO telemetry_frames(received_at, payload) VALUES (?, ?)",
                        (received_at, payload),
                    )
                    sequence = cursor.lastrowid
                else:
                    sequence = self._total_frames + 1
                self._total_frames = max(self._total_frames, sequence)
                self._frames.append(
                    {
                        **frame,
                        "sequence": sequence,
                        "received_at": received_at,
                        "_received_monotonic": time.monotonic(),
                    }
                )
                self._collect_network_calibration_frame(frame)
                self._stored_count += 1
                sequences.append(sequence)

            accepted_sensor_packets = 0
            rejected_sensor_packets = 0
            for packet in sensor_packets:
                sequence_key = (packet["node_id"], packet["source_mac"])
                previous = self._sensor_sequences.get(sequence_key)
                if previous is not None and not self._sequence_is_newer(
                    packet["sequence"], previous
                ):
                    rejected_sensor_packets += 1
                    continue
                self._sensor_sequences[sequence_key] = packet["sequence"]
                if self._database:
                    self._database.execute(
                        "INSERT INTO sensor_node_sequences(node_id, source_mac, sequence) "
                        "VALUES (?, ?, ?) ON CONFLICT(node_id, source_mac) "
                        "DO UPDATE SET sequence=excluded.sequence",
                        (packet["node_id"], packet["source_mac"], packet["sequence"]),
                    )
                for reading in packet["readings"]:
                    stored_reading = {
                        "node_id": packet["node_id"],
                        "source_mac": packet["source_mac"],
                        "sequence": packet["sequence"],
                        **reading,
                        "received_at": received_at,
                    }
                    self._sensor_readings.append(stored_reading)
                    if self._database:
                        self._database.execute(
                            "INSERT INTO sensor_readings("
                            "node_id, source_mac, sequence, sensor_type, unit, "
                            "value_milli, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                packet["node_id"],
                                packet["source_mac"],
                                packet["sequence"],
                                reading["sensor_type"],
                                reading["unit"],
                                reading["value_milli"],
                                received_at,
                            ),
                        )
                accepted_sensor_packets += 1

            if node_id and (
                frames or capture_stats is not None or discovery is not None
                or sensor_packets
            ):
                stats = self._node_stats.setdefault(
                    node_id,
                    {
                        "node_id": node_id,
                        "boot_id": capture_stats["boot_id"] if capture_stats else "",
                        **{key: None for key in CAPTURE_COUNTERS},
                        "firmware_version": capture_stats.get("firmware_version") if capture_stats else None,
                        "server_accepted": 0,
                        "updated_at": received_at,
                    },
                )
                stats["updated_at"] = received_at
                if capture_stats:
                    if capture_stats.get("firmware_version"):
                        stats["firmware_version"] = capture_stats["firmware_version"]
                    if stats["boot_id"] != capture_stats["boot_id"]:
                        stats["boot_id"] = capture_stats["boot_id"]
                        for key in CAPTURE_COUNTERS:
                            stats[key] = capture_stats.get(key)
                    for key in CAPTURE_COUNTERS:
                        value = capture_stats.get(key)
                        if value is not None:
                            stats[key] = (
                                value if stats[key] is None
                                else max(stats[key], value)
                            )
                stats["server_accepted"] += len(frames)
                if self._database:
                    self._database.execute(
                        "INSERT INTO node_capture_stats("
                        "node_id, boot_id, callbacks, queue_drops, rate_limited, "
                        "http_attempts, http_failures, http_accepted_frames, "
                        "espnow_queue_drops, free_heap, free_internal_heap, "
                        "server_accepted, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(node_id) DO UPDATE SET "
                        "boot_id=excluded.boot_id, "
                        "callbacks=excluded.callbacks, queue_drops=excluded.queue_drops, "
                        "rate_limited=excluded.rate_limited, "
                        "http_attempts=excluded.http_attempts, "
                        "http_failures=excluded.http_failures, "
                        "http_accepted_frames=excluded.http_accepted_frames, "
                        "espnow_queue_drops=excluded.espnow_queue_drops, "
                        "free_heap=excluded.free_heap, "
                        "free_internal_heap=excluded.free_internal_heap, "
                        "server_accepted=excluded.server_accepted, "
                        "updated_at=excluded.updated_at",
                        (
                            node_id,
                            stats["boot_id"],
                            stats["callbacks"],
                            stats["queue_drops"],
                            stats["rate_limited"],
                            stats["http_attempts"],
                            stats["http_failures"],
                            stats["http_accepted_frames"],
                            stats["espnow_queue_drops"],
                            stats["free_heap"],
                            stats["free_internal_heap"],
                            stats["server_accepted"],
                            received_at,
                        ),
                    )
                if discovery is not None:
                    stored_discovery = {
                        "updated_at": received_at,
                        **discovery,
                    }
                    self._node_discovery[node_id] = stored_discovery
                    if self._database:
                        self._database.execute(
                            "INSERT INTO node_discovery("
                            "node_id, ble_devices, ap_clients, updated_at) "
                            "VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(node_id) DO UPDATE SET "
                            "ble_devices=excluded.ble_devices, "
                            "ap_clients=excluded.ap_clients, "
                            "updated_at=excluded.updated_at",
                            (
                                node_id,
                                json.dumps(discovery["ble_devices"], separators=(",", ":")),
                                json.dumps(discovery["ap_clients"], separators=(",", ":")),
                                received_at,
                            ),
                        )
            if self._database:
                    now_monotonic = time.monotonic()
                    self._pending_write_count += max(1, len(frames))
                    should_commit = (
                        self._pending_write_count >= SQLITE_BATCH_MAX_FRAMES
                        or now_monotonic - self._write_last_commit_monotonic
                        >= SQLITE_BATCH_INTERVAL_SECONDS
                    )
                    if should_commit:
                        self._database.commit()
                        self._pending_write_count = 0
                        self._write_last_commit_monotonic = now_monotonic
                    if now_monotonic - self._last_retention_check >= 3600:
                        self._prune_expired_frames()
        return sequences, accepted_sensor_packets, rejected_sensor_packets

    def begin_network_calibration_capture(
        self,
        session_id,
        participant_ids,
        duration_seconds,
    ):
        with self._lock:
            now = time.monotonic()
            self._network_calibration_capture = {
                "session_id": session_id,
                "participant_ids": set(participant_ids),
                "started_monotonic": now,
                "ends_monotonic": now + duration_seconds,
                "nodes": {
                    node_id: {
                        "sample_count": 0,
                        "mean": [],
                        "m2": [],
                        "variance_mean": 0.0,
                        "variance_m2": 0.0,
                    }
                    for node_id in participant_ids
                },
            }

    def _collect_network_calibration_frame(self, frame):
        capture = self._network_calibration_capture
        if (
            not capture
            or time.monotonic() >= capture["ends_monotonic"]
            or frame["rx_node_id"] not in capture["participant_ids"]
        ):
            return

        subcarriers = frame["subcarriers"]
        node = capture["nodes"][frame["rx_node_id"]]
        if node["sample_count"] and len(node["mean"]) != len(subcarriers):
            return

        node["sample_count"] += 1
        count = node["sample_count"]
        if not node["mean"]:
            node["mean"] = [0.0] * len(subcarriers)
            node["m2"] = [0.0] * len(subcarriers)
        for index, value in enumerate(subcarriers):
            delta = value - node["mean"][index]
            node["mean"][index] += delta / count
            node["m2"][index] += delta * (value - node["mean"][index])

        variance = frame["variance"]
        delta = variance - node["variance_mean"]
        node["variance_mean"] += delta / count
        node["variance_m2"] += delta * (variance - node["variance_mean"])

    def network_calibration_capture_state(self, session_id):
        with self._lock:
            capture = self._network_calibration_capture
            if not capture or capture["session_id"] != session_id:
                return {}
            profiles = {}
            for node_id, node in capture["nodes"].items():
                count = node["sample_count"]
                profiles[node_id] = {
                    "sample_count": count,
                    "mean": list(node["mean"]),
                    "standard_deviation": [
                        math.sqrt(value / count) for value in node["m2"]
                    ] if count else [],
                    "variance_mean": node["variance_mean"] if count else None,
                    "variance_standard_deviation": (
                        math.sqrt(node["variance_m2"] / count) if count else None
                    ),
                    "ready": count >= MIN_NETWORK_CALIBRATION_FRAMES,
                }
            return {
                "started_monotonic": capture["started_monotonic"],
                "ends_monotonic": capture["ends_monotonic"],
                "node_baselines": profiles,
            }

    def sensor_readings(self):
        with self._lock:
            cutoff = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp()
                - self._retention_days * 86400,
                timezone.utc,
            ).isoformat(timespec="milliseconds")
            return [
                dict(reading)
                for reading in self._sensor_readings
                if reading["received_at"] >= cutoff
            ]

    def capture_stats(self):
        with self._lock:
            cutoff = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp()
                - self._retention_days * 86400,
                timezone.utc,
            ).isoformat(timespec="milliseconds")
            return [
                dict(stats)
                for stats in self._node_stats.values()
                if stats.get("updated_at", "") >= cutoff
            ]

    def discovery_snapshot(self):
        with self._lock:
            by_node = {
                node_id: {
                    "updated_at": state["updated_at"],
                    "ble_devices": list(state["ble_devices"]),
                    "ap_clients": list(state["ap_clients"]),
                }
                for node_id, state in self._node_discovery.items()
            }
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp()
            - self._retention_days * 86400,
            timezone.utc,
        ).isoformat(timespec="milliseconds")
        ble_devices = []
        ap_clients = []
        for node_id, state in by_node.items():
            if state["updated_at"] < cutoff:
                continue
            ble_devices.extend(
                {
                    **device,
                    "node_id": node_id,
                    "last_seen_at": state["updated_at"],
                }
                for device in state["ble_devices"]
            )
            ap_clients.extend(
                {
                    **device,
                    "node_id": node_id,
                    "last_seen_at": state["updated_at"],
                }
                for device in state["ap_clients"]
            )
        return {"ble_devices": ble_devices, "ap_clients": ap_clients}

    def mac_aliases(self):
        with self._lock:
            if self._database:
                rows = self._database.execute(
                    "SELECT mac, alias FROM mac_aliases ORDER BY mac"
                ).fetchall()
                return dict(rows)
            return dict(self._mac_aliases)

    def set_mac_alias(self, mac, alias):
        with self._lock:
            if self._database:
                if alias:
                    exists = self._database.execute(
                        "SELECT 1 FROM mac_aliases WHERE mac = ?",
                        (mac,),
                    ).fetchone()
                    count = self._database.execute(
                        "SELECT COUNT(*) FROM mac_aliases"
                    ).fetchone()[0]
                    if not exists and count >= MAX_MAC_ALIASES:
                        raise OverflowError("Too many saved MAC aliases")
                    self._database.execute(
                        "INSERT INTO mac_aliases(mac, alias, updated_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(mac) DO UPDATE SET "
                        "alias=excluded.alias, updated_at=excluded.updated_at",
                        (
                            mac,
                            alias,
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                else:
                    self._database.execute(
                        "DELETE FROM mac_aliases WHERE mac = ?",
                        (mac,),
                    )
                self._database.commit()
                return

            if alias and mac not in self._mac_aliases:
                if len(self._mac_aliases) >= MAX_MAC_ALIASES:
                    raise OverflowError("Too many saved MAC aliases")
            if alias:
                self._mac_aliases[mac] = alias
            else:
                self._mac_aliases.pop(mac, None)

    def export_snapshot(self):
        with self._lock:
            frames = [
                {key: value for key, value in frame.items() if not key.startswith("_")}
                for frame in self._frames
            ]
        return {
            "frames": frames,
            "capture_stats": self.capture_stats(),
            "sensor_readings": self.sensor_readings(),
        }

    def health_details(self):
        with self._lock:
            return {
                "storage": "sqlite" if self._database else "memory",
                "frames_retained": self._stored_count,
                "retention_days": self._retention_days,
            }

    def close(self):
        with self._lock:
            if self._database:
                if self._pending_write_count:
                    self._database.commit()
                    self._pending_write_count = 0
                self._database.close()
                self._database = None

    def set_room_config(self, width_m, depth_m, height_m):
        with self._lock:
            if not all(isinstance(v, (int, float)) and v > 0 for v in [width_m, depth_m, height_m]):
                raise ValueError("Room dimensions must be positive numbers")
            if self._database:
                self._database.execute(
                    "INSERT INTO room_config(room_id, width_m, depth_m, height_m, updated_at) "
                    "VALUES (1, ?, ?, ?, ?) ON CONFLICT(room_id) DO UPDATE SET "
                    "width_m=excluded.width_m, depth_m=excluded.depth_m, "
                    "height_m=excluded.height_m, updated_at=excluded.updated_at",
                    (width_m, depth_m, height_m, datetime.now(timezone.utc).isoformat(timespec="seconds"))
                )
                self._database.commit()
                return {"width_m": width_m, "depth_m": depth_m, "height_m": height_m}

    def get_room_config(self):
        with self._lock:
            if self._database:
                row = self._database.execute(
                    "SELECT width_m, depth_m, height_m FROM room_config WHERE room_id = 1"
                ).fetchone()
                if row:
                    return {"width_m": row[0], "depth_m": row[1], "height_m": row[2]}
            return None

    def set_node_geometry(self, node_id, x_m, y_m, z_m):
        with self._lock:
            if not all(isinstance(v, (int, float)) for v in [x_m, y_m, z_m]):
                raise ValueError("Coordinates must be numbers")
            if self._database:
                self._database.execute(
                    "INSERT INTO node_geometry(node_id, x_m, y_m, z_m, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(node_id) DO UPDATE SET "
                    "x_m=excluded.x_m, y_m=excluded.y_m, z_m=excluded.z_m, "
                    "updated_at=excluded.updated_at",
                    (node_id, x_m, y_m, z_m, datetime.now(timezone.utc).isoformat(timespec="seconds"))
                )
                self._database.commit()
                return {"node_id": node_id, "x_m": x_m, "y_m": y_m, "z_m": z_m}

    def set_ftm_node_macs(self, node_id, ap_mac, sta_mac, channel):
        if not NODE_ID_PATTERN.fullmatch(node_id):
            raise ValueError("node_id is invalid")
        if not MAC_PATTERN.fullmatch(ap_mac) or not MAC_PATTERN.fullmatch(sta_mac):
            raise ValueError("MAC addresses are invalid")
        if type(channel) is not int or not 1 <= channel <= 165:
            raise ValueError("channel is invalid")
        with self._lock:
            if self._database:
                self._database.execute(
                    "INSERT INTO ftm_node_macs(node_id, ap_mac, sta_mac, channel, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(node_id) DO UPDATE SET "
                    "ap_mac=excluded.ap_mac, sta_mac=excluded.sta_mac, "
                    "channel=excluded.channel, updated_at=excluded.updated_at",
                    (node_id, ap_mac.upper(), sta_mac.upper(), channel,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                self._database.commit()

    def ftm_node_macs(self):
        with self._lock:
            if not self._database:
                return {}
            rows = self._database.execute(
                "SELECT node_id, ap_mac, sta_mac, channel FROM ftm_node_macs"
            ).fetchall()
            return {
                row[0]: {"ap_mac": row[1], "sta_mac": row[2], "channel": row[3]}
                for row in rows
            }

    def record_ftm_distance(self, report):
        initiator_id = report["initiator_id"]
        responder_id = report["responder_id"]
        with self._lock:
            if self._database:
                self._database.execute(
                    "INSERT INTO ftm_distances("
                    "initiator_id, responder_id, responder_mac, distance_m, "
                    "std_dev_m, rtt_ns, sample_count, channel, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(initiator_id, responder_id) DO UPDATE SET "
                    "responder_mac=excluded.responder_mac, "
                    "distance_m=excluded.distance_m, std_dev_m=excluded.std_dev_m, "
                    "rtt_ns=excluded.rtt_ns, sample_count=excluded.sample_count, "
                    "channel=excluded.channel, updated_at=excluded.updated_at",
                    (
                        initiator_id,
                        responder_id,
                        report["responder_mac"].upper(),
                        report["distance_m"],
                        report["std_dev_m"],
                        report["rtt_ns"],
                        report["sample_count"],
                        report["channel"],
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    ),
                )
                self._database.commit()

    def ftm_distances(self):
        with self._lock:
            if not self._database:
                return {}
            rows = self._database.execute(
                "SELECT initiator_id, responder_id, responder_mac, distance_m, "
                "std_dev_m, rtt_ns, sample_count, channel, updated_at "
                "FROM ftm_distances"
            ).fetchall()
            result = {}
            for row in rows:
                key = tuple(sorted((row[0], row[1])))
                result[key] = {
                    "initiator_id": row[0],
                    "responder_id": row[1],
                    "responder_mac": row[2],
                    "distance_m": row[3],
                    "std_dev_m": row[4],
                    "rtt_ns": row[5],
                    "sample_count": row[6],
                    "channel": row[7],
                    "updated_at": row[8],
                }
            return result

    def get_node_geometry(self, node_id=None):
        with self._lock:
            if self._database:
                if node_id:
                    row = self._database.execute(
                        "SELECT node_id, x_m, y_m, z_m FROM node_geometry WHERE node_id = ?",
                        (node_id,)
                    ).fetchone()
                    if row:
                        return {"node_id": row[0], "x_m": row[1], "y_m": row[2], "z_m": row[3]}
                    return None
                else:
                    rows = self._database.execute(
                        "SELECT node_id, x_m, y_m, z_m FROM node_geometry ORDER BY node_id"
                    ).fetchall()
                    return [{"node_id": row[0], "x_m": row[1], "y_m": row[2], "z_m": row[3]} for row in rows]
            return None

    def request_node_access(self, node_id, display_name):
        with self._lock:
            if self._database:
                existing = self._database.execute(
                    "SELECT request_id, node_id, display_name, status, created_at "
                    "FROM node_access_requests WHERE node_id = ? AND status = 'pending' "
                    "ORDER BY created_at DESC LIMIT 1",
                    (node_id,),
                ).fetchone()
                if existing:
                    return dict(
                        zip(
                            ("request_id", "node_id", "display_name", "status", "created_at"),
                            existing,
                        )
                    )
                pending_count = self._database.execute(
                    "SELECT COUNT(*) FROM node_access_requests WHERE status = 'pending'"
                ).fetchone()[0]
                if pending_count >= MAX_PENDING_NODE_REQUESTS:
                    raise OverflowError("Too many pending node access requests")
                request = {
                    "request_id": secrets.token_hex(16),
                    "node_id": node_id,
                    "display_name": display_name,
                    "status": "pending",
                    "created_at": datetime.now(timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                }
                self._database.execute(
                    "INSERT INTO node_access_requests "
                    "(request_id, node_id, display_name, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'pending', ?, ?)",
                    (
                        request["request_id"],
                        node_id,
                        display_name,
                        request["created_at"],
                        request["created_at"],
                    ),
                )
                self._database.commit()
                return request

            existing = next(
                (
                    request
                    for request in reversed(self._node_requests)
                    if request["node_id"] == node_id
                    and request["status"] == "pending"
                ),
                None,
            )
            if existing:
                return dict(existing)
            pending_count = sum(
                request["status"] == "pending" for request in self._node_requests
            )
            if pending_count >= MAX_PENDING_NODE_REQUESTS:
                raise OverflowError("Too many pending node access requests")
            request = {
                "request_id": secrets.token_hex(16),
                "node_id": node_id,
                "display_name": display_name,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
            }
            self._node_requests.append(request)
            return dict(request)

    def node_access_requests(self):
        with self._lock:
            if self._database:
                rows = self._database.execute(
                    "SELECT request_id, node_id, display_name, status, created_at "
                    "FROM node_access_requests ORDER BY created_at DESC LIMIT 100"
                ).fetchall()
                keys = ("request_id", "node_id", "display_name", "status", "created_at")
                return [dict(zip(keys, row)) for row in rows]
            return [dict(request) for request in reversed(self._node_requests[-100:])]

    def get_node_access_request(self, request_id):
        with self._lock:
            if self._database:
                row = self._database.execute(
                    "SELECT request_id, node_id, display_name, status, created_at "
                    "FROM node_access_requests WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                if not row:
                    return None
                return dict(
                    zip(
                        ("request_id", "node_id", "display_name", "status", "created_at"),
                        row,
                    )
                )
            request = next(
                (
                    item
                    for item in self._node_requests
                    if item["request_id"] == request_id
                ),
                None,
            )
            return dict(request) if request else None

    def resolve_node_access_request(self, request_id, status):
        if status not in ("approved", "denied"):
            raise ValueError("Invalid node request status")
        with self._lock:
            if self._database:
                cursor = self._database.execute(
                    "UPDATE node_access_requests SET status = ?, updated_at = ? "
                    "WHERE request_id = ? AND status = 'pending'",
                    (
                        status,
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        request_id,
                    ),
                )
                self._database.commit()
                return cursor.rowcount == 1
            request = next(
                (
                    item
                    for item in self._node_requests
                    if item["request_id"] == request_id
                    and item["status"] == "pending"
                ),
                None,
            )
            if not request:
                return False
            request["status"] = status
            return True

    @staticmethod
    def _summary(frame):
        return {
            "sequence": frame["sequence"],
            "received_at": frame["received_at"],
            "rx_node_id": frame["rx_node_id"],
            "tx_mac": frame["tx_mac"],
            "rssi": frame["rssi"],
            "noise_floor": frame["noise_floor"],
            "variance": frame["variance"],
        }

    def snapshot(self):
        with self._lock:
            frames = list(self._frames)

        if not frames:
            return {
                "status": "waiting",
                "frames_total": self._stored_count,
                "frames_per_second": 0,
                "last_received_at": None,
                "latest": None,
                "trend": [],
                "nodes": [],
                "observed_sources": [],
                "capture_stats": self.capture_stats(),
                "insights": {
                    "status": "waiting",
                    "confidence": None,
                    "recommendation": "Waiting for compatible CSI telemetry.",
                },
                "cross_node": _cross_node_signal_summary(frames),
                "waterfall": [],
            }

        now = time.monotonic()
        latest = frames[-1]
        latest_age = now - latest["_received_monotonic"]
        recent = [
            frame
            for frame in frames
            if now - frame["_received_monotonic"] <= LIVE_WINDOW_SECONDS
        ]
        active_window = min(
            LIVE_WINDOW_SECONDS,
            max(0.5, now - frames[0]["_received_monotonic"]),
        )

        stride = max(1, math.ceil(len(frames) / MAX_TREND_POINTS))
        trend_frames = frames[::stride]
        if trend_frames[-1]["sequence"] != latest["sequence"]:
            trend_frames.append(latest)

        nodes = {}
        sources = {}
        for frame in frames:
            source = sources.setdefault(
                frame["tx_mac"],
                {"tx_mac": frame["tx_mac"], "frames_observed": 0, "history": []},
            )
            source["frames_observed"] += 1
            source["latest"] = frame
            source["history"].append(frame)

            node = nodes.setdefault(
                frame["rx_node_id"],
                {"rx_node_id": frame["rx_node_id"], "frames_buffered": 0},
            )
            node["frames_buffered"] += 1
            node["latest"] = frame

        node_summaries = []
        for node in nodes.values():
            node_latest = node.pop("latest")
            node_summaries.append(
                {
                    **node,
                    "online": now - node_latest["_received_monotonic"]
                    <= ONLINE_TIMEOUT_SECONDS,
                    "last_received_at": node_latest["received_at"],
                    "rssi": node_latest["rssi"],
                    "variance": node_latest["variance"],
                }
            )
        node_summaries.sort(key=lambda item: item["rx_node_id"])
        observed_sources = []
        for source in sources.values():
            source_latest = source.pop("latest")
            source_history = source.pop("history")
            insight = _source_insight(source_history, source_latest)
            observed_sources.append(
                {
                    **source,
                    "tx_name": source_latest.get("tx_name"),
                    "rssi": source_latest["rssi"],
                    "last_received_at": source_latest["received_at"],
                    **insight,
                }
            )
        observed_sources.sort(key=lambda item: item["tx_mac"])
        change_count = sum(
            source["status"] == "change" for source in observed_sources
        )
        learning_count = sum(
            source["status"] == "learning" for source in observed_sources
        )
        if change_count:
            insight_summary = {
                "status": "change",
                "confidence": round(
                    min(source["confidence"] for source in observed_sources), 2
                ),
                "recommendation": (
                    f"{change_count} source(s) show higher signal variation than "
                    "their recent baseline. This is a local signal observation, "
                    "not a diagnosis."
                ),
            }
        elif learning_count:
            insight_summary = {
                "status": "learning",
                "confidence": round(
                    min(source["confidence"] for source in observed_sources), 2
                ),
                "recommendation": (
                    "Learning per-source baselines. No cloud AI is used, and "
                    "the hub does not change firmware or settings automatically."
                ),
            }
        else:
            insight_summary = {
                "status": "typical",
                "confidence": round(
                    min(source["confidence"] for source in observed_sources), 2
                ),
                "recommendation": (
                    "No unusual signal variation versus the recent local baselines."
                ),
            }

        latest_public = self._summary(latest)
        latest_public["timestamp_us"] = latest["timestamp_us"]
        latest_public["subcarriers"] = latest["subcarriers"]
        waterfall_frames = [
            frame for frame in frames if frame["rx_node_id"] == latest["rx_node_id"]
        ][-MAX_WATERFALL_FRAMES:]

        return {
            "status": "live" if latest_age <= ONLINE_TIMEOUT_SECONDS else "waiting",
            "frames_total": (
                self._stored_count if self._database else len(frames)
            ),
            "frames_per_second": round(len(recent) / active_window, 2),
            "last_received_at": latest["received_at"],
            "latest": latest_public,
            "trend": [self._summary(frame) for frame in trend_frames],
            "nodes": node_summaries,
            "observed_sources": observed_sources,
            "capture_stats": self.capture_stats(),
            "insights": insight_summary,
            "cross_node": _cross_node_signal_summary(frames),
            "waterfall": [
                {
                    "received_at": frame["received_at"],
                    "subcarriers": frame["subcarriers"],
                }
                for frame in waterfall_frames
            ],
        }


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        frame_store=None,
        node_tokens=None,
        node_tokens_file=None,
        node_tokens_lock=None,
        require_auth=False,
        require_tls_for_ingest=False,
        tls_enabled=False,
        firmware_directory=None,
        tls_context=None,
    ):
        self.frame_store = frame_store or FrameStore()
        self.node_tokens = node_tokens if node_tokens is not None else {}
        self.node_tokens_file = Path(node_tokens_file) if node_tokens_file else None
        self.firmware_directory = Path(
            firmware_directory or default_firmware_directory()
        )
        self.firmware_assignments_path = (
            self.firmware_directory / "assignments.json"
        )
        self.firmware_assignments_lock = threading.RLock()
        self.firmware_assignments = self._load_firmware_assignments()
        self.node_tokens_lock = node_tokens_lock or threading.RLock()
        self.node_request_attempts = {}
        self.node_request_attempts_lock = threading.Lock()
        self.rate_limiter = TokenBucketLimiter()
        self.ws_manager = WebSocketManager()
        self.frame_alignment_buffer = FrameAlignmentBuffer(
            max_jitter_ms=5.0,
            alignment_timeout_ms=50.0,
        )
        self.require_auth = require_auth
        self.require_tls_for_ingest = require_tls_for_ingest
        self.tls_enabled = tls_enabled
        self.tls_context = tls_context
        self.network_calibration_lock = threading.RLock()
        self.network_calibration = None
        self.ftm_sweep_lock = threading.RLock()
        self.ftm_sweep = None
        super().__init__(address, DashboardHandler)

    def start_ftm_sweep(self):
        state = self.frame_store.snapshot()
        participants = sorted(
            node["rx_node_id"] for node in state["nodes"] if node["online"]
        )
        if len(participants) != 3:
            raise ValueError("Exactly three online nodes are required")
        macs = self.frame_store.ftm_node_macs()
        missing = [node_id for node_id in participants if node_id not in macs]
        if missing:
            raise RuntimeError(
                "FTM node MAC registration is missing: " + ", ".join(missing)
            )
        pairs = []
        for left_index, left_id in enumerate(participants):
            for right_id in participants[left_index + 1:]:
                mac = macs[right_id]["ap_mac"]
                channel = macs[right_id]["channel"]
                pairs.append({
                    "initiator_id": left_id,
                    "responder_id": right_id,
                    "target_mac": mac,
                    "channel": channel,
                    "distance_m": None,
                    "std_dev_m": None,
                    "sample_count": 0,
                })
        with self.ftm_sweep_lock:
            session_id = secrets.token_hex(8)
            self.ftm_sweep = {
                "session_id": session_id,
                "pairs": pairs,
                "started_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "status": "running",
            }
        return dict(self.ftm_sweep)

    def ftm_sweep_node_command(self, node_id):
        with self.ftm_sweep_lock:
            sweep = self.ftm_sweep
            if not sweep or sweep["status"] != "running":
                return None
            for pair in sweep["pairs"]:
                if pair["initiator_id"] != node_id or pair["distance_m"] is not None:
                    continue
                return {
                    "initiator": True,
                    "responder_id": pair["responder_id"],
                    "target_mac": pair["target_mac"],
                    "channel": pair["channel"],
                }
        return None

    def record_ftm_report(self, report):
        with self.ftm_sweep_lock:
            sweep = self.ftm_sweep
            if not sweep:
                raise LookupError("No FTM sweep is active")
            for pair in sweep["pairs"]:
                if (
                    pair["initiator_id"] == report["initiator_id"]
                    and pair["responder_id"] == report["responder_id"]
                ):
                    pair["distance_m"] = report["distance_m"]
                    pair["std_dev_m"] = report["std_dev_m"]
                    pair["sample_count"] = report["sample_count"]
                    break
            else:
                raise LookupError("FTM pair is not part of the active sweep")
            report["channel"] = report.get("channel", pair["channel"])
            if all(item["distance_m"] is not None for item in sweep["pairs"]):
                sweep["status"] = "complete"
                distances = {}
                node_ids = set()
                for item in sweep["pairs"]:
                    key = tuple(sorted((item["initiator_id"], item["responder_id"])))
                    distances[key] = item
                    node_ids.update(key)
                coordinates = _solve_ftm_triangle(sorted(node_ids), distances)
                if coordinates:
                    for node_id, (x_m, y_m, z_m) in coordinates.items():
                        self.frame_store.set_node_geometry(node_id, x_m, y_m, z_m)
        self.frame_store.record_ftm_distance(report)
        return sweep

    def ftm_sweep_public_state(self):
        with self.ftm_sweep_lock:
            if not self.ftm_sweep:
                return {"status": "idle", "pairs": []}
            return dict(self.ftm_sweep)

    def process_request_thread(self, request, client_address):
        if self.tls_context is not None:
            try:
                request.settimeout(5)
                request = self.tls_context.wrap_socket(request, server_side=True)
                request.settimeout(None)
            except OSError as error:
                print(f"TLS handshake failed: {error}", flush=True)
                request.close()
                return
        super().process_request_thread(request, client_address)

    def _read_firmware_release(self, release_id):
        if not re.fullmatch(r"[0-9a-f]{64}", release_id):
            raise ValueError("Firmware release ID is invalid")
        metadata_path = self.firmware_directory / f"{release_id}.json"
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ValueError("Firmware release was not found") from error
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RuntimeError("Firmware release metadata is unreadable") from error
        if (
            not isinstance(metadata, dict)
            or metadata.get("release_id") != release_id
            or metadata.get("sha256") != release_id
            or not isinstance(metadata.get("version"), str)
            or not FIRMWARE_VERSION_PATTERN.fullmatch(metadata["version"])
            or type(metadata.get("size")) is not int
            or not 1 <= metadata["size"] <= MAX_FIRMWARE_IMAGE_BYTES
        ):
            raise RuntimeError("Firmware release metadata is invalid")
        return metadata

    def _load_firmware_assignments(self):
        try:
            assignments = json.loads(
                self.firmware_assignments_path.read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RuntimeError("Firmware update assignments are unreadable") from error
        if not isinstance(assignments, dict):
            raise RuntimeError("Firmware update assignments are invalid")
        for node_id, release_id in assignments.items():
            if (
                not isinstance(node_id, str)
                or not NODE_ID_PATTERN.fullmatch(node_id)
                or not isinstance(release_id, str)
            ):
                raise RuntimeError("Firmware update assignments are invalid")
            try:
                self._read_firmware_release(release_id)
            except (ValueError, RuntimeError) as error:
                raise RuntimeError(
                    f"Firmware assignment for {node_id} is invalid"
                ) from error
        return assignments

    def _persist_firmware_assignments(self, assignments):
        self.firmware_directory.mkdir(parents=True, exist_ok=True)
        temporary_path = self.firmware_assignments_path.with_name(
            self.firmware_assignments_path.name + "." + secrets.token_hex(8) + ".tmp"
        )
        try:
            temporary_path.write_text(
                json.dumps(assignments, separators=(",", ":"), sort_keys=True),
                encoding="utf-8",
            )
            os.replace(temporary_path, self.firmware_assignments_path)
        except OSError:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            raise

    def queue_firmware_update(self, node_id, image):
        if not NODE_ID_PATTERN.fullmatch(node_id):
            raise ValueError("Node ID is invalid")
        if (
            not isinstance(image, bytes)
            or not 1 <= len(image) <= MAX_FIRMWARE_IMAGE_BYTES
            or image[0] != 0xE9
        ):
            raise ValueError("Firmware image is not a supported ESP application")
        version = extract_esp_firmware_version(image)

        release_id = hashlib.sha256(image).hexdigest()
        metadata = {
            "release_id": release_id,
            "sha256": release_id,
            "version": version,
            "size": len(image),
        }
        self.firmware_directory.mkdir(parents=True, exist_ok=True)
        image_path = self.firmware_directory / f"{release_id}.bin"
        metadata_path = self.firmware_directory / f"{release_id}.json"
        if image_path.exists():
            if hashlib.sha256(image_path.read_bytes()).hexdigest() != release_id:
                raise RuntimeError("Stored firmware image failed SHA-256 verification")
            existing_metadata = self._read_firmware_release(release_id)
            if existing_metadata["version"] != version:
                raise ValueError("This image is already registered with another version")
        else:
            temporary_path = image_path.with_name(
                image_path.name + "." + secrets.token_hex(8) + ".tmp"
            )
            try:
                temporary_path.write_bytes(image)
                os.replace(temporary_path, image_path)
            except OSError:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
                raise
            metadata_temp_path = metadata_path.with_name(
                metadata_path.name + "." + secrets.token_hex(8) + ".tmp"
            )
            try:
                metadata_temp_path.write_text(
                    json.dumps(metadata, separators=(",", ":"), sort_keys=True),
                    encoding="utf-8",
                )
                os.replace(metadata_temp_path, metadata_path)
            except OSError:
                try:
                    metadata_temp_path.unlink()
                except FileNotFoundError:
                    pass
                raise

        with self.firmware_assignments_lock:
            updated_assignments = dict(self.firmware_assignments)
            updated_assignments[node_id] = release_id
            self._persist_firmware_assignments(updated_assignments)
            self.firmware_assignments = updated_assignments
        return metadata

    def queued_firmware_update(self, node_id, current_version):
        with self.firmware_assignments_lock:
            release_id = self.firmware_assignments.get(node_id)
            if not release_id:
                return None
            metadata = self._read_firmware_release(release_id)
            if metadata["version"] == current_version:
                updated_assignments = dict(self.firmware_assignments)
                del updated_assignments[node_id]
                self._persist_firmware_assignments(updated_assignments)
                self.firmware_assignments = updated_assignments
                return None
            return metadata

    def read_queued_firmware_image(self, node_id, release_id):
        with self.firmware_assignments_lock:
            if self.firmware_assignments.get(node_id) != release_id:
                raise ValueError("Firmware update is not assigned to this node")
            metadata = self._read_firmware_release(release_id)
            image_path = self.firmware_directory / f"{release_id}.bin"
            try:
                image = image_path.read_bytes()
            except OSError as error:
                raise RuntimeError("Firmware image is unavailable") from error
        if (
            len(image) != metadata["size"]
            or hashlib.sha256(image).hexdigest() != metadata["sha256"]
        ):
            raise RuntimeError("Stored firmware image failed SHA-256 verification")
        return metadata, image

    def firmware_update_status(self):
        with self.firmware_assignments_lock:
            updates = []
            for node_id, release_id in sorted(self.firmware_assignments.items()):
                metadata = self._read_firmware_release(release_id)
                updates.append({"node_id": node_id, **metadata})
            return updates

    def start_network_calibration(self):
        state = self.frame_store.snapshot()
        participants = sorted(
            node["rx_node_id"] for node in state["nodes"] if node["online"]
        )
        if len(participants) < 2:
            raise ValueError("At least two online CSI receivers are required.")
        if len(participants) > MAX_NETWORK_CALIBRATION_PARTICIPANTS:
            raise ValueError(
                f"Calibration supports at most "
                f"{MAX_NETWORK_CALIBRATION_PARTICIPANTS} online receivers."
            )

        with self.network_calibration_lock:
            now = time.monotonic()
            previous = self.network_calibration
            if (
                previous
                and now < previous["ends_monotonic"]
                + NETWORK_CALIBRATION_RESULT_GRACE_SECONDS
            ):
                raise RuntimeError("A node network calibration is already active.")

            session_id = secrets.token_hex(8)
            session_key = secrets.token_bytes(32)
            started_at = datetime.now(timezone.utc)
            session = {
                "session_id": session_id,
                "session_key": session_key,
                "participants": participants,
                "started_monotonic": now,
                "ends_monotonic": now + NETWORK_CALIBRATION_SECONDS,
                "started_at": started_at.isoformat(timespec="milliseconds"),
                "ends_at": (
                    started_at.timestamp() + NETWORK_CALIBRATION_SECONDS
                ),
                "results": {},
            }
            self.frame_store.begin_network_calibration_capture(
                session_id,
                participants,
                NETWORK_CALIBRATION_SECONDS,
            )
            self.network_calibration = session
        return self.network_calibration_public_state()

    def network_calibration_command(self, node_id):
        with self.network_calibration_lock:
            session = self.network_calibration
            if (
                not session
                or node_id not in session["participants"]
                or time.monotonic()
                >= session["ends_monotonic"] + NETWORK_CALIBRATION_RESULT_GRACE_SECONDS
            ):
                return None
            return {
                "session_id": session["session_id"],
                "session_key": session["session_key"].hex(),
                "participants": list(session["participants"]),
                "remaining_ms": max(
                    0,
                    int((session["ends_monotonic"] - time.monotonic()) * 1000),
                ),
                "probe_interval_ms": 250,
            }

    def record_network_calibration_result(self, node_id, payload):
        with self.network_calibration_lock:
            session = self.network_calibration
            if not session or payload.get("session_id") != session["session_id"]:
                raise LookupError("Calibration session is no longer available.")
            if node_id not in session["participants"]:
                raise ValueError("Reporting node is not a calibration participant.")
            if time.monotonic() >= (
                session["ends_monotonic"] + NETWORK_CALIBRATION_RESULT_GRACE_SECONDS
            ):
                raise LookupError("Calibration result arrived after the reporting window.")

            probes_sent = payload.get("probes_sent")
            links = payload.get("links")
            if (
                type(probes_sent) is not int
                or not 0 <= probes_sent <= MAX_NETWORK_CALIBRATION_PROBES
                or not isinstance(links, list)
                or len(links) > len(session["participants"]) - 1
            ):
                raise ValueError("Calibration counters or links are invalid.")

            clean_links = {}
            for link in links:
                if not isinstance(link, dict):
                    raise ValueError("Calibration link entry must be an object.")
                peer_id = link.get("peer_node_id")
                if (
                    not isinstance(peer_id, str)
                    or peer_id == node_id
                    or peer_id not in session["participants"]
                    or peer_id in clean_links
                ):
                    raise ValueError("Calibration peer is invalid or duplicated.")
                counters = {}
                for field in (
                    "probes_received",
                    "probe_rssi_samples",
                    "probe_rssi_sum",
                    "acks_sent",
                    "acks_received",
                    "ack_rssi_samples",
                    "ack_rssi_sum",
                    "rtt_samples",
                    "rtt_total_us",
                ):
                    value = link.get(field)
                    if type(value) is not int:
                        raise ValueError(f"{field} must be an integer.")
                    counters[field] = value
                if (
                    not 0 <= counters["probes_received"] <= MAX_NETWORK_CALIBRATION_PROBES
                    or not 0 <= counters["acks_sent"] <= counters["probes_received"]
                    or not 0 <= counters["acks_received"] <= probes_sent
                    or not 0 <= counters["probe_rssi_samples"]
                    <= counters["probes_received"]
                    or not 0 <= counters["ack_rssi_samples"]
                    <= counters["acks_received"]
                    or not 0 <= counters["rtt_samples"]
                    <= counters["acks_received"]
                    or not 0 <= counters["rtt_total_us"]
                    <= counters["rtt_samples"] * 10_000_000
                ):
                    raise ValueError("Calibration link counters are out of range.")
                for sum_field, sample_field in (
                    ("probe_rssi_sum", "probe_rssi_samples"),
                    ("ack_rssi_sum", "ack_rssi_samples"),
                ):
                    sample_count = counters[sample_field]
                    if not -127 * sample_count <= counters[sum_field] <= 0:
                        raise ValueError(f"{sum_field} is outside the RSSI range.")
                clean_links[peer_id] = counters

            session["results"][node_id] = {
                "probes_sent": probes_sent,
                "links": clean_links,
                "received_at": datetime.now(timezone.utc).isoformat(
                    timespec="milliseconds"
                ),
            }

    def network_calibration_public_state(self):
        with self.network_calibration_lock:
            session = self.network_calibration
            if not session:
                return {
                    "status": "idle",
                    "participants": [],
                    "reports_received": [],
                    "node_baselines": {},
                    "peer_links": [],
                }
            session_snapshot = {
                "session_id": session["session_id"],
                "participants": list(session["participants"]),
                "started_at": session["started_at"],
                "ends_at": datetime.fromtimestamp(
                    session["ends_at"],
                    timezone.utc,
                ).isoformat(timespec="milliseconds"),
                "started_monotonic": session["started_monotonic"],
                "ends_monotonic": session["ends_monotonic"],
                "results": dict(session["results"]),
            }

        capture = self.frame_store.network_calibration_capture_state(
            session_snapshot["session_id"]
        )
        now = time.monotonic()
        baseline_profiles = capture.get("node_baselines", {})
        results = session_snapshot["results"]
        reports_received = sorted(results)
        capture_finished = now >= session_snapshot["ends_monotonic"]
        if not capture_finished:
            status = "running"
        elif (
            len(reports_received) == len(session_snapshot["participants"])
            and all(
                baseline_profiles.get(node_id, {}).get("ready")
                for node_id in session_snapshot["participants"]
            )
        ):
            status = "complete"
        elif now < (
            session_snapshot["ends_monotonic"]
            + NETWORK_CALIBRATION_RESULT_GRACE_SECONDS
        ):
            status = "collecting_results"
        else:
            status = "partial"

        peer_links = []
        for from_node in session_snapshot["participants"]:
            sender = results.get(from_node, {})
            sender_links = sender.get("links", {})
            probes_sent = sender.get("probes_sent", 0)
            for to_node in session_snapshot["participants"]:
                if from_node == to_node:
                    continue
                receiver_link = results.get(to_node, {}).get(
                    "links",
                    {},
                ).get(from_node, {})
                sender_link = sender_links.get(to_node, {})
                probes_received = receiver_link.get("probes_received")
                acks_received = sender_link.get("acks_received")
                probe_rssi_samples = receiver_link.get("probe_rssi_samples", 0)
                ack_rssi_samples = sender_link.get("ack_rssi_samples", 0)
                rtt_samples = sender_link.get("rtt_samples", 0)
                peer_links.append(
                    {
                        "from_node": from_node,
                        "to_node": to_node,
                        "probes_sent": probes_sent if from_node in results else None,
                        "probes_received": probes_received,
                        "probe_delivery_percent": (
                            round(
                                min(100.0, 100 * probes_received / probes_sent),
                                1,
                            )
                            if probes_sent and probes_received is not None
                            else None
                        ),
                        "probe_rssi_dbm": (
                            round(
                                receiver_link["probe_rssi_sum"]
                                / probe_rssi_samples,
                                1,
                            )
                            if probe_rssi_samples
                            else None
                        ),
                        "acks_received": acks_received,
                        "ack_rssi_dbm": (
                            round(
                                sender_link["ack_rssi_sum"] / ack_rssi_samples,
                                1,
                            )
                            if ack_rssi_samples
                            else None
                        ),
                        "round_trip_ms": (
                            round(sender_link["rtt_total_us"] / rtt_samples / 1000, 2)
                            if rtt_samples
                            else None
                        ),
                    }
                )

        return {
            "session_id": session_snapshot["session_id"],
            "status": status,
            "participants": session_snapshot["participants"],
            "reports_received": reports_received,
            "started_at": session_snapshot["started_at"],
            "ends_at": session_snapshot["ends_at"],
            "duration_seconds": NETWORK_CALIBRATION_SECONDS,
            "node_baselines": baseline_profiles,
            "peer_links": peer_links,
        }

    def allow_node_request(self, address):
        now = time.monotonic()
        with self.node_request_attempts_lock:
            recent = [
                attempt
                for attempt in self.node_request_attempts.get(address, [])
                if now - attempt < 60
            ]
            if len(recent) >= MAX_NODE_REQUESTS_PER_MINUTE:
                self.node_request_attempts[address] = recent
                return False
            recent.append(now)
            self.node_request_attempts[address] = recent
            return True

    def persist_node_tokens(self, tokens):
        if not self.node_tokens_file:
            raise RuntimeError("Node credential storage is read-only")
        self.node_tokens_file.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.node_tokens_file.with_name(
            self.node_tokens_file.name + "." + secrets.token_hex(8) + ".tmp"
        )
        try:
            with temporary_path.open("x", encoding="utf-8") as token_file:
                json.dump(tokens, token_file, indent=2, sort_keys=True)
                token_file.write("\n")
            os.replace(temporary_path, self.node_tokens_file)
        finally:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass

    def approve_node_access_request(self, request_id):
        request = self.frame_store.get_node_access_request(request_id)
        if not request:
            raise LookupError("Node access request was not found")
        if request["status"] != "pending":
            raise ValueError("Node access request is no longer pending")

        with self.node_tokens_lock:
            if request["node_id"] in self.node_tokens:
                raise ValueError("This node already has a credential")
            token = secrets.token_hex(32)
            original_tokens = dict(self.node_tokens)
            updated_tokens = dict(original_tokens)
            updated_tokens[request["node_id"]] = token
            self.persist_node_tokens(updated_tokens)
            try:
                resolved = self.frame_store.resolve_node_access_request(
                    request_id,
                    "approved",
                )
            except sqlite3.Error:
                self.persist_node_tokens(original_tokens)
                raise
            if not resolved:
                self.persist_node_tokens(original_tokens)
                raise ValueError("Node access request is no longer pending")
            self.node_tokens.clear()
            self.node_tokens.update(updated_tokens)
            return request, token


class WebSocketManager:
    """Manages WebSocket connections for real-time telemetry broadcast."""
    
    def __init__(self):
        self._clients = []
        self._lock = threading.Lock()
    
    def add_client(self, ws_connection):
        with self._lock:
            self._clients.append(ws_connection)
    
    def remove_client(self, ws_connection):
        with self._lock:
            if ws_connection in self._clients:
                self._clients.remove(ws_connection)
    
    def broadcast(self, message_type, data):
        """Broadcast a message to all connected clients."""
        payload = json.dumps({
            "type": message_type,
            "data": data,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }, separators=(",", ":"), allow_nan=False)
        
        with self._lock:
            disconnected = []
            for client in self._clients:
                try:
                    client.send_message(payload)
                except Exception:
                    disconnected.append(client)
            
            for client in disconnected:
                try:
                    self._clients.remove(client)
                except ValueError:
                    pass


class WebSocketConnection:
    """Wraps a WebSocket for send operations."""
    
    def __init__(self, rfile, wfile):
        self.rfile = rfile
        self.wfile = wfile
        self.is_connected = True
    
    def send_message(self, payload):
        """Send a text WebSocket frame."""
        if not isinstance(payload, bytes):
            payload = payload.encode("utf-8")
        
        frame = bytearray()
        frame.append(0x81)
        payload_len = len(payload)
        
        if payload_len < 126:
            frame.append(payload_len)
        elif payload_len < 65536:
            frame.append(126)
            frame.extend(payload_len.to_bytes(2, 'big'))
        else:
            frame.append(127)
            frame.extend(payload_len.to_bytes(8, 'big'))
        
        frame.extend(payload)
        self.wfile.write(frame)
        self.wfile.flush()


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "WaveWatcherHubDashboard/1.0"

    def _node_token_snapshot(self):
        with self.server.node_tokens_lock:
            return dict(self.server.node_tokens)

    def _read_json_body(self, max_size):
        content_length = self.headers.get("Content-Length")
        try:
            body_size = int(content_length)
        except (TypeError, ValueError):
            self._send_json(
                HTTPStatus.LENGTH_REQUIRED,
                {"error": "Content-Length required"},
            )
            return None
        if body_size <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "request body is empty"})
            return None
        if body_size > max_size:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "request body too large"},
            )
            return None
        body = self.rfile.read(body_size)
        if len(body) != body_size:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "incomplete request body"},
            )
            return None
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
            return None
        if not isinstance(payload, dict):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "JSON body must be an object"},
            )
            return None
        return payload

    def _read_binary_body(self, max_size):
        content_length = self.headers.get("Content-Length")
        try:
            body_size = int(content_length)
        except (TypeError, ValueError):
            self._send_json(
                HTTPStatus.LENGTH_REQUIRED,
                {"error": "Content-Length required"},
            )
            return None
        if body_size <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "request body is empty"})
            return None
        if body_size > max_size:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "firmware image is too large"},
            )
            return None
        body = self.rfile.read(body_size)
        if len(body) != body_size:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "incomplete request body"},
            )
            return None
        return body

    def _is_local_approver(self):
        try:
            address = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        return self.server.tls_enabled and address.is_loopback

    def _is_same_origin_request(self):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if not origin or not host:
            return False
        try:
            parsed_origin = urlsplit(origin)
        except ValueError:
            return False
        return (
            parsed_origin.scheme == "https"
            and parsed_origin.netloc.casefold() == host.casefold()
        )

    def _require_local_approver(self):
        if self._is_local_approver() and (
            self.command != "POST" or self._is_same_origin_request()
        ):
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"error": "Node access decisions are available only on the host over HTTPS"},
        )
        return False

    def _is_authenticated_node(self, node_id):
        authorization = self.headers.get("Authorization", "")
        with self.server.node_tokens_lock:
            expected = self.server.node_tokens.get(node_id)
        return bool(
            expected
            and authorization.startswith("Bearer ")
            and hmac.compare_digest(authorization[7:], expected)
        )

    def _handle_websocket_upgrade(self):
        """Handle WebSocket upgrade request and maintain connection."""
        upgrade_header = self.headers.get("Upgrade", "").lower()
        connection_header = self.headers.get("Connection", "").lower()
        sec_key = self.headers.get("Sec-WebSocket-Key")
        version = self.headers.get("Sec-WebSocket-Version")
        
        if (upgrade_header != "websocket" or "upgrade" not in connection_header
            or not sec_key or version != "13"):
            self.send_response(HTTPStatus.BAD_REQUEST)
            self.end_headers()
            return
        
        magic_string = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        response_key = b64encode(
            hashlib.sha1((sec_key + magic_string).encode()).digest()
        ).decode()
        
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", response_key)
        self.end_headers()
        
        ws_conn = WebSocketConnection(self.rfile, self.wfile)
        self.server.ws_manager.add_client(ws_conn)
        
        try:
            self._websocket_message_loop(ws_conn)
        finally:
            self.server.ws_manager.remove_client(ws_conn)
    
    def _websocket_message_loop(self, ws_conn):
        """Read WebSocket frames and respond to keep-alive pings."""
        while ws_conn.is_connected:
            try:
                frame_data = self.rfile.read(2)
                if len(frame_data) < 2:
                    break
                
                opcode = frame_data[0] & 0x0F
                is_masked = (frame_data[1] & 0x80) != 0
                payload_len = frame_data[1] & 0x7F
                
                if payload_len == 126:
                    payload_len = int.from_bytes(self.rfile.read(2), 'big')
                elif payload_len == 127:
                    payload_len = int.from_bytes(self.rfile.read(8), 'big')
                
                if is_masked:
                    mask = self.rfile.read(4)
                    payload = self.rfile.read(payload_len)
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                else:
                    payload = self.rfile.read(payload_len)
                
                if opcode == 0x9:
                    pong_frame = bytearray([0x8A, 0x00])
                    self.wfile.write(pong_frame)
                    self.wfile.flush()
                elif opcode == 0x8:
                    ws_conn.is_connected = False
            except Exception:
                ws_conn.is_connected = False
                break

    def _handle_binary_websocket_upgrade(self):
        """Handle binary WebSocket upgrade for CSI ingestion."""
        upgrade_header = self.headers.get("Upgrade", "").lower()
        connection_header = self.headers.get("Connection", "").lower()
        sec_key = self.headers.get("Sec-WebSocket-Key")
        version = self.headers.get("Sec-WebSocket-Version")
        
        if (upgrade_header != "websocket" or "upgrade" not in connection_header
            or not sec_key or version != "13"):
            self.send_response(HTTPStatus.BAD_REQUEST)
            self.end_headers()
            return
        
        magic_string = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        response_key = b64encode(
            hashlib.sha1((sec_key + magic_string).encode()).digest()
        ).decode()
        
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", response_key)
        self.end_headers()
        
        try:
            self._binary_csi_message_loop()
        except Exception as error:
            print(f"Binary CSI WebSocket error: {error}", flush=True)
    
    def _binary_csi_message_loop(self):
        """Read binary CSI frames and feed into alignment buffer."""
        node_id = None
        frame_count = 0
        
        while True:
            try:
                # Read WebSocket frame header
                frame_data = self.rfile.read(2)
                if len(frame_data) < 2:
                    break
                
                opcode = frame_data[0] & 0x0F
                is_masked = (frame_data[1] & 0x80) != 0
                payload_len = frame_data[1] & 0x7F
                
                if payload_len == 126:
                    payload_len = int.from_bytes(self.rfile.read(2), 'big')
                elif payload_len == 127:
                    payload_len = int.from_bytes(self.rfile.read(8), 'big')
                
                if is_masked:
                    mask = self.rfile.read(4)
                    payload = self.rfile.read(payload_len)
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                else:
                    payload = self.rfile.read(payload_len)
                
                # Handle WebSocket control frames
                if opcode == 0x9:  # Ping
                    pong_frame = bytearray([0x8A, 0x00])
                    self.wfile.write(pong_frame)
                    self.wfile.flush()
                    continue
                elif opcode == 0x8:  # Close
                    break
                elif opcode != 0x2:  # Binary frame
                    continue
                
                # Parse CSI frame
                try:
                    csi_frame = CSIStreamFrame.from_binary(payload)
                    node_id = node_id or csi_frame.rx_node_id
                    
                    # Rate limiting and authentication
                    allowed, _ = self.server.rate_limiter.try_consume(node_id, 1)
                    if not allowed:
                        continue
                    
                    # Convert CSIStreamFrame to dict for FrameAlignmentBuffer
                    frame_dict = {
                        "rx_node_id": csi_frame.rx_node_id,
                        "sequence_number": csi_frame.sequence_number,
                        "sync_seq": csi_frame.sync_seq,
                        "timestamp_us": csi_frame.timestamp_us,
                        "tx_mac": csi_frame.tx_mac.hex(":").upper(),
                        "rssi": csi_frame.rssi,
                        "noise_floor": csi_frame.noise_floor,
                        "variance": csi_frame.variance,
                        "subcarriers": csi_frame.subcarriers,
                    }
                    
                    # Feed into frame alignment buffer and collect aligned groups
                    for aligned_group in self.server.frame_alignment_buffer.add_frame(frame_dict):
                        self._broadcast_aligned_group(aligned_group, csi_frame)
                    
                    frame_count += 1
                except (ValueError, struct.error) as error:
                    print(f"CSI frame parsing error: {error}", flush=True)
                    continue
            except Exception:
                break
    
    def _broadcast_aligned_group(self, aligned_group, reference_frame):
        """Convert aligned frame group to JSON and broadcast to WebSocket clients."""
        try:
            payload = json.dumps({
                "type": "aligned_csi_group",
                "sync_seq": aligned_group.get("sync_seq"),
                "frame_count": len(aligned_group["frames"]),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }, separators=(",", ":"), allow_nan=False)
            self.server.ws_manager.broadcast("aligned_csi", payload)
        except Exception as error:
            print(f"Error broadcasting aligned group: {error}", flush=True)

    def _send_json(self, status, payload):
        body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed_url = urlsplit(self.path)
        path = parsed_url.path
        
        if path == "/ws/telemetry":
            self._handle_websocket_upgrade()
            return
        
        if path == "/ws/csi-ingest":
            self._handle_binary_websocket_upgrade()
            return
        
        if path in ("/", "/index.html") or path in STATIC_ASSETS:
            asset_path, content_type = (
                (DASHBOARD_PATH, "text/html; charset=utf-8")
                if path in ("/", "/index.html")
                else STATIC_ASSETS[path]
            )
            try:
                body = asset_path.read_bytes()
            except OSError:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "dashboard page is unavailable"},
                )
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_type.startswith("text/html"):
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; style-src 'self'; "
                    "script-src 'self'; connect-src 'self'; object-src 'none'; "
                    "base-uri 'none'; frame-ancestors 'none'",
                )
            elif path == "/service-worker.js":
                self.send_header("Service-Worker-Allowed", "/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/firmware/updates":
            if not self._require_local_approver():
                return
            try:
                updates = self.server.firmware_update_status()
            except (OSError, RuntimeError, ValueError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Firmware update status is unavailable"},
                )
                return
            self._send_json(HTTPStatus.OK, {"updates": updates})
            return

        if path == "/api/firmware/node":
            if not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Firmware updates require HTTPS"},
                )
                return
            try:
                query = parse_qs(
                    parsed_url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                )
                node_ids = query.get("node_id", [])
                versions = query.get("version", [])
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Node ID and current firmware version are required"},
                )
                return
            if (
                len(node_ids) != 1
                or not NODE_ID_PATTERN.fullmatch(node_ids[0])
                or len(versions) != 1
                or not FIRMWARE_VERSION_PATTERN.fullmatch(versions[0])
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Node ID and current firmware version are required"},
                )
                return
            node_id = node_ids[0]
            if not self._is_authenticated_node(node_id):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            try:
                update = self.server.queued_firmware_update(node_id, versions[0])
            except (OSError, RuntimeError, ValueError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Firmware update metadata is unavailable"},
                )
                return
            if update is None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            with self.server.node_tokens_lock:
                token = self.server.node_tokens.get(node_id)
            if not token:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            update["signature"] = hmac.new(
                token.encode("utf-8"),
                firmware_manifest_message(node_id, update),
                hashlib.sha256,
            ).hexdigest()
            self._send_json(HTTPStatus.OK, update)
            return

        if path == "/api/firmware/node/image":
            if not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Firmware downloads require HTTPS"},
                )
                return
            try:
                query = parse_qs(
                    parsed_url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                )
                node_ids = query.get("node_id", [])
                sha256_values = query.get("sha256", [])
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Node ID and SHA-256 are required"},
                )
                return
            if (
                len(node_ids) != 1
                or not NODE_ID_PATTERN.fullmatch(node_ids[0])
                or len(sha256_values) != 1
                or not re.fullmatch(r"[0-9a-f]{64}", sha256_values[0])
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Node ID and SHA-256 are required"},
                )
                return
            node_id = node_ids[0]
            if not self._is_authenticated_node(node_id):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            try:
                metadata, image = self.server.read_queued_firmware_image(
                    node_id,
                    sha256_values[0],
                )
            except ValueError:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "Firmware release was not found for this node"},
                )
                return
            except (OSError, RuntimeError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Firmware image failed integrity verification"},
                )
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(metadata["size"]))
            self.end_headers()
            self.wfile.write(image)
            return

        if path == "/api/node-requests":
            if not self._require_local_approver():
                return
            self._send_json(
                HTTPStatus.OK,
                {"requests": self.server.frame_store.node_access_requests()},
            )
            return

        if path == "/api/network-calibration/node":
            if not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Node calibration requires HTTPS"},
                )
                return
            try:
                node_ids = parse_qs(
                    parsed_url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                ).get("node_id", [])
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "A valid node_id is required"},
                )
                return
            if (
                len(node_ids) != 1
                or not NODE_ID_PATTERN.fullmatch(node_ids[0])
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "A valid node_id is required"},
                )
                return
            node_id = node_ids[0]
            if not self._is_authenticated_node(node_id):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            command = self.server.network_calibration_command(node_id)
            if command is None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self._send_json(HTTPStatus.OK, command)
            return

        token_match = re.fullmatch(
            r"/api/node-requests/([0-9a-f]{32})/token",
            path,
        )
        if token_match:
            if not self._require_local_approver():
                return
            request = self.server.frame_store.get_node_access_request(
                token_match.group(1)
            )
            if not request or request["status"] != "approved":
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "Approved node credential was not found"},
                )
                return
            with self.server.node_tokens_lock:
                token = self.server.node_tokens.get(request["node_id"])
            if not token:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "Approved node credential was not found"},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {"node_id": request["node_id"], "token": token},
            )
            return

        if path == "/api/state":
            if self.server.require_tls_for_ingest and not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "dashboard state requires HTTPS"},
                )
                return
            state = self.server.frame_store.snapshot()
            state.update(self.server.frame_store.discovery_snapshot())
            state["sensor_readings"] = self.server.frame_store.sensor_readings()
            state["network_calibration"] = (
                self.server.network_calibration_public_state()
            )
            self._send_json(HTTPStatus.OK, state)
            return

        if path == "/api/export":
            if self.server.require_tls_for_ingest and not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "session export requires HTTPS"},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                self.server.frame_store.export_snapshot(),
            )
            return

        if path == "/api/mac-aliases":
            if self.server.require_tls_for_ingest and not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "MAC aliases require HTTPS"},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {"aliases": self.server.frame_store.mac_aliases()},
            )
            return

        if path == "/api/spatial/ftm-sweep":
            self._send_json(
                HTTPStatus.OK,
                self.server.ftm_sweep_public_state(),
            )
            return

        if path == "/api/spatial/ftm-node":
            payload = self._read_json_body(4096)
            if payload is None:
                return
            node_id = payload.get("node_id")
            ap_mac = payload.get("ap_mac")
            sta_mac = payload.get("sta_mac")
            channel = payload.get("channel")
            if (
                not isinstance(node_id, str)
                or not NODE_ID_PATTERN.fullmatch(node_id)
                or not self._is_authenticated_node(node_id)
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            if not isinstance(ap_mac, str) or not MAC_PATTERN.fullmatch(ap_mac):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ap_mac is invalid"})
                return
            if not isinstance(sta_mac, str) or not MAC_PATTERN.fullmatch(sta_mac):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "sta_mac is invalid"})
                return
            if type(channel) is not int or not 1 <= channel <= 165:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "channel is invalid"})
                return
            try:
                self.server.frame_store.set_ftm_node_macs(
                    node_id, ap_mac, sta_mac, channel
                )
            except (ValueError, RuntimeError) as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            self._send_json(HTTPStatus.ACCEPTED, {"status": "registered"})
            return

        if path == "/api/spatial/ftm-report":
            payload = self._read_json_body(4096)
            if payload is None:
                return
            initiator_id = payload.get("initiator_id")
            responder_id = payload.get("responder_id")
            responder_mac = payload.get("responder_mac")
            distance_m = payload.get("distance_m")
            std_dev_m = payload.get("std_dev_m")
            rtt_ns = payload.get("rtt_ns")
            sample_count = payload.get("sample_count")
            channel = payload.get("channel")
            if (
                not isinstance(initiator_id, str)
                or not NODE_ID_PATTERN.fullmatch(initiator_id)
                or not self._is_authenticated_node(initiator_id)
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            if (
                not isinstance(responder_id, str)
                or not NODE_ID_PATTERN.fullmatch(responder_id)
                or not isinstance(responder_mac, str)
                or not MAC_PATTERN.fullmatch(responder_mac)
                or not isinstance(distance_m, (int, float))
                or distance_m <= 0
                or not isinstance(std_dev_m, (int, float))
                or std_dev_m < 0
                or type(rtt_ns) is not int
                or rtt_ns < 0
                or type(sample_count) is not int
                or sample_count < 1
                or type(channel) is not int
                or not 1 <= channel <= 165
            ):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "FTM report is invalid"})
                return
            try:
                sweep = self.server.record_ftm_report({
                    "initiator_id": initiator_id,
                    "responder_id": responder_id,
                    "responder_mac": responder_mac,
                    "distance_m": float(distance_m),
                    "std_dev_m": float(std_dev_m),
                    "rtt_ns": rtt_ns,
                    "sample_count": sample_count,
                    "channel": channel,
                })
            except LookupError as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            self._send_json(HTTPStatus.ACCEPTED, sweep)
            return

        if path == "/api/spatial/room-config":
            if self.server.require_tls_for_ingest and not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Spatial configuration requires HTTPS"},
                )
                return
            room_config = self.server.frame_store.get_room_config()
            self._send_json(HTTPStatus.OK, {"room_config": room_config})
            return

        if path == "/api/spatial/ftm-sweep/node":
            try:
                query = parse_qs(
                    parsed_url.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                )
                node_ids = query.get("node_id", [])
            except ValueError:
                node_ids = []
            if (
                len(node_ids) != 1
                or not NODE_ID_PATTERN.fullmatch(node_ids[0])
                or not self._is_authenticated_node(node_ids[0])
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            command = self.server.ftm_sweep_node_command(node_ids[0])
            if command is None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self._send_json(HTTPStatus.OK, command)
            return

        if path == "/api/spatial/ftm-sweep":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "FTM sweep requires same-origin HTTPS"},
                )
                return
            try:
                sweep = self.server.start_ftm_sweep()
            except (ValueError, RuntimeError) as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            self._send_json(HTTPStatus.ACCEPTED, sweep)
            return

        if path == "/api/spatial/node-geometry":
            if self.server.require_tls_for_ingest and not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Spatial configuration requires HTTPS"},
                )
                return
            node_geometry_list = self.server.frame_store.get_node_geometry()
            self._send_json(HTTPStatus.OK, {"nodes": node_geometry_list or []})
            return

        if path == "/api/health":
            snapshot = self.server.frame_store.snapshot()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "telemetry": snapshot["status"],
                    "frames_total": snapshot["frames_total"],
                    "tls_enabled": self.server.tls_enabled,
                    "retention_store": self.server.frame_store.health_details(),
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/api/firmware/update":
            if not self._require_local_approver():
                return
            node_id = self.headers.get("X-Node-Id", "")
            if not NODE_ID_PATTERN.fullmatch(node_id):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "A valid node ID is required"},
                )
                return
            if self.headers.get_content_type() != "application/octet-stream":
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"error": "Firmware must be uploaded as application/octet-stream"},
                )
                return
            with self.server.node_tokens_lock:
                enrolled = node_id in self.server.node_tokens
            if not enrolled:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "The target node is not enrolled"},
                )
                return
            image = self._read_binary_body(MAX_FIRMWARE_IMAGE_BYTES)
            if image is None:
                return
            try:
                release = self.server.queue_firmware_update(
                    node_id,
                    image,
                )
            except ValueError as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            except (OSError, RuntimeError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Firmware release could not be stored"},
                )
                return
            self._send_json(
                HTTPStatus.ACCEPTED,
                {"node_id": node_id, **release},
            )
            return

        if path == "/api/network-calibration":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Network calibration requires same-origin HTTPS"},
                )
                return
            try:
                session = self.server.start_network_calibration()
            except ValueError as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            except RuntimeError as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            self._send_json(HTTPStatus.ACCEPTED, session)
            return

        if path == "/api/network-calibration/node/results":
            if not self.server.tls_enabled:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Node calibration results require HTTPS"},
                )
                return
            payload = self._read_json_body(16 * 1024)
            if payload is None:
                return
            node_id = payload.get("node_id")
            if (
                not isinstance(node_id, str)
                or not NODE_ID_PATTERN.fullmatch(node_id)
                or not self._is_authenticated_node(node_id)
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Node credentials are invalid"},
                )
                return
            try:
                self.server.record_network_calibration_result(node_id, payload)
            except LookupError as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            except ValueError as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            self._send_json(HTTPStatus.ACCEPTED, {"status": "accepted"})
            return

        if path == "/api/mac-aliases":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "MAC alias updates require same-origin HTTPS"},
                )
                return
            payload = self._read_json_body(4096)
            if payload is None:
                return
            mac = payload.get("mac")
            alias = payload.get("alias")
            if not isinstance(mac, str) or not MAC_PATTERN.fullmatch(mac):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "mac must be a valid hardware address"},
                )
                return
            if (
                not isinstance(alias, str)
                or len(alias) > 64
                or any(ord(character) < 32 or ord(character) == 127 for character in alias)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "alias must be at most 64 printable characters"},
                )
                return
            try:
                self.server.frame_store.set_mac_alias(mac.upper(), alias.strip())
            except OverflowError as error:
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": str(error)},
                )
                return
            self._send_json(HTTPStatus.OK, {"saved": bool(alias.strip())})
            return

        if path == "/api/spatial/room-config":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Spatial configuration updates require same-origin HTTPS"},
                )
                return
            payload = self._read_json_body(4096)
            if payload is None:
                return
            width_m = payload.get("width_m")
            depth_m = payload.get("depth_m")
            height_m = payload.get("height_m")
            if not all(isinstance(v, (int, float)) and v > 0 for v in [width_m, depth_m, height_m]):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "width_m, depth_m, height_m must be positive numbers"},
                )
                return
            try:
                config = self.server.frame_store.set_room_config(width_m, depth_m, height_m)
                self._send_json(HTTPStatus.OK, {"room_config": config})
            except (ValueError, RuntimeError) as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return

        if path == "/api/spatial/node-geometry":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Spatial configuration updates require same-origin HTTPS"},
                )
                return
            payload = self._read_json_body(4096)
            if payload is None:
                return
            node_id = payload.get("node_id")
            x_m = payload.get("x_m")
            y_m = payload.get("y_m")
            z_m = payload.get("z_m")
            if not isinstance(node_id, str) or not NODE_ID_PATTERN.fullmatch(node_id):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "node_id must be valid"},
                )
                return
            if not all(isinstance(v, (int, float)) for v in [x_m, y_m, z_m]):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "x_m, y_m, z_m must be numbers"},
                )
                return
            try:
                geom = self.server.frame_store.set_node_geometry(node_id, x_m, y_m, z_m)
                self._send_json(HTTPStatus.OK, {"node_geometry": geom})
            except (ValueError, RuntimeError) as error:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return

        if path == "/api/node-requests":
            if not self.server.tls_enabled or not self._is_same_origin_request():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Node access requests require same-origin HTTPS"},
                )
                return
            if not self.server.allow_node_request(self.client_address[0]):
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": "Too many node access requests; wait one minute"},
                )
                return
            payload = self._read_json_body(4096)
            if payload is None:
                return
            node_id = payload.get("node_id")
            display_name = payload.get("display_name", "")
            if not isinstance(node_id, str) or not NODE_ID_PATTERN.fullmatch(node_id):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "node_id must be 1-64 letters, digits, dot, underscore, or hyphen"},
                )
                return
            if (
                not isinstance(display_name, str)
                or len(display_name) > 64
                or any(ord(character) < 32 for character in display_name)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "display_name must be at most 64 printable characters"},
                )
                return
            if payload.get("consent") is not True:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "The device owner must explicitly request access"},
                )
                return
            with self.server.node_tokens_lock:
                already_paired = node_id in self.server.node_tokens
            if already_paired:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "This node already has a credential"},
                )
                return
            try:
                request = self.server.frame_store.request_node_access(
                    node_id,
                    display_name.strip(),
                )
            except OverflowError as error:
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": str(error)},
                )
                return
            self._send_json(HTTPStatus.ACCEPTED, request)
            return

        review_match = re.fullmatch(
            r"/api/node-requests/([0-9a-f]{32})/(approve|deny)",
            path,
        )
        if review_match:
            if not self._require_local_approver():
                return
            request_id, action = review_match.groups()
            if action == "deny":
                request = self.server.frame_store.get_node_access_request(request_id)
                if not request:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "Node access request was not found"},
                    )
                    return
                if not self.server.frame_store.resolve_node_access_request(
                    request_id,
                    "denied",
                ):
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"error": "Node access request is no longer pending"},
                    )
                    return
                self._send_json(HTTPStatus.OK, {"status": "denied"})
                return
            try:
                request, token = self.server.approve_node_access_request(request_id)
            except LookupError as error:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(error)})
                return
            except ValueError as error:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(error)})
                return
            except RuntimeError as error:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": str(error)},
                )
                return
            except OSError:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Could not persist the node credential"},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {"status": "approved", "node_id": request["node_id"], "token": token},
            )
            return

        if path not in ("/api/ingest/csi", "/api/ingest/csi/batch"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        content_length = self.headers.get("Content-Length")
        try:
            body_size = int(content_length)
        except (TypeError, ValueError):
            self._send_json(
                HTTPStatus.LENGTH_REQUIRED,
                {"error": "Content-Length required"},
            )
            return

        if body_size <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "request body is empty"})
            return
        if body_size > MAX_BODY_SIZE:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "request body too large"},
            )
            return

        body = self.rfile.read(body_size)
        if len(body) != body_size:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "incomplete request body"})
            return

        try:
            payload = json.loads(body.decode("utf-8"))
            if path == "/api/ingest/csi/batch":
                if not isinstance(payload, dict) or not isinstance(
                    payload.get("frames"), list
                ):
                    raise ValueError("frames must be an array")
                raw_frames = payload["frames"]
                if len(raw_frames) > MAX_BATCH_FRAMES:
                    raise ValueError(f"batch cannot exceed {MAX_BATCH_FRAMES} frames")
                frames = [validate_frame(frame) for frame in raw_frames]
                capture_stats = validate_capture_stats(
                    payload.get("capture_stats")
                )
                discovery = validate_discovery_devices(payload.get("discovery"))
                gateway_node_id = payload.get("gateway_node_id")
                if gateway_node_id is not None and (
                    not isinstance(gateway_node_id, str)
                    or not NODE_ID_PATTERN.fullmatch(gateway_node_id)
                ):
                    raise ValueError("gateway_node_id is invalid")
                sensor_packets = validate_espnow_packets(
                    payload.get("espnow_packets"),
                    self._node_token_snapshot(),
                )
                if not frames and not sensor_packets:
                    raise ValueError("batch must contain frames or ESP-NOW packets")
            else:
                frames = [validate_frame(payload)]
                capture_stats = None
                discovery = None
                gateway_node_id = None
                sensor_packets = []
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return

        node_ids = {frame["rx_node_id"] for frame in frames}
        if len(node_ids) > 1:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "all frames in a batch must come from the same node"},
            )
            return
        frame_node_id = next(iter(node_ids), None)
        node_id = gateway_node_id or frame_node_id
        if not node_id or (frame_node_id and frame_node_id != node_id):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "gateway_node_id must match the CSI frame node"},
            )
            return
        if self.server.require_tls_for_ingest and not self.server.tls_enabled:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "telemetry ingestion requires HTTPS"},
            )
            return
        if self.server.require_auth:
            supplied = self.headers.get("Authorization", "")
            with self.server.node_tokens_lock:
                expected = self.server.node_tokens.get(node_id)
            if (
                not expected
                or not supplied.startswith("Bearer ")
                or not hmac.compare_digest(supplied[7:], expected)
            ):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "node is not paired or credentials are invalid"},
                )
                return

        allowed, retry_after = self.server.rate_limiter.try_consume(node_id, len(frames))
        if not allowed:
            retry_seconds = int(math.ceil(retry_after)) if retry_after else 1
            self.send_response(HTTPStatus.TOO_MANY_REQUESTS)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", str(retry_seconds))
            self.end_headers()
            self.wfile.write(json.dumps(
                {"error": "rate limit exceeded for this node"},
                separators=(",", ":"),
            ).encode("utf-8"))
            return

        sequences, accepted_sensor_packets, rejected_sensor_packets = (
            self.server.frame_store.add_many(
                frames,
                capture_stats,
                discovery,
                sensor_packets,
                node_id,
            )
        )
        for frame in frames:
            for aligned_group in self.server.frame_alignment_buffer.add_frame(frame):
                self._broadcast_aligned_group(aligned_group, None)
        self._send_json(
            HTTPStatus.ACCEPTED,
            {
                "accepted": len(sequences),
                "first_sequence": sequences[0] if sequences else None,
                "last_sequence": sequences[-1] if sequences else None,
                "sensor_accepted": accepted_sensor_packets,
                "sensor_rejected": rejected_sensor_packets,
            },
        )

    def log_message(self, format_string, *args):
        print(
            "%s - %s"
            % (self.address_string(), format_string % args),
            flush=True,
        )


def main():
    host = os.environ.get("WAVEWATCHER_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("WAVEWATCHER_PORT", "3000"))
        https_port = int(os.environ.get("WAVEWATCHER_HTTPS_PORT", "3443"))
        retention_days = int(os.environ.get("WAVEWATCHER_RETENTION_DAYS", "30"))
    except ValueError as error:
        raise SystemExit("Dashboard ports and retention days must be integers") from error
    if not 1 <= port <= 65535:
        raise SystemExit("WAVEWATCHER_PORT must be between 1 and 65535")
    if not 1 <= retention_days <= 3650:
        raise SystemExit("WAVEWATCHER_RETENTION_DAYS must be between 1 and 3650")

    local_app_data = os.environ.get("LOCALAPPDATA")
    default_token_file = (
        Path(local_app_data) / "WaveWatcher" / "node_tokens.json"
        if local_app_data
        else Path.home() / ".config" / "WaveWatcher" / "node_tokens.json"
    )
    token_file = Path(
        os.environ.get("WAVEWATCHER_NODE_TOKENS_FILE", str(default_token_file))
    )
    token_value = os.environ.get("WAVEWATCHER_NODE_TOKENS")
    writable_token_file = token_file if token_value is None else None
    if token_value is None:
        try:
            token_value = token_file.read_text(encoding="utf-8")
        except OSError as error:
            if not isinstance(error, FileNotFoundError):
                raise SystemExit(f"Could not read paired-node token file: {error}") from error
            token_value = None
    if token_value:
        try:
            node_tokens = parse_node_tokens(token_value)
        except ValueError as error:
            raise SystemExit(str(error)) from error
    else:
        node_tokens = {}
        print(
            "No paired node credentials found. Dashboard starts read-only; "
            f"create {token_file} to enable authenticated telemetry.",
            flush=True,
        )

    certificate = os.environ.get("WAVEWATCHER_TLS_CERT")
    private_key = os.environ.get("WAVEWATCHER_TLS_KEY")
    if not certificate and not private_key and local_app_data:
        certificate_dir = Path(local_app_data) / "WaveWatcher" / "certs"
        default_certificate = certificate_dir / "dashboard-chain.pem"
        default_private_key = certificate_dir / "dashboard-key.pem"
        if default_certificate.exists() and default_private_key.exists():
            certificate = str(default_certificate)
            private_key = str(default_private_key)

    if bool(certificate) != bool(private_key):
        raise SystemExit("Set both WAVEWATCHER_TLS_CERT and WAVEWATCHER_TLS_KEY")
    if not certificate:
        raise SystemExit("Authenticated telemetry requires the HTTPS certificate and key")
    if not 1 <= https_port <= 65535 or https_port == port:
        raise SystemExit("WAVEWATCHER_HTTPS_PORT must be a different valid port")

    database_path = os.environ.get("WAVEWATCHER_DB_PATH")
    if database_path is None:
        if local_app_data:
            database_path = str(
                Path(local_app_data) / "WaveWatcher" / "telemetry.sqlite3"
            )
        else:
            state_home = os.environ.get(
                "XDG_STATE_HOME",
                str(Path.home() / ".local" / "state"),
            )
            database_path = str(Path(state_home) / "WaveWatcher" / "telemetry.sqlite3")

    store = FrameStore(database_path, retention_days)
    node_tokens_lock = threading.RLock()
    http_server = DashboardServer(
        (host, port),
        store,
        node_tokens=node_tokens,
        node_tokens_file=writable_token_file,
        node_tokens_lock=node_tokens_lock,
        require_auth=True,
        require_tls_for_ingest=True,
    )
    https_server = None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(certificate, private_key)
        https_server = DashboardServer(
            (host, https_port),
            store,
            node_tokens=node_tokens,
            node_tokens_file=writable_token_file,
            node_tokens_lock=node_tokens_lock,
            require_auth=True,
            require_tls_for_ingest=True,
            tls_enabled=True,
            tls_context=context,
        )
    except (OSError, ssl.SSLError):
        http_server.server_close()
        if https_server:
            https_server.server_close()
        store.close()
        raise

    https_thread = threading.Thread(
        target=https_server.serve_forever,
        name="wavewatcher-https",
        daemon=True,
    )
    https_thread.start()
    print(
        f"Secure tablet dashboard and telemetry endpoint listening on "
        f"https://{host}:{https_port}",
        flush=True,
    )

    print(
        f"HTTP dashboard state and ingestion are disabled; use HTTPS. "
        f"HTTP listener remains on {host}:{port}.",
        flush=True,
    )
    try:
        http_server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http_server.server_close()
        https_server.shutdown()
        https_server.server_close()
        store.close()


if __name__ == "__main__":
    main()
