import argparse
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import bounce_test as bt  # noqa: E402


class Grid:
    """A tiny screen that checks every pixel."""

    def __init__(self, w, h):
        self.w, self.h, self.px = w, h, [[0] * w for _ in range(h)]

    def screen_rect(self, x, y, w, h, rgb):
        for j in range(y, y + h):
            for i in range(x, x + w):
                self.px[j][i] = int(rgb == bt.WHITE)


class Bounce(unittest.TestCase):
    def test_size_is_the_share(self):
        for percent in (10, 26, 33):
            w, h = bt.box_size(percent)
            self.assertAlmostEqual(w * h / (bt.SW * bt.SH) * 100, percent, 1)

    def test_stays_on_screen_and_reaches_the_edges(self):
        w, h = bt.box_size(26)
        at = [bt.place(i / 60, w, h) for i in range(60 * 60)]
        xs, ys = [p[0] for p in at], [p[1] for p in at]
        self.assertTrue(0 <= min(xs) < 5 and bt.SW - w - 5 < max(xs) <= bt.SW - w)
        self.assertTrue(0 <= min(ys) < 5 and bt.SH - h - 5 < max(ys) <= bt.SH - h)
        self.assertLess(max(abs(a[0] - b[0]) for a, b in zip(at, at[1:])), 8)
        self.assertEqual(bt.place(9.0, bt.SW, bt.SH), (0, 0))

    def test_moving_leaves_exactly_one_box(self):
        with unittest.mock.patch.multiple(bt, SW=40, SH=24, SPEED=(37, 23)):
            grid, w, h = Grid(40, 24), 12, 9
            old = bt.place(0, w, h)
            grid.screen_rect(*old, w, h, bt.WHITE)
            for i in range(1, 400):
                new = bt.place(i / 10, w, h)
                bt.move(grid, old, new, w, h)
                old = new
                want = [[int(new[0] <= x < new[0] + w and new[1] <= y < new[1] + h) for x in range(40)] for y in range(24)]
                self.assertEqual(grid.px, want)

    def test_summary(self):
        a = argparse.Namespace(window=26, still=False, level=0x1FFF, hz=60, minutes=10)
        samples = [{"t": 0, "watts": None, "k10temp": 50.0}, {"t": 590, "watts": None, "k10temp": 55.0}]
        self.assertIn("held 10 min 00 s", bt.summarise(a, {"held": 600, "samples": samples})[0])
        self.assertIn("bars after 1 min 15 s", bt.summarise(a, {"held": 75, "bars": 75.2, "samples": samples})[0])
        self.assertIn("stopped after 0 min 30 s", bt.summarise(a, {"held": 30, "samples": []})[0])


if __name__ == "__main__":
    unittest.main()
