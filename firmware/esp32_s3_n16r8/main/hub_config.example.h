#pragma once

#define HUB_NODE_ID             "wavewatcherhub-node-1"
#define HUB_NODE_NAME           "WaveWatcherHub Node 1"
#define HUB_MDNS_HOSTNAME       "wavewatcherhub.local"

// Configure Wi-Fi credentials in the setup portal after first boot.
#define WIFI_UPLINK_SSID        ""
#define WIFI_UPLINK_PASS        ""
#define BRIDGE_AP_ENABLED       1
#define BRIDGE_AP_SSID          "WaveWatcherHub-Setup"
#define BRIDGE_AP_PASS          ""
#define BRIDGE_AP_CHANNEL       6
#define BRIDGE_AP_MAX_CLIENTS   10

#define CSI_SAMPLE_HZ           40
#define CSI_SENSITIVITY_PCT     72
#define CSI_WALL_ATTEN_DB       8.5
#define CSI_SUBCARRIER_BINS     96

#define HOST_CSI_INGEST_URL     "http://192.168.4.100:3000/api/ingest/csi"
#define GOOGLE_DRIVE_FOLDER_ID  ""
#define GOOGLE_DRIVE_SYNC       0
#define AUTO_SCAN_SOURCES       0
