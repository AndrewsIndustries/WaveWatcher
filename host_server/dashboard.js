const statusDot = document.querySelector("#status-dot");
const connectionStatus = document.querySelector("#connection-status");
const lastSeen = document.querySelector("#last-seen");
const errorLabel = document.querySelector("#api-error");
const installButton = document.querySelector("#install-app");
const discoveryMode = document.querySelector("#discovery-mode");
const bluetoothMode = document.querySelector("#bluetooth-mode");
const bluetoothStatus = document.querySelector("#bluetooth-status");
const bluetoothButton = document.querySelector("#connect-bluetooth");
const wifiSetupLink = document.querySelector("#open-wifi-setup");
const wifiSetupStatus = document.querySelector("#wifi-setup-status");
const nodeRequestForm = document.querySelector("#node-request-form");
const nodeRequestStatus = document.querySelector("#node-request-status");
const nodeRequestsList = document.querySelector("#node-requests-list");
const nodeApprovalNote = document.querySelector("#node-approval-note");
const firmwareUpdatePanel = document.querySelector("#firmware-update-panel");
const firmwareUpdateForm = document.querySelector("#firmware-update-form");
const firmwareUpdateStatus = document.querySelector("#firmware-update-status");
const firmwareUpdateQueue = document.querySelector("#firmware-update-queue");
const firmwareUpdateSubmit = document.querySelector("#firmware-update-submit");
const issuedNodeTokenPanel = document.querySelector("#issued-node-token-panel");
const issuedNodeToken = document.querySelector("#issued-node-token");
const issuedNodeTokenNote = document.querySelector("#issued-node-token-note");
const issuedNodeTokenStatus = document.querySelector("#issued-node-token-status");
const copyNodeTokenButton = document.querySelector("#copy-node-token");
const diagnosticsApi = document.querySelector("#diag-api");
const diagnosticsTls = document.querySelector("#diag-tls");
const diagnosticsStream = document.querySelector("#diag-stream");
const diagnosticsStore = document.querySelector("#diag-store");
const diagnosticsMessage = document.querySelector("#diagnostic-message");
const diagnosticCurl = document.querySelector("#diagnostic-curl");
const testApiButton = document.querySelector("#test-api-endpoint");
const copyDiagnosticCurlButton = document.querySelector("#copy-diagnostic-curl");
const modeToggle = document.querySelector("#mode-toggle");
const replayFileInput = document.querySelector("#replay-file");
const replayStatus = document.querySelector("#replay-status");
const eventLog = document.querySelector("#event-log");
const eventCount = document.querySelector("#event-count");
const calibrateButton = document.querySelector("#calibrate-baseline");
const calibrationProgress = document.querySelector("#calibration-progress");
const calibrationCountdown = document.querySelector("#calibration-countdown");
const clearBaselineButton = document.querySelector("#clear-baseline");
const networkCalibrationButton = document.querySelector("#calibrate-node-network");
const networkCalibrationProgress = document.querySelector("#network-calibration-progress");
const networkCalibrationBadge = document.querySelector("#network-calibration-badge");
const networkCalibrationStatus = document.querySelector("#network-calibration-status");
const networkCalibrationLinksBody = document.querySelector("#network-calibration-links-body");
const hideRandomizedMacs = document.querySelector("#hide-randomized-macs");
const bleRssiThreshold = document.querySelector("#ble-rssi-threshold");
const bleRssiThresholdValue = document.querySelector("#ble-rssi-threshold-value");
const BASELINE_STORAGE_KEY = "wavewatcherhub-empty-room-baseline-v1";
const MAC_ALIASES_STORAGE_KEY = "wavewatcherhub-mac-aliases-v1";
const HIDE_RANDOMIZED_MACS_KEY = "wavewatcherhub-hide-randomized-macs-v1";
const MAX_LOCAL_EVENTS = 200;
let lastState = null;
let pendingInstallPrompt = null;
let bluetoothModeCharacteristic = null;
let bluetoothServer = null;
let refreshTimer = null;
let refreshInFlight = false;
let refreshFailures = 0;
let replayMode = false;
let replayState = null;
let calibrationSession = null;
let calibrationTimer = null;
let baselineProfile = loadBaselineProfile();
let savedNetworkCalibrationId = null;
let macAliases = loadMacAliases();
let previousSourceMacs = null;
let previousNodeOnline = new Map();
let signalEvents = [];
let selectedEventTime = null;

const bluetoothServiceUuid = "0000ffa0-0000-1000-8000-00805f9b34fb";
const bluetoothStatusUuid = "0000ffa1-0000-1000-8000-00805f9b34fb";
const bluetoothModeUuid = "0000ffa2-0000-1000-8000-00805f9b34fb";

function setText(selector, value) {
  document.querySelector(selector).textContent = value;
}

function formatTime(value) {
  if (!value) return "--";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "--" : date.toLocaleTimeString();
}

function loadStoredJson(key, fallback) {
  try {
    const stored = localStorage.getItem(key);
    return stored ? JSON.parse(stored) : fallback;
  } catch (error) {
    errorLabel.textContent = `Could not read saved dashboard settings: ${error.message}`;
    return fallback;
  }
}

function loadBaselineProfile() {
  const profile = loadStoredJson(BASELINE_STORAGE_KEY, null);
  return profile && (
    (Array.isArray(profile.mean) && Array.isArray(profile.standard_deviation)) ||
    (profile.by_node && typeof profile.by_node === "object" && !Array.isArray(profile.by_node))
  )
    ? profile
    : null;
}

function loadMacAliases() {
  const aliases = loadStoredJson(MAC_ALIASES_STORAGE_KEY, {});
  return aliases && typeof aliases === "object" && !Array.isArray(aliases)
    ? aliases
    : {};
}

function saveStoredJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    errorLabel.textContent = `Could not save dashboard settings: ${error.message}`;
    throw error;
  }
}

function delay(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

async function requestJson(url, options = {}, retries = 0) {
  let lastError;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 3000);
    try {
      const response = await fetch(url, {
        cache: "no-store",
        ...options,
        signal: controller.signal,
      });
      let payload;
      try {
        payload = await response.json();
      } catch (error) {
        throw new Error(`API returned invalid JSON: ${error.message}`);
      }
      if (!response.ok) {
        const apiError = new Error(payload.error || `HTTP ${response.status}`);
        apiError.status = response.status;
        throw apiError;
      }
      return payload;
    } catch (error) {
      lastError = controller.signal.aborted
        ? new Error("Request timed out after 3 seconds")
        : error;
      if (lastError.status && lastError.status < 500 && lastError.status !== 429) {
        throw lastError;
      }
    } finally {
      window.clearTimeout(timeout);
    }
    if (attempt < retries) await delay(250 * (2 ** attempt));
  }
  throw lastError;
}

function describeApiFailure(error) {
  if (!navigator.onLine) {
    return "This device reports no network connection.";
  }
  if (error.status) {
    return `The API responded with HTTP ${error.status}: ${error.message}`;
  }
  if (location.protocol !== "https:") {
    return "The dashboard is not using HTTPS. Open it through the hub's trusted local HTTPS address.";
  }
  return "The API request failed. The browser does not expose whether this is a refused connection, TLS trust failure, or browser policy block; inspect the browser console and run the curl check.";
}

async function testApiEndpoint() {
  diagnosticsApi.textContent = "Testing...";
  diagnosticsTls.textContent = "Testing...";
  diagnosticsStore.textContent = "Testing...";
  diagnosticsMessage.textContent = "";
  try {
    const health = await requestJson("/api/health", {}, 0);
    diagnosticsApi.textContent = "Reachable";
    diagnosticsTls.textContent = location.protocol === "https:"
      ? "Browser accepted HTTPS certificate"
      : "Not using HTTPS";
    diagnosticsStream.textContent = "REST polling active; WebSocket is not configured";
    diagnosticsStore.textContent = health.retention_store
      ? `${health.retention_store.storage}; ${health.retention_store.frames_retained} retained`
      : "Health endpoint did not report store details";
    diagnosticsMessage.textContent = health.frames_total === 0
      ? "API is healthy, but no telemetry frames have been received yet."
      : `${health.frames_total} telemetry frames received.`;
    await loadServerAliases();
  } catch (error) {
    diagnosticsApi.textContent = navigator.onLine ? "Request failed" : "Device offline";
    diagnosticsTls.textContent = location.protocol === "https:"
      ? "Current handshake could not be verified"
      : "HTTPS is not in use";
    diagnosticsStore.textContent = "Unavailable until API responds";
    diagnosticsMessage.textContent = describeApiFailure(error);
  }
}

function setConnection(status, message) {
  statusDot.classList.toggle("live", status === "live");
  statusDot.classList.toggle("error", status === "error");
  connectionStatus.textContent =
    status === "replay" ? "Offline replay" :
    status === "live" ? "Receiving data" :
    status === "error" ? "Dashboard unavailable" : "Waiting for telemetry";
  lastSeen.textContent = message;
}

function drawEventMarkers(ctx, frames, left, top, width, height, orientation) {
  if (!frames.length) return;
  const frameTimes = frames.map((frame) =>
    Date.parse(frame.received_at || frame.timestamp || ""),
  );
  const validTimes = frameTimes.filter(Number.isFinite);
  if (!validTimes.length) return;
  const firstTime = Math.min(...validTimes);
  const lastTime = Math.max(...validTimes);
  const duration = Math.max(1, lastTime - firstTime);
  signalEvents.forEach((event) => {
    const time = Date.parse(event.timestamp);
    if (!Number.isFinite(time) || time < firstTime || time > lastTime) return;
    const fraction = (time - firstTime) / duration;
    const color = event.type === "anomaly" ? "#ff8c70" :
      event.type === "receiver-drop" ? "#f5cf73" : "#79b8ff";
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = event.timestamp === selectedEventTime ? 2 : 1;
    ctx.setLineDash(event.timestamp === selectedEventTime ? [] : [3, 3]);
    ctx.beginPath();
    if (orientation === "waterfall") {
      const y = top + fraction * height;
      ctx.moveTo(left, y);
      ctx.lineTo(left + width, y);
    } else {
      const x = left + fraction * width;
      ctx.moveTo(x, top);
      ctx.lineTo(x, top + height);
    }
    ctx.stroke();
    ctx.restore();
  });
}

function drawChart(canvas, draw) {
  const bounds = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(bounds.width * ratio));
  canvas.height = Math.max(1, Math.floor(bounds.height * ratio));
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  draw(context, bounds.width, bounds.height);
}

