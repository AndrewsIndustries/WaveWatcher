import json
import threading
import unittest
import urllib.error
import urllib.request

from host_server.dashboard_server import DashboardServer


def sample_frame():
    return {
        "rx_node_id": "wavewatcher-esp32-s3",
        "tx_mac": "AA:BB:CC:DD:EE:FF",
        "timestamp_us": 123456789,
        "rssi": -48,
        "noise_floor": -95,
        "variance": 3.25,
        "subcarriers": [float(index) for index in range(96)],
    }


class DashboardServerTests(unittest.TestCase):
    def setUp(self):
        self.server = DashboardServer(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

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
        self.assertEqual(state["latest"]["rx_node_id"], "wavewatcher-esp32-s3")
        self.assertEqual(len(state["latest"]["subcarriers"]), 96)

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


if __name__ == "__main__":
    unittest.main()
