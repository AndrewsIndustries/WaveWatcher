# WaveWatcher

WaveWatcher is an ESP32-S3 edge hub with a local Wi-Fi setup page, CSI capture,
and optional host-side processing.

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

This adds **WaveWatcher** and **WaveWatcher Stop** icons to your desktop. Click
**WaveWatcher** to start the dashboard server and open it. First launch creates
a private HTTPS certificate, trusts its local CA for the current Windows user,
and places the public certificate `WaveWatcher-Local-CA.cer` on your desktop.
The server's private key stays in `%LOCALAPPDATA%\WaveWatcher\certs`; never
share `dashboard-key.pem`.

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

## Device Wi-Fi setup and telemetry

Use the dashboard's **Configure Wi-Fi** link, or connect the tablet to the
ESP32's **WaveWatcher setup Wi-Fi** and open `http://192.168.4.1/`. Enter the
2.4 GHz home network name and password. The network names are shown, but saved
passwords are not; leave a password blank to keep it. To join an open Wi-Fi
network, choose **Use no password**. To disable the uplink, clear the home
network name. Saving restarts the ESP32. On first boot, its generated setup
network password appears in the ESP32 serial monitor.

The dashboard displays RSSI, variance, CSI subcarrier amplitudes, receiver
status, and recent frames. The firmware's ingest URL lives in your ignored local
`firmware/esp32_s3_n16r8/main/hub_config.h`. Set `HOST_CSI_INGEST_URL` to
`http://<host-lan-ip>:3000/api/ingest/csi`, then rebuild and flash. The ESP32
must be on the home network to send telemetry; setup-AP-only mode is for
configuration. If the host's IP changes, update the local URL and flash again.

```powershell
idf.py -C firmware\esp32_s3_n16r8 build
idf.py -C firmware\esp32_s3_n16r8 -p COM6 flash monitor
```

Recent frames are held in memory and reset when the dashboard restarts. The
dashboard reports CSI measurements, not 3D positions; position estimates and
CSI start/stop controls are not implemented. The ingest endpoint has no
authentication. Keep ports 3000 and 3443 on a trusted LAN and do not forward
them to the internet.

For Linux or manual startup, run `python3 host_server/dashboard_server.py`.
Configure `WAVEWATCHER_TLS_CERT` and `WAVEWATCHER_TLS_KEY` for the HTTPS PWA
listener. The Compose configurations expose the ingestion/dashboard HTTP
service on port 3000; configure trusted TLS separately before tablet PWA
installation. `host_server` also contains Windows scripts; `linux_host` has
Linux service and udev examples with machine-specific paths to review.
