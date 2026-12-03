import hashlib
import hmac
import json
import socket
import sqlite3
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from host_server.dashboard_server import (
    DashboardServer,
    FrameStore,
    _cross_node_signal_summary,
    _solve_ftm_triangle,
    firmware_manifest_message,
    validate_frame,
    validate_espnow_packets,
)


def sample_frame():
    return {
        "rx_node_id": "wavewatcherhub-node-1",
        "tx_mac": "AA:BB:CC:DD:EE:FF",
        "timestamp_us": 123456789,
        "rssi": -48,
        "noise_floor": -95,
        "variance": 3.25,
        "subcarriers": [float(index) for index in range(96)],
    }


def sample_firmware(version="1.0.1"):
    image = bytearray(1024)
    image[0] = 0xE9
    image[32:36] = b"\x32\x54\xcd\xab"
    encoded_version = version.encode("ascii")
    image[48:48 + len(encoded_version)] = encoded_version
    return bytes(image)


def signed_espnow_packet(node_id, token, source_mac, sequence, readings):
    node_id_bytes = node_id.encode("ascii")
    packet = bytearray(
        struct.pack(
            "<4sBB32sIB",
            b"WWH1",
            1,
            len(node_id_bytes),
            node_id_bytes.ljust(32, b"\0"),
            sequence,
            len(readings),
        )
    )
    for sensor_type, unit, value_milli in readings:
        packet.extend(struct.pack("<BBi", sensor_type, unit, value_milli))
    source_mac_bytes = bytes.fromhex(source_mac.replace(":", ""))
    packet.extend(
        hmac.new(token.encode(), source_mac_bytes + packet, "sha256").digest()[:16]
    )
    return packet.hex()