function drawTrend(frames) {
  const canvas = document.querySelector("#trend-chart");
  drawChart(canvas, (ctx, width, height) => {
    ctx.clearRect(0, 0, width, height);
    const left = 42, right = 42, top = 14, bottom = 25;
    const plotWidth = Math.max(1, width - left - right);
    const plotHeight = Math.max(1, height - top - bottom);
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.strokeStyle = "#2a3c47";
    ctx.fillStyle = "#9aabb4";
    ctx.lineWidth = 1;

    for (let step = 0; step <= 4; step++) {
      const y = top + (plotHeight * step) / 4;
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(width - right, y);
      ctx.stroke();
      ctx.fillText(String(-step * 25), 3, y + 4);
    }

    if (frames.length < 2) {
      ctx.fillText("Waiting for more frames", left + 10, top + plotHeight / 2);
      return;
    }

    const maxVariance = Math.max(1, ...frames.map((frame) => frame.variance));
    const drawSeries = (color, valueAt) => {
      ctx.beginPath();
      frames.forEach((frame, index) => {
        const x = left + (plotWidth * index) / (frames.length - 1);
        const y = top + valueAt(frame) * plotHeight;
        if (index === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.stroke();
    };

    drawSeries("#79b8ff", (frame) => Math.max(0, Math.min(1, (0 - frame.rssi) / 100)));
    drawSeries("#ffba78", (frame) => 1 - Math.min(1, frame.variance / maxVariance));
    drawEventMarkers(ctx, frames, left, top, plotWidth, plotHeight, "trend");
    ctx.fillStyle = "#9aabb4";
    ctx.fillText("oldest", left, height - 5);
    ctx.textAlign = "right";
    ctx.fillText("now", width - right, height - 5);
    ctx.textAlign = "left";
    ctx.fillText(`variance max ${maxVariance.toFixed(1)}`, width - right - 112, 11);
  });
}

function drawSpectrum(values) {
  const canvas = document.querySelector("#spectrum-chart");
  drawChart(canvas, (ctx, width, height) => {
    ctx.clearRect(0, 0, width, height);
    const left = 8, right = 8, top = 10, bottom = 24;
    const plotWidth = Math.max(1, width - left - right);
    const plotHeight = Math.max(1, height - top - bottom);
    ctx.strokeStyle = "#2a3c47";
    ctx.beginPath();
    ctx.moveTo(left, top + plotHeight);
    ctx.lineTo(width - right, top + plotHeight);
    ctx.stroke();

    if (!values.length) {
      ctx.fillStyle = "#9aabb4";
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.fillText("Waiting for CSI samples", left + 8, top + plotHeight / 2);
      return;
    }

    const maxValue = Math.max(1, ...values);
    const gap = Math.max(1, plotWidth / values.length * 0.18);
    const barWidth = Math.max(1, (plotWidth - gap * values.length) / values.length);
    ctx.fillStyle = "#65aefc";
    values.forEach((value, index) => {
      const barHeight = (value / maxValue) * plotHeight;
      const x = left + index * (barWidth + gap);
      ctx.fillRect(x, top + plotHeight - barHeight, barWidth, barHeight);
    });
    ctx.fillStyle = "#9aabb4";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillText("subcarrier index", left, height - 5);
  });
}

function drawWaterfall(frames) {
  const canvas = document.querySelector("#waterfall-chart");
  const status = document.querySelector("#waterfall-status");
  status.textContent = frames.length
    ? `${frames.length} recent frames · newest at bottom`
    : "Waiting for samples";

  drawChart(canvas, (ctx, width, height) => {
    ctx.clearRect(0, 0, width, height);
    const left = 42, right = 8, top = 10, bottom = 24;
    const plotWidth = Math.max(1, width - left - right);
    const plotHeight = Math.max(1, height - top - bottom);
    if (!frames.length) {
      ctx.fillStyle = "#9aabb4";
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.fillText("Waiting for CSI history", left + 8, top + plotHeight / 2);
      return;
    }

    const bins = frames.reduce(
      (maximum, frame) =>
        Math.max(
          maximum,
          Array.isArray(frame.subcarriers) ? frame.subcarriers.length : 0,
        ),
      0,
    );
    if (!bins) {
      ctx.fillStyle = "#9aabb4";
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.fillText("No CSI subcarriers in received frames", left + 8, top + plotHeight / 2);
      return;
    }
    let maxValue = 1;
    frames.forEach((frame) => {
      frame.subcarriers.forEach((value) => {
        maxValue = Math.max(maxValue, value);
      });
    });

    const rowHeight = plotHeight / frames.length;
    const binWidth = plotWidth / bins;
    frames.forEach((frame, rowIndex) => {
      const y = top + rowIndex * rowHeight;
      frame.subcarriers.forEach((value, binIndex) => {
        const intensity = Math.sqrt(value / maxValue);
        const red = Math.round(8 + intensity * 65);
        const green = Math.round(20 + intensity * 135);
        const blue = Math.round(42 + intensity * 205);
        ctx.fillStyle = `rgb(${red}, ${green}, ${blue})`;
        ctx.fillRect(
          left + binIndex * binWidth,
          y,
          Math.ceil(binWidth),
          Math.ceil(rowHeight),
        );
      });
    });

    drawEventMarkers(ctx, frames, left, top, plotWidth, plotHeight, "waterfall");
    ctx.fillStyle = "#9aabb4";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillText("earlier", 2, top + 10);
    ctx.fillText("now", 12, top + plotHeight - 3);
    ctx.textAlign = "right";
    ctx.fillText("subcarrier index", width - right, height - 5);
    ctx.textAlign = "left";
  });
}

const RADAR_WINDOW_MS = 30000;
const radarSourceColors = new Map();

function radarSourceColor(mac) {
  if (radarSourceColors.has(mac)) return radarSourceColors.get(mac);
  let hash = 0;
  for (const character of mac) hash = ((hash * 31) + character.charCodeAt(0)) >>> 0;
  let hue = hash % 360;
  const used = new Set(radarSourceColors.values());
  for (let attempt = 0; attempt < 360 && used.has(`hsl(${hue} 85% 65%)`); attempt++) {
    hue = (hue + 137) % 360;
  }
  const color = `hsl(${hue} 85% 65%)`;
  radarSourceColors.set(mac, color);
  return color;
}

function drawActivityRadar(state) {
  const canvas = document.querySelector("#activity-radar");
  const status = document.querySelector("#radar-status");
  const legend = document.querySelector("#radar-sources");
  const samples = (state?.trend || []).filter((frame) =>
    frame.rx_node_id && frame.tx_mac && Number.isFinite(frame.variance) &&
    Number.isFinite(Date.parse(frame.received_at)),
  );
  const latestTime = samples.reduce(
    (latest, frame) => Math.max(latest, Date.parse(frame.received_at)), 0,
  );
  const now = replayMode ? latestTime : Date.now();
  const recent = samples
    .map((frame) => ({ ...frame, age: Math.max(0, now - Date.parse(frame.received_at)) }))
    .filter((frame) => frame.age < RADAR_WINDOW_MS)
    .sort((a, b) => b.age - a.age);
  const receivers = [...new Set(recent.map((frame) => frame.rx_node_id))].sort();
  const sources = new Map();
  recent.forEach((frame) => sources.set(String(frame.tx_mac).toUpperCase(), frame));
  for (const mac of radarSourceColors.keys()) {
    if (!sources.has(mac)) radarSourceColors.delete(mac);
  }

  status.textContent = recent.length
    ? `${replayMode ? "Recorded" : "Recent"} · ${receivers.length} receiver${receivers.length === 1 ? "" : "s"}`
    : "No recent measurements";
  legend.replaceChildren();
  if (!sources.size) {
    const empty = document.createElement("li");
    empty.className = "radar-empty";
    empty.textContent = "No recent transmitter measurements";
    legend.append(empty);
  }
  [...sources.keys()].sort().forEach((mac) => {
    const item = document.createElement("li");
    const dot = document.createElement("i");
    dot.style.backgroundColor = radarSourceColor(mac);
    const label = document.createElement("span");
    label.textContent = macAliases[mac] ? `${macAliases[mac]} (${mac})` : mac;
    item.append(dot, label);
    legend.append(item);
  });

  drawChart(canvas, (ctx, width, height) => {
    ctx.clearRect(0, 0, width, height);
    const left = Math.min(115, width * .27);
    const right = width - 18;
    const top = 32;
    const bottom = height - 38;
    const depthX = Math.min((right - left) * .22, 100);
    const depthY = Math.min((bottom - top) * .30, 95);
    const plotWidth = Math.max(1, right - left - depthX);
    const elevation = Math.max(1, (bottom - top - depthY) * .7);
    const maxVariance = Math.max(1, ...recent.map((frame) => frame.variance));
    const point = (age, lane, variance = 0) => {
      const depth = receivers.length > 1 ? lane / (receivers.length - 1) : .5;
      return {
        x: left + (1 - age / RADAR_WINDOW_MS) * plotWidth + depth * depthX,
        y: bottom - depth * depthY - Math.max(0, variance) / maxVariance * elevation,
      };
    };

    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillStyle = "#87a7b6";
    ctx.fillText(`VARIATION ↑  ${maxVariance.toFixed(1)} max`, 12, 16);
    if (!recent.length) {
      ctx.textAlign = "center";
      ctx.fillStyle = "#b0c8d3";
      ctx.fillText("Waiting for recent CSI measurements", width / 2, height / 2);
      ctx.textAlign = "left";
      return;
    }

    ctx.lineWidth = 1;
    receivers.forEach((receiver, lane) => {
      const start = point(RADAR_WINDOW_MS, lane);
      const end = point(0, lane);
      ctx.strokeStyle = "rgba(110, 178, 195, .25)";
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();
      ctx.fillStyle = "#a9c1cb";
      ctx.textAlign = "right";
      ctx.fillText(receiver.length > 15 ? `${receiver.slice(0, 14)}…` : receiver,
        start.x - 7, start.y + 4);
    });
    for (let seconds = 0; seconds <= 30; seconds += 5) {
      const start = point(seconds * 1000, 0);
      const end = point(seconds * 1000, receivers.length - 1);
      ctx.strokeStyle = "rgba(110, 178, 195, .15)";
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();
    }

    const previous = new Map();
    recent.forEach((frame) => {
      const mac = String(frame.tx_mac).toUpperCase();
      const lane = receivers.indexOf(frame.rx_node_id);
      const current = point(frame.age, lane, frame.variance);
      const floor = point(frame.age, lane);
      const key = `${frame.rx_node_id}:${mac}`;
      const prior = previous.get(key);
      const color = radarSourceColor(mac);
      ctx.globalAlpha = Math.max(.08, 1 - frame.age / RADAR_WINDOW_MS);
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(floor.x, floor.y);
      ctx.lineTo(current.x, current.y);
      ctx.stroke();
      if (prior && prior.age - frame.age <= 5000) {
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(prior.x, prior.y);
        ctx.lineTo(current.x, current.y);
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(current.x, current.y, 3, 0, Math.PI * 2);
      ctx.fill();
      previous.set(key, { ...current, age: frame.age });
    });
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#87a7b6";
    ctx.textAlign = "left";
    ctx.fillText("30s AGO", left, height - 8);
    ctx.textAlign = "right";
    ctx.fillText(replayMode ? "LATEST RECORDED" : "NOW", right, height - 8);
    ctx.textAlign = "left";
  });
}

function drawSignalMap(frames, receiverId) {
  const canvas = document.querySelector("#signal-map");
  const status = document.querySelector("#signal-map-status");
  status.textContent = frames.length
    ? `${frames.length} frames · ${receiverId || "receiver"}`
    : "Waiting for samples";

  drawChart(canvas, (ctx, width, height) => {
    ctx.clearRect(0, 0, width, height);
    const top = 14, bottom = 32;
    const plotHeight = Math.max(1, height - top - bottom);
    const centerX = width / 2;
    const baseY = top + plotHeight * 0.34;
    const halfWidth = Math.max(1, width * 0.36);
    const depth = plotHeight * 0.15;
    const elevation = plotHeight * 0.46;

    if (frames.length < 2) {
      ctx.fillStyle = "#9aabb4";
      ctx.font = "12px Segoe UI, sans-serif";
      ctx.fillText("Waiting for more CSI frames", 16, top + plotHeight / 2);
      return;
    }

    const bins = frames.reduce(
      (minimum, frame) => Math.min(minimum, frame.subcarriers.length),
      Infinity,
    );
    const rows = Math.min(24, frames.length);
    const columns = Math.min(48, bins);
    const sample = Array.from({ length: rows }, (_, row) =>
      Array.from({ length: columns }, (_, column) => {
        const frameIndex = Math.round(
          (row * (frames.length - 1)) / Math.max(1, rows - 1),
        );
        const binIndex = Math.round(
          (column * (bins - 1)) / Math.max(1, columns - 1),
        );
        return frames[frameIndex].subcarriers[binIndex];
      }),
    );
    let maxValue = 1;
    sample.forEach((row) => row.forEach((value) => {
      maxValue = Math.max(maxValue, value);
    }));

    const project = (column, row, intensity) => {
      const x = column / Math.max(1, columns - 1);
      const y = row / Math.max(1, rows - 1);
      return {
        x: centerX + (x - y) * halfWidth,
        y: baseY + (x + y) * depth - intensity * elevation,
      };
    };

    const floor = [
      project(0, 0, 0),
      project(columns - 1, 0, 0),
      project(columns - 1, rows - 1, 0),
      project(0, rows - 1, 0),
    ];
    ctx.beginPath();
    ctx.moveTo(floor[0].x, floor[0].y);
    floor.slice(1).forEach((point) => ctx.lineTo(point.x, point.y));
    ctx.closePath();
    ctx.fillStyle = "rgba(31, 74, 108, .22)";
    ctx.fill();

    ctx.strokeStyle = "rgba(98, 182, 255, .2)";
    ctx.lineWidth = 1;
    for (let step = 0; step <= 6; step++) {
      const row = ((rows - 1) * step) / 6;
      const start = project(0, row, 0);
      const end = project(columns - 1, row, 0);
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();
    }
    for (let step = 0; step <= 8; step++) {
      const column = ((columns - 1) * step) / 8;
      const start = project(column, 0, 0);
      const end = project(column, rows - 1, 0);
      ctx.beginPath();
      ctx.moveTo(start.x, start.y);
      ctx.lineTo(end.x, end.y);
      ctx.stroke();
    }

    for (let row = 0; row < rows - 1; row++) {
      for (let column = 0; column < columns - 1; column++) {
        const values = [
          sample[row][column],
          sample[row][column + 1],
          sample[row + 1][column + 1],
          sample[row + 1][column],
        ];
        const points = [
          project(column, row, Math.sqrt(values[0] / maxValue)),
          project(column + 1, row, Math.sqrt(values[1] / maxValue)),
          project(column + 1, row + 1, Math.sqrt(values[2] / maxValue)),
          project(column, row + 1, Math.sqrt(values[3] / maxValue)),
        ];
        const intensity = Math.sqrt(
          values.reduce((sum, value) => sum + value, 0) / (values.length * maxValue),
        );
        ctx.beginPath();
        ctx.moveTo(points[0].x, points[0].y);
        points.slice(1).forEach((point) => ctx.lineTo(point.x, point.y));
        ctx.closePath();
        const red = Math.round(8 + intensity * 65);
        const green = Math.round(20 + intensity * 135);
        const blue = Math.round(42 + intensity * 205);
        ctx.fillStyle = `rgb(${red}, ${green}, ${blue})`;
        ctx.fill();
        ctx.strokeStyle = "rgba(8, 24, 38, .32)";
        ctx.stroke();
      }
    }

    ctx.fillStyle = "#9aabb4";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillText("OLDER", 4, height - 8);
    ctx.fillText("NOW", width / 2 - 16, height - 8);
    ctx.textAlign = "right";
    ctx.fillText("SUBCARRIER INDEX →", width - 4, height - 8);
    ctx.textAlign = "left";
    ctx.fillText("AMPLITUDE ↑", 4, top + 8);
  });
}

function addCell(row, value, className = "") {
  const cell = document.createElement("td");
  cell.textContent = value;
  if (className) cell.className = className;
  row.append(cell);
}

function renderNodes(nodes) {
  const body = document.querySelector("#nodes-body");
  body.replaceChildren();
  if (!nodes.length) {
    const row = body.insertRow();
    addCell(row, "Waiting for telemetry from a receiver", "empty");
    row.firstChild.colSpan = 4;
    return;
  }
  nodes.forEach((node) => {
    const row = body.insertRow();
    addCell(row, node.rx_node_id);
    const statusCell = row.insertCell();
    statusCell.className = `node-status${node.online ? " online" : ""}`;
    statusCell.textContent = node.online ? "Online" : "Waiting";
    addCell(row, `${node.rssi} dBm`);
    addCell(row, String(node.frames_buffered));
  });
}

function isHostDashboard() {
  return window.location.hostname === "127.0.0.1" ||
    window.location.hostname === "localhost";
}

async function nodeRequestApi(url, options) {
  return requestJson(url, options || {}, 0);
}

function showNodeToken(requestId, nodeId, token) {
  issuedNodeToken.value = token;
  issuedNodeTokenNote.textContent =
    `Credential for ${nodeId}. Install it only in this compatible node's private configuration.`;
  issuedNodeTokenStatus.textContent =
    "This credential is stored on the host. Copy it to the node owner over a trusted channel.";
  issuedNodeTokenPanel.dataset.requestId = requestId;
  issuedNodeTokenPanel.hidden = false;
  issuedNodeTokenPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function loadNodeToken(requestId, nodeId) {
  try {
    const result = await nodeRequestApi(
      `/api/node-requests/${encodeURIComponent(requestId)}/token`,
    );
    showNodeToken(requestId, nodeId, result.token);
  } catch (error) {
    nodeApprovalNote.textContent = `Could not load the approved credential: ${error.message}`;
  }
}

async function reviewNodeRequest(request, action) {
  try {
    const result = await nodeRequestApi(
      `/api/node-requests/${encodeURIComponent(request.request_id)}/${action}`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
    );
    if (action === "approve") {
      showNodeToken(request.request_id, request.node_id, result.token);
    }
    await refreshNodeRequests();
  } catch (error) {
    nodeApprovalNote.textContent = `Could not ${action} request: ${error.message}`;
  }
}

function renderNodeRequests(requests) {
  nodeRequestsList.replaceChildren();
  if (!requests.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No node access requests.";
    nodeRequestsList.append(empty);
    return;
  }
  requests.forEach((request) => {
    const item = document.createElement("article");
    item.className = "node-request-item";
    const heading = document.createElement("strong");
    heading.textContent = request.display_name || request.node_id;
    const details = document.createElement("p");
    details.textContent =
      `ID: ${request.node_id} · ${request.status} · ${formatTime(request.created_at)}`;
    item.append(heading, details);

    const actions = document.createElement("div");
    actions.className = "node-request-actions";
    if (request.status === "pending") {
      const approve = document.createElement("button");
      approve.className = "grant-node";
      approve.type = "button";
      approve.textContent = "Grant";
      approve.addEventListener("click", () => reviewNodeRequest(request, "approve"));
      const deny = document.createElement("button");
      deny.className = "deny-node";
      deny.type = "button";
      deny.textContent = "Deny";
      deny.addEventListener("click", () => reviewNodeRequest(request, "deny"));
      actions.append(approve, deny);
    } else if (request.status === "approved") {
      const showToken = document.createElement("button");
      showToken.type = "button";
      showToken.textContent = "Show token";
      showToken.addEventListener("click", () =>
        loadNodeToken(request.request_id, request.node_id));
      actions.append(showToken);
    }
    if (actions.childElementCount) item.append(actions);
    nodeRequestsList.append(item);
  });
}

async function refreshNodeRequests() {
  try {
    const result = await nodeRequestApi("/api/node-requests");
    nodeApprovalNote.textContent =
      "Grant only devices whose owner requested access. Approval is limited to this host computer.";
    renderNodeRequests(result.requests);
  } catch (error) {
    nodeApprovalNote.textContent = `Could not load node requests: ${error.message}`;
  }
}

function renderFirmwareUpdates(updates) {
  firmwareUpdateQueue.replaceChildren();
  if (!updates.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "No firmware updates are queued.";
    firmwareUpdateQueue.append(empty);
    return;
  }
  updates.forEach((update) => {
    const item = document.createElement("article");
    item.className = "node-request-item";
    const heading = document.createElement("strong");
    heading.textContent = `${update.node_id}: ${update.version}`;
    const details = document.createElement("p");
    details.textContent =
      `Waiting for node check-in · ${update.size} bytes · SHA-256 ${update.sha256.slice(0, 12)}…`;
    item.append(heading, details);
    firmwareUpdateQueue.append(item);
  });
}

async function refreshFirmwareUpdates() {
  if (!isHostDashboard()) return;
  try {
    const result = await requestJson("/api/firmware/updates", {}, 0);
    renderFirmwareUpdates(result.updates || []);
  } catch (error) {
    firmwareUpdateStatus.textContent =
      `Could not load queued firmware updates: ${error.message}`;
  }
}

async function loadServerAliases() {
  try {
    const result = await requestJson("/api/mac-aliases", {}, 0);
    const serverAliases = result.aliases || {};
    const localAliases = macAliases;
    macAliases = { ...serverAliases, ...localAliases };
    saveStoredJson(MAC_ALIASES_STORAGE_KEY, macAliases);
    const unsynced = Object.entries(localAliases).filter(
      ([mac]) => !Object.prototype.hasOwnProperty.call(serverAliases, mac),
    );
    for (const [mac, alias] of unsynced) {
      await requestJson(
        "/api/mac-aliases",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mac, alias }),
        },
        0,
      );
    }
    if (lastState) renderSources(lastState.observed_sources || []);
  } catch (error) {
    errorLabel.textContent = `MAC aliases could not be synced: ${error.message}`;
  }
}

async function saveMacAlias(mac, input, button) {
  const alias = input.value.trim();
  button.disabled = true;
  macAliases = { ...macAliases };
  if (alias) macAliases[mac] = alias;
  else delete macAliases[mac];
  let savedLocally = false;
  try {
    saveStoredJson(MAC_ALIASES_STORAGE_KEY, macAliases);
    savedLocally = true;
    if (lastState) renderSources(lastState.observed_sources || []);
    await requestJson(
      "/api/mac-aliases",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mac, alias }),
      },
      0,
    );
    diagnosticsMessage.textContent = `Alias for ${mac} synced to the hub.`;
  } catch (error) {
    errorLabel.textContent = savedLocally
      ? `Alias saved locally but not synced: ${error.message}`
      : `Alias could not be saved locally: ${error.message}`;
  } finally {
    button.disabled = false;
  }
}

