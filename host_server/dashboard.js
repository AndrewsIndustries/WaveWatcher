const statusDot = document.querySelector("#status-dot");
const connectionStatus = document.querySelector("#connection-status");
const lastSeen = document.querySelector("#last-seen");
const errorLabel = document.querySelector("#api-error");
const installButton = document.querySelector("#install-app");
const discoveryMode = document.querySelector("#discovery-mode");
const bluetoothMode = document.querySelector("#bluetooth-mode");
const bluetoothStatus = document.querySelector("#bluetooth-status");
const bluetoothButton = document.querySelector("#connect-bluetooth");
let lastState = null;
let pendingInstallPrompt = null;
let bluetoothModeCharacteristic = null;
let bluetoothServer = null;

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

function setConnection(status, message) {
  statusDot.classList.toggle("live", status === "live");
  statusDot.classList.toggle("error", status === "error");
  connectionStatus.textContent =
    status === "live" ? "Receiving data" :
    status === "error" ? "Dashboard unavailable" : "Waiting for telemetry";
  lastSeen.textContent = message;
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
      (maximum, frame) => Math.max(maximum, frame.subcarriers.length),
      Infinity,
    );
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

    ctx.fillStyle = "#9aabb4";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillText("earlier", 2, top + 10);
    ctx.fillText("now", 12, top + plotHeight - 3);
    ctx.textAlign = "right";
    ctx.fillText("subcarrier index", width - right, height - 5);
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

function approvedNodeIds() {
  try {
    const stored = JSON.parse(localStorage.getItem("wavewatcherhub-approved-nodes") || "[]");
    return new Set(Array.isArray(stored) ? stored.filter((id) => typeof id === "string") : []);
  } catch (error) {
    errorLabel.textContent = `Saved node approvals could not be read: ${error.message}`;
    return new Set();
  }
}

function renderNodes(nodes) {
  const body = document.querySelector("#nodes-body");
  body.replaceChildren();
  const approvals = approvedNodeIds();
  const visibleNodes = nodes;
  if (!visibleNodes.length) {
    const row = body.insertRow();
    addCell(
      row,
      discoveryMode.value === "approve"
        ? "New nodes will appear here for approval"
        : "Waiting for telemetry from a receiver",
      "empty",
    );
    row.firstChild.colSpan = 4;
    return;
  }
  visibleNodes.forEach((node) => {
    const row = body.insertRow();
    addCell(row, node.rx_node_id);
    const needsApproval =
      discoveryMode.value === "approve" && !approvals.has(node.rx_node_id);
    const statusCell = row.insertCell();
    statusCell.className = `node-status${node.online && !needsApproval ? " online" : ""}`;
    statusCell.textContent = needsApproval
      ? "Approval required"
      : node.online ? "Online" : "Waiting";
    addCell(row, `${node.rssi} dBm`);
    addCell(row, String(node.frames_buffered));
    if (needsApproval) {
      const approveButton = document.createElement("button");
      approveButton.className = "approve-button";
      approveButton.type = "button";
      approveButton.textContent = "Approve";
      approveButton.addEventListener("click", () => {
        approvals.add(node.rx_node_id);
        localStorage.setItem(
          "wavewatcherhub-approved-nodes",
          JSON.stringify([...approvals]),
        );
        renderNodes(nodes);
      });
      statusCell.append(" ", approveButton);
    }
  });
}

