"""Generate the frontend favicon (16x16 navy #1e3a8a) as a valid .ico.

Pure-stdlib construction: a PNG payload wrapped in the ICO container, so no
Pillow dependency is introduced to the project.
"""

import os
import struct
import zlib

W = H = 16
COLOR = (30, 58, 138, 255)  # navy #1e3a8a — the site's classic theme primary


def _chunk(tag, data):
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def make_png():
    ihdr = struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0)
    rows = b""
    for _ in range(H):
        row = bytes(COLOR) * W
        rows += b"\x00" + row
    idat = zlib.compress(rows, 9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def make_ico():
    png = make_png()
    ico = struct.pack("<HHH", 0, 1, 1)  # reserved, type=icon, count=1
    ico += struct.pack(
        "<BBBBHHII",
        W,          # width
        H,          # height
        0,          # palette
        0,          # reserved
        1,          # color planes
        32,         # bits per pixel
        len(png),   # data size
        22,         # data offset (6 + 16)
    )
    ico += png
    return ico


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root (tools/ lives in school_backend/)
    out = os.path.join(root, "school_frontend", "public", "favicon.ico")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(make_ico())
    print("wrote", out, os.path.getsize(out), "bytes")
