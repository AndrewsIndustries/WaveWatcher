#!/usr/bin/env bash
set -euo pipefail

STORAGE_PATH="C:\Users\andre\Videos\CSI RADAR"
RETENTION_DAYS="14"

mkdir -p "$STORAGE_PATH/clips" "$STORAGE_PATH/csi_3d_logs" "$STORAGE_PATH/backups"

# Ring-buffer cleanup when retention days are exceeded
find "$STORAGE_PATH/clips" -type f -mtime +"$RETENTION_DAYS" -delete
find "$STORAGE_PATH/csi_3d_logs" -type f -mtime +"$RETENTION_DAYS" -delete

echo "Host storage ready at $STORAGE_PATH (retention: ${RETENTION_DAYS}d)"
