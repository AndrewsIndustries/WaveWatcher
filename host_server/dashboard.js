const statusDot = document.querySelector("#status-dot");
const connectionStatus = document.querySelector("#connection-status");
const lastSeen = document.querySelector("#last-seen");
const errorLabel = document.querySelector("#api-error");
const installButton = document.querySelector("#install-app");
let lastState = null;
let pendingInstallPrompt = null;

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
    ctx.fillStyle = "#7ee0c3";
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
    addCell(row, "Waiting for a receiver", "empty");
    row.firstChild.colSpan = 4;
    return;
  }
  nodes.forEach((node) => {
    const row = body.insertRow();
    addCell(row, node.rx_node_id);
    addCell(row, node.online ? "Online" : "Waiting", `node-status${node.online ? " online" : ""}`);
    addCell(row, `${node.rssi} dBm`);
    addCell(row, String(node.frames_buffered));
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

function render(state) {
  lastState = state;
  const latest = state.latest;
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
  renderNodes(state.nodes);
  renderFrames(state.trend);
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

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/service-worker.js").catch((error) => {
    errorLabel.textContent = `Offline app setup failed: ${error.message}`;
  });
}

refresh();
window.setInterval(refresh, 1000);