function isRandomizedMac(mac) {
  const firstOctet = String(mac || "").split(":")[0] || "";
  return /^[0-9A-Fa-f][26AaEe]$/.test(firstOctet);
}

function renderSources(sources) {
  const body = document.querySelector("#sources-body");
  const count = document.querySelector("#source-count");
  body.replaceChildren();
  const visibleSources = hideRandomizedMacs.checked
    ? sources.filter((source) => !isRandomizedMac(source.tx_mac))
    : sources;
  count.textContent = `${visibleSources.length} observed source${visibleSources.length === 1 ? "" : "s"}`;
  if (discoveryMode.value !== "observe" || !visibleSources.length) {
    const row = body.insertRow();
    addCell(
      row,
      discoveryMode.value === "observe"
        ? sources.length && hideRandomizedMacs.checked
          ? "All observed transmitters are currently filtered"
          : "Waiting for ambient Wi-Fi traffic"
        : "Choose “Show observed Wi-Fi transmitters” to view passive observations",
      "empty",
    );
    row.firstChild.colSpan = 4;
    return;
  }
  visibleSources.forEach((source) => {
    const row = body.insertRow();
    const aliasCell = row.insertCell();
    const aliasEditor = document.createElement("div");
    aliasEditor.className = "source-alias";
    const aliasInput = document.createElement("input");
    const mac = String(source.tx_mac || "").toUpperCase();
    aliasInput.maxLength = 64;
    aliasInput.value = macAliases[mac] || "";
    aliasInput.placeholder = source.tx_name || mac;
    aliasInput.setAttribute("aria-label", `Alias for ${mac}`);
    const saveButton = document.createElement("button");
    saveButton.type = "button";
    saveButton.className = "approve-button";
    saveButton.textContent = "Save";
    saveButton.addEventListener("click", () =>
      saveMacAlias(mac, aliasInput, saveButton),
    );
    aliasEditor.append(aliasInput, saveButton);
    aliasCell.append(aliasEditor);
    const insightCell = row.insertCell();
    insightCell.className = `node-status${source.status === "change" ? " error" : ""}`;
    insightCell.textContent =
      source.status === "learning" ? "Learning baseline" :
      source.status === "change" ? "Change detected" : "Typical";
    addCell(row, `${source.rssi} dBm`);
    addCell(row, String(source.frames_observed));
  });
}

