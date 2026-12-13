import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib.touch_test import touch_noise  # noqa: E402


def slide(n=500):
    return [(i / 125, {0: (100 + i * 0.5, 200)}) for i in range(n)]


class TouchNoise(unittest.TestCase):
    def test_smooth_slide_is_clean(self):
        self.assertIn("0 flickers", touch_noise(slide()))
        self.assertIn("spikes >15 px: 0 ", touch_noise(slide()))

    def test_counts_a_spike(self):
        frames = slide()
        frames[100] = (frames[100][0], {0: (150, 240)})          # 40 px off the line
        self.assertIn("spikes >15 px: 1 ", touch_noise(frames))

    def test_counts_flicker_and_second_contact(self):
        frames = slide()
        for i in (300, 301):
            frames[i] = (frames[i][0], {**frames[i][1], 1: (500, 500)})
        line = touch_noise(frames)
        self.assertIn("2 contacts, 1 flickers", line)
        self.assertIn("2 reports with 2+ contacts", line)

    def test_too_few(self):
        self.assertIn("too few", touch_noise(slide(10)))


if __name__ == "__main__":
    unittest.main()
