# WaveWatcherHub

WaveWatcherHub is an ESP32-S3 Node 1 with a Wi-Fi AP+STA/NAPT bridge, local
Wi-Fi setup page, passive Wi-Fi CSI capture, a host dashboard, and Bluetooth
status/control.

## Configure the firmware

The real device settings are kept in the ignored local file
`firmware/esp32_s3_n16r8/main/hub_config.h`. To make a fresh checkout:

```powershell
Copy-Item firmware\esp32_s3_n16r8\main\hub_config.example.h firmware\esp32_s3_n16r8\main\hub_config.h
```

The example contains no personal credentials. The firmware creates a secure
setup-network password on first boot and prints it to the ESP32 serial log.
Connect to that Wi-Fi network, then open `http://192.168.4.1/` in a browser.
Enter the home Wi-Fi settings and choose a setup-network name and password.
Saving restarts the ESP32. To use setup-AP-only mode, clear the home Wi-Fi SSID.

The setup page is available only to devices connected to the ESP32 setup Wi-Fi.
Use a unique setup password and change Wi-Fi passwords if they have been
exposed.

## Build and flash

Install ESP-IDF 6.1.1 and copy the example config as described above. In an
ESP-IDF PowerShell environment, run:

```powershell
idf.py -C firmware\esp32_s3_n16r8 build
idf.py -C firmware\esp32_s3_n16r8 flash monitor
```

## GitHub Actions

The CI workflow runs dashboard tests and builds the ESP32-S3 firmware on pushes
to `main`, pull requests, or a manual dispatch. Firmware CI uses the
credential-free example configuration and does not flash a physical device.

## Desktop dashboard and tablet app

The Python dashboard server has no third-party packages. On Windows, run this
once from the project root in PowerShell:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\host_server\scripts\create_windows_shortcuts.ps1
```

This adds **WaveWatcherHub** and **WaveWatcherHub Stop** icons to your desktop.
Click **WaveWatcherHub** to start the dashboard server and open it. First
launch creates a private HTTPS certificate, trusts its local CA for the current
Windows user, and places the public certificate `WaveWatcher-Local-CA.cer` on
your desktop. For compatibility with existing installs, the server's private
key remains in `%LOCALAPPDATA%\WaveWatcher\certs`; never share
`dashboard-key.pem`.

Keep the host computer running and on the same home network as the ESP32 and
tablet. Reserve the host's LAN IP in your router. Use the `https://<host-lan-ip>:3443/`
address printed by the launcher on your tablet. Allow Python through Windows
Firewall on **private networks** if asked.

### Install on Android

1. Transfer `WaveWatcher-Local-CA.cer` from the host desktop to the tablet. It
   is the public certificate only; do not transfer the private server key.
2. In Android **Settings > Security** (wording varies by manufacturer), install
   it as a **CA certificate**. Android will warn that this local authority can
   inspect encrypted traffic; this is the local CA you just created.
3. Open `https://<host-lan-ip>:3443/` in Chrome and choose **Install app** or
   **Add to Home screen**.

### Install on iPad

1. AirDrop or otherwise transfer `WaveWatcher-Local-CA.cer` to the iPad, then
   install its downloaded profile in **Settings**.
2. In **Settings > General > About > Certificate Trust Settings**, enable full
   trust for the WaveWatcher local certificate authority.
3. Open `https://<host-lan-ip>:3443/` in Safari, tap **Share**, then **Add to
   Home Screen**.

The Windows launcher trusts the certificate only for the current Windows user.
Install that same public `.cer` on each tablet that should trust the dashboard.
The app's dashboard shell works offline; live telemetry requires the host
server and network.

### Pairing telemetry nodes

The production dashboard accepts telemetry only over HTTPS from node IDs with
matching credentials. Generate a unique token for each node:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
  -File .\host_server\scripts\pair_node.ps1 `
  -NodeId wavewatcherhub-node-1
```

The script saves the node ID and token to
`%LOCALAPPDATA%\WaveWatcher\node_tokens.json` and prints the token once.
Keep this output private.

The server starts in read-only mode if there are no
paired-node credentials. Each receiver must use the same token and trust the
dashboard's local CA certificate. Configure its ignored local `hub_config.h`
with the matching `HUB_NODE_TOKEN`, `HUB_INGEST_ROOT_CA_PEM`, and an HTTPS
`HOST_CSI_INGEST_URL` ending in `/api/ingest/csi/batch`; then build and flash
that receiver. The example configuration intentionally contains no token or
private certificate.

The dashboard also offers an opt-in node-access request. A device owner can
submit a compatible node ID and explicitly request access; the request is
pending until the hub owner reviews it from the host computer at
`https://127.0.0.1:3443/`. Granting a request generates and persists a unique
token when the server has writable token-file storage. Deliver that token only
to the device owner over a trusted channel, then configure it in the compatible
node's private configuration. This approval flow does not install node
software, make an ordinary phone or laptop a CSI receiver, or admit unsupported
devices to telemetry.

### ESP-NOW sensor-node protocol

