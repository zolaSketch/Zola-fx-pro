# frames.py — screen frame representation, downscaling and PNG/JPEG encoding (stdlib-first).
"""A Frame is raw RGB bytes. Encoding uses Pillow when installed (JPEG, fast
downsizing) and otherwise a stdlib PNG encoder (zlib) + pure-Python box
downscale, so the core pipeline runs with zero third-party packages."""
from __future__ import annotations

import base64
import io
import struct
import zlib
from dataclasses import dataclass


@dataclass
class Frame:
    width: int
    height: int
    rgb: bytes  # row-major RGB, len == width*height*3
    timestamp: float = 0.0
    region: tuple[int, int, int, int] | None = None  # (x, y, w, h) on the real screen

    def __post_init__(self):
        if len(self.rgb) != self.width * self.height * 3:
            raise ValueError(f"rgb buffer {len(self.rgb)} != {self.width}x{self.height}x3")

    @property
    def size(self) -> int:
        return len(self.rgb)

    def crop(self, x: int, y: int, w: int, h: int) -> Frame:
        x, y = max(0, x), max(0, y)
        w, h = min(w, self.width - x), min(h, self.height - y)
        if w <= 0 or h <= 0:
            raise ValueError("empty crop")
        stride = self.width * 3
        out = bytearray(w * h * 3)
        for row in range(h):
            src = (y + row) * stride + x * 3
            out[row * w * 3:(row + 1) * w * 3] = self.rgb[src:src + w * 3]
        ox, oy = (self.region[0], self.region[1]) if self.region else (0, 0)
        return Frame(w, h, bytes(out), self.timestamp, (ox + x, oy + y, w, h))

    def downscale(self, max_w: int, max_h: int) -> Frame:
        if self.width <= max_w and self.height <= max_h:
            return self
        try:
            from PIL import Image

            img = Image.frombytes("RGB", (self.width, self.height), self.rgb)
            img.thumbnail((max_w, max_h), Image.LANCZOS)
            w, h = img.size
            return Frame(w, h, img.tobytes(), self.timestamp, self.region)
        except Exception:
            pass
        # Pure-python box downscale by integer stride (good enough for tests/headless).
        factor = max(self.width / max_w, self.height / max_h, 1.0)
        f = int(factor) or 1
        nw, nh = max(1, self.width // f), max(1, self.height // f)
        out = bytearray(nw * nh * 3)
        for yy in range(nh):
            for xx in range(nw):
                sr = sg = sb = n = 0
                for dy in range(f):
                    base = ((yy * f + dy) * self.width + xx * f) * 3
                    for dx in range(f):
                        i = base + dx * 3
                        if i + 2 < len(self.rgb):
                            sr += self.rgb[i]; sg += self.rgb[i + 1]; sb += self.rgb[i + 2]; n += 1
                o = (yy * nw + xx) * 3
                out[o], out[o + 1], out[o + 2] = sr // n, sg // n, sb // n
        return Frame(nw, nh, bytes(out), self.timestamp, self.region)

    def to_png(self) -> bytes:
        try:
            from PIL import Image

            buf = io.BytesIO()
            Image.frombytes("RGB", (self.width, self.height), self.rgb).save(buf, format="PNG")
            return buf.getvalue()
        except Exception:
            return encode_png_stdlib(self.rgb, self.width, self.height)

    def to_jpeg(self, quality: int = 70) -> bytes:
        try:
            from PIL import Image

            buf = io.BytesIO()
            Image.frombytes("RGB", (self.width, self.height), self.rgb).save(
                buf, format="JPEG", quality=quality)
            return buf.getvalue()
        except Exception:
            return self.to_png()  # providers accept PNG too

    def to_b64(self, prefer_jpeg: bool = True) -> tuple[str, str]:
        if prefer_jpeg:
            data, mime = self.to_jpeg(), "image/jpeg"
        else:
            data, mime = self.to_png(), "image/png"
        return mime, base64.b64encode(data).decode("ascii")

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        i = (y * self.width + x) * 3
        return self.rgb[i], self.rgb[i + 1], self.rgb[i + 2]


def encode_png_stdlib(rgb: bytes, w: int, h: int) -> bytes:
    """Minimal PNG encoder using only zlib/struct (filter 0 per row)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += rgb[y * stride:(y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def solid_frame(w: int, h: int, color=(24, 26, 32)) -> Frame:
    return Frame(w, h, bytes(color) * (w * h))
