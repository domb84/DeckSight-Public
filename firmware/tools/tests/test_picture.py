import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import panel_write, picture_test as pt  # noqa: E402
from decksight_lib.refresh import FONT_ROWS  # noqa: E402


class Experiments(unittest.TestCase):
    def test_wrctrl_values(self):
        self.assertEqual(pt.setting_writes("wr-dc"), [(0, 0x53, (0x65,))])
        self.assertEqual(pt.setting_writes("wr-hbm-off"), [(0, 0x53, (0x20,))])
        self.assertEqual(pt.setting_writes(pt.BASELINE), [])
        self.assertEqual(pt.setting_writes("wr-r04"), [(0, 0x53, (0x69,))])
        self.assertEqual(pt.setting_writes("wr-vendor"), [(0, 0x53, (0xE0,))])

    def test_every_setting_fits_the_list(self):
        for name in pt.DEFAULT_SETTINGS:
            panel_write.ocm_patch.encode_writes(pt.setting_writes(name), panel_write.ocm_patch.WRITES_LIST_MAX)

    def test_dimming_bit_stays_off(self):          # bit 3: Fix v3.3 turned the fade off
        for name in set(panel_write.WRCTRL_EXPERIMENTS) - {"wr-r04"}:
            self.assertFalse(pt.setting_writes(name)[0][2][0] & 0x08, name)


class Oscillator(unittest.TestCase):
    def test_ce_settings(self):
        self.assertEqual(pt.setting_writes("ce-00"), [(0x0F, 0xCE, (0x00,))])
        self.assertEqual(pt.setting_writes("ce-24"), [(0x0F, 0xCE, (0x24,))])
        self.assertEqual(pt.setting_name("ce-06"), "ce-06")
        for bad in ("ce-", "ce-xyz", "ce-123", "nonsense"):
            with self.assertRaises(Exception):
                pt.setting_name(bad)

    def test_ce_on_the_command_line(self):
        a = pt.parse_args(["--settings", "baseline", "ce-00", "wr-vendor"])
        self.assertEqual(a.settings, ["baseline", "ce-00", "wr-vendor"])


class Plan(unittest.TestCase):
    def test_baseline_twice(self):
        plan = pt.make_plan(list(pt.DEFAULT_SETTINGS), rng=random.Random(2))
        self.assertEqual(plan.count(pt.BASELINE), 2)
        self.assertEqual(len(plan), len(pt.DEFAULT_SETTINGS) + 1)

    def test_unshuffled_keeps_the_order(self):
        self.assertEqual(pt.make_plan(["baseline", "ce-00", "vgl-7v9"], shuffle=False),
                         ["baseline", "ce-00", "vgl-7v9"])

    def test_repeats_and_shuffle(self):
        plan = pt.make_plan(["baseline", "wr-dc"], repeats=3, rng=random.Random(1))
        self.assertEqual(sorted(plan), ["baseline"] * 4 + ["wr-dc"] * 3)

    def test_no_baseline(self):
        self.assertEqual(pt.make_plan(["wr-dc"], shuffle=False), ["wr-dc"])


class Picture(unittest.TestCase):
    def test_ramp_covers_the_width(self):
        runs = pt.ramp_runs(1920, (0, 0, 0), (31, 31, 31))
        self.assertEqual(sum(w for _, w, _ in runs), 1920)
        self.assertEqual(len(runs), 32)
        self.assertEqual(runs[0][2], (0, 0, 0))
        self.assertEqual(runs[-1][2], (31, 31, 31))

    def test_text_uses_the_font(self):
        for item in pt.scene(3, 7, 30, pt.picture_items())["items"]:
            if item[0] == "text":
                for ch in item[1]:
                    self.assertTrue(ch == " " or ch in FONT_ROWS, repr(ch))

    def test_fits_the_screen(self):
        for item in pt.picture_items():
            if item[0] == "rect":
                _, x, y, w, h, _ = item
                self.assertTrue(0 <= x and x + w <= pt.SW and 0 <= y and y + h <= pt.SH - 100, item)


class Summary(unittest.TestCase):
    def test_tally_and_lines(self):
        trials = [{"index": 1, "setting": "wr-dc", "answer": "good", "sent": True, "brightness": 30},
                  {"index": 2, "setting": "baseline", "answer": "bad", "sent": None, "brightness": 30},
                  {"index": 3, "setting": "baseline", "answer": "unsure", "sent": None, "brightness": 25},
                  {"index": 4, "setting": "wr-hbm-off", "answer": "good", "sent": False, "brightness": 25}]
        rows = pt.tally(trials)
        self.assertEqual(rows["baseline"], {"good": 0, "bad": 1, "unsure": 1, "unsent": 0})
        self.assertEqual(rows["wr-hbm-off"]["unsent"], 1)
        text = "\n".join(pt.summary({"started": "now", "firmware": "Fix v3.5", "brightness": 30}, trials))
        self.assertIn("NOT SENT 1x", text)
        self.assertIn("53 65", text)

    def test_unanswered_trial(self):
        lines = pt.summary({"started": "now", "firmware": "x", "brightness": 30, "stopped": "stopped by you"},
                           [{"index": 1, "setting": "wr-dc", "sent": True, "brightness": 30}])
        self.assertIn("stopped: stopped by you", lines[-1])


class Keys(unittest.TestCase):
    def test_controller(self):
        self.assertEqual((pt.KEYS[304], pt.KEYS[307], pt.KEYS[308], pt.KEYS[305]), ("good", "bad", "unsure", "quit"))
        self.assertEqual((pt.KEYS[544], pt.KEYS[545]), ("up", "down"))


if __name__ == "__main__":
    unittest.main()
