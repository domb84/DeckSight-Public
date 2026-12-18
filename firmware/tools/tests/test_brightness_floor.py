import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import brightness_floor as bf  # noqa: E402


class FloorTest(unittest.TestCase):
    def test_lowest_unbroken_fine(self):
        self.assertEqual(bf.floor([(0x280, "fine"), (0x200, "fine"), (0x180, "bars"), (0x100, "fine")]), 0x200)
        self.assertIsNone(bf.floor([(0x280, "flicker")]))
        self.assertEqual(bf.floor([(0x280, "fine")]), 0x280)

    def test_summary(self):
        lines = bf.summarise([(0x280, "fine"), (0x200, "cast")])
        self.assertIn("0x0200 (512): colour cast", lines)
        self.assertIn("candidate bottom level", lines[-1])
        self.assertIn("so far", bf.summarise([(0x280, "fine")], stopped="stopped by you")[-1])
        self.assertIn("keep today's bottom", bf.summarise([(0x280, "dark")])[-1])

    def test_ladder_and_arguments(self):
        self.assertEqual(bf.LADDER[0], bf.TOP)
        self.assertEqual(list(bf.LADDER), sorted(bf.LADDER, reverse=True))
        self.assertNotIn(0, bf.LADDER)
        self.assertEqual(bf.parse_args(["--levels", "0x280", "0x100"]).levels, [0x280, 0x100])
        for bad in (["0x100", "0x280"], ["0x300"], ["0"], ["0x100", "0x100"]):
            with self.assertRaises(SystemExit):
                bf.parse_args(["--levels", *bad])

    def test_scenes(self):
        for view in bf.VIEWS:
            for comparing in (False, True):
                scene = bf.scene(0x100, 3, 15, view, comparing)
                self.assertIn("background", scene)
                self.assertTrue(any(i[0] == "text" for i in scene["items"]))

    def test_every_answer_key_is_described(self):
        answers = set(bf.KEYS.values()) | set(bf.HAT.values()) | set(bf.STDIN_KEYS.values())
        self.assertLessEqual(answers - {"view", "compare", "quit"}, set(bf.ANSWERS))


if __name__ == "__main__":
    unittest.main()
