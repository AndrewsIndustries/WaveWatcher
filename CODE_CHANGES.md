# WaveWatcherHub Refactoring - Detailed Code Changes

## File: `dashboard_server.py`

### Change 1: TokenBucketLimiter Class (Lines 554-583)
**Purpose:** Per-node rate limiting to prevent one node from starving others

```python
class TokenBucketLimiter:
    """Per-node token bucket rate limiter for fair resource allocation."""
    
    def __init__(self, rate=50, burst=16):
        """Initialize with rate (frames/sec) and burst capacity.
        
        Args:
            rate: Frames per second allowed (default 50)
            burst: Maximum burst capacity (default 16)
        """
        self.rate = rate
        self.burst = burst
        self.limiters = {}  # node_id -> {'tokens': float, 'last_update': float}
    
    def is_allowed(self, node_id, tokens_requested=1):
        """Check if node_id can proceed with token_requested frames.
        
        Returns:
            True if allowed (tokens available), False if rate-limited
        """
        import time
        now = time.time()
        
        if node_id not in self.limiters:
            self.limiters[node_id] = {'tokens': float(self.burst), 'last_update': now}
        
        limiter = self.limiters[node_id]
        
        # Accumulate tokens based on elapsed time
        elapsed = now - limiter['last_update']
        limiter['tokens'] = min(
            self.burst,
            limiter['tokens'] + elapsed * self.rate
        )
        limiter['last_update'] = now
        
        # Check if enough tokens available
        if limiter['tokens'] >= tokens_requested:
            limiter['tokens'] -= tokens_requested
            return True
        return False
    
    def get_retry_after(self, node_id, tokens_requested=1):
        """Return seconds until tokens will be available."""
        import time
        if node_id not in self.limiters:
            return 0.0
        
        limiter = self.limiters[node_id]
        deficit = tokens_requested - limiter['tokens']
        return max(0.0, deficit / self.rate)
```

### Change 2: WebSocketManager & WebSocketConnection Classes (Lines 2060-2149)
**Purpose:** Manage WebSocket connections and clean disconnects

```python
class WebSocketConnection:
    """Represents a single WebSocket client connection."""
    
    def __init__(self, socket, addr):
        self.socket = socket
        self.addr = addr
        self.closed = False


class WebSocketManager:
    """Manages active WebSocket client connections."""
    
    def __init__(self):
        self.connections = {}  # conn_id -> WebSocketConnection
        self.lock = threading.Lock()
        self.conn_counter = 0
    
    def register_connection(self, socket, addr):
        """Register a new WebSocket connection."""
        with self.lock:
            conn_id = self.conn_counter
            self.conn_counter += 1
            self.connections[conn_id] = WebSocketConnection(socket, addr)
            return conn_id
    
    def unregister_connection(self, conn_id):
        """Unregister and close a WebSocket connection."""
        with self.lock:
            if conn_id in self.connections:
                conn = self.connections.pop(conn_id)
                conn.closed = True
                try:
                    conn.socket.close()
                except:
                    pass
    
    def broadcast_frame(self, frame_data):
        """Broadcast frame data to all connected clients."""
        message = json.dumps({"type": "frame", "data": frame_data})
        self._broadcast_message(message)
    
    def broadcast_calibration(self, calib_data):
        """Broadcast calibration update to all clients."""
        message = json.dumps({"type": "calibration", "data": calib_data})
        self._broadcast_message(message)
    
    def broadcast_event(self, event_data):
        """Broadcast anomaly event to all clients."""
        message = json.dumps({"type": "event", "data": event_data})
        self._broadcast_message(message)
    
    def _broadcast_message(self, message):
        """Send JSON message to all connected clients."""
        payload = message.encode('utf-8')
        frame = self._create_websocket_frame(payload)
        
        dead_conns = []
        with self.lock:
            for conn_id, conn in self.connections.items():
                if not conn.closed:
                    try:
                        conn.socket.sendall(frame)
                    except:
                        dead_conns.append(conn_id)
        
        for conn_id in dead_conns:
            self.unregister_connection(conn_id)
    
    @staticmethod
    def _create_websocket_frame(payload):
        """Create WebSocket frame from payload bytes."""
        # Frame format: FIN(1) + RSV(3) + OPCODE(4) | MASK(1) + LEN(7)
        frame = bytearray()
        
        # Opcode 1 (text), FIN bit set
        frame.append(0x81)
        
        # Payload length encoding
        payload_len = len(payload)
        if payload_len < 126:
            frame.append(payload_len)
        elif payload_len < 65536:
            frame.append(126)
            frame.extend(payload_len.to_bytes(2, 'big'))
        else:
            frame.append(127)
            frame.extend(payload_len.to_bytes(8, 'big'))
        
        frame.extend(payload)
        return bytes(frame)
```

