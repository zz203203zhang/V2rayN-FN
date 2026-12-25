#!/usr/bin/env python3
"""Generate PNG icons for v2rayn-fn using Python stdlib only."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

# 5x7 pixel bitmap glyphs for "V", "2", "N"
GLYPHS = {
    "V": [
        "10001",
        "10001",
        "10001",
        "10001",
        "10001",
        "01010",
        "00100",
    ],
    "2": [
        "01110",
        "10001",
        "00001",
        "00110",
        "01000",
        "10000",
        "11111",
    ],
    "N": [
        "10001",
        "11001",
        "10101",
        "10011",
        "10001",
        "10001",
        "10001",
    ],
}


def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    chunk = chunk_type + data
    return struct.pack(">I", len(data)) + chunk + struct.pack(">I", zlib.crc32(chunk) & 0xFFFFFFFF)


def encode_rgba_png(size: int, pixels: bytearray) -> bytes:
    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        start = y * stride
        raw.extend(pixels[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", idat)
        + png_chunk(b"IEND", b"")
    )


def render_icon(size: int) -> bytes:
    pixels = bytearray(size * size * 4)
    margin = size * 0.06
    half = size / 2.0
    box_half = half - margin
    radius = size * 0.20
    inner_half = box_half - radius

    for y in range(size):
        for x in range(size):
            px = x + 0.5
            py = y + 0.5
            dx = max(abs(px - half) - inner_half, 0.0)
            dy = max(abs(py - half) - inner_half, 0.0)
            dist = math.hypot(dx, dy) - radius

            if dist > 0.75:
                alpha = 0
            elif dist > -0.75:
                alpha = int(max(0.0, min(1.0, (0.75 - dist) / 1.5)) * 255)
            else:
                alpha = 255

            t = (px + py) / (2.0 * size)
            # Deep navy (#0b1f3a) -> vibrant teal (#0ea5a4)
            r = int(11 * (1.0 - t) + 14 * t)
            g = int(31 * (1.0 - t) + 165 * t)
            b = int(58 * (1.0 - t) + 164 * t)

            # Subtle inner highlight ring
            if -size * 0.03 < dist <= 0 and alpha > 0:
                r = min(255, r + 28)
                g = min(255, g + 34)
                b = min(255, b + 36)

            idx = (y * size + x) * 4
            pixels[idx] = r
            pixels[idx + 1] = g
            pixels[idx + 2] = b
            pixels[idx + 3] = alpha

    # Draw crisp "V2N" centered
    text = "V2N"
    cell = max(2, int(round(size / 26)))
    glyph_w = 5 * cell
    glyph_h = 7 * cell
    gap = max(1, cell)
    total_w = len(text) * glyph_w + (len(text) - 1) * gap
    start_x = (size - total_w) // 2
    start_y = (size - glyph_h) // 2

    for gi, ch in enumerate(text):
        bitmap = GLYPHS[ch]
        gx = start_x + gi * (glyph_w + gap)
        for row_idx, row in enumerate(bitmap):
            for col_idx, bit in enumerate(row):
                if bit != "1":
                    continue
                x0 = gx + col_idx * cell
                y0 = start_y + row_idx * cell
                for py in range(y0, min(size, y0 + cell)):
                    for px in range(x0, min(size, x0 + cell)):
                        idx = (py * size + px) * 4
                        if pixels[idx + 3] > 0:
                            pixels[idx] = 248
                            pixels[idx + 1] = 250
                            pixels[idx + 2] = 252

    return encode_rgba_png(size, pixels)


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    outputs = [
        (root / "ICON.PNG", 64),
        (root / "ICON_256.PNG", 256),
        (root / "app" / "ui" / "images" / "panel_64.png", 64),
        (root / "app" / "ui" / "images" / "panel_128.png", 128),
        (root / "app" / "ui" / "images" / "panel_256.png", 256),
    ]
    for path, size in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(render_icon(size))
        print(f"Generated {path.relative_to(root)} ({size}x{size})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