The hub forwards structurally valid ESP-NOW sensor packets; the HTTPS host
checks each sender's paired token before storing or displaying measurements.
Pair every sensor node with a unique ID and token using the pairing script
above. Packets use this bounded binary format, with integer fields little
endian:

- Header: ASCII `WWH1`, version `1`, node-ID byte length, 32-byte zero-padded
  ASCII node ID, 32-bit sequence number, and reading count (1–8).
- Each reading: 8-bit sensor type, 8-bit unit, signed 32-bit value in
  thousandths. Types are temperature (1), humidity (2), pressure (3),
  illuminance (4), and motion (5); units are raw (0), Celsius (1), percent RH
  (2), hPa (3), lux (4), and boolean (5).
- Trailer: first 16 bytes of HMAC-SHA256 over the six source-MAC bytes followed
  by the header and readings, keyed by the sender's UTF-8 pairing token.

The host rejects invalid signatures and replayed sequence numbers, and stores
only the authenticated readings. The ESP-NOW radio packet is not encrypted by
this application protocol, so nearby receivers may observe its contents.
This protocol transports sensor measurements; it does not make unrelated
Wi-Fi devices compatible nodes or report their private traffic.

## Device Wi-Fi setup and telemetry

To configure Wi-Fi from a tablet, first join the ESP32's setup Wi-Fi in Android
Settings, then use the dashboard's **Open Wi-Fi setup page** link or browse to
`http://192.168.4.1/`. The link opens the page but cannot switch the tablet's
Wi-Fi network for you. Enter the 2.4 GHz home network name and password. The
network names are shown, but saved passwords are not; leave a password blank
to keep it. To join an open Wi-Fi network, choose **Use no password**. To
disable the uplink, clear the home network name. Saving restarts the ESP32. On
first boot, its generated setup network password appears in the ESP32 serial
monitor.

The dashboard displays RSSI, variance, CSI subcarrier amplitudes, receiver
status and reported capture counters, recent frames, a 2D waterfall of the
last 120 CSI frames, and a perspective 3D surface for the most recently active
receiver. It also learns a short robust local baseline for each observed
transmitter and flags unusually high CSI variation after eight baseline
samples. The dashboard reports sample coverage during warm-up; this bounded
statistical check runs on the dashboard host, uses no cloud AI, does not
identify the cause of a change, and never modifies device settings or firmware.
The waterfall uses time top-to-bottom and subcarrier index left-to-right; the
3D surface uses amplitude as height and color. These views visualize received
measurements, not physical device locations. Telemetry is stored in a local
SQLite database. Set `WAVEWATCHER_RETENTION_DAYS` to change the default 30-day
retention or `WAVEWATCHER_DB_PATH` to choose another local database file. The
ESP32 must be on the home network to send telemetry; setup-AP-only mode is for
configuration. If the host's IP or certificate changes, update the receiver
configuration and re-provision its trusted CA before rebuilding/flashing.

The dashboard's radio activity view combines the recent trend samples from
all receivers. Each transmitter has a consistent color, height represents
reported variance, and older samples fade over 30 seconds. The receiver lanes
are categories, not positions, and the visualization does not identify people,
animals, walls, fences, or other objects. Offline replay uses recorded timestamps.
An object-level 3D map would require additional mapping sensors (such as
depth cameras or lidar), device position and orientation tracking, calibration,
and mapping software; it cannot be derived from the current CSI data alone.

The dashboard's connection drawer checks `/api/health`, reports storage and
telemetry status, and provides a `curl.exe -k` diagnostic command. The browser
uses same-origin REST polling with a 3-second timeout and bounded exponential
backoff; this server does not currently provide WebSocket streaming. Browser
`fetch()` errors do not reliably distinguish an untrusted certificate from a
refused connection or browser policy failure, so use the direct HTTPS endpoint
and curl diagnostic to investigate those cases. A healthy API with no received
frames is reported separately from an API request failure.