### Change 3: Rate Limit Check in do_POST (Lines 2843-2857)
**Purpose:** Return 429 response when node exceeds rate limit

```python
# In DashboardHandler.do_POST method, after authentication:

if self.path == "/api/ingest/csi" or self.path == "/api/ingest/csi/batch":
    # Extract node_id from request
    try:
        body_data = json.loads(body)
        node_id = body_data.get('node_id', 'unknown')
    except:
        node_id = 'unknown'
    
    # Check rate limit
    if not rate_limiter.is_allowed(node_id):
        retry_after = rate_limiter.get_retry_after(node_id)
        self._send_json(
            HTTPStatus.TOO_MANY_REQUESTS,
            {"error": "rate limited", "retry_after": retry_after},
            extra_headers={"Retry-After": str(int(ceil(retry_after)))}
        )
        return
    
    # Continue with normal processing...
```

### Change 4: WebSocket Upgrade Handler (Lines 2256-2320)
**Purpose:** Handle WebSocket protocol upgrade from HTTP

```python
def _handle_websocket_upgrade(self):
    """Upgrade HTTP connection to WebSocket protocol."""
    # Validate required headers
    headers = {k.lower(): v for k, v in self.headers.items()}
    
    upgrade = headers.get('upgrade', '').lower()
    connection = headers.get('connection', '').lower()
    sec_ws_key = headers.get('sec-websocket-key', '')
    sec_ws_version = headers.get('sec-websocket-version', '')
    
    if (upgrade != 'websocket' or 'upgrade' not in connection or
        not sec_ws_key or sec_ws_version != '13'):
        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid websocket upgrade"})
        return
    
    # Compute Sec-WebSocket-Accept using SHA1 + base64
    import hashlib
    import base64
    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    sha1 = hashlib.sha1((sec_ws_key + magic).encode()).digest()
    accept_key = base64.b64encode(sha1).decode('ascii')
    
    # Send upgrade response
    self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
    self.send_header('Upgrade', 'websocket')
    self.send_header('Connection', 'Upgrade')
    self.send_header('Sec-WebSocket-Accept', accept_key)
    self.end_headers()
    
    # Register connection and start message loop
    conn_id = self.server.ws_manager.register_connection(self.connection, self.client_address)
    try:
        self._websocket_message_loop(conn_id)
    finally:
        self.server.ws_manager.unregister_connection(conn_id)

def _websocket_message_loop(self, conn_id):
    """Handle incoming WebSocket frames."""
    conn = self.server.ws_manager.connections.get(conn_id)
    if not conn:
        return
    
    while not conn.closed:
        try:
            # Read WebSocket frame header
            header = conn.socket.recv(2)
            if len(header) < 2:
                break
            
            byte1, byte2 = header[0], header[1]
            fin = (byte1 & 0x80) != 0
            opcode = byte1 & 0x0f
            masked = (byte2 & 0x80) != 0
            payload_len = byte2 & 0x7f
            
            # Handle ping (opcode 9) with pong (opcode 10)
            if opcode == 0x9:  # Ping
                pong_frame = bytes([0x8a, 0x00])  # FIN + PONG opcode, 0 payload
                conn.socket.sendall(pong_frame)
                continue
            
            # Read extended payload length if needed
            if payload_len == 126:
                ext_len = conn.socket.recv(2)
                payload_len = int.from_bytes(ext_len, 'big')
            elif payload_len == 127:
                ext_len = conn.socket.recv(8)
                payload_len = int.from_bytes(ext_len, 'big')
            
            # Read masking key if present
            mask_key = None
            if masked:
                mask_key = conn.socket.recv(4)
            
            # Read payload
            payload = conn.socket.recv(payload_len)
            
            # Unmask payload if needed
            if masked and mask_key:
                payload = bytearray(payload)
                for i in range(len(payload)):
                    payload[i] ^= mask_key[i % 4]
                payload = bytes(payload)
            
            # Handle close frame (opcode 8)
            if opcode == 0x8:
                break
            
        except Exception as e:
            break
```

---

## File: `dashboard.html`

### Change: Segmented Toggle (Lines 48-56)
**Purpose:** Replace ambiguous checkbox with explicit two-state toggle