function renderFrames(frames) {
  const body = document.querySelector("#frames-body");
  body.replaceChildren();
  if (!frames.length) {
    const row = body.insertRow();
    addCell(row, "Waiting for CSI frames", "empty");
    row.firstChild.colSpan = 5;
    return;
  }
  [...frames].reverse().slice(0, 10).forEach((frame) => {
    const row = body.insertRow();
    addCell(row, formatTime(frame.received_at));
    addCell(row, frame.rx_node_id);
    addCell(row, frame.tx_mac);
    addCell(row, `${frame.rssi} dBm`);
    addCell(row, frame.variance.toFixed(2));
  });
}

function renderCaptureStats(stats) {
  const body = document.querySelector("#capture-stats-body");
  const note = document.querySelector("#capture-stats-note");
  body.replaceChildren();
  if (!stats.length) {
    note.textContent =
      "This receiver firmware has not reported capture counters; no values are estimated.";
    const row = body.insertRow();
    addCell(row, "Waiting for measured receiver counters", "empty");
    row.firstChild.colSpan = 9;
    return;
  }
  note.textContent = "Counters are cumulative for the receiver's current boot.";
  const displayCounter = (value) =>
    Number.isInteger(value) ? value.toLocaleString() : "Not reported";
  stats.forEach((item) => {
    const row = body.insertRow();
    addCell(row,
      item.firmware_version
        ? `${item.node_id}<br><span class="muted">${item.firmware_version}</span>`
        : item.node_id
    );
    addCell(row, displayCounter(item.callbacks));
    addCell(row, displayCounter(item.queue_drops));
    addCell(row, displayCounter(item.rate_limited));
    addCell(row, displayCounter(item.http_failures));
    addCell(row, displayCounter(item.espnow_queue_drops));
    addCell(row,
      item.free_heap == null
        ? "Not reported"
        : `${Math.round(item.free_heap / 1024).toLocaleString()} KiB`
    );
    addCell(row,
      item.free_internal_heap == null
        ? "Not reported"
        : `${Math.round(item.free_internal_heap / 1024).toLocaleString()} KiB`
    );
    addCell(row, item.server_accepted.toLocaleString());
  });
}

function renderSensorReadings(readings) {
  const body = document.querySelector("#sensor-readings-body");
  const count = document.querySelector("#sensor-reading-count");
  body.replaceChildren();
  count.textContent = `${readings.length} reported`;
  if (!readings.length) {
    const row = body.insertRow();
    addCell(row, "No paired sensor readings reported", "empty");
    row.firstChild.colSpan = 6;
    return;
  }
  [...readings].reverse().slice(0, 40).forEach((reading) => {
    const row = body.insertRow();
    addCell(row, reading.node_id);
    addCell(row, reading.source_mac);
    addCell(row, reading.sensor_type);
    addCell(
      row,
      `${(reading.value_milli / 1000).toLocaleString(undefined, {
        maximumFractionDigits: 3,
      })} ${reading.unit}`,
    );
    addCell(row, String(reading.sequence));
    addCell(row, formatTime(reading.received_at));
  });
}

function renderDiscoveredDevices(devices, bodySelector, countSelector, emptyMessage) {
  const body = document.querySelector(bodySelector);
  const count = document.querySelector(countSelector);
  body.replaceChildren();
  
  if (!devices.length) {
    count.textContent = "0 reported";
    const row = body.insertRow();
    addCell(row, emptyMessage, "empty");
    row.firstChild.colSpan = 3;
    return;
  }
  
  const isBleDevices = bodySelector.includes("ble");
  
  if (isBleDevices) {
    const threshold = Number.isFinite(Number(bleRssiThreshold?.value))
      ? Number(bleRssiThreshold.value)
      : -85;
    devices = devices.filter((device) =>
      typeof device.rssi !== "number" || device.rssi >= threshold
    );
    if (hideRandomizedMacs.checked) {
      devices = devices.filter((device) => !isRandomizedMac(device.address));
    }
    if (!devices.length) {
      count.textContent = "0 reported";
      const row = body.insertRow();
      addCell(row, "No BLE devices meet the RSSI/filter settings", "empty");
      row.firstChild.colSpan = 3;
      return;
    }
    const grouped = new Map();
    devices.forEach((device) => {
      const key = (device.name || device.address).toUpperCase();
      if (!grouped.has(key)) {
        grouped.set(key, {
          name: device.name || device.address,
          address: device.address,
          rssi_values: [device.rssi],
          count: 1,
          last_seen: device.last_seen || new Date().toISOString(),
        });
      } else {
        const entry = grouped.get(key);
        entry.rssi_values.push(device.rssi);
        entry.count += 1;
        entry.last_seen = device.last_seen || new Date().toISOString();
      }
    });
    
    count.textContent = `${grouped.size} unique`;
    
    grouped.forEach((entry) => {
      const row = body.insertRow();
      addCell(row, entry.name);
      
      const min_rssi = Math.min(...entry.rssi_values);
      const max_rssi = Math.max(...entry.rssi_values);
      const latest_rssi = entry.rssi_values[entry.rssi_values.length - 1];
      
      const rssi_display = entry.count > 1 
        ? `${latest_rssi} dBm (min: ${min_rssi}, max: ${max_rssi})`
        : `${latest_rssi} dBm`;
      addCell(row, rssi_display);
      
      const age = new Date() - new Date(entry.last_seen);
      const age_seconds = Math.round(age / 1000);
      const age_text = age_seconds < 60 ? `now` : `${Math.round(age_seconds / 60)}m ago`;
      addCell(row, `${entry.count} seen · ${age_text}`);
    });
  } else {
    count.textContent = `${devices.length} reported`;
    devices.forEach((device) => {
      const row = body.insertRow();
      addCell(row, device.name || device.address);
      addCell(row, `${device.rssi} dBm`);
      addCell(row, device.node_id);
    });
  }
}

function addSignalEvent(type, description, timestamp, key = "") {
  const eventTime = timestamp || new Date().toISOString();
  const recentDuplicate = signalEvents.some((event) =>
    event.type === type &&
    event.key === key &&
    Math.abs(Date.parse(event.timestamp) - Date.parse(eventTime)) < 10000,
  );
  if (recentDuplicate) return;
  signalEvents.unshift({ type, description, timestamp: eventTime, key });
  signalEvents = signalEvents.slice(0, MAX_LOCAL_EVENTS);
  renderEventLog();
}

function renderEventLog() {
  eventLog.replaceChildren();
  eventCount.textContent = `${signalEvents.length} event${signalEvents.length === 1 ? "" : "s"}`;
  if (!signalEvents.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "No signal events recorded yet.";
    eventLog.append(empty);
    return;
  }
  signalEvents.forEach((event) => {
    const item = document.createElement("li");
    const timestamp = document.createElement("time");
    timestamp.dateTime = event.timestamp;
    timestamp.textContent = formatTime(event.timestamp);
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = event.description;
    button.addEventListener("click", () => {
      selectedEventTime = event.timestamp;
      if (lastState) {
        drawTrend(lastState.trend || []);
        drawWaterfall(lastState.waterfall || []);
      }
    });
    item.append(timestamp, button);
    eventLog.append(item);
  });
}

function resetEventSession() {
  signalEvents = [];
  selectedEventTime = null;
  previousSourceMacs = null;
  previousNodeOnline = new Map();
  renderEventLog();
}

function trackSignalEvents(state) {
  const receivedAt = state.last_received_at || new Date().toISOString();
  const sources = state.observed_sources || [];
  const currentMacs = new Set(sources.map((source) => String(source.tx_mac || "").toUpperCase()));
  if (previousSourceMacs) {
    currentMacs.forEach((mac) => {
      if (mac && !previousSourceMacs.has(mac)) {
        addSignalEvent("new-mac", `New transmitter ${mac}`, receivedAt, mac);
      }
    });
  }
  previousSourceMacs = currentMacs;

  const currentNodeOnline = new Map(
    (state.nodes || []).map((node) => [node.rx_node_id, Boolean(node.online)]),
  );
  previousNodeOnline.forEach((wasOnline, nodeId) => {
    if (wasOnline && currentNodeOnline.get(nodeId) === false) {
      addSignalEvent("receiver-drop", `Receiver ${nodeId} went offline`, receivedAt, nodeId);
    }
  });
  previousNodeOnline = currentNodeOnline;

  const latest = state.latest;
  if (latest && isSignalAnomaly(latest)) {
    addSignalEvent(
      "anomaly",
      `Motion/anomaly detected · variance ${Number(latest.variance).toFixed(2)}`,
      latest.received_at || receivedAt,
      latest.rx_node_id || "",
    );
  }
}

function isSignalAnomaly(frame) {
  if (!baselineProfile) return false;
  const nodeProfile = baselineProfile.by_node &&
    baselineProfile.by_node[frame.rx_node_id];
  const profile = nodeProfile ||
    (Array.isArray(baselineProfile.mean) ? baselineProfile : null);
  if (!profile) return false;
  const varianceThreshold = profile.variance_mean +
    3 * profile.variance_standard_deviation;
  if (Number.isFinite(frame.variance) && frame.variance > varianceThreshold) return true;
  if (!Array.isArray(frame.subcarriers)) return false;
  return frame.subcarriers.some((value, index) => {
    if (!Number.isFinite(value) || index >= profile.mean.length) return false;
    const sigma = profile.standard_deviation[index] || 0;
    return Math.abs(value - profile.mean[index]) > 3 * Math.max(sigma, 1e-6);
  });
}

function collectCalibrationFrame(frame) {
  if (!calibrationSession || !Array.isArray(frame.subcarriers)) return;
  const key = `${frame.rx_node_id || ""}:${frame.timestamp_us || frame.received_at || ""}`;
  if (calibrationSession.seen.has(key)) return;
  calibrationSession.seen.add(key);
  calibrationSession.frames.push({
    subcarriers: frame.subcarriers,
    variance: Number(frame.variance) || 0,
  });
}

