# change_detector.py — frame differencing: send only changed regions / keyframes, cut upload cost.
"""Compares each captured frame against the last *sent* frame on a coarse grid.
Unchanged screens produce no packet at all; small changes produce a cropped
region packet; big changes (or a periodic timer) produce a full keyframe.
This is what makes the continuous feed cheap enough to keep open."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .frames import Frame


@dataclass
class FramePacket:
    frame: Frame                 # possibly cropped to changed bounding box
    is_keyframe: bool
    changed_fraction: float     # 0..1 of grid cells that changed
    regions: list[tuple[int, int, int, int]] = field(default_factory=list)  # px boxes
    seq: int = 0
    sent_at: float = 0.0


class ChangeDetector:
    def __init__(self, grid: int = 24, cell_threshold: float = 8.0,
                 keyframe_fraction: float = 0.55, keyframe_every_s: float = 2.0,
                 send_crops: bool = True):
        self.grid = grid
        self.cell_threshold = cell_threshold
        self.keyframe_fraction = keyframe_fraction
        self.keyframe_every_s = keyframe_every_s
        self.send_crops = send_crops
        self._last_fp: list[float] | None = None
        self._last_size: tuple[int, int] | None = None
        self._last_key_at = 0.0
        self._seq = 0
        self.stats = {"frames_seen": 0, "packets_sent": 0, "keyframes": 0,
                      "bytes_raw_seen": 0, "bytes_sent_est": 0}

    def fingerprint(self, frame: Frame) -> list[float]:
        """Average luminance per grid cell (cheap, resolution independent)."""
        g = self.grid
        cells = [0.0] * (g * g)
        counts = [0] * (g * g)
        w, h, rgb = frame.width, frame.height, frame.rgb
        step_x = max(1, w // (g * 4))
        step_y = max(1, h // (g * 4))
        for y in range(0, h, step_y):
            cy = min(g - 1, y * g // h)
            row = y * w * 3
            for x in range(0, w, step_x):
                cx = min(g - 1, x * g // w)
                i = row + x * 3
                lum = 0.299 * rgb[i] + 0.587 * rgb[i + 1] + 0.114 * rgb[i + 2]
                idx = cy * g + cx
                cells[idx] += lum
                counts[idx] += 1
        return [cells[i] / counts[i] if counts[i] else 0.0 for i in range(g * g)]

    def consider(self, frame: Frame, force_keyframe: bool = False) -> FramePacket | None:
        """Return a packet to send, or None if the screen is unchanged."""
        self.stats["frames_seen"] += 1
        self.stats["bytes_raw_seen"] += frame.size
        fp = self.fingerprint(frame)
        now = time.monotonic()
        need_key_time = (now - self._last_key_at) >= self.keyframe_every_s
        if self._last_fp is None or self._last_size != (frame.width, frame.height) \
                or force_keyframe or need_key_time:
            return self._emit(frame, fp, 1.0, True, frame.region and [frame.region] or
                              [(0, 0, frame.width, frame.height)])
        changed = [i for i, (a, b) in enumerate(zip(fp, self._last_fp, strict=False))
                   if abs(a - b) > self.cell_threshold]
        frac = len(changed) / len(fp)
        if not changed:
            return None
        if frac >= self.keyframe_fraction:
            return self._emit(frame, fp, frac, True,
                              [(0, 0, frame.width, frame.height)])
        # bounding box of changed cells, padded
        g = self.grid
        cw, ch = frame.width / g, frame.height / g
        xs = [i % g for i in changed]; ys = [i // g for i in changed]
        x0 = max(0, int(min(xs) * cw - cw)); x1 = min(frame.width, int((max(xs) + 1) * cw + cw))
        y0 = max(0, int(min(ys) * ch - ch)); y1 = min(frame.height, int((max(ys) + 1) * ch + ch))
        box = (x0, y0, x1 - x0, y1 - y0)
        send_frame = frame.crop(*box) if self.send_crops else frame
        return self._emit(send_frame, fp, frac, False, [box], full_frame=frame)

    def _emit(self, frame: Frame, fp, frac, is_key, regions, full_frame=None) -> FramePacket:
        self._seq += 1
        self._last_fp = fp
        if full_frame is not None:
            self._last_size = (full_frame.width, full_frame.height)
        else:
            self._last_size = (frame.width, frame.height)
        if is_key:
            self._last_key_at = time.monotonic()
            self.stats["keyframes"] += 1
        self.stats["packets_sent"] += 1
        self.stats["bytes_sent_est"] += frame.size // 6  # rough compressed estimate
        return FramePacket(frame=frame, is_keyframe=is_key, changed_fraction=frac,
                           regions=regions, seq=self._seq, sent_at=time.monotonic())

    def reset(self) -> None:
        self._last_fp = None
        self._last_size = None
        self._last_key_at = 0.0