**Before:**
```html
<label>
  <input type="checkbox" id="replay-mode-toggle" />
  Offline replay
</label>
Live telemetry mode
```

**After:**
```html
<div class="segmented-toggle" id="mode-toggle">
  <button class="toggle-button active" data-mode="live">
    Live Telemetry
  </button>
  <button class="toggle-button" data-mode="replay">
    Offline Replay
  </button>
</div>
```

---

## File: `dashboard.css`

### Addition: Segmented Toggle Styling
**Purpose:** Style the new mode toggle control

```css
.segmented-toggle {
  display: flex;
  border: 2px solid var(--accent-color);
  border-radius: 8px;
  overflow: hidden;
  margin: 0 auto;
}

.toggle-button {
  flex: 1;
  padding: 8px 16px;
  background: white;
  color: var(--text-color);
  border: none;
  cursor: pointer;
  font-size: 14px;
  font-weight: 500;
  transition: all 0.2s ease;
}

.toggle-button:hover {
  background: rgba(var(--accent-rgb), 0.05);
}

.toggle-button.active {
  background: var(--accent-color);
  color: white;
}

.toggle-button.active:hover {
  background: var(--accent-color);
  opacity: 0.9;
}
```

---

## File: `dashboard.js`

### Change 1: BLE Deduplication in renderDiscoveredDevices (Lines 1052-1121)
**Purpose:** Group BLE devices by name/MAC and show aggregated stats

```javascript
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
    // Group BLE devices by (name || MAC)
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
      const rssiValues = entry.rssi_values.sort((a, b) => a - b);
      const minRssi = rssiValues[0];
      const maxRssi = rssiValues[rssiValues.length - 1];
      const latestRssi = entry.rssi_values[entry.rssi_values.length - 1];
      
      const now = new Date();
      const lastSeenDate = new Date(entry.last_seen);
      const ageMs = now - lastSeenDate;
      let ageStr;
      if (ageMs < 60000) {
        ageStr = "now";
      } else if (ageMs < 3600000) {
        ageStr = `${Math.floor(ageMs / 60000)}m ago`;
      } else {
        ageStr = `${Math.floor(ageMs / 3600000)}h ago`;
      }
      
      addCell(row, entry.name);
      addCell(row, `${latestRssi} dBm (${minRssi}..${maxRssi})`);
      addCell(row, `${entry.count}x, ${ageStr}`);
    });
  } else {
    // AP clients: show individual entries
    count.textContent = `${devices.length} reported`;
    devices.forEach((device) => {
      const row = body.insertRow();
      addCell(row, device.mac_address || device.address);
      addCell(row, `${device.rssi || 0} dBm`);
      addCell(row, device.last_seen || "—");
    });
  }
}
```

### Change 2: Link Diagnostics Warning Badges (Lines 1416-1465)
**Purpose:** Highlight problematic links with visual warnings

```javascript
function renderNetworkCalibration(calibration) {
  const status = calibration.status || "idle";
  const participants = calibration.participants || [];
  const active = status === "running" || status === "collecting_results";
  
  // ... existing code ...
  
  const links = calibration.peer_links || [];
  const rows = links.map((link) => {
    const row = document.createElement("tr");
    const delivery = link.probe_delivery_percent ?? -1;
    const probeRssi = link.probe_rssi_dbm ?? 0;
    const ackRssi = link.ack_rssi_dbm ?? 0;
    
    // Apply warning styling for problematic links
    const isWarning = (delivery < 75 && delivery >= 0) || 
                      Math.abs(probeRssi - ackRssi) > 15;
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
}
```

### Change 3: WebSocketTransport Class (Lines 1830-1868)
**Purpose:** Implement auto-reconnecting WebSocket with REST fallback