function finishCalibration() {
  if (!calibrationSession) return;
  const elapsed = (Date.now() - calibrationSession.startedAt) / 1000;
  const frames = calibrationSession.frames;
  calibrationSession = null;
  window.clearInterval(calibrationTimer);
  calibrationTimer = null;
  calibrateButton.disabled = replayMode;
  calibrationProgress.value = Math.min(30, elapsed);
  if (frames.length < 8) {
    calibrationCountdown.textContent =
      `Calibration failed: only ${frames.length} unique frames arrived; keep the hub connected and retry.`;
    renderBaselineStatus(lastState && lastState.latest);
    return;
  }
  const bins = Math.min(...frames.map((frame) => frame.subcarriers.length));
  const mean = [];
  const standardDeviation = [];
  for (let bin = 0; bin < bins; bin++) {
    const values = frames.map((frame) => frame.subcarriers[bin]);
    const average = values.reduce((sum, value) => sum + value, 0) / values.length;
    const variance = values.reduce((sum, value) => sum + ((value - average) ** 2), 0) /
      values.length;
    mean.push(average);
    standardDeviation.push(Math.sqrt(variance));
  }
  const varianceValues = frames.map((frame) => frame.variance);
  const varianceMean = varianceValues.reduce((sum, value) => sum + value, 0) /
    varianceValues.length;
  const varianceStdDev = Math.sqrt(
    varianceValues.reduce((sum, value) => sum + ((value - varianceMean) ** 2), 0) /
      varianceValues.length,
  );
  baselineProfile = {
    ...(baselineProfile || {}),
    mean,
    standard_deviation: standardDeviation,
    variance_mean: varianceMean,
    variance_standard_deviation: varianceStdDev,
    sample_count: frames.length,
    locked_at: new Date().toISOString(),
  };
  try {
    saveStoredJson(BASELINE_STORAGE_KEY, baselineProfile);
    calibrationCountdown.textContent =
      `Baseline locked from ${frames.length} unique frames; motion threshold is μ + 3σ.`;
  } catch (error) {
    calibrationCountdown.textContent = `Baseline was calculated but could not be saved: ${error.message}`;
  }
  renderBaselineStatus(lastState && lastState.latest);
}

function renderBaselineStatus(latest) {
  const badge = document.querySelector("#adaptive-status");
  if (calibrationSession) {
    badge.textContent = "Calibrating...";
    badge.className = "status-badge calibrating";
    return;
  }
  const profileForLatest = latest && baselineProfile
    ? (baselineProfile.by_node && baselineProfile.by_node[latest.rx_node_id]) ||
      (Array.isArray(baselineProfile.mean) ? baselineProfile : null)
    : null;
  if (!profileForLatest) {
    badge.textContent = "Uncalibrated";
    badge.className = "status-badge";
    return;
  }
  if (latest && isSignalAnomaly(latest)) {
    badge.textContent = "Motion / Anomaly Detected";
    badge.className = "status-badge anomaly";
    return;
  }
  badge.textContent = "Baseline Locked (Quiet)";
  badge.className = "status-badge locked";
}

function formatCalibrationValue(value, suffix = "") {
  return Number.isFinite(value) ? `${value}${suffix}` : "—";
}

function saveNetworkBaselines(calibration) {
  if (savedNetworkCalibrationId === calibration.session_id) return;
  savedNetworkCalibrationId = calibration.session_id;
  const readyProfiles = Object.fromEntries(
    Object.entries(calibration.node_baselines || {})
      .filter(([, profile]) =>
        profile.ready &&
        Array.isArray(profile.mean) &&
        Array.isArray(profile.standard_deviation),
      )
      .map(([nodeId, profile]) => [nodeId, profile]),
  );
  if (!Object.keys(readyProfiles).length) return;
  baselineProfile = {
    ...(baselineProfile || {}),
    by_node: {
      ...((baselineProfile && baselineProfile.by_node) || {}),
      ...readyProfiles,
    },
    network_calibration_at: new Date().toISOString(),
  };
  try {
    saveStoredJson(BASELINE_STORAGE_KEY, baselineProfile);
  } catch (error) {
    networkCalibrationStatus.textContent =
      `Calibration completed, but local profiles could not be saved: ${error.message}`;
  }
}

function renderNetworkCalibration(calibration) {
  const status = calibration.status || "idle";
  const participants = calibration.participants || [];
  const active = status === "running" || status === "collecting_results";
  const onlineCount = (lastState && lastState.nodes || [])
    .filter((node) => node.online).length;
  networkCalibrationButton.disabled =
    replayMode || active || (status === "idle" && onlineCount < 2);

  const badgeLabels = {
    idle: "Not run",
    running: "Checking in",
    collecting_results: "Finishing",
    complete: "Complete",
    partial: "Partial",
  };
  networkCalibrationBadge.textContent = badgeLabels[status] || "Unknown";
  networkCalibrationBadge.className = `status-badge${
    status === "running" || status === "collecting_results"
      ? " calibrating"
      : status === "complete"
        ? " locked"
        : status === "partial"
          ? " anomaly"
          : ""
  }`;

  if (status === "running") {
    const start = Date.parse(calibration.started_at);
    const end = Date.parse(calibration.ends_at);
    const duration = Number(calibration.duration_seconds) || 30;
    const remaining = Number.isFinite(end) ? Math.max(0, (end - Date.now()) / 1000) : duration;
    networkCalibrationProgress.value = Math.max(0, duration - remaining);
    const counts = Object.entries(calibration.node_baselines || {})
      .map(([nodeId, profile]) => `${nodeId}: ${profile.sample_count} CSI frames`)
      .join(" · ");
    const elapsedLabel = Number.isFinite(start)
      ? `${Math.max(0, Math.ceil(remaining))}s remaining`
      : "starting";
    networkCalibrationStatus.textContent =
      `${participants.join(", ")} · ${elapsedLabel}${counts ? ` · ${counts}` : ""}`;
  } else if (status === "collecting_results") {
    networkCalibrationProgress.value = calibration.duration_seconds || 30;
    networkCalibrationStatus.textContent =
      `Radio session ended; received ${calibration.reports_received.length} of ` +
      `${participants.length} node reports.`;
  } else if (status === "complete") {
    networkCalibrationProgress.value = calibration.duration_seconds || 30;
    saveNetworkBaselines(calibration);
    const counts = Object.entries(calibration.node_baselines || {})
      .map(([nodeId, profile]) => `${nodeId}: ${profile.sample_count} CSI frames`)
      .join(" · ");
    networkCalibrationStatus.textContent =
      `All ${participants.length} nodes reported. Per-node CSI baselines locked. ${counts}`;
  } else if (status === "partial") {
    networkCalibrationProgress.value = calibration.duration_seconds || 30;
    saveNetworkBaselines(calibration);
    const missingReports = participants.filter(
      (nodeId) => !(calibration.reports_received || []).includes(nodeId),
    );
    const missingBaselines = participants.filter(
      (nodeId) => !(calibration.node_baselines || {})[nodeId]?.ready,
    );
    const missing = [
      missingReports.length ? `radio reports missing: ${missingReports.join(", ")}` : "",
      missingBaselines.length ? `CSI baselines missing: ${missingBaselines.join(", ")}` : "",
    ].filter(Boolean);
    networkCalibrationStatus.textContent =
      `Partial calibration${missing.length ? ` — ${missing.join("; ")}` : ""}.`;
  } else {
    networkCalibrationProgress.value = 0;
    networkCalibrationStatus.textContent = onlineCount < 2
      ? `Requires at least two online CSI receivers; currently ${onlineCount} online.`
      : "Ready. Nodes exchange authenticated ESP-NOW probes and the hub records per-node CSI baselines.";
  }

  const links = calibration.peer_links || [];
  const rows = links.map((link) => {
    const row = document.createElement("tr");
    const delivery = link.probe_delivery_percent ?? -1;
    const probeRssi = link.probe_rssi_dbm ?? 0;
    const ackRssi = link.ack_rssi_dbm ?? 0;
    
    const isWarning = (delivery < 75 && delivery >= 0) || Math.abs(probeRssi - ackRssi) > 15;
    if (isWarning) {
      row.style.opacity = "0.8";
      row.style.backgroundColor = "rgba(255, 192, 143, 0.1)";
      row.style.borderLeft = "3px solid #ffba78";
    }
    
    const values = [
      link.from_node,
      link.to_node,
      link.probes_received === null || link.probes_received === undefined
        ? "—"
        : `${link.probes_received}/${link.probes_sent ?? "—"}`,
      formatCalibrationValue(link.probe_delivery_percent, "%") + 
        (delivery < 75 && delivery >= 0 ? " ⚠" : ""),
      formatCalibrationValue(link.probe_rssi_dbm, " dBm"),
      link.acks_received === null || link.acks_received === undefined
        ? "—"
        : String(link.acks_received),
      formatCalibrationValue(link.ack_rssi_dbm, " dBm") +
        (Math.abs(probeRssi - ackRssi) > 15 ? " ⚠" : ""),
      formatCalibrationValue(link.round_trip_ms, " ms"),
    ];
    values.forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    });
    return row;
  });
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 8;
    cell.className = "empty";
    cell.textContent = "No peer measurements yet";
    row.append(cell);
    rows.push(row);
  }
  networkCalibrationLinksBody.replaceChildren(...rows);
}

function startCalibration() {
  if (replayMode) {
    calibrationCountdown.textContent = "Switch to live telemetry to record a 30-second baseline.";
    return;
  }
  calibrationSession = {
    startedAt: Date.now(),
    frames: [],
    seen: new Set(),
  };
  calibrateButton.disabled = true;
  calibrationProgress.value = 0;
  calibrationCountdown.textContent = "Keep the monitored room quiet during calibration.";
  renderBaselineStatus(lastState && lastState.latest);
  calibrationTimer = window.setInterval(() => {
    const elapsed = (Date.now() - calibrationSession.startedAt) / 1000;
    calibrationProgress.value = Math.min(30, elapsed);
    calibrationCountdown.textContent =
      `${Math.max(0, Math.ceil(30 - elapsed))} seconds remaining · ${calibrationSession.frames.length} unique frames`;
    if (elapsed >= 30) finishCalibration();
  }, 250);
}

async function startNetworkCalibration() {
  if (replayMode) {
    networkCalibrationStatus.textContent =
      "Switch to live telemetry to calibrate connected nodes.";
    return;
  }
  networkCalibrationButton.disabled = true;
  networkCalibrationStatus.textContent = "Starting authenticated node check-in...";
  try {
    const calibration = await requestJson(
      "/api/network-calibration",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      },
    );
    if (lastState) lastState.network_calibration = calibration;
    renderNetworkCalibration(calibration);
  } catch (error) {
    networkCalibrationStatus.textContent =
      `Could not start node calibration: ${error.message}`;
    networkCalibrationButton.disabled = false;
  }
}

