import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import brightness_floor as bf, brightness_power as bp  # noqa: E402


class FloorTest(unittest.TestCase):
    def test_every_level(self):
        self.assertEqual(bf.ladder(0x40, 0), list(range(0x40, -1, -1)))     # each one, none skipped
        self.assertEqual(len(bf.ladder(0x0A00, 0)), 2561)
        self.assertEqual(bf.ladder(5, 5), [5])

    def test_raw_levels(self):
        old = bp.raw
        try:
            bp.raw = True
            for level in (0, 1, 5, 0x40, 0x0A00):
                self.assertEqual(bp.level_value(None, level), bp.ocm_patch.RAW_MARK << 24 | level)
        finally:
            bp.raw = old

    def test_result(self):
        history = [(8, "fine"), (7, "fine"), (6, "bars"), (5, "fine"), (4, "same"), (3, "same"), (0, "off")]
        self.assertEqual(bf.result(history), ([8, 7, 5], 3, [(6, "bars"), (0, "off")]))
        self.assertEqual(bf.result([(1, "off")]), ([], None, [(1, "off")]))

    def test_summary(self):
        lines = bf.summarise([(6, "fine"), (5, "same"), (4, "cast")])
        self.assertTrue(any("0x0004" in line and "colour cast" in line for line in lines))
        self.assertIn("GOT DIMMER at: 0x0006", lines[-3])
        self.assertIn("dimmest working level 0x0005", lines[-2])
        self.assertIn("PROBLEMS: 0x0004 colour cast", lines[-1])
        self.assertIn("stopped early", bf.summarise([(6, "fine")], stopped="stopped by you")[-2])
        self.assertIn("no level worked", bf.summarise([(0, "off")])[-2])

    def test_arguments(self):
        a = bf.parse_args([])
        self.assertEqual((a.top, a.bottom), (bf.FROM, bf.TO))
        a = bf.parse_args(["--from", "0x0A00", "--to", "0x10"])
        self.assertEqual((a.top, a.bottom), (0x0A00, 0x10))
        for bad in (["--from", "0x10", "--to", "0x20"], ["--from", "0x2000"], ["--to", "-1"]):
            with self.assertRaises(SystemExit):
                bf.parse_args(bad)

    def test_scenes(self):
        for view in bf.VIEWS:
            for comparing in (False, True):
                scene = bf.scene(0, 65, 65, view, comparing)
                self.assertIn("background", scene)
                self.assertTrue(any(i[0] == "text" for i in scene["items"]))

    def test_every_answer_key_is_described(self):
        answers = set(bf.KEYS.values()) | set(bf.HAT.values()) | set(bf.STDIN_KEYS.values())
        self.assertLessEqual(answers - {"view", "compare", "quit"}, set(bf.ANSWERS))
        self.assertEqual(set(bf.ANSWERS) - answers, set())


if __name__ == "__main__":
    unittest.main()
