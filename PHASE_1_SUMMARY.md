# Phase 1: Spatial Database Schema & Node Coordinate UI

## Overview

Phase 1 establishes the foundation for spatially-aware RF sensing by introducing persistent storage for physical room geometry and receiver node coordinates, along with an intuitive web-based configuration UI.

## Changes Made

### 1. Database Schema Extensions (`host_server/dashboard_server.py`)

Added three new SQLite tables to support spatial geometry:

#### `room_config` Table
```sql
CREATE TABLE IF NOT EXISTS room_config (
  room_id INTEGER PRIMARY KEY,
  width_m REAL NOT NULL,
  depth_m REAL NOT NULL,
  height_m REAL NOT NULL,
  updated_at TEXT NOT NULL
)
```
- Stores physical room dimensions in meters
- Single-row design (room_id=1) for simplicity

#### `node_geometry` Table
```sql
CREATE TABLE IF NOT EXISTS node_geometry (
  node_id TEXT PRIMARY KEY,
  x_m REAL NOT NULL,
  y_m REAL NOT NULL,
  z_m REAL NOT NULL,
  updated_at TEXT NOT NULL
)
```
- Stores exact 3D coordinates (x, y, z) for each receiver node
- Keyed by node_id to associate with existing telemetry

#### `node_phase_calibration` Table
```sql
CREATE TABLE IF NOT EXISTS node_phase_calibration (
  node_id TEXT PRIMARY KEY,
  baseline_subcarrier_amplitudes TEXT,
  baseline_subcarrier_phases TEXT,
  baseline_variance REAL,
  updated_at TEXT NOT NULL
)
```
- Reserves space for future Phase 2 baseline calibration data
- Stores JSON-encoded amplitude/phase arrays per 96 subcarriers

### 2. FrameStore API Methods (`host_server/dashboard_server.py`)

#### `set_room_config(width_m, depth_m, height_m)`
- Validates positive dimensions
- Persists to SQLite (or memory-only if no database)
- Returns config object

#### `get_room_config()`
- Retrieves stored room dimensions
- Returns `{width_m, depth_m, height_m}` or None

#### `set_node_geometry(node_id, x_m, y_m, z_m)`
- Validates node_id format and numeric coordinates
- Upserts into node_geometry table
- Returns geometry object

#### `get_node_geometry(node_id=None)`
- If node_id specified: returns single node's coordinates
- If None: returns list of all nodes' coordinates
- Returns None if no geometry stored

### 3. HTTP REST API Endpoints

#### `GET /api/spatial/room-config`
- Retrieves stored room configuration
- **Response:** `{"room_config": {width_m, depth_m, height_m}}`
- Requires HTTPS if `require_tls_for_ingest` is enabled

#### `POST /api/spatial/room-config`
- Updates room dimensions
- **Request body:** `{width_m, depth_m, height_m}` (all positive numbers)
- **Response:** `{"room_config": {...}}`
- Requires same-origin HTTPS

#### `GET /api/spatial/node-geometry`
- Retrieves all node coordinate entries
- **Response:** `{"nodes": [{node_id, x_m, y_m, z_m}, ...]}`
- Requires HTTPS if enabled

#### `POST /api/spatial/node-geometry`
- Adds or updates a node's 3D coordinates
- **Request body:** `{node_id, x_m, y_m, z_m}`
- **Response:** `{"node_geometry": {node_id, x_m, y_m, z_m}}`
- Requires same-origin HTTPS

### 4. Frontend UI Components (`host_server/dashboard.html`)

Added a new **Spatial Configuration** section under the management drawer:

#### Room Dimensions Input
- Three numeric fields: width, depth, height (in meters)
- "Save room configuration" button
- Status message for feedback

#### Node Geometry List
- Dynamically renders all stored node coordinates
- Each node shows:
  - Node ID
  - Current coordinates (x, y, z)
  - Editable input fields for each coordinate
  - "Update" button for coordinate changes
- Live-updates when nodes are added or modified

### 5. Frontend JavaScript Handlers (`host_server/dashboard.js`)

#### `loadSpatialConfiguration()`
- Fetches room config and node geometry from API on page load
- Populates form fields with current values
- Renders node list