function csvEscape(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function csvRecord(type, values) {
  return [type, ...values].map(csvEscape).join(",");
}

function createExportCsv(snapshot) {
  const columns = [
    "record_type", "received_at", "rx_node_id", "tx_mac", "rssi",
    "noise_floor", "variance", "subcarriers_json", "callbacks",
    "queue_drops", "rate_limited", "http_failures", "espnow_queue_drops",
    "server_accepted", "sensor_type", "value_milli", "unit", "sequence",
    "source_mac",
  ];
  const lines = [columns.join(",")];
  (snapshot.frames || []).forEach((frame) => {
    lines.push(csvRecord("csi_frame", [
      frame.received_at, frame.rx_node_id, frame.tx_mac, frame.rssi,
      frame.noise_floor, frame.variance, JSON.stringify(frame.subcarriers || []),
    ]));
  });
  (snapshot.capture_stats || []).forEach((stats) => {
    lines.push(csvRecord("receiver_counters", [
      "", stats.node_id, "", "", "", "", "", stats.callbacks,
      stats.queue_drops, stats.rate_limited, stats.http_failures,
      stats.espnow_queue_drops, stats.server_accepted,
    ]));
  });
  (snapshot.sensor_readings || []).forEach((reading) => {
    lines.push(csvRecord("sensor_reading", [
      reading.received_at, reading.node_id, "", "", "", "", "", "",
      "", "", "", "", "", reading.sensor_type, reading.value_milli,
      reading.unit, reading.sequence, reading.source_mac,
    ]));
  });
  return lines.join("\r\n");
}

function downloadText(content, type, filename) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function exportSession(format) {
  try {
    const snapshot = replayMode
      ? replayState
      : await requestJson("/api/export", {}, 1);
    const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
    if (format === "csv") {
      downloadText(createExportCsv(snapshot), "text/csv;charset=utf-8", `wavewatcher-session-${timestamp}.csv`);
    } else {
      const records = [
        ...(snapshot.frames || []).map((frame) => ({ record_type: "csi_frame", ...frame })),
        ...(snapshot.capture_stats || []).map((item) => ({ record_type: "receiver_counters", ...item })),
        ...(snapshot.sensor_readings || []).map((item) => ({ record_type: "sensor_reading", ...item })),
      ];
      downloadText(
        records.map((record) => JSON.stringify(record)).join("\n"),
        "application/x-ndjson;charset=utf-8",
        `wavewatcher-session-${timestamp}.jsonl`,
      );
    }
  } catch (error) {
    errorLabel.textContent = `Session export failed: ${error.message}`;
  }
}

function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  for (let index = 0; index < text.length; index++) {
    const character = text[index];
    if (quoted && character === '"' && text[index + 1] === '"') {
      field += '"';
      index++;
    } else if (character === '"') {
      quoted = !quoted;
    } else if (!quoted && character === ",") {
      row.push(field);
      field = "";
    } else if (!quoted && (character === "\n" || character === "\r")) {
      if (character === "\r" && text[index + 1] === "\n") index++;
      row.push(field);
      if (row.some((cell) => cell !== "")) rows.push(row);
      row = [];
      field = "";
    } else {
      field += character;
    }
  }
  if (field || row.length) {
    row.push(field);
    if (row.some((cell) => cell !== "")) rows.push(row);
  }
  const headers = rows.shift() || [];
  return rows.map((cells) =>
    Object.fromEntries(headers.map((header, index) => [header, cells[index] || ""])),
  );
}

function normalizeReplayFrame(frame) {
  const subcarriers = Array.isArray(frame.subcarriers)
    ? frame.subcarriers.map(Number).filter(Number.isFinite)
    : [];
  if (!subcarriers.length) return null;
  return {
    ...frame,
    received_at: frame.received_at || frame.timestamp || new Date().toISOString(),
    rx_node_id: frame.rx_node_id || frame.node_id || "recorded receiver",
    tx_mac: frame.tx_mac || "",
    rssi: Number(frame.rssi) || 0,
    noise_floor: Number(frame.noise_floor) || 0,
    variance: Number(frame.variance) || 0,
    subcarriers,
  };
}

function makeReplayState(records, original = {}) {
  const frames = records.map(normalizeReplayFrame).filter(Boolean).slice(-1200);
  if (!frames.length) throw new Error("The selected file contains no usable CSI subcarrier frames.");
  const latest = frames[frames.length - 1];
  const sourceMap = new Map();
  frames.forEach((frame) => {
    if (!frame.tx_mac) return;
    const key = frame.tx_mac.toUpperCase();
    const source = sourceMap.get(key) || {
      tx_mac: key, tx_name: "", frames_observed: 0, rssi: frame.rssi,
      last_received_at: frame.received_at, status: "learning",
    };
    source.frames_observed++;
    source.rssi = frame.rssi;
    source.last_received_at = frame.received_at;
    sourceMap.set(key, source);
  });
  const nodesMap = new Map();
  frames.forEach((frame) => {
    const node = nodesMap.get(frame.rx_node_id) || {
      rx_node_id: frame.rx_node_id, online: true, frames_buffered: 0, rssi: frame.rssi,
    };
    node.frames_buffered++;
    node.rssi = frame.rssi;
    nodesMap.set(frame.rx_node_id, node);
  });
  return {
    status: "live",
    latest,
    frames_total: frames.length,
    frames_per_second: 0,
    trend: frames.slice(-120),
    waterfall: frames.slice(-120),
    nodes: [...nodesMap.values()],
    observed_sources: [...sourceMap.values()],
    capture_stats: original.capture_stats || [],
    sensor_readings: original.sensor_readings || [],
    ble_devices: [],
    ap_clients: [],
    last_received_at: latest.received_at,
    insights: {},
  };
}

async function loadReplayFile(file) {
  if (file.size > 20 * 1024 * 1024) {
    throw new Error("Replay files must be 20 MB or smaller.");
  }
  const text = await file.text();
  let replay;
  if (file.name.toLowerCase().endsWith(".csv")) {
    const rows = parseCsv(text);
    replay = makeReplayState(
      rows.filter((row) => row.record_type === "csi_frame").map((row) => ({
        ...row,
        rssi: Number(row.rssi),
        noise_floor: Number(row.noise_floor),
        variance: Number(row.variance),
        subcarriers: JSON.parse(row.subcarriers_json || "[]"),
      })),
      {
        capture_stats: rows.filter((row) => row.record_type === "receiver_counters"),
        sensor_readings: rows.filter((row) => row.record_type === "sensor_reading"),
      },
    );
  } else {
    let parsed;
    if (file.name.toLowerCase().endsWith(".jsonl") || file.name.toLowerCase().endsWith(".ndjson")) {
      parsed = text.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line));
    } else {
      parsed = JSON.parse(text);
    }
    const original = Array.isArray(parsed) ? {} : parsed;
    const records = Array.isArray(parsed)
      ? parsed
      : (parsed.frames || parsed.waterfall || []);
    const frames = records.filter((record) =>
      !record.record_type || record.record_type === "csi_frame",
    );
    replay = makeReplayState(frames, original);
    if (Array.isArray(parsed) && parsed.some((item) => item.record_type)) {
      replay.capture_stats = parsed.filter((item) => item.record_type === "receiver_counters");
      replay.sensor_readings = parsed.filter((item) => item.record_type === "sensor_reading");
    }
  }
  replayState = replay;
  replayMode = true;
  replayModeToggle.checked = true;
  resetEventSession();
  replayStatus.textContent = `Replay loaded: ${file.name} · ${replay.frames_total} CSI frames`;
  setConnection("replay", "Offline replay · recorded measurements");
  diagnosticsMessage.textContent = "Showing recorded data; this is not live telemetry.";
  render(replay);
}

function render(state) {
  lastState = state;
  trackSignalEvents(state);
  if (calibrationSession) {
    (state.waterfall || []).forEach(collectCalibrationFrame);
  }
  const latest = state.latest;
  const insights = state.insights || {};
  const crossNode = state.cross_node || {};
  const insightStatus =
    insights.status === "waiting" ? "Waiting for telemetry" :
    insights.status === "change" ? "Change detected" :
    insights.status === "typical" ? "Baseline learned" :
    "Learning baseline";
  setText("#adaptive-status", insightStatus);
  setText(
    "#adaptive-recommendation",
    baselineProfile
      ? latest && isSignalAnomaly(latest)
        ? "Subcarrier amplitude or variance exceeded the saved quiet-room μ + 3σ threshold."
        : "Measured signal remains within the saved quiet-room baseline thresholds."
      : insights.recommendation || "Waiting for compatible CSI telemetry.",
  );
  const baselineFrameCount = baselineProfile && baselineProfile.by_node
    ? Object.values(baselineProfile.by_node)
        .reduce((sum, node) => sum + (node.sample_count || 0), 0)
    : 0;
  setText(
    "#adaptive-confidence",
    baselineProfile && baselineFrameCount > 0
      ? `Saved baseline: ${baselineFrameCount} unique frames · per-subcarrier μ ± 3σ`
      : typeof insights.confidence === "number"
      ? `Baseline sample coverage: ${Math.round(insights.confidence * 100)}%`
      : "Baseline coverage unavailable until real samples arrive.",
  );
  const pairCorrelations = [];
  Object.entries(crossNode.correlation_matrix || {}).forEach(([nodeId, row]) => {
    Object.entries(row).forEach(([otherId, value]) => {
      if (nodeId < otherId && Number.isFinite(value)) pairCorrelations.push(value);
    });
  });
  const correlationNote = pairCorrelations.length
    ? ` · max |r| ${Math.max(...pairCorrelations.map(Math.abs)).toFixed(2)}`
    : "";
  const crossNodeDescription = replayMode
    ? "Offline replay does not include a live host cross-node classification."
    : crossNode.status === "global_rf_interference"
    ? `Global RF interference: simultaneous variance spikes on ${crossNode.spike_nodes.join(", ")}${correlationNote}.`
    : crossNode.status === "localized_motion"
    ? `Localized motion candidate: spike on ${crossNode.spike_nodes.join(", ")}${correlationNote}.`
    : crossNode.status === "no_anomaly"
    ? `${crossNode.active_nodes.length} receivers analyzed; no simultaneous variance spike${correlationNote}.`
    : crossNode.status === "warming_up"
    ? "Two or more receivers are present; waiting for overlapping time buckets."
    : "Cross-node analysis requires at least two active receivers.";
  setText("#cross-node-summary", crossNodeDescription);
  renderBaselineStatus(latest);
  renderNetworkCalibration(state.network_calibration || {});
  setText("#frames-total", state.frames_total.toLocaleString());
  setText("#frame-rate", state.frames_per_second.toFixed(1));
  setText("#rssi", latest ? String(latest.rssi) : "--");
  setText("#variance", latest ? latest.variance.toFixed(2) : "--");
  setText("#subcarrier-count", latest ? `${latest.subcarriers.length} bins` : "No sample");
  setConnection(
    replayMode ? "replay" : latest ? state.status : "waiting",
    state.last_received_at
      ? `${replayMode ? "Recorded frame" : "Last frame"} ${formatTime(state.last_received_at)}`
      : replayMode ? "No recorded telemetry frames" : "API healthy; zero telemetry frames received",
  );
  drawTrend(state.trend);
  drawSpectrum(latest ? latest.subcarriers : []);
  drawWaterfall(state.waterfall || []);
  drawActivityRadar(state);
  drawSignalMap(state.waterfall || [], latest ? latest.rx_node_id : "");
  renderNodes(state.nodes);
  renderSources(state.observed_sources || []);
  renderFrames(state.trend);
  renderCaptureStats(state.capture_stats || []);
  renderSensorReadings(state.sensor_readings || []);
  renderEventLog();
  renderDiscoveredDevices(
    state.ble_devices || [],
    "#ble-devices-body",
    "#ble-device-count",
    "No BLE scan results reported",
  );
  renderDiscoveredDevices(
    state.ap_clients || [],
    "#ap-clients-body",
    "#ap-client-count",
    "No access-point clients reported",
  );
  errorLabel.textContent = "";
}

class WebSocketTransport {
  constructor() {
    this.ws = null;
    this.reconnectAttempt = 0;
    this.maxReconnectAttempt = 5;
    this.reconnectDelay = 1000;
    this.onMessage = null;
    this.onStatusChange = null;
  }

