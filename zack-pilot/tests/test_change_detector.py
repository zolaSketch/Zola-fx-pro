# Tests: change detection — unchanged screens send nothing, crops, keyframes.
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.change_detector import ChangeDetector
from zack_pilot.frames import Frame, solid_frame


def frame_with_box(w=240, h=240, box=None, color=(200, 200, 200)):
    buf = bytearray(solid_frame(w, h, (30, 30, 30)).rgb)
    if box:
        x, y, bw, bh = box
        for yy in range(y, y + bh):
            i = (yy * w + x) * 3
            buf[i:i + bw * 3] = bytes(color) * bw
        return Frame(w, h, bytes(buf))
    return Frame(w, h, bytes(buf))


class TestChangeDetector(unittest.TestCase):
    def test_first_frame_is_keyframe(self):
        d = ChangeDetector()
        p = d.consider(frame_with_box())
        self.assertIsNotNone(p)
        self.assertTrue(p.is_keyframe)

    def test_unchanged_screen_sends_nothing(self):
        d = ChangeDetector()
        f = frame_with_box()
        d.consider(f)
        self.assertIsNone(d.consider(f))

    def test_small_change_sends_crop_not_keyframe(self):
        d = ChangeDetector()
        d.consider(frame_with_box())
        p = d.consider(frame_with_box(box=(20, 20, 20, 20)))
        self.assertIsNotNone(p)
        self.assertFalse(p.is_keyframe)
        self.assertLess(p.frame.width * p.frame.height, 240 * 240)

    def test_big_change_forces_keyframe(self):
        d = ChangeDetector(keyframe_fraction=0.3)
        d.consider(frame_with_box())
        p = d.consider(solid_frame(240, 240, (240, 240, 240)))
        self.assertTrue(p.is_keyframe)

    def test_stats_track_savings(self):
        d = ChangeDetector()
        f = frame_with_box()
        for _ in range(5):
            d.consider(f)
        self.assertEqual(d.stats["frames_seen"], 5)
        self.assertEqual(d.stats["packets_sent"], 1)


if __name__ == "__main__":
    unittest.main()