function renderSources(sources) {
  const body = document.querySelector("#sources-body");
  const count = document.querySelector("#source-count");
  body.replaceChildren();
  count.textContent = `${sources.length} observed source${sources.length === 1 ? "" : "s"}`;
  if (discoveryMode.value !== "observe" || !sources.length) {
    const row = body.insertRow();
    addCell(
      row,
      discoveryMode.value === "observe"
        ? "Waiting for ambient Wi-Fi traffic"
        : "Choose “Show observed Wi-Fi transmitters” to view passive observations",
      "empty",
    );
    row.firstChild.colSpan = 4;
    return;
  }
  sources.forEach((source) => {
    const row = body.insertRow();
    addCell(row, source.tx_name || source.tx_mac);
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
    row.firstChild.colSpan = 6;
    return;
  }
  note.textContent = "Counters are cumulative for the receiver's current boot.";
  const displayCounter = (value) =>
    Number.isInteger(value) ? value.toLocaleString() : "Not reported";
  stats.forEach((item) => {
    const row = body.insertRow();
    addCell(row, item.node_id);
    addCell(row, displayCounter(item.callbacks));
    addCell(row, displayCounter(item.queue_drops));
    addCell(row, displayCounter(item.rate_limited));
    addCell(row, displayCounter(item.http_failures));
    addCell(row, displayCounter(item.espnow_queue_drops));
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
  count.textContent = `${devices.length} reported`;
  if (!devices.length) {
    const row = body.insertRow();
    addCell(row, emptyMessage, "empty");
    row.firstChild.colSpan = 3;
    return;
  }
  devices.forEach((device) => {
    const row = body.insertRow();
    addCell(row, device.name || device.address);
    addCell(row, `${device.rssi} dBm`);
    addCell(row, device.node_id);
  });
}

function render(state) {
  lastState = state;
  const latest = state.latest;
  const insights = state.insights || {};
  const insightStatus =
    insights.status === "waiting" ? "Waiting for telemetry" :
    insights.status === "change" ? "Change detected" :
    insights.status === "typical" ? "Baseline learned" :
    "Learning baseline";
  setText("#adaptive-status", insightStatus);
  setText(
    "#adaptive-recommendation",
    insights.recommendation || "Waiting for compatible CSI telemetry.",
  );
  setText(
    "#adaptive-confidence",
    typeof insights.confidence === "number"
      ? `Baseline sample coverage: ${Math.round(insights.confidence * 100)}%`
      : "Baseline coverage unavailable until real samples arrive.",
  );
  setText("#frames-total", state.frames_total.toLocaleString());
  setText("#frame-rate", state.frames_per_second.toFixed(1));
  setText("#rssi", latest ? String(latest.rssi) : "--");
  setText("#variance", latest ? latest.variance.toFixed(2) : "--");
  setText("#subcarrier-count", latest ? `${latest.subcarriers.length} bins` : "No sample");
  setConnection(
    state.status,
    state.last_received_at ? `Last frame ${formatTime(state.last_received_at)}` : "Waiting for telemetry",
  );
  drawTrend(state.trend);
  drawSpectrum(latest ? latest.subcarriers : []);
  drawWaterfall(state.waterfall || []);
  drawSignalMap(state.waterfall || [], latest ? latest.rx_node_id : "");
  renderNodes(state.nodes);
  renderSources(state.observed_sources || []);
  renderFrames(state.trend);
  renderCaptureStats(state.capture_stats || []);
  renderSensorReadings(state.sensor_readings || []);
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

async function refresh() {
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    render(await response.json());
  } catch (error) {
    setConnection("error", "Could not reach the dashboard API");
    errorLabel.textContent = error.message;
  }
}

window.addEventListener("resize", () => {
  if (lastState) {
    drawTrend(lastState.trend);
    drawSpectrum(lastState.latest ? lastState.latest.subcarriers : []);
    drawWaterfall(lastState.waterfall || []);
    drawSignalMap(
      lastState.waterfall || [],
      lastState.latest ? lastState.latest.rx_node_id : "",
    );
  }
});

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

discoveryMode.value = localStorage.getItem("wavewatcherhub-discovery-mode") || "observe";
discoveryMode.addEventListener("change", () => {
  localStorage.setItem("wavewatcherhub-discovery-mode", discoveryMode.value);
  if (lastState) {
    renderNodes(lastState.nodes);
    renderSources(lastState.observed_sources || []);
  }
});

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

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/service-worker.js").catch((error) => {
    errorLabel.textContent = `Offline app setup failed: ${error.message}`;
  });
}

refresh();
window.setInterval(refresh, 1000);
