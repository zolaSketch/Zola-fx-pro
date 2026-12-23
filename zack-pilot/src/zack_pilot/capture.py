# capture.py — screen capture backends: Windows GDI (real), Pillow/mss when present, synthetic for tests.
"""Backend priority on Windows: WindowsGDI (pure ctypes, no packages needed)
→ Pillow ImageGrab → MSS. On other OSes: Pillow → MSS → Synthetic (headless /
benchmark / tests). Every backend returns RGB `Frame`s and never writes to disk."""
from __future__ import annotations

import contextlib
import platform
import sys
import threading
import time
from typing import Protocol

from .frames import Frame, solid_frame


class CaptureBackend(Protocol):
    name: str

    def grab(self) -> Frame: ...
    def close(self) -> None: ...


class SyntheticCapture:
    """Deterministic animated screen: a moving box + blinking cursor.

    Used for tests and the offline benchmark so the whole pipeline (change
    detection, live feed, executor) can run on any machine with no display.
    It is clearly labelled synthetic everywhere it is used."""

    name = "synthetic"

    def __init__(self, width: int = 640, height: int = 400):
        self.width, self.height = width, height
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self.frames_taken = 0

    def grab(self) -> Frame:
        with self._lock:
            self.frames_taken += 1
            n = self.frames_taken
        w, h = self.width, self.height
        buf = bytearray(solid_frame(w, h).rgb)
        # moving box (changes every frame so change detection sees motion)
        bw, bh = min(90, w), min(50, h)
        bx = (n * 7) % max(1, w - bw + 1)
        by = (n * 3) % max(1, h - bh + 1)
        for y in range(by, by + bh):
            row = (y * w + bx) * 3
            buf[row:row + bw * 3] = bytes((220, 90, 40)) * bw
        # blinking text caret at left edge
        if n % 4 < 2:
            for y in range(min(20, h), min(44, h)):
                i = (y * w + 16) * 3
                buf[i:i + 3] = b"\xff\xff\xff"
        return Frame(w, h, bytes(buf), time.monotonic() - self._t0, (0, 0, w, h))

    def close(self) -> None:
        pass


class PillowCapture:
    """Windows/macOS/Linux via Pillow's ImageGrab (Windows: native GDI)."""

    name = "pillow-imagegrab"

    def __init__(self):
        from PIL import ImageGrab  # noqa: F401  (raises if unavailable)
        self._grab = ImageGrab.grab

    def grab(self) -> Frame:
        from PIL import ImageGrab

        img = ImageGrab.grab().convert("RGB")
        w, h = img.size
        return Frame(w, h, img.tobytes(), time.monotonic(), (0, 0, w, h))

    def close(self) -> None:
        pass


class MssCapture:
    name = "mss"

    def __init__(self):
        import mss  # noqa: F401

        self._sct = mss.mss()

    def grab(self) -> Frame:
        mon = self._sct.monitors[1]
        shot = self._sct.grab(mon)
        # mss gives BGRA rows with padding == width*4
        w, h = shot.width, shot.height
        raw = shot.bgra
        out = bytearray(w * h * 3)
        for y in range(h):
            src_row = y * w * 4
            dst_row = y * w * 3
            for x in range(w):
                s, d = src_row + x * 4, dst_row + x * 3
                out[d], out[d + 1], out[d + 2] = raw[s + 2], raw[s + 1], raw[s]
        return Frame(w, h, bytes(out), time.monotonic(),
                     (mon["left"], mon["top"], w, h))

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._sct.close()