class DashboardServerTests(unittest.TestCase):
    def setUp(self):
        self.firmware_tempdir = tempfile.TemporaryDirectory()
        self.server = DashboardServer(
            ("127.0.0.1", 0),
            firmware_directory=self.firmware_tempdir.name,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.firmware_tempdir.cleanup()

    def test_ingests_firmware_frame_and_exposes_state(self):
        body = json.dumps(sample_frame()).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/csi",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            accepted = json.load(response)
            self.assertEqual(response.status, 202)
        self.assertTrue(accepted["accepted"])

        with urllib.request.urlopen(f"{self.base_url}/api/state", timeout=2) as response:
            state = json.load(response)
        self.assertEqual(state["status"], "live")
        self.assertEqual(state["frames_total"], 1)
        self.assertEqual(state["latest"]["rx_node_id"], "wavewatcherhub-node-1")
        self.assertEqual(len(state["latest"]["subcarriers"]), 96)
        self.assertEqual(state["ble_devices"], [])
        self.assertEqual(state["ap_clients"], [])
        self.assertIsNone(state["capture_stats"][0]["callbacks"])
        self.assertEqual(state["capture_stats"][0]["server_accepted"], 1)
        self.assertEqual(len(state["waterfall"]), 1)
        self.assertEqual(
            state["waterfall"][0]["subcarriers"],
            state["latest"]["subcarriers"],
        )
        source = state["observed_sources"][0]
        self.assertEqual(source["tx_mac"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(source["frames_observed"], 1)
        self.assertEqual(source["rssi"], -48)
        self.assertEqual(source["last_received_at"], state["last_received_at"])
        self.assertEqual(source["status"], "learning")
        self.assertEqual(source["baseline_frames"], 0)

    def test_groups_observed_wifi_frames_by_transmitter(self):
        first = sample_frame()
        second = {**sample_frame(), "tx_mac": "11:22:33:44:55:66", "rssi": -42}
        repeated = {**sample_frame(), "rssi": -51}
        for frame in (first, second, repeated):
            self.server.frame_store.add(frame)

        state = self.server.frame_store.snapshot()

        self.assertEqual(
            [
                (source["tx_mac"], source["frames_observed"], source["rssi"])
                for source in state["observed_sources"]
            ],
            [
                ("11:22:33:44:55:66", 1, -42),
                ("AA:BB:CC:DD:EE:FF", 2, -51),
            ],
        )
        self.assertTrue(
            all(source["last_received_at"] for source in state["observed_sources"])
        )

    def test_learns_source_baseline_and_flags_large_variation_change(self):
        for index, variance in enumerate([2.0] * 8 + [20.0]):
            self.server.frame_store.add(
                {**sample_frame(), "timestamp_us": 123456789 + index, "variance": variance}
            )

        state = self.server.frame_store.snapshot()
        source = state["observed_sources"][0]

        self.assertEqual(source["status"], "change")
        self.assertEqual(source["baseline_frames"], 8)
        self.assertIn("above this source's recent baseline", source["recommendation"])
        self.assertEqual(state["insights"]["status"], "change")

    def test_source_name_is_optional_and_displayable(self):
        self.server.frame_store.add({**sample_frame(), "tx_name": "sensor-node"})

        source = self.server.frame_store.snapshot()["observed_sources"][0]

        self.assertEqual(source["tx_name"], "sensor-node")

    def test_batch_ingest_requires_paired_token_and_records_capture_counters(self):
        token = "a" * 64
        server = DashboardServer(
            ("127.0.0.1", 0),
            node_tokens={"wavewatcherhub-node-1": token},
            require_auth=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/api/ingest/csi/batch"
        capture_stats = {
            "boot_id": "1234ABCD",
            "callbacks": 20,
            "queue_drops": 2,
            "rate_limited": 3,
            "http_attempts": 2,
            "http_failures": 1,
            "http_accepted_frames": 8,
        }
        payload = {
            "frames": [
                sample_frame(),
                {**sample_frame(), "timestamp_us": 123456790},
            ],
            "capture_stats": capture_stats,
        }
        body = json.dumps(payload).encode("utf-8")
        try:
            unauthorized = urllib.request.Request(
                endpoint,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as context:
                urllib.request.urlopen(unauthorized, timeout=2)
            self.assertEqual(context.exception.code, 401)
            context.exception.close()

            authorized = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
                method="POST",
            )
            with urllib.request.urlopen(authorized, timeout=2) as response:
                result = json.load(response)
            self.assertEqual(result["accepted"], 2)
            state = server.frame_store.snapshot()
            self.assertEqual(state["frames_total"], 2)
            self.assertEqual(state["capture_stats"][0]["queue_drops"], 2)
            self.assertEqual(state["capture_stats"][0]["server_accepted"], 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_paired_telemetry_rejects_plain_http(self):
        token = "b" * 64
        server = DashboardServer(
            ("127.0.0.1", 0),
            node_tokens={"wavewatcherhub-node-1": token},
            require_auth=True,
            require_tls_for_ingest=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        frame = sample_frame()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/ingest/csi",
            data=json.dumps(frame).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        try:
            with self.assertRaises(urllib.error.HTTPError) as context:
                urllib.request.urlopen(request, timeout=2)
            self.assertEqual(context.exception.code, 403)
            context.exception.close()
            self.assertEqual(server.frame_store.snapshot()["frames_total"], 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_frame_store_restores_persisted_history(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"
            first_store = FrameStore(database_path)
            first_store.add(sample_frame())
            first_store.close()

            restored_store = FrameStore(database_path)
            state = restored_store.snapshot()
            self.assertEqual(state["frames_total"], 1)
            self.assertEqual(state["latest"]["tx_mac"], "AA:BB:CC:DD:EE:FF")
            self.assertEqual(state["status"], "waiting")
            restored_store.close()

    def test_batch_ingest_exposes_only_reported_discovery_devices(self):
        frame = sample_frame()
        payload = {
            "frames": [frame],
            "discovery": {
                "ble_devices": [
                    {"address": "11:22:33:44:55:66", "name": "BLE sensor", "rssi": -61}
                ],
                "ap_clients": [
                    {"address": "AA:BB:CC:DD:EE:01", "rssi": -44}
                ],
            },
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/csi/batch",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            self.assertEqual(response.status, 202)
        with urllib.request.urlopen(f"{self.base_url}/api/state", timeout=2) as response:
            state = json.load(response)

        self.assertEqual(state["ble_devices"][0]["name"], "BLE sensor")
        self.assertEqual(
            state["ap_clients"][0]["address"],
            "AA:BB:CC:DD:EE:01",
        )

    def test_signed_espnow_sensor_packets_are_paired_and_replay_protected(self):
        gateway_token = "g" * 64
        sensor_token = "s" * 64
        server = DashboardServer(
            ("127.0.0.1", 0),
            node_tokens={
                "wavewatcherhub-node-1": gateway_token,
                "sensor-node-7": sensor_token,
            },
            require_auth=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/api/ingest/csi/batch"
        packet = signed_espnow_packet(
            "sensor-node-7",
            sensor_token,
            "11:22:33:44:55:66",
            1,
            [(1, 1, 21500), (2, 2, 48250)],
        )
        payload = {
            "gateway_node_id": "wavewatcherhub-node-1",
            "frames": [],
            "espnow_packets": [
                {
                    "source_mac": "11:22:33:44:55:66",
                    "packet_hex": packet,
                }
            ],
        }

        def send_batch(packet_hex):
            body = json.dumps(
                {
                    **payload,
                    "espnow_packets": [
                        {
                            "source_mac": "11:22:33:44:55:66",
                            "packet_hex": packet_hex,
                        }
                    ],
                }
            ).encode("utf-8")
            request = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {gateway_token}",
                },
                method="POST",
            )
            return urllib.request.urlopen(request, timeout=2)

        try:
            with send_batch(packet) as response:
                first_result = json.load(response)
            self.assertEqual(first_result["accepted"], 0)
            self.assertEqual(first_result["sensor_accepted"], 1)

            with send_batch(packet) as response:
                replay_result = json.load(response)
            self.assertEqual(replay_result["sensor_accepted"], 0)
            self.assertEqual(replay_result["sensor_rejected"], 1)

            with self.assertRaises(urllib.error.HTTPError) as context:
                send_batch(packet[:-2] + "00")
            self.assertEqual(context.exception.code, 400)
            context.exception.close()

            with urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/api/state", timeout=2
            ) as response:
                state = json.load(response)
            self.assertEqual(len(state["sensor_readings"]), 2)
            self.assertEqual(state["sensor_readings"][0]["value_milli"], 21500)
            self.assertEqual(state["sensor_readings"][1]["unit"], "%RH")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_sensor_readings_and_replay_sequence_survive_restart(self):
        token = "n" * 64
        envelope = {
            "source_mac": "22:33:44:55:66:77",
            "packet_hex": signed_espnow_packet(
                "sensor-node-8",
                token,
                "22:33:44:55:66:77",
                17,
                [(3, 3, 101325)],
            ),
        }
        packets = validate_espnow_packets([envelope], {"sensor-node-8": token})

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"
            first_store = FrameStore(database_path)
            self.assertEqual(
                first_store.add_many(
                    [],
                    sensor_packets=packets,
                    gateway_node_id="wavewatcherhub-node-1",
                ),
                ([], 1, 0),
            )
            first_store.close()

            restored_store = FrameStore(database_path)
            self.assertEqual(restored_store.sensor_readings()[0]["value_milli"], 101325)
            self.assertEqual(
                restored_store.add_many(
                    [],
                    sensor_packets=packets,
                    gateway_node_id="wavewatcherhub-node-1",
                ),
                ([], 0, 1),
            )
            restored_store.close()

    def test_existing_database_migrates_capture_stats_for_espnow_drops(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "telemetry.sqlite3"
            connection = sqlite3.connect(database_path)
            connection.execute(
                "CREATE TABLE telemetry_frames ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "received_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE node_capture_stats ("
                "node_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, "
                "callbacks INTEGER, queue_drops INTEGER, rate_limited INTEGER, "
                "http_attempts INTEGER, http_failures INTEGER, "
                "http_accepted_frames INTEGER, server_accepted INTEGER NOT NULL, "
                "updated_at TEXT NOT NULL)"
            )
            connection.commit()
            connection.close()

            store = FrameStore(database_path)
            columns = {
                row[1]
                for row in store._database.execute(
                    "PRAGMA table_info(node_capture_stats)"
                )
            }
            self.assertIn("espnow_queue_drops", columns)
            store.close()

    def test_rejects_control_characters_in_source_name(self):
        frame = {**sample_frame(), "tx_name": "bad\nname"}
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/csi",
            data=json.dumps(frame).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()

    def test_waterfall_is_bounded_to_latest_receiver_frames(self):
        for index in range(125):
            frame = {
                **sample_frame(),
                "rx_node_id": "receiver-a",
                "subcarriers": [float(index)] * 96,
            }
            self.server.frame_store.add(frame)
        self.server.frame_store.add(
            {**sample_frame(), "rx_node_id": "receiver-b"}
        )

        waterfall = self.server.frame_store.snapshot()["waterfall"]

        self.assertEqual(len(waterfall), 1)
        self.assertEqual(waterfall[0]["subcarriers"], sample_frame()["subcarriers"])

    def test_serves_dashboard_assets(self):
        for path, content_type in (
            ("/", "text/html"),
            ("/dashboard.css", "text/css"),
            ("/dashboard.js", "text/javascript"),
            ("/manifest.webmanifest", "application/manifest+json"),
            ("/service-worker.js", "text/javascript"),
            ("/icons/apple-touch-icon.png", "image/png"),
            ("/icons/wavewatcher-192.png", "image/png"),
            ("/icons/wavewatcher-512.png", "image/png"),
        ):
            with self.subTest(path=path):
                with urllib.request.urlopen(f"{self.base_url}{path}", timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.headers["Content-Type"].startswith(content_type))

    def test_slow_tls_handshake_does_not_block_other_clients(self):
        started = threading.Event()

        class HandshakeProbe:
            def wrap_socket(self, request, server_side):
                started.set()
                if request.recv(1) != b"\0":
                    raise OSError("invalid handshake")
                return request

        server = DashboardServer(
            ("127.0.0.1", 0),
            firmware_directory=self.firmware_tempdir.name,
            tls_context=HandshakeProbe(),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with socket.create_connection(server.server_address, timeout=2):
                self.assertTrue(started.wait(timeout=2))
                with socket.create_connection(server.server_address, timeout=2) as client:
                    client.sendall(
                        b"\0GET /api/health HTTP/1.1\r\n"
                        b"Host: localhost\r\nConnection: close\r\n\r\n"
                    )
                    self.assertIn(b"200 OK", client.recv(1024))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_rejects_malformed_telemetry(self):
        frame = sample_frame()
        frame["tx_mac"] = "not-a-mac"
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/csi",
            data=json.dumps(frame).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()

    def test_rejects_non_finite_measurements(self):
        frame = sample_frame()
        frame["subcarriers"][0] = float("nan")
        request = urllib.request.Request(
            f"{self.base_url}/api/ingest/csi",
            data=json.dumps(frame).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()

    def test_node_access_request_requires_https_and_explicit_consent(self):
        endpoint = f"{self.base_url}/api/node-requests"

        def submit(payload, origin=None):
            headers = {"Content-Type": "application/json"}
            headers["Origin"] = origin or (
                f"https://127.0.0.1:{self.server.server_port}"
            )
            return urllib.request.urlopen(
                urllib.request.Request(
                    endpoint,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                ),
                timeout=2,
            )

        with self.assertRaises(urllib.error.HTTPError) as context:
            submit(
                {
                    "node_id": "sensor-node-2",
                    "display_name": "Workshop sensor",
                    "consent": True,
                }
            )
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

        self.server.tls_enabled = True
        with self.assertRaises(urllib.error.HTTPError) as context:
            submit({"node_id": "sensor-node-2", "consent": False})
        self.assertEqual(context.exception.code, 400)
        context.exception.close()

        with self.assertRaises(urllib.error.HTTPError) as context:
            submit(
                {"node_id": "sensor-node-4", "consent": True},
                "https://attacker.example",
            )
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

        with submit(
            {
                "node_id": "sensor-node-2",
                "display_name": "Workshop sensor",
                "consent": True,
            }
        ) as response:
            result = json.load(response)
            self.assertEqual(response.status, 202)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["node_id"], "sensor-node-2")
        with submit(
            {
                "node_id": "sensor-node-2",
                "display_name": "Renamed sensor",
                "consent": True,
            }
        ) as response:
            duplicate = json.load(response)
        self.assertEqual(duplicate["request_id"], result["request_id"])

    def test_node_approval_is_host_only_and_persists_credential(self):
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(
                f"{self.base_url}/api/node-requests",
                timeout=2,
            )
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

        with tempfile.TemporaryDirectory() as directory:
            token_path = Path(directory) / "node_tokens.json"
            database_path = Path(directory) / "telemetry.sqlite3"
            server = DashboardServer(
                ("127.0.0.1", 0),
                frame_store=FrameStore(database_path),
                node_tokens_file=token_path,
                tls_enabled=True,
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            endpoint = f"http://127.0.0.1:{server.server_port}/api/node-requests"

            def post(url, payload):
                return urllib.request.urlopen(
                    urllib.request.Request(
                        url,
                        data=json.dumps(payload).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Origin": f"https://127.0.0.1:{server.server_port}",
                        },
                        method="POST",
                    ),
                    timeout=2,
                )

            try:
                with post(
                    endpoint,
                    {"node_id": "sensor-node-3", "consent": True},
                ) as response:
                    request = json.load(response)
                cross_origin_approval = urllib.request.Request(
                    f"{endpoint}/{request['request_id']}/approve",
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "Origin": "https://attacker.example",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as context:
                    urllib.request.urlopen(cross_origin_approval, timeout=2)
                self.assertEqual(context.exception.code, 403)
                context.exception.close()

                with post(
                    f"{endpoint}/{request['request_id']}/approve",
                    {},
                ) as response:
                    approval = json.load(response)
                self.assertEqual(approval["status"], "approved")
                self.assertRegex(approval["token"], r"^[0-9a-f]{64}$")
                self.assertEqual(
                    json.loads(token_path.read_text(encoding="utf-8")),
                    {"sensor-node-3": approval["token"]},
                )

                with self.assertRaises(urllib.error.HTTPError) as context:
                    post(
                        endpoint,
                        {"node_id": "sensor-node-3", "consent": True},
                    )
                self.assertEqual(context.exception.code, 409)
                context.exception.close()

                with post(
                    endpoint,
                    {"node_id": "sensor-node-4", "consent": True},
                ) as response:
                    denied_request = json.load(response)
                with post(
                    f"{endpoint}/{denied_request['request_id']}/deny",
                    {},
                ) as response:
                    self.assertEqual(json.load(response)["status"], "denied")

                with urllib.request.urlopen(
                    f"{endpoint}/{request['request_id']}/token",
                    timeout=2,
                ) as response:
                    retrieved = json.load(response)
                self.assertEqual(retrieved["token"], approval["token"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                server.frame_store.close()

            restored_store = FrameStore(database_path)
            request_statuses = {
                item["node_id"]: item["status"]
                for item in restored_store.node_access_requests()
            }
            self.assertEqual(request_statuses["sensor-node-3"], "approved")
            self.assertEqual(request_statuses["sensor-node-4"], "denied")
            restored_store.close()

    def test_api_health_and_export_include_storage_and_raw_frame_buffer(self):
        self.server.frame_store.add(sample_frame())

        with urllib.request.urlopen(f"{self.base_url}/api/health", timeout=2) as response:
            health = json.load(response)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["retention_store"]["storage"], "memory")

        with urllib.request.urlopen(f"{self.base_url}/api/export", timeout=2) as response:
            exported = json.load(response)
        self.assertEqual(len(exported["frames"]), 1)
        self.assertEqual(
            exported["frames"][0]["subcarriers"],
            sample_frame()["subcarriers"],
        )
        self.assertNotIn("_received_monotonic", exported["frames"][0])

    def test_ftm_triangle_coordinate_alignment(self):
        node_ids = ["wavewatcherhub-node-1", "wavewatcherhub-node-2", "wavewatcherhub-node-3"]
        distances = {
            tuple(sorted(("wavewatcherhub-node-1", "wavewatcherhub-node-2"))): {"distance_m": 3.0},
            tuple(sorted(("wavewatcherhub-node-1", "wavewatcherhub-node-3"))): {"distance_m": 4.0},
            tuple(sorted(("wavewatcherhub-node-2", "wavewatcherhub-node-3"))): {"distance_m": 5.0},
        }
        coordinates = _solve_ftm_triangle(node_ids, distances)
        self.assertIsNotNone(coordinates)
        self.assertEqual(coordinates["wavewatcherhub-node-1"], (0.0, 0.0, 0.0))
        self.assertEqual(coordinates["wavewatcherhub-node-2"], (3.0, 0.0, 0.0))
        self.assertAlmostEqual(coordinates["wavewatcherhub-node-3"][0], 0.0, places=5)
        self.assertAlmostEqual(coordinates["wavewatcherhub-node-3"][1], 4.0, places=5)

    def test_cross_node_summary_correlates_shared_spikes(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        values = [1, 2, 3, 2, 1, 2, 3, 2, 1, 50]
        frames = []
        for node_id, node_values in (
            ("receiver-a", values),
            ("receiver-b", values),
        ):
            for index, value in enumerate(node_values):
                received_at = datetime.fromtimestamp(
                    now - (len(values) - index - 1) * 0.5,
                    timezone.utc,
                ).isoformat()
                frames.append(
                    {
                        "rx_node_id": node_id,
                        "received_at": received_at,
                        "variance": value,
                    }
                )

        global_result = _cross_node_signal_summary(frames, now)
        self.assertEqual(global_result["status"], "global_rf_interference")
        self.assertEqual(
            global_result["correlation_matrix"]["receiver-a"]["receiver-b"],
            1.0,
        )

        frames[-1]["variance"] = 2
        localized_result = _cross_node_signal_summary(frames, now)
        self.assertEqual(localized_result["status"], "localized_motion")
        self.assertEqual(localized_result["spike_nodes"], ["receiver-a"])

    def test_validate_frame_sanitizes_unsafe_subcarriers(self):
        payload = sample_frame()
        payload["subcarriers"] = [1.0, 10001.0, -2.0]
        frame = validate_frame(payload)
        median_value = 1.0
        self.assertEqual(frame["subcarriers"][0], 1.0)
        self.assertEqual(frame["subcarriers"][1], median_value)
        self.assertEqual(frame["subcarriers"][2], median_value)

    def test_cross_node_summary_requires_persistent_consensus(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        frames = []
        for node_id in ("receiver-a", "receiver-b", "receiver-c"):
            for index in range(12):
                value = 1.0
                if index >= 9:
                    value = 50.0
                received_at = datetime.fromtimestamp(
                    now - (11 - index) * 0.5,
                    timezone.utc,
                ).isoformat()
                frames.append({
                    "rx_node_id": node_id,
                    "received_at": received_at,
                    "variance": value,
                })
        result = _cross_node_signal_summary(frames, now)
        self.assertIn(result["status"], ("global_rf_interference", "no_anomaly"))

    def test_mac_aliases_require_same_origin_https_and_persist(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FrameStore(Path(directory) / "telemetry.sqlite3")
            server = DashboardServer(
                ("127.0.0.1", 0),
                frame_store=store,
                tls_enabled=True,
                require_tls_for_ingest=True,
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            endpoint = f"http://127.0.0.1:{server.server_port}/api/mac-aliases"
            body = json.dumps(
                {"mac": "AA:BB:CC:DD:EE:FF", "alias": "Kitchen router"}
            ).encode("utf-8")
            try:
                cross_origin = urllib.request.Request(
                    endpoint,
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "Origin": "https://attacker.example",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as context:
                    urllib.request.urlopen(cross_origin, timeout=2)
                self.assertEqual(context.exception.code, 403)
                context.exception.close()

                request = urllib.request.Request(
                    endpoint,
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "Origin": f"https://127.0.0.1:{server.server_port}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=2) as response:
                    self.assertTrue(json.load(response)["saved"])
                with urllib.request.urlopen(endpoint, timeout=2) as response:
                    aliases = json.load(response)["aliases"]
                self.assertEqual(aliases["AA:BB:CC:DD:EE:FF"], "Kitchen router")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                store.close()

            restored_store = FrameStore(Path(directory) / "telemetry.sqlite3")
            self.assertEqual(
                restored_store.mac_aliases()["AA:BB:CC:DD:EE:FF"],
                "Kitchen router",
            )
            restored_store.close()

    def test_network_calibration_captures_independent_node_baselines(self):
        store = FrameStore()
        participants = ["receiver-a", "receiver-b"]
        store.begin_network_calibration_capture("0123456789abcdef", participants, 30)

        for index in range(10):
            store.add(
                {
                    **sample_frame(),
                    "rx_node_id": "receiver-a",
                    "variance": float(index),
                    "subcarriers": [float(index)] * 96,
                }
            )
            store.add(
                {
                    **sample_frame(),
                    "rx_node_id": "receiver-b",
                    "variance": float(index + 10),
                    "subcarriers": [float(index + 10)] * 96,
                }
            )

        capture = store.network_calibration_capture_state("0123456789abcdef")
        self.assertEqual(capture["node_baselines"]["receiver-a"]["sample_count"], 10)
        self.assertEqual(capture["node_baselines"]["receiver-a"]["mean"][0], 4.5)
        self.assertEqual(capture["node_baselines"]["receiver-b"]["mean"][0], 14.5)
        self.assertTrue(capture["node_baselines"]["receiver-a"]["ready"])
        self.assertTrue(capture["node_baselines"]["receiver-b"]["ready"])
        store.close()

    def test_network_calibration_requires_authenticated_participant_reports(self):
        tokens = {
            "receiver-a": "a" * 64,
            "receiver-b": "b" * 64,
        }
        store = FrameStore()
        store.add({**sample_frame(), "rx_node_id": "receiver-a"})
        store.add({**sample_frame(), "rx_node_id": "receiver-b"})
        server = DashboardServer(
            ("127.0.0.1", 0),
            frame_store=store,
            node_tokens=tokens,
            require_auth=True,
            tls_enabled=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            start_request = urllib.request.Request(
                f"{base_url}/api/network-calibration",
                data=b"",
                headers={
                    "Origin": f"https://127.0.0.1:{server.server_port}",
                },
                method="POST",
            )
            with urllib.request.urlopen(start_request, timeout=2) as response:
                session = json.load(response)
                self.assertEqual(response.status, 202)
            self.assertEqual(session["participants"], ["receiver-a", "receiver-b"])

            command_url = (
                f"{base_url}/api/network-calibration/node?node_id=receiver-a"
            )
            unauthorized = urllib.request.Request(command_url)
            with self.assertRaises(urllib.error.HTTPError) as context:
                urllib.request.urlopen(unauthorized, timeout=2)
            self.assertEqual(context.exception.code, 401)
            context.exception.close()

            malformed_query = urllib.request.Request(
                f"{base_url}/api/network-calibration/node?node_id"
            )
            with self.assertRaises(urllib.error.HTTPError) as context:
                urllib.request.urlopen(malformed_query, timeout=2)
            self.assertEqual(context.exception.code, 400)
            context.exception.close()

            command = urllib.request.Request(
                command_url,
                headers={"Authorization": f"Bearer {tokens['receiver-a']}"},
            )
            with urllib.request.urlopen(command, timeout=2) as response:
                node_command = json.load(response)
            self.assertEqual(node_command["session_id"], session["session_id"])
            self.assertEqual(len(node_command["session_key"]), 64)

            def result_payload(node_id, peer_id, counters):
                return {
                    "session_id": session["session_id"],
                    "node_id": node_id,
                    "probes_sent": 4,
                    "links": [{"peer_node_id": peer_id, **counters}],
                }

            common = {
                "probes_received": 4,
                "probe_rssi_sum": -200,
                "probe_rssi_samples": 4,
                "acks_sent": 4,
                "acks_received": 3,
                "ack_rssi_sum": -180,
                "ack_rssi_samples": 3,
                "rtt_samples": 3,
                "rtt_total_us": 15000,
            }
            for node_id, peer_id in (
                ("receiver-a", "receiver-b"),
                ("receiver-b", "receiver-a"),
            ):
                report = urllib.request.Request(
                    f"{base_url}/api/network-calibration/node/results",
                    data=json.dumps(
                        result_payload(node_id, peer_id, common)
                    ).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {tokens[node_id]}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(report, timeout=2) as response:
                    self.assertEqual(response.status, 202)

            with urllib.request.urlopen(
                f"{base_url}/api/state",
                timeout=2,
            ) as response:
                state = json.load(response)
            link = next(
                item for item in state["network_calibration"]["peer_links"]
                if item["from_node"] == "receiver-a"
                and item["to_node"] == "receiver-b"
            )
            self.assertEqual(link["probe_delivery_percent"], 100.0)
            self.assertEqual(link["probe_rssi_dbm"], -50.0)
            self.assertEqual(link["ack_rssi_dbm"], -60.0)
            self.assertEqual(link["round_trip_ms"], 5.0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            store.close()

    def test_firmware_updates_require_local_https_owner_and_valid_image(self):
        body = sample_firmware()
        url = f"{self.base_url}/api/firmware/update"
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Node-Id": "wavewatcherhub-node-1",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 403)
        context.exception.close()

        self.server.tls_enabled = True
        self.server.node_tokens["wavewatcherhub-node-1"] = "n" * 64
        invalid_image_request = urllib.request.Request(
            url,
            data=b"not-an-esp-image",
            headers={
                "Content-Type": "application/octet-stream",
                "Origin": f"https://127.0.0.1:{self.server.server_port}",
                "X-Node-Id": "wavewatcherhub-node-1",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(invalid_image_request, timeout=2)
        self.assertEqual(context.exception.code, 400)
        context.exception.close()

    def test_firmware_update_is_authenticated_persistent_and_hash_verified(self):
        node_id = "wavewatcherhub-node-1"
        token = "n" * 64
        self.server.tls_enabled = True
        self.server.node_tokens[node_id] = token
        image = sample_firmware()
        upload = urllib.request.Request(
            f"{self.base_url}/api/firmware/update",
            data=image,
            headers={
                "Content-Type": "application/octet-stream",
                "Origin": f"https://127.0.0.1:{self.server.server_port}",
                "X-Node-Id": node_id,
            },
            method="POST",
        )
        with urllib.request.urlopen(upload, timeout=2) as response:
            release = json.load(response)
            self.assertEqual(response.status, 202)
        expected_sha256 = hashlib.sha256(image).hexdigest()
        self.assertEqual(release["sha256"], expected_sha256)
        self.assertEqual(release["release_id"], expected_sha256)
        self.assertEqual(release["size"], len(image))

        def authenticated_get(path):
            return urllib.request.Request(
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {token}"},
            )

        update_url = (
            f"/api/firmware/node?node_id={node_id}&version=1.0.0"
        )
        with urllib.request.urlopen(
            authenticated_get(update_url),
            timeout=2,
        ) as response:
            manifest = json.load(response)
        self.assertEqual(manifest["version"], "1.0.1")
        self.assertEqual(manifest["sha256"], expected_sha256)
        expected_signature = hmac.new(
            token.encode("utf-8"),
            firmware_manifest_message(node_id, manifest),
            hashlib.sha256,
        ).hexdigest()
        self.assertEqual(manifest["signature"], expected_signature)

        wrong_node_image = authenticated_get(
            f"/api/firmware/node/image?node_id=other-node&sha256={expected_sha256}"
        )
        with self.assertRaises(urllib.error.HTTPError) as context:
            urllib.request.urlopen(wrong_node_image, timeout=2)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()

        image_url = (
            f"/api/firmware/node/image?node_id={node_id}&sha256={expected_sha256}"
        )
        with urllib.request.urlopen(
            authenticated_get(image_url),
            timeout=2,
        ) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), image)

        restored_server = DashboardServer(
            ("127.0.0.1", 0),
            firmware_directory=self.firmware_tempdir.name,
        )
        try:
            self.assertEqual(
                restored_server.firmware_update_status()[0]["node_id"],
                node_id,
            )
        finally:
            restored_server.server_close()

        current_version_url = (
            f"/api/firmware/node?node_id={node_id}&version=1.0.1"
        )
        with urllib.request.urlopen(
            authenticated_get(current_version_url),
            timeout=2,
        ) as response:
            self.assertEqual(response.status, 204)
        self.assertEqual(self.server.firmware_update_status(), [])


if __name__ == "__main__":
    unittest.main()
