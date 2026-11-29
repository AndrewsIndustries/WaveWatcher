import json
import math
import os
import re
import ssl
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


MAX_BODY_SIZE = 16 * 1024
MAX_SUBCARRIERS = 256
MAX_STORED_FRAMES = 1200
MAX_TREND_POINTS = 180
LIVE_WINDOW_SECONDS = 5.0
ONLINE_TIMEOUT_SECONDS = 5.0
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
MAC_PATTERN = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\Z")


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
    timestamp_us = payload.get("timestamp_us")
    rssi = payload.get("rssi")
    noise_floor = payload.get("noise_floor")
    variance = payload.get("variance")
    subcarriers = payload.get("subcarriers")

    if not isinstance(node_id, str) or not NODE_ID_PATTERN.fullmatch(node_id):
        raise ValueError("rx_node_id is invalid")
    if not isinstance(tx_mac, str) or not MAC_PATTERN.fullmatch(tx_mac):
        raise ValueError("tx_mac is invalid")
    if (
        type(timestamp_us) is not int
        or not 0 <= timestamp_us <= 9_223_372_036_854_775_807
    ):
        raise ValueError("timestamp_us is invalid")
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
        or any(
            not _finite_number(value) or value < 0 or value > 10000
            for value in subcarriers
        )
    ):
        raise ValueError("subcarriers is invalid")

    return {
        "rx_node_id": node_id,
        "tx_mac": tx_mac.upper(),
        "timestamp_us": timestamp_us,
        "rssi": rssi,
        "noise_floor": noise_floor,
        "variance": float(variance),
        "subcarriers": [float(value) for value in subcarriers],
    }


class FrameStore:
    def __init__(self):
        self._frames = deque(maxlen=MAX_STORED_FRAMES)
        self._lock = threading.Lock()
        self._total_frames = 0

    def add(self, frame):
        received_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with self._lock:
            self._total_frames += 1
            stored = {
                **frame,
                "sequence": self._total_frames,
                "received_at": received_at,
                "_received_monotonic": time.monotonic(),
            }
            self._frames.append(stored)
        return stored["sequence"]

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
            total_frames = self._total_frames

        if not frames:
            return {
                "status": "waiting",
                "frames_total": 0,
                "frames_per_second": 0,
                "last_received_at": None,
                "latest": None,
                "trend": [],
                "nodes": [],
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
        for frame in frames:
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

        latest_public = self._summary(latest)
        latest_public["timestamp_us"] = latest["timestamp_us"]
        latest_public["subcarriers"] = latest["subcarriers"]

        return {
            "status": "live" if latest_age <= ONLINE_TIMEOUT_SECONDS else "waiting",
            "frames_total": total_frames,
            "frames_per_second": round(len(recent) / active_window, 2),
            "last_received_at": latest["received_at"],
            "latest": latest_public,
            "trend": [self._summary(frame) for frame in trend_frames],
            "nodes": node_summaries,
        }


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, frame_store=None):
        self.frame_store = frame_store or FrameStore()
        super().__init__(address, DashboardHandler)


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "WaveWatcherDashboard/1.0"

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
        path = urlsplit(self.path).path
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

        if path == "/api/state":
            self._send_json(HTTPStatus.OK, self.server.frame_store.snapshot())
            return

        if path == "/api/health":
            snapshot = self.server.frame_store.snapshot()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "telemetry": snapshot["status"],
                    "frames_total": snapshot["frames_total"],
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        if urlsplit(self.path).path != "/api/ingest/csi":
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
            frame = validate_frame(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return

        sequence = self.server.frame_store.add(frame)
        self._send_json(HTTPStatus.ACCEPTED, {"accepted": True, "sequence": sequence})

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
    except ValueError as error:
        raise SystemExit("Dashboard ports must be integers") from error
    if not 1 <= port <= 65535:
        raise SystemExit("WAVEWATCHER_PORT must be between 1 and 65535")

    certificate = os.environ.get("WAVEWATCHER_TLS_CERT")
    private_key = os.environ.get("WAVEWATCHER_TLS_KEY")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not certificate and not private_key and local_app_data:
        certificate_dir = Path(local_app_data) / "WaveWatcher" / "certs"
        default_certificate = certificate_dir / "dashboard-chain.pem"
        default_private_key = certificate_dir / "dashboard-key.pem"
        if default_certificate.exists() and default_private_key.exists():
            certificate = str(default_certificate)
            private_key = str(default_private_key)

    if bool(certificate) != bool(private_key):
        raise SystemExit("Set both WAVEWATCHER_TLS_CERT and WAVEWATCHER_TLS_KEY")

    store = FrameStore()
    http_server = DashboardServer((host, port), store)
    https_server = None
    if certificate and private_key:
        if not 1 <= https_port <= 65535 or https_port == port:
            raise SystemExit("WAVEWATCHER_HTTPS_PORT must be a different valid port")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_cert_chain(certificate, private_key)
            https_server = DashboardServer((host, https_port), store)
            https_server.socket = context.wrap_socket(
                https_server.socket,
                server_side=True,
            )
        except (OSError, ssl.SSLError):
            http_server.server_close()
            if https_server:
                https_server.server_close()
            raise

    if https_server:
        https_thread = threading.Thread(
            target=https_server.serve_forever,
            name="wavewatcher-https",
            daemon=True,
        )
        https_thread.start()
        print(
            f"Secure tablet dashboard listening on https://{host}:{https_port}",
            flush=True,
        )

    print(f"Device telemetry endpoint listening on http://{host}:{port}", flush=True)
    try:
        http_server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http_server.server_close()
        if https_server:
            https_server.shutdown()
            https_server.server_close()


if __name__ == "__main__":
    main()
