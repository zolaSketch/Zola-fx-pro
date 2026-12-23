# Tests: frame encoding/downscale/crop and capture backends.
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zack_pilot.capture import SyntheticCapture, default_capture
from zack_pilot.frames import Frame, encode_png_stdlib, solid_frame


class TestFrames(unittest.TestCase):
    def test_png_stdlib_header_and_roundtrip_size(self):
        png = encode_png_stdlib(solid_frame(8, 8, (10, 20, 30)).rgb, 8, 8)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IHDR", png)
        self.assertIn(b"IEND", png)

    def test_frame_validates_buffer(self):
        with self.assertRaises(ValueError):
            Frame(4, 4, b"too short")

    def test_crop_keeps_region_offset(self):
        f = Frame(10, 10, bytes([7] * 300), 0.0, (100, 200, 10, 10))
        c = f.crop(2, 3, 4, 4)
        self.assertEqual((c.width, c.height), (4, 4))
        self.assertEqual(c.region, (102, 203, 4, 4))
        self.assertEqual(len(c.rgb), 4 * 4 * 3)

    def test_downscale_never_upscales(self):
        f = solid_frame(8, 8)
        d = f.downscale(80, 80)
        self.assertEqual((d.width, d.height), (8, 8))
        big = solid_frame(800, 600, (200, 100, 50))
        d2 = big.downscale(200, 200)
        self.assertLessEqual(d2.width, 200)
        self.assertLessEqual(d2.height, 200)

    def test_b64(self):
        mime, b64 = solid_frame(4, 4).to_b64()
        self.assertIn("image/", mime)
        self.assertTrue(b64)


class TestCapture(unittest.TestCase):
    def test_synthetic_frames_animate(self):
        c = SyntheticCapture(120, 90)
        a, b = c.grab(), c.grab()
        self.assertEqual((a.width, a.height), (120, 90))
        self.assertNotEqual(a.rgb, b.rgb)

    def test_synthetic_small_sizes_do_not_overflow(self):
        for w, h in [(16, 12), (64, 48), (640, 400)]:
            f = SyntheticCapture(w, h).grab()
            self.assertEqual(len(f.rgb), w * h * 3)

    def test_default_capture_returns_backend(self):
        cap = default_capture(allow_synthetic=True)
        f = cap.grab()
        self.assertGreater(f.width, 0)
        cap.close()


if __name__ == "__main__":
    unittest.main()
