import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import brightness_search as bs  # noqa: E402


def run(true_top, low=0x900, high=0xA00, resolution=8):
    s = bs.Search(low, high, resolution)
    tries = 0
    while not s.done():
        s.answer(s.level() >= true_top)
        tries += 1
    return s, tries


class SearchTest(unittest.TestCase):
    def test_finds_the_top(self):
        for top in (0x901, 0x955, 0x9F8, 0xA00):
            s, tries = run(top)
            self.assertIsNone(s.problem)
            self.assertTrue(s.low < top <= s.high, hex(top))
            self.assertLessEqual(s.high - s.low, 8)
            self.assertEqual(tries, 2 + 5)

    def test_surprising_ends(self):
        self.assertIn("above", run(0xA10)[0].result())
        self.assertIn("at or below", run(0x900)[0].problem)

    def test_floor(self):
        for plateau in (0x01, 0x10, 0x9F, 0x27F):          # levels up to plateau look like 0x0001
            s = bs.Search(1, 0x280, 1, floor=True)
            while not s.done():
                s.answer(s.level() <= plateau)
            self.assertIsNone(s.problem)
            self.assertEqual(s.low, plateau)
            self.assertIn(f"use {plateau:#06x} as the bottom", s.result())
        s = bs.Search(1, 0x280, 1, floor=True)
        s.answer(True)                                  # 0x0280 steady: the panel is flat there
        self.assertIn("doesn't get darker", s.result())

    def test_arguments(self):
        a = bs.parse_args(["--floor"])
        self.assertEqual((a.low, a.high, a.resolution), (1, 0x280, 1))
        a = bs.parse_args([])
        self.assertEqual((a.low, a.high, a.resolution), (0x900, 0xA00, 8))
        with self.assertRaises(SystemExit):
            bs.parse_args(["--floor", "--high", "0xA00"])

    def test_scene_says_what_it_compares(self):
        self.assertIn("DARKEST", bs.scene(bs.Search(1, 0x280, 1, True), False, 0, 1)["items"][0][1])
        self.assertIn("FULL BRIGHTNESS", bs.scene(bs.Search(0x900, 0xA00, 8), False, 0, 1)["items"][0][1])

    def test_raw_value(self):
        self.assertEqual(bs.raw_value(0x0A00), 0x5A000A00)
        self.assertGreater(bs.raw_value(1), 496000)       # never a driver value
        with self.assertRaises(ValueError):
            bs.raw_value(0x2000)


if __name__ == "__main__":
    unittest.main()