  connect() {
    if (replayMode || this.ws) return;
    
    const wsUrl = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/telemetry`;
    
    try {
      this.ws = new WebSocket(wsUrl);
      this.ws.onopen = () => this._handleOpen();
      this.ws.onmessage = (event) => this._handleMessage(event);
      this.ws.onerror = () => this._handleError();
      this.ws.onclose = () => this._handleClose();
    } catch (error) {
      this._handleError();
    }
  }

  _handleOpen() {
    this.reconnectAttempt = 0;
    this.reconnectDelay = 1000;
    if (this.onStatusChange) {
      this.onStatusChange("connected");
    }
  }

  _handleMessage(event) {
    try {
      const { type, data } = JSON.parse(event.data);
      if (this.onMessage) {
        this.onMessage(type, data);
      }
    } catch (error) {
      console.error("WebSocket message parse error:", error);
    }
  }

  _handleError() {
    if (this.onStatusChange) {
      this.onStatusChange("error");
    }
    this._attemptReconnect();
  }

  _handleClose() {
    this.ws = null;
    if (this.onStatusChange && !replayMode) {
      this.onStatusChange("disconnected");
    }
    if (!replayMode) {
      this._attemptReconnect();
    }
  }

  _attemptReconnect() {
    if (replayMode || this.reconnectAttempt >= this.maxReconnectAttempt) return;
    
    this.reconnectAttempt++;
    this.reconnectDelay = Math.min(15000, this.reconnectDelay * 2);
    setTimeout(() => this.connect(), this.reconnectDelay);
  }

  disconnect() {
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    this.reconnectAttempt = 0;
  }

  isConnected() {
    return this.ws && this.ws.readyState === WebSocket.OPEN;
  }
}

const wsTransport = new WebSocketTransport();

function handleWebSocketMessage(type, data) {
  if (type === "frame" && data) {
    if (!lastState) lastState = {};
    lastState.latest = data;
    refreshFailures = 0;
    diagnosticsStream.textContent = "WebSocket live";
    render(lastState);
  }
}

function handleWebSocketStatus(status) {
  if (status === "connected") {
    setConnection("ok", "Connected");
    diagnosticsStream.textContent = "WebSocket live";
  } else if (status === "disconnected") {
    diagnosticsStream.textContent = "WebSocket disconnected; using REST polling";
  } else if (status === "error") {
    diagnosticsStream.textContent = "WebSocket connection error; using REST polling";
  }
}

wsTransport.onMessage = handleWebSocketMessage;
wsTransport.onStatusChange = handleWebSocketStatus;

async function refresh() {
  if (refreshInFlight || replayMode) return;
  refreshInFlight = true;
  try {
    const state = await requestJson("/api/state", {}, 2);
    if (replayMode) return;
    refreshFailures = 0;
    diagnosticsApi.textContent = "Reachable";
    diagnosticsTls.textContent = location.protocol === "https:"
      ? "Browser accepted HTTPS certificate"
      : "Not using HTTPS";
    if (!wsTransport.isConnected()) {
      diagnosticsStream.textContent = "REST polling active; WebSocket not connected";
    }
    render(state);
    if (!state.frames_total) {
      diagnosticsMessage.textContent = "API is healthy, but no telemetry frames have been received yet.";
    }
  } catch (error) {
    refreshFailures++;
    setConnection("error", "Could not reach the dashboard API");
    errorLabel.textContent = describeApiFailure(error);
    diagnosticsApi.textContent = navigator.onLine ? "Request failed" : "Device offline";
    diagnosticsTls.textContent = location.protocol === "https:"
      ? "Current handshake could not be verified"
      : "HTTPS is not in use";
    diagnosticsStore.textContent = "Unavailable until API responds";
    diagnosticsMessage.textContent = describeApiFailure(error);
  } finally {
    refreshInFlight = false;
    window.clearTimeout(refreshTimer);
    const wait = refreshFailures
      ? Math.min(30000, 1000 * (2 ** Math.min(refreshFailures - 1, 5)))
      : 1000;
    refreshTimer = window.setTimeout(refresh, wait);
  }
}

window.addEventListener("resize", () => {
  if (lastState) {
    drawTrend(lastState.trend);
    drawSpectrum(lastState.latest ? lastState.latest.subcarriers : []);
    drawWaterfall(lastState.waterfall || []);
    drawActivityRadar(lastState);
    drawSignalMap(
      lastState.waterfall || [],
      lastState.latest ? lastState.latest.rx_node_id : "",
    );
  }
});

drawActivityRadar(null);
window.setInterval(() => {
  if (lastState && !replayMode) drawActivityRadar(lastState);
}, 1000);

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  pendingInstallPrompt = event;
  installButton.hidden = false;
});

window.addEventListener("appinstalled", () => {
  pendingInstallPrompt = null;
  installButton.hidden = true;
});

installButton.addEventListener("click", async () => {
  if (!pendingInstallPrompt) {
    errorLabel.textContent =
      "Use your browser’s Share or menu button, then choose Add to Home Screen.";
    return;
  }
  pendingInstallPrompt.prompt();
  await pendingInstallPrompt.userChoice;
  pendingInstallPrompt = null;
  installButton.hidden = true;
});

const savedDiscoveryMode = localStorage.getItem("wavewatcherhub-discovery-mode");
discoveryMode.value =
  savedDiscoveryMode === "compatible" ? "compatible" : "observe";
discoveryMode.addEventListener("change", () => {
  localStorage.setItem("wavewatcherhub-discovery-mode", discoveryMode.value);
  if (lastState) {
    renderNodes(lastState.nodes);
    renderSources(lastState.observed_sources || []);
  }
});

hideRandomizedMacs.checked = localStorage.getItem(HIDE_RANDOMIZED_MACS_KEY) === "true";
hideRandomizedMacs.addEventListener("change", () => {
  localStorage.setItem(HIDE_RANDOMIZED_MACS_KEY, String(hideRandomizedMacs.checked));
  if (lastState) renderSources(lastState.observed_sources || []);
});

if (bleRssiThreshold && bleRssiThresholdValue) {
  const savedBleThreshold = Number(localStorage.getItem("wavewatcherhub-ble-rssi-threshold"));
  if (Number.isFinite(savedBleThreshold) && savedBleThreshold >= -100 && savedBleThreshold <= -40) {
    bleRssiThreshold.value = String(savedBleThreshold);
  }
  bleRssiThresholdValue.textContent = `${bleRssiThreshold.value} dBm`;
  bleRssiThreshold.addEventListener("input", () => {
    bleRssiThresholdValue.textContent = `${bleRssiThreshold.value} dBm`;
    localStorage.setItem(
      "wavewatcherhub-ble-rssi-threshold",
      bleRssiThreshold.value,
    );
    if (lastState) {
      renderDiscoveredDevices(
        lastState.ble_devices || [],
        "#ble-devices-body",
        "#ble-device-count",
        "No BLE scan results reported",
      );
    }
  });
}

calibrateButton.addEventListener("click", startCalibration);
networkCalibrationButton.addEventListener("click", startNetworkCalibration);
clearBaselineButton.addEventListener("click", () => {
  try {
    localStorage.removeItem(BASELINE_STORAGE_KEY);
    baselineProfile = null;
    calibrationProgress.value = 0;
    calibrationCountdown.textContent = "Saved baseline cleared.";
    if (lastState) renderBaselineStatus(lastState.latest);
  } catch (error) {
    errorLabel.textContent = `Could not clear the saved baseline: ${error.message}`;
  }
});

testApiButton.addEventListener("click", testApiEndpoint);
diagnosticCurl.textContent =
  `curl.exe -k -i "${new URL("/api/health", window.location.href).href}"`;
copyDiagnosticCurlButton.addEventListener("click", async () => {
  try {
    if (!navigator.clipboard) throw new Error("Clipboard access is unavailable");
    await navigator.clipboard.writeText(diagnosticCurl.textContent);
    diagnosticsMessage.textContent = "curl verification command copied.";
  } catch (error) {
    diagnosticsMessage.textContent = `Could not copy command: ${error.message}`;
  }
});

modeToggle.addEventListener("click", (event) => {
  const button = event.target.closest(".toggle-button");
  if (!button) return;
  
  const mode = button.dataset.mode;
  const isLiveMode = mode === "live";
  
  modeToggle.querySelectorAll(".toggle-button").forEach(b => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  
  if (isLiveMode) {
    replayMode = false;
    replayState = null;
    resetEventSession();
    replayFileInput.value = "";
    replayStatus.textContent = "Live telemetry mode";
    wsTransport.connect();
    refresh();
    return;
  }
  
  wsTransport.disconnect();
  replayFileInput.click();
});

replayFileInput.addEventListener("change", async () => {
  const file = replayFileInput.files && replayFileInput.files[0];
  if (!file) {
    modeToggle.querySelectorAll(".toggle-button").forEach(b => {
      b.classList.toggle("active", b.dataset.mode === "live");
    });
    return;
  }
  try {
    await loadReplayFile(file);
  } catch (error) {
    replayMode = false;
    replayState = null;
    modeToggle.querySelectorAll(".toggle-button").forEach(b => {
      b.classList.toggle("active", b.dataset.mode === "live");
    });
    replayFileInput.value = "";
    replayStatus.textContent = `Replay could not be loaded: ${error.message}`;
    errorLabel.textContent = replayStatus.textContent;
    refresh();
  }
});

replayFileInput.addEventListener("cancel", () => {
  modeToggle.querySelectorAll(".toggle-button").forEach(b => {
    b.classList.toggle("active", b.dataset.mode === "live");
  });
});
document.querySelector("#export-csv").addEventListener("click", () => exportSession("csv"));
document.querySelector("#export-jsonl").addEventListener("click", () => exportSession("jsonl"));

wifiSetupLink.addEventListener("click", () => {
  wifiSetupStatus.textContent =
    "If the setup page does not load, first connect the tablet to the hub's setup Wi-Fi in Android Settings, then retry.";
});

firmwareUpdatePanel.hidden = !isHostDashboard();
firmwareUpdateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const nodeId = document.querySelector("#firmware-node-id").value.trim();
  const imageInput = document.querySelector("#firmware-image");
  const image = imageInput.files && imageInput.files[0];
  if (!image) {
    firmwareUpdateStatus.textContent = "Choose an ESP-IDF .bin image first.";
    return;
  }
  if (image.size < 1 || image.size > 1700 * 1024) {
    firmwareUpdateStatus.textContent = "Firmware image must not exceed 1700 KiB.";
    return;
  }
  if (!/^[A-Za-z0-9._-]{1,64}$/.test(nodeId)) {
    firmwareUpdateStatus.textContent = "Enter a valid node ID.";
    return;
  }
  if (!window.confirm(
    `Queue this firmware image for ${nodeId}? The node will reboot to install it.`,
  )) {
    firmwareUpdateStatus.textContent = "Firmware update canceled.";
    return;
  }

  firmwareUpdateSubmit.disabled = true;
  firmwareUpdateStatus.textContent = `Uploading ${image.name} for ${nodeId}...`;
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 60000);
  try {
    const response = await fetch("/api/firmware/update", {
      method: "POST",
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Node-Id": nodeId,
      },
      body: image,
      signal: controller.signal,
      cache: "no-store",
    });
    let payload;
    try {
      payload = await response.json();
    } catch (error) {
      throw new Error(`API returned invalid JSON: ${error.message}`);
    }
    if (!response.ok) {
      throw new Error(payload.error || `HTTP ${response.status}`);
    }
    firmwareUpdateStatus.textContent =
      `Queued ${payload.version} for ${payload.node_id}. The node will update at its next check-in.`;
    imageInput.value = "";
    await refreshFirmwareUpdates();
  } catch (error) {
    firmwareUpdateStatus.textContent = controller.signal.aborted
      ? "Firmware upload timed out after 60 seconds."
      : `Firmware update could not be queued: ${error.message}`;
  } finally {
    window.clearTimeout(timeout);
    firmwareUpdateSubmit.disabled = false;
  }
});

nodeRequestForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submitButton = nodeRequestForm.querySelector('button[type="submit"]');
  const request = {
    node_id: document.querySelector("#node-request-id").value.trim(),
    display_name: document.querySelector("#node-request-name").value.trim(),
    consent: document.querySelector("#node-request-consent").checked,
  };
  submitButton.disabled = true;
  nodeRequestStatus.textContent = "Submitting the opt-in request...";
  try {
    const result = await nodeRequestApi("/api/node-requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
    nodeRequestStatus.textContent =
      `Request for ${result.node_id} is pending. The hub owner must review it on the host computer.`;
    nodeRequestForm.reset();
    if (isHostDashboard()) await refreshNodeRequests();
  } catch (error) {
    nodeRequestStatus.textContent = `Request failed: ${error.message}`;
  } finally {
    submitButton.disabled = false;
  }
});

copyNodeTokenButton.addEventListener("click", async () => {
  try {
    if (!navigator.clipboard) throw new Error("Clipboard access is unavailable");
    await navigator.clipboard.writeText(issuedNodeToken.value);
    issuedNodeTokenStatus.textContent = "Node credential copied.";
  } catch (error) {
    issuedNodeTokenStatus.textContent =
      `Copy failed: ${error.message}. Select the token field and copy it manually.`;
  }
});

if (isHostDashboard()) {
  refreshNodeRequests();
  window.setInterval(refreshNodeRequests, 5000);
  refreshFirmwareUpdates();
  window.setInterval(refreshFirmwareUpdates, 5000);
} else {
  nodeApprovalNote.textContent =
    "Requests can be submitted from this device. Review and approval are available only on the host computer.";
  const ownerNotice = document.createElement("p");
  ownerNotice.className = "empty";
  ownerNotice.textContent =
    "Open https://127.0.0.1:3443/ on the host computer to review requests.";
  nodeRequestsList.replaceChildren(ownerNotice);
}

bluetoothMode.addEventListener("change", async () => {
  if (!bluetoothModeCharacteristic) return;
  try {
    const value = Number(bluetoothMode.value);
    if (!Number.isInteger(value) || value < 1 || value > 3) {
      throw new Error("Choose a valid Bluetooth role");
    }
    const payload = new Uint8Array([value]);
    if (bluetoothModeCharacteristic.writeValueWithResponse) {
      await bluetoothModeCharacteristic.writeValueWithResponse(payload);
    } else {
      await bluetoothModeCharacteristic.writeValue(payload);
    }
    bluetoothStatus.textContent = "Bluetooth role updated on WaveWatcherHub Node 1.";
  } catch (error) {
    errorLabel.textContent = `Could not update Bluetooth role: ${error.message}`;
  }
});

if (!navigator.bluetooth) {
  bluetoothButton.disabled = true;
  bluetoothStatus.textContent =
    "Web Bluetooth is unavailable here. Use Chrome on Android or a supported desktop browser.";
}

bluetoothButton.addEventListener("click", async () => {
  if (!navigator.bluetooth) return;
  if (bluetoothServer && bluetoothServer.connected) {
    bluetoothServer.disconnect();
    return;
  }
  bluetoothButton.disabled = true;
  bluetoothStatus.textContent = "Choose WaveWatcherHub Node 1 in the Bluetooth picker.";
  try {
    const device = await navigator.bluetooth.requestDevice({
      filters: [{ services: [bluetoothServiceUuid] }],
    });
    device.addEventListener("gattserverdisconnected", () => {
      bluetoothModeCharacteristic = null;
      bluetoothServer = null;
      bluetoothStatus.textContent = "Bluetooth disconnected.";
      bluetoothButton.textContent = "Connect Bluetooth";
      bluetoothButton.disabled = false;
    });
    bluetoothServer = await device.gatt.connect();
    const service = await bluetoothServer.getPrimaryService(bluetoothServiceUuid);
    const status = await service.getCharacteristic(bluetoothStatusUuid);
    const mode = await service.getCharacteristic(bluetoothModeUuid);
    const statusValue = await status.readValue();
    const modeValue = await mode.readValue();
    bluetoothModeCharacteristic = mode;
    bluetoothMode.value = String(modeValue.getUint8(0));
    bluetoothStatus.textContent = new TextDecoder().decode(statusValue);
    bluetoothButton.textContent = "Disconnect Bluetooth";
    bluetoothButton.disabled = false;
  } catch (error) {
    bluetoothStatus.textContent = `Bluetooth connection failed: ${error.message}`;
    bluetoothButton.disabled = false;
  }
});

// Spatial Configuration Handlers
const roomConfigForm = document.querySelector("#room-config-form");
const saveRoomConfigButton = document.querySelector("#save-room-config");
const roomConfigStatus = document.querySelector("#room-config-status");
const nodeGeometryList = document.querySelector("#node-geometry-list");

async function refreshFtmSweepState() {
  try {
    const sweep = await requestJson("/api/spatial/ftm-sweep", {}, 0);
    const status = document.querySelector("#ftm-sweep-status");
    const body = document.querySelector("#ftm-sweep-table-body");
    if (!status || !body) return;
    body.replaceChildren();
    const pairs = sweep.pairs || [];
    if (!pairs.length) {
      status.textContent = sweep.status === "idle"
        ? "FTM sweep ready"
        : "No FTM pair measurements";
      const row = body.insertRow();
      addCell(row, "No FTM distances measured", "empty");
      row.firstChild.colSpan = 6;
      return;
    }
    status.textContent = sweep.status === "complete"
      ? "FTM sweep complete; coordinates updated"
      : `FTM sweep ${sweep.status}`;
    pairs.forEach((pair) => {
      const row = body.insertRow();
      addCell(row, pair.initiator_id);
      addCell(row, pair.responder_id);
      addCell(row, pair.distance_m == null ? "Pending" : `${pair.distance_m.toFixed(2)} m`);
      addCell(row, pair.std_dev_m == null ? "Pending" : `±${pair.std_dev_m.toFixed(3)} m`);
      addCell(row, pair.sample_count ? String(pair.sample_count) : "0");
      addCell(row, pair.channel ? String(pair.channel) : "Pending");
    });
  } catch (error) {
    const status = document.querySelector("#ftm-sweep-status");
    if (status) status.textContent = `FTM sweep unavailable: ${error.message}`;
  }
}

async function loadSpatialConfiguration() {
  try {
    const response = await fetch("/api/spatial/room-config", {
      cache: "no-store",
    });
    if (!response.ok) return;
    const { room_config } = await response.json();
    if (room_config) {
      document.querySelector("#room-width").value = room_config.width_m || "";
      document.querySelector("#room-depth").value = room_config.depth_m || "";
      document.querySelector("#room-height").value = room_config.height_m || "";
    }
    
    const nodesResponse = await fetch("/api/spatial/node-geometry", {
      cache: "no-store",
    });
    if (!nodesResponse.ok) return;
    const { nodes } = await nodesResponse.json();
    renderNodeGeometry(nodes || []);
  } catch (error) {
    console.error("Failed to load spatial config:", error);
  }
}

function renderNodeGeometry(nodes) {
  if (nodes.length === 0) {
    nodeGeometryList.innerHTML = "<p class=\"metric-note\">No node coordinates defined yet.</p>";
    return;
  }
  
  const html = nodes.map(node => `
    <div class="node-geometry-item" data-node-id="${node.node_id}">
      <div class="node-geometry-header">
        <strong>${node.node_id}</strong>
        <span class="node-coordinates">(${node.x_m.toFixed(2)}, ${node.y_m.toFixed(2)}, ${node.z_m.toFixed(2)})</span>
      </div>
      <div class="node-geometry-controls">
        <input type="number" step="0.1" value="${node.x_m}" placeholder="X (m)" class="coord-input" data-coord="x_m">
        <input type="number" step="0.1" value="${node.y_m}" placeholder="Y (m)" class="coord-input" data-coord="y_m">
        <input type="number" step="0.1" value="${node.z_m}" placeholder="Z (m)" class="coord-input" data-coord="z_m">
        <button class="node-geometry-save connect-button" data-node-id="${node.node_id}" type="button">Update</button>
      </div>
    </div>
  `).join("");
  
  nodeGeometryList.innerHTML = html;
  
  document.querySelectorAll(".node-geometry-save").forEach(btn => {
    btn.addEventListener("click", async () => {
      const nodeId = btn.dataset.nodeId;
      const item = btn.closest(".node-geometry-item");
      const x_m = parseFloat(item.querySelector('[data-coord="x_m"]').value);
      const y_m = parseFloat(item.querySelector('[data-coord="y_m"]').value);
      const z_m = parseFloat(item.querySelector('[data-coord="z_m"]').value);
      
      if (isNaN(x_m) || isNaN(y_m) || isNaN(z_m)) {
        roomConfigStatus.textContent = "Invalid coordinates";
        return;
      }
      
      try {
        const response = await fetch("/api/spatial/node-geometry", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ node_id: nodeId, x_m, y_m, z_m }),
        });
        if (!response.ok) {
          const { error } = await response.json();
          throw new Error(error);
        }
        roomConfigStatus.textContent = `Updated ${nodeId} coordinates`;
      } catch (error) {
        roomConfigStatus.textContent = `Error: ${error.message}`;
      }
    });
  });
}

const startFtmSweepButton = document.querySelector("#start-ftm-sweep");
if (startFtmSweepButton) {
  startFtmSweepButton.addEventListener("click", async () => {
    const status = document.querySelector("#ftm-sweep-status");
    startFtmSweepButton.disabled = true;
    if (status) status.textContent = "Starting FTM sweep...";
    try {
      await requestJson(
        "/api/spatial/ftm-sweep",
        { method: "POST", headers: { "Content-Type": "application/json" } },
        0,
      );
      await refreshFtmSweepState();
    } catch (error) {
      if (status) status.textContent = `FTM sweep failed: ${error.message}`;
    } finally {
      startFtmSweepButton.disabled = false;
    }
  });
}

refreshFtmSweepState();
window.setInterval(refreshFtmSweepState, 3000);

if (saveRoomConfigButton) {
  saveRoomConfigButton.addEventListener("click", async () => {
    const width_m = parseFloat(document.querySelector("#room-width").value);
    const depth_m = parseFloat(document.querySelector("#room-depth").value);
    const height_m = parseFloat(document.querySelector("#room-height").value);
    
    if (isNaN(width_m) || isNaN(depth_m) || isNaN(height_m)) {
      roomConfigStatus.textContent = "Please enter valid room dimensions";
      return;
    }
    
    try {
      saveRoomConfigButton.disabled = true;
      const response = await fetch("/api/spatial/room-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ width_m, depth_m, height_m }),
      });
      if (!response.ok) {
        const { error } = await response.json();
        throw new Error(error);
      }
      roomConfigStatus.textContent = "Room configuration saved successfully";
    } catch (error) {
      roomConfigStatus.textContent = `Error: ${error.message}`;
    } finally {
      saveRoomConfigButton.disabled = false;
    }
  });
}

// Load spatial config on startup
loadSpatialConfiguration();

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/service-worker.js").catch((error) => {
    errorLabel.textContent = `Offline app setup failed: ${error.message}`;
  });
}

testApiEndpoint();
wsTransport.connect();
refresh();
