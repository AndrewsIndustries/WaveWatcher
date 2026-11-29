import json
import os
import time
from pathlib import Path

CSI_LOG_DIR = Path(os.environ.get("CSI_LOG_DIR", Path.home() / "Videos" / "CSI RADAR" / "csi_3d_logs"))
ROOM_W = 8
ROOM_D = 6
ROOM_H = 3

def fuse_csi_links(link_frames: list[dict]) -> dict:
    """Compute weighted centroid across perturbed multi-node Fresnel links."""
    CSI_LOG_DIR.mkdir(parents=True, exist_ok=True)
    if not link_frames:
        return {"targets": []}

    wx, wy, wz, total_w = 0.0, 0.0, 0.0, 0.0
    for lf in link_frames:
        weight = max(0.01, float(lf.get("variance", 0.0)))
        mid_x = (lf["tx_pos"]["x"] + lf["rx_pos"]["x"]) * 0.5
        mid_y = (lf["tx_pos"]["y"] + lf["rx_pos"]["y"]) * 0.5
        mid_z = (lf["tx_pos"]["z"] + lf["rx_pos"]["z"]) * 0.5
        wx += mid_x * weight
        wy += mid_y * weight
        wz += mid_z * weight
        total_w += weight

    target = {
        "x": round(max(0.0, min(ROOM_W, wx / total_w)), 2),
        "y": round(max(0.4, min(ROOM_H, wy / total_w)), 2),
        "z": round(max(0.0, min(ROOM_D, wz / total_w)), 2),
        "ts": time.time(),
    }

    log_file = CSI_LOG_DIR / time.strftime("csi_%Y-%m-%d.jsonl")
    with open(log_file, "a", encoding="utf-8") as fp:
        fp.write(json.dumps(target) + "\n")

    return {"targets": [target]}