class WindowsGdiCapture:
    """Real Windows screen capture with pure `ctypes` (GDI BitBlt → BGRA → RGB).

    Needs no third-party packages. This is the default backend on Windows 11.
    Only constructs on win32; raises elsewhere."""

    name = "windows-gdi"

    def __init__(self):
        if sys.platform != "win32":
            raise RuntimeError("WindowsGdiCapture is Windows-only")
        import ctypes

        self._ct = ctypes
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        u.SetProcessDPIAware()
        self._u, self._g = u, g
        self._w = u.GetSystemMetrics(0)  # SM_CXSCREEN
        self._h = u.GetSystemMetrics(1)  # SM_CYSCREEN
        if self._w <= 0 or self._h <= 0:
            raise RuntimeError("could not determine screen size")

    def grab(self) -> Frame:
        ct, u, g = self._ct, self._u, self._g
        w, h = self._w, self._h
        hdc_screen = u.GetDC(0)
        hdc_mem = g.CreateCompatibleDC(hdc_screen)
        hbmp = g.CreateCompatibleBitmap(hdc_screen, w, h)
        try:
            g.SelectObject(hdc_mem, hbmp)
            SRCCOPY = 0x00CC0020
            CAPTUREBLT = 0x40000000
            if not g.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, SRCCOPY | CAPTUREBLT):
                raise RuntimeError("BitBlt failed (screen capture blocked?)")
            class BITMAPINFOHEADER(ct.Structure):
                _fields_ = [("biSize", ct.c_ulong), ("biWidth", ct.c_long),
                            ("biHeight", ct.c_long), ("biPlanes", ct.c_ushort),
                            ("biBitCount", ct.c_ushort), ("biCompression", ct.c_ulong),
                            ("biSizeImage", ct.c_ulong), ("biXPelsPerMeter", ct.c_long),
                            ("biYPelsPerMeter", ct.c_long), ("biClrUsed", ct.c_ulong),
                            ("biClrImportant", ct.c_ulong)]

            class BITMAPINFO(ct.Structure):
                _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                            ("bmiColors", ct.c_ulong * 1)]

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ct.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # negative = top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            buf = ct.create_string_buffer(w * h * 4)
            got = g.GetDIBits(hdc_screen, hbmp, 0, h, buf, ct.byref(bmi), 0)  # DIB_RGB_COLORS=0
            if not got:
                raise RuntimeError("GetDIBits failed")
            bgra = buf.raw
        finally:
            g.DeleteObject(hbmp)
            g.DeleteDC(hdc_mem)
            u.ReleaseDC(0, hdc_screen)
        out = bytearray(w * h * 3)
        step = 4
        for i in range(w * h):
            s, d = i * step, i * 3
            out[d], out[d + 1], out[d + 2] = bgra[s + 2], bgra[s + 1], bgra[s]
        return Frame(w, h, bytes(out), time.monotonic(), (0, 0, w, h))

    def close(self) -> None:
        pass


def describe_backends() -> list[dict]:
    """Human-readable availability report for `zack-pilot doctor`."""
    rows = []
    for cls, label in [(WindowsGdiCapture, "Windows GDI (ctypes)"),
                       (PillowCapture, "Pillow ImageGrab"), (MssCapture, "mss")]:
        try:
            probe = cls()
            f = probe.grab()
            probe.close()
            rows.append({"backend": label, "ok": True,
                         "detail": f"{f.width}x{f.height}"})
        except Exception as e:  # noqa: BLE001 - report, don't crash
            rows.append({"backend": label, "ok": False, "detail": f"{type(e).__name__}: {e}"})
    rows.append({"backend": "Synthetic (tests/benchmark/headless)", "ok": True,
                 "detail": "640x400 animated test screen"})
    return rows


def default_capture(allow_synthetic: bool = True) -> CaptureBackend:
    """Pick the best available real backend; fall back to synthetic only if asked/needed."""
    candidates = []
    if sys.platform == "win32":
        candidates += [WindowsGdiCapture, PillowCapture, MssCapture]
    else:
        candidates += [PillowCapture, MssCapture]
    errors = []
    for cls in candidates:
        try:
            backend = cls()
            backend.grab()  # probe: construction alone can succeed on headless systems
            return backend
        except Exception as e:  # noqa: BLE001
            errors.append(f"{cls.__name__}: {e}")
    if allow_synthetic:
        return SyntheticCapture()
    raise RuntimeError("no screen capture backend available: " + "; ".join(errors))


def platform_name() -> str:
    return f"{platform.system()} {platform.release()} ({sys.platform})"
