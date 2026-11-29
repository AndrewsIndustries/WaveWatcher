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
Saving restarts the ESP32. Leave both home Wi-Fi fields blank to use setup-AP-only
mode.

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

## Host-side services

Both Compose configurations now include the host dashboard and CSI ingestion API.
Start it from the repository root with the compose file for your host:

```powershell
docker compose -f host_server\docker-compose.yml up -d --build wavewatcher-dashboard
```

```sh
docker compose -f linux_host/docker-compose.yml up -d --build wavewatcher-dashboard
```

You can also run the dependency-free Python server directly:

```powershell
python host_server\dashboard_server.py
```

```sh
python3 host_server/dashboard_server.py
```

Open `http://<host-lan-ip>:3000/` to view live RSSI, variance, CSI subcarrier
amplitudes, and recent receiver frames. The firmware posts to
`HOST_CSI_INGEST_URL` in the local `hub_config.h`; set it to
`http://<host-lan-ip>:3000/api/ingest/csi`, rebuild, and flash if the configured
host address is different. The ESP32 must be connected to the same LAN as the
host (setup-AP-only mode cannot reach it).

The dashboard displays measurements, not 3D positions: the current firmware
payload does not include transmitter/receiver coordinates or room calibration.
It is a read-only telemetry view; use the ESP32 setup portal to change its
network settings. Recent frames are held in memory and reset when the dashboard
server restarts. The ingest endpoint has no authentication, so allow port 3000
only on a trusted LAN and do not forward it to the internet.

`host_server` also contains Windows-oriented scripts. `linux_host` contains
Linux service and udev examples. Review their machine-specific paths before use.