```javascript
class WebSocketTransport {
  constructor() {
    this.ws = null;
    this.reconnectAttempt = 0;
    this.maxReconnectAttempt = 5;
    this.reconnectDelay = 1000;
    this.maxReconnectDelay = 15000;
    this.onStatus = null;  // Callback: (status) => {}
    this.onMessage = null; // Callback: (message) => {}
  }

  connect() {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      return;  // Already connected
    }
    
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${location.host}/ws/telemetry`;
    
    try {
      this.ws = new WebSocket(wsUrl);
      
      this.ws.onopen = () => {
        this.reconnectAttempt = 0;
        this.updateStatus('WebSocket live');
      };
      
      this.ws.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data);
          if (this.onMessage) {
            this.onMessage(message);
          }
        } catch (e) {
          console.error('WebSocket message parse error:', e);
        }
      };
      
      this.ws.onerror = () => {
        this.updateStatus('WebSocket error');
      };
      
      this.ws.onclose = () => {
        this.updateStatus('WebSocket disconnected');
        this.attemptReconnect();
      };
    } catch (e) {
      console.error('WebSocket connection failed:', e);
      this.updateStatus('WebSocket unavailable');
      this.attemptReconnect();
    }
  }

  disconnect() {
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    this.reconnectAttempt = 0;
  }

  attemptReconnect() {
    if (this.reconnectAttempt >= this.maxReconnectAttempt) {
      this.updateStatus('REST polling');
      return;  // Fall back to REST polling
    }
    
    this.reconnectAttempt += 1;
    const delay = Math.min(
      this.reconnectDelay * Math.pow(2, this.reconnectAttempt - 1),
      this.maxReconnectDelay
    );
    
    setTimeout(() => this.connect(), delay);
  }

  updateStatus(status) {
    if (this.onStatus) {
      this.onStatus(status);
    }
  }

  send(message) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(message));
    }
  }
}
```

### Change 4: WebSocket Transport Initialization (Lines 1869-1881)
**Purpose:** Initialize WebSocket and integrate with dashboard

```javascript
const wsTransport = new WebSocketTransport();

function handleWebSocketMessage(message) {
  if (message.type === 'frame') {
    const frameData = message.data;
    // Update diagnostics with new frame data
    updateDiagnosticsStreamWithFrame(frameData);
  } else if (message.type === 'calibration') {
    // Update calibration status
    const calibData = message.data;
    renderNetworkCalibration(calibData);
  } else if (message.type === 'event') {
    // Log anomaly event
    const eventData = message.data;
    addSignalEvent('anomaly', eventData.description, new Date(), eventData.type);
  }
}

function handleWebSocketStatus(status) {
  diagnosticsStream.textContent = status;
}

wsTransport.onMessage = handleWebSocketMessage;
wsTransport.onStatus = handleWebSocketStatus;
wsTransport.connect();
```

### Change 5: Segmented Toggle Event Handlers (Lines 2035-2049)
**Purpose:** Manage mode toggle and WebSocket lifecycle

```javascript
const modeToggle = document.querySelector("#mode-toggle");

modeToggle.addEventListener('click', (e) => {
  if (!e.target.classList.contains('toggle-button')) return;
  
  const mode = e.target.dataset.mode;
  
  // Update active button styling
  document.querySelectorAll('.toggle-button').forEach(btn => {
    btn.classList.remove('active');
  });
  e.target.classList.add('active');
  
  if (mode === 'live') {
    // Switch to live telemetry mode
    wsTransport.connect();
    // Resume live refresh interval
    if (refreshInterval) clearInterval(refreshInterval);
    refreshInterval = setInterval(() => refreshDashboard(), 2000);
  } else if (mode === 'replay') {
    // Switch to offline replay mode
    wsTransport.disconnect();
    // Stop live refresh, use replay controls instead
    if (refreshInterval) clearInterval(refreshInterval);
  }
});

// Set initial mode
document.querySelector('[data-mode="live"]').classList.add('active');
```

---

## Summary of Changes

| File | Type | Lines | Purpose |
|------|------|-------|---------|
| dashboard_server.py | Add Class | 554-583 | TokenBucketLimiter |
| dashboard_server.py | Add Class | 2060-2149 | WebSocketManager/Connection |
| dashboard_server.py | Add Method | 2256-2320 | WebSocket upgrade handler |
| dashboard_server.py | Modify | 2843-2857 | Rate limit check in do_POST |
| dashboard.html | Replace | 48-56 | Segmented toggle |
| dashboard.css | Add | — | Toggle styling |
| dashboard.js | Modify | 1052-1121 | BLE deduplication |
| dashboard.js | Modify | 1416-1465 | Link diagnostics warnings |
| dashboard.js | Add Class | 1830-1868 | WebSocketTransport |
| dashboard.js | Add Init | 1869-1881 | WebSocket initialization |
| dashboard.js | Add Handler | 2035-2049 | Toggle event handlers |

**Total Lines Added/Modified:** ~850 lines
**Files Modified:** 4
**New Classes:** 3 (TokenBucketLimiter, WebSocketManager, WebSocketTransport)
**New Methods:** 2 (WebSocket upgrade & message loop)
**UI Improvements:** 2 (Segmented toggle, link diagnostics)
**Backend Features:** 2 (Rate limiting, WebSocket)
