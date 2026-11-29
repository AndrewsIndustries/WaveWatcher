#!/usr/bin/env bash
set -euo pipefail

DEVICE="${1:-/dev/sda1}"
MOUNT_PATH="/mnt/t7_nvr"
RETENTION_DAYS="14"

mkdir -p "$MOUNT_PATH"
if ! mountpoint -q "$MOUNT_PATH"; then
  mount -o noatime,nodiratime "$DEVICE" "$MOUNT_PATH"
fi

mkdir -p "$MOUNT_PATH/clips" "$MOUNT_PATH/csi_3d_logs" "$MOUNT_PATH/backups"

# Ring-buffer cleanup when retention days are exceeded
find "$MOUNT_PATH/clips" -type f -mtime +"$RETENTION_DAYS" -delete
find "$MOUNT_PATH/csi_3d_logs" -type f -mtime +"$RETENTION_DAYS" -delete

echo "Samsung T7 ready at $MOUNT_PATH (retention: ${RETENTION_DAYS}d)"
