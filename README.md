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

`host_server` contains Windows-oriented scripts and Docker Compose configuration.
`linux_host` contains Linux service and udev examples. Review the paths and
network settings in those files for your machine before running them.