Dashboard-only tools include a 30-second quiet-room calibration (per-subcarrier
mean and standard deviation saved in that browser's local storage), event markers
for observed anomalies, receiver drops, and newly seen transmitter MACs, and
editable MAC aliases stored locally and synced to the host. The optional
randomized-MAC filter uses the requested first-octet nibble heuristic and is not
an identity or privacy inference. Export CSV or JSONL for retained CSI frames, reported
receiver counters, and ESP-NOW sensor readings; those exports can be loaded in
Offline replay without connecting hardware. Replay displays recorded values and
is explicitly labeled as offline; it does not generate simulated measurements.
The single-receiver calibration and event log are browser-local dashboard
analysis, not a model running on the ESP32. With at least two receivers and
overlapping host-received variance buckets, the host also reports rolling
pairwise correlation. It labels simultaneous spikes as global RF interference
and single-receiver spikes as localized-motion candidates. This is a signal
classification, not a location estimate.

**Check In & Calibrate Nodes (30s)** runs a separate, real multi-node check. It
requires at least two online CSI receivers, each running firmware with this
protocol and its own paired node ID and token. During the same 30-second window,
the host captures a per-node CSI baseline while nodes exchange HMAC-authenticated
ESP-NOW probes and acknowledgements. The dashboard reports directional probe
delivery, receive RSSI, and round-trip measurements, plus each node's baseline
sample count. Missing reports or insufficient CSI frames produce a partial
result; the dashboard does not invent or simulate measurements. Rebuild and
flash the updated firmware to each participating board before using this check.

### Discovery and Bluetooth limits

The Wi-Fi transmitter list is passive: it contains transmitters from Wi-Fi
frames for which the ESP32 actually produced CSI. The ESP32-S3 has one 2.4-GHz
radio shared by its AP+STA bridge, so it listens on the active channel and
cannot observe every channel or every over-the-air transmission. Packets must
reach the receiver and be supported by the CSI driver. This is not a complete
inventory of every Wi-Fi client and does not detect devices from radio energy
alone. CSI data provides a transmitter MAC, not a phone or computer hostname;
randomized MAC addresses are not reliable device identities.

The additional device tables contain actual BLE advertisement names and
clients currently associated to the WaveWatcherHub access point when the
receiver reports them. BLE names are only present when broadcast; Wi-Fi clients
connected directly to the hub are shown by MAC and RSSI. Neither table
represents every device on the upstream home Wi-Fi network.

Ordinary Wi-Fi devices are observations, not active sensor nodes. A device can
become a telemetry receiver only by running compatible, opt-in node software
or firmware that sends the dashboard's authenticated CSI batch format. Nodes
without a matching token are rejected. The host-only request approval flow
creates a credential; it does not provision firmware or turn unsupported
devices into nodes. The hub validates the ESP-NOW packet structure and forwards
bounded batches; the HTTPS host verifies each sensor node's HMAC and sequence
number before showing its readings. Compatible nodes must implement the
documented ESP-NOW sensor-node protocol and be paired separately.

Bluetooth exposes a status and role-control GATT service and can passively
count up to 32 distinct BLE advertiser addresses on the hub. Advertised names
and RSSI are included when the firmware reports discovery metadata.
Bluetooth role selection does not configure Wi-Fi credentials. Browser
Bluetooth controls require Web Bluetooth support (typically Chrome on Android
or desktop Chromium); Safari on iPad does not support this flow.

```powershell
idf.py -C firmware\esp32_s3_n16r8 build
idf.py -C firmware\esp32_s3_n16r8 -p COM6 flash monitor
```

Stored telemetry survives dashboard restarts and is pruned according to the
retention setting. The dashboard reports CSI measurements, not 3D positions;
position estimates and CSI start/stop controls are not implemented. A physical
3D map needs multiple spatially separated receivers and calibration data,
which the current telemetry does not provide. The inactive centroid prototype
has been removed rather than presented as a real location estimate. Wider
channel coverage requires dedicated additional receivers and still only
reports transmissions those receivers actually receive. Telemetry ingestion
and dashboard state require HTTPS and paired-node tokens; do not forward
dashboard ports to the internet.

The host does not yet apply HT20/HT40 null- and guard-subcarrier masks or SNR
weighting: the current firmware payload sends a fixed 96-amplitude array without
enough packet-layout metadata to identify those bins reliably. Do not infer a
universal mask from array length alone. Automatic UDP/ICMP stimulation is also
not used; it changes network traffic and cannot guarantee CSI-compatible
responses. The BLE service exposes status and role control only; it does not
transmit Wi-Fi credentials.

The host dashboard supports owner-triggered OTA for one enrolled node at a
time. On the host, upload an ESP-IDF application `.bin` from the local HTTPS
dashboard and select the target node ID. The server reads the version from the
image descriptor, stores the image under the local WaveWatcher state directory,
and queues that release for the selected node. The node polls over
CA-validated HTTPS with its paired bearer token, verifies a node-token HMAC
manifest and the downloaded image SHA-256, checks the embedded app version,
then writes the inactive slot and reboots. Bootloader rollback is enabled; the
new image is marked valid after the main firmware services start. Keep the hub
dashboard private and do not forward its ports to the internet.

Each node requires a one-time USB flash to install the dual-slot OTA partition
layout. Existing single-app firmware cannot change its own partition table
remotely. The two application slots are 1700 KiB each; the build fails if an
image exceeds that limit. Keep the device on stable power during the initial
USB flash and while it installs an OTA image.

For Linux or manual startup, run `python3 host_server/dashboard_server.py`.
Configure `WAVEWATCHER_TLS_CERT`, `WAVEWATCHER_TLS_KEY`, and
`WAVEWATCHER_NODE_TOKENS_FILE` before enabling telemetry. The default token-file
path is `%LOCALAPPDATA%\WaveWatcher\node_tokens.json` on Windows and
`~/.config/WaveWatcher/node_tokens.json` on Linux. HTTP port 3000 does not serve
dashboard state or accept telemetry; use HTTPS port 3443. The Compose files
mount the certificate, token file, and persistent database directory and
require those host files/paths to exist. `host_server` also contains Windows
scripts; `linux_host` has Linux service and udev examples with machine-specific
paths to review.
