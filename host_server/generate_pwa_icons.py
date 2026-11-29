import math
import struct
import zlib
from pathlib import Path


OUTPUT_DIR = Path(__file__).with_name("icons")
BACKGROUND = (16, 24, 32, 255)
ACCENT = (126, 224, 195, 255)


def _chunk(kind, data):
    checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)


def make_icon(size, destination):
    pixels = bytearray(size * size * 4)
    center = (size - 1) / 2
    scale = size / 192
    inner_radius = 49 * scale

    def paint(x, y, color):
        if 0 <= x < size and 0 <= y < size:
            offset = (y * size + x) * 4
            pixels[offset : offset + 4] = bytes(color)

    for y in range(size):
        for x in range(size):
            dx = x - center
            dy = y - center
            radius = math.hypot(dx, dy)
            if radius <= 89 * scale:
                paint(x, y, BACKGROUND)
                if 53 * scale <= radius <= 58 * scale:
                    paint(x, y, ACCENT)
                elif 68 * scale <= radius <= 72 * scale:
                    paint(x, y, ACCENT)

    # A clean, block-drawn W keeps the icon legible when scaled down.
    points = [
        (55, 79), (65, 79), (76, 115), (88, 88),
        (96, 88), (108, 115), (119, 79), (129, 79),
        (112, 132), (104, 132), (92, 104), (80, 132),
        (72, 132),
    ]
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
        steps = max(abs(x2 - x1), abs(y2 - y1), 1) * 3
        for index in range(steps + 1):
            t = index / steps
            px = round((x1 + (x2 - x1) * t) * scale)
            py = round((y1 + (y2 - y1) * t) * scale)
            for oy in range(-round(2 * scale), round(2 * scale) + 1):
                for ox in range(-round(2 * scale), round(2 * scale) + 1):
                    paint(px + ox, py + oy, ACCENT)

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        start = y * size * 4
        rows.extend(pixels[start : start + size * 4])
    image = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">2I5B", size, size, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(rows), level=9))
        + _chunk(b"IEND", b"")
    )
    destination.write_bytes(image)


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for size, name in (
        (180, "apple-touch-icon.png"),
        (192, "wavewatcher-192.png"),
        (512, "wavewatcher-512.png"),
    ):
        make_icon(size, OUTPUT_DIR / name)


if __name__ == "__main__":
    main()