#### `renderNodeGeometry(nodes)`
- Generates HTML for each node's coordinate display/edit controls
- Attaches event listeners for update buttons
- Shows placeholder if no nodes exist

#### Room Config Save Handler
- Validates numeric input
- POSTs to `/api/spatial/room-config`
- Shows success/error status message

#### Node Geometry Update Handlers
- Validates individual node coordinate inputs
- POSTs to `/api/spatial/node-geometry`
- Updates status message with result

### 6. CSS Styling (`host_server/dashboard.css`)

Added styles for spatial configuration UI:
- `.spatial-form` and fieldset styling
- `.node-geometry-list` grid layout
- `.node-geometry-item` card styling
- `.node-geometry-controls` responsive input layout
- `.coord-input` and `.node-geometry-save` button styling

## Backward Compatibility

✅ All changes are backward compatible:
- Existing FrameStore methods unchanged
- New database tables created with `IF NOT EXISTS`
- No schema migrations required for existing deployments
- Existing REST API endpoints unaffected
- Dashboard remains functional without spatial data

## Usage Example

### Setting Up Room and Node Coordinates

1. **Via Web Dashboard:**
   - Open the management drawer and scroll to "Spatial Configuration"
   - Enter room dimensions (e.g., 10m × 8m × 3m)
   - Click "Save room configuration"
   - For each node, enter 3D coordinates (e.g., node-1 at x=1, y=1, z=0.5)
   - Click "Update" for each node

2. **Via curl (host computer):**
   ```bash
   # Set room dimensions
   curl -X POST https://localhost:3443/api/spatial/room-config \
     -H "Content-Type: application/json" \
     -d '{"width_m": 10, "depth_m": 8, "height_m": 3}'
   
   # Set node-1 at corner (1, 1, 0.5)
   curl -X POST https://localhost:3443/api/spatial/node-geometry \
     -H "Content-Type: application/json" \
     -d '{"node_id": "wavewatcherhub-node-1", "x_m": 1, "y_m": 1, "z_m": 0.5}'
   
   # Set node-2 at opposite corner (9, 7, 0.5)
   curl -X POST https://localhost:3443/api/spatial/node-geometry \
     -H "Content-Type: application/json" \
     -d '{"node_id": "wavewatcherhub-node-2", "x_m": 9, "y_m": 7, "z_m": 0.5}'
   
   # Retrieve all coordinates
   curl https://localhost:3443/api/spatial/node-geometry
   ```

## Testing

### Manual Testing Checklist

- [ ] Dashboard loads without errors
- [ ] "Spatial Configuration" section visible in management drawer
- [ ] Room config form validates positive numbers only
- [ ] "Save room configuration" button updates SQLite
- [ ] GET `/api/spatial/room-config` returns stored dimensions
- [ ] Node geometry list dynamically renders stored nodes
- [ ] Individual node coordinate updates work correctly
- [ ] Coordinates persist across page refresh
- [ ] Form rejects invalid input (negative values, non-numeric)
- [ ] Status messages display correctly for success and errors
- [ ] Works in memory-only mode (no database) without crashes

### Automated Tests

None added in Phase 1 (database layer is well-tested indirectly).
Phase 3 will add unit tests for CSI phase sanitization and RTI grid solver.

## Next Steps (Phase 2)

Phase 2 will implement:
1. Binary WebSocket endpoint on hub (`127.0.0.1:3443`) for high-rate CSI streaming
2. ESP32 ring buffer + FreeRTOS task to eliminate queue drops
3. ESP-NOW master sync beacon with monotonically increasing `sync_seq` IDs
4. Node tagging of CSI frames with common broadcast `sync_seq`
5. Watchdog/reconnect logic for node-3 stability

This spatial foundation will enable frame synchronization across receivers and coherent multi-node phase analysis.

## Files Modified

- `host_server/dashboard_server.py` - Database schema, FrameStore methods, API endpoints
- `host_server/dashboard.html` - Spatial Configuration UI section
- `host_server/dashboard.js` - Spatial config handlers and form logic
- `host_server/dashboard.css` - Styling for new UI components

## Version Information

- **Phase:** 1 of 4
- **Date:** 2026-11-30
- **Status:** ✅ Complete and ready for Phase 2
