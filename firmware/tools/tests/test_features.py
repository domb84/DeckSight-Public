#!/usr/bin/env python3
"""Offline tests for the feature tests (display/decksight_features.py) and the
firmware names (decksight_version.py). No hardware."""
import os
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
from decksight_lib import features as ft, refresh as rs, version as dv  # noqa: E402
import ocm_patch  # noqa: E402
from decksight_lib import bridge  # noqa: E402
HERE = TOOLS

STOCK = os.environ.get("DECKSIGHT_OCM_STOCK") or bridge.stock_backup() or ""
MAX = 496000


def all_scenes():
    scenes = [ft.scene_text("DIMMING", ["THE BRIGHTNESS JUMPS BETWEEN LOW AND FULL EVERY 2 SECONDS."],
                                "A = INSTANT    X = IT FADES    B = STOP", big="NOW FULL")]
    return scenes


class Dimming(unittest.TestCase):
    def test_expected_by_build(self):
        self.assertEqual([ft.expected_wrctrl(b) for b in (0xF9, 0xFA, 0xFC)], ["69", "61", "61"])

    def test_verdict(self):
        read = {"values": {"54": "61"}}
        levels = [(100, 100), (496000, 496000)]
        self.assertTrue(ft.dimming_verdict(0xFC, read, "yes", levels)[0])
        self.assertFalse(ft.dimming_verdict(0xFC, read, "no", levels)[0])          # you saw fades
        self.assertFalse(ft.dimming_verdict(0xFC, {"values": {"54": "69"}}, "yes", levels)[0])
        self.assertFalse(ft.dimming_verdict(0xFC, read, "yes", [(100, 90)])[0])     # bridge didn't get it
        self.assertFalse(ft.dimming_verdict(0xFC, read, "yes", [(None, None)])[0])  # never calibrated
        self.assertFalse(ft.dimming_verdict(0xFC, read, None, levels)[0])
        self.assertTrue(ft.dimming_verdict(0xF9, {"values": {"54": "69"}}, "no", levels)[0])   # v3.2 fades
        ok, text = ft.dimming_verdict(0xFC, {"error": "busy"}, "yes", levels)
        self.assertTrue(ok)                                                          # unread: the eye decides
        self.assertIn("not read (busy)", text)


class Screens(unittest.TestCase):
    def test_text_drawable_and_fits(self):
        for scene in all_scenes():
            for item in scene["items"]:
                if item[0] != "text":
                    continue
                _, text, scale, _, x, y = item
                missing = {c for c in text.upper() if c != " " and c not in rs.FONT_ROWS}
                self.assertFalse(missing, text)
                self.assertLessEqual(x + rs.text_width(text, scale), ft.SW, text)
                self.assertLessEqual(y + 7 * scale, ft.SH, text)

    def test_paints_on_a_canvas(self):
        w, h = 1080, 1920
        buf = bytearray(4 * w * h)
        canvas = rs.Canvas(buf, w, h, 4 * w)
        ft.paint(canvas, ft.scene_text("DIMMING", ["X"], "B = STOP", background=(200, 200, 200)))
        self.assertIn(200, set(buf[0::4]))                         # the background

    def test_answers_keys(self):
        self.assertEqual(ft.ANSWER_KEYS[304], "yes")               # A
        self.assertEqual(ft.ANSWER_KEYS[307], "no")                # X
        self.assertEqual(ft.ANSWER_KEYS[305], "quit")              # B


def adaptive(steps, game=True, bridge=True):
    """steps: (seconds, lux, brightness)."""
    out, t = [], 0.0
    for seconds, lux, brightness in steps:
        for _ in range(int(seconds / 0.25)):
            out.append({"t": t, "lux": lux, "brightness": brightness,
                        "level": brightness if bridge else 1000, "game": game})
            t += 0.25
    return out


class Adaptive(unittest.TestCase):
    STEPS = [(6, 100, 300000), (3, 2, 300000), (6, 2, 100000), (3, 100, 100000), (6, 100, 300000)]

    def test_follows(self):
        ok, lines = ft.adaptive_verdict(adaptive(self.STEPS))
        self.assertTrue(ok, lines)

    def test_not_in_game_mode(self):
        self.assertFalse(ft.adaptive_verdict(adaptive(self.STEPS, game=False))[0])

    def test_bridge_stuck(self):
        ok, lines = ft.adaptive_verdict(adaptive(self.STEPS, bridge=False))
        self.assertFalse(ok)

    def test_no_changes(self):
        ok, lines = ft.adaptive_verdict(adaptive([(10, 100, 300000), (10, 2, 300000)]))
        self.assertFalse(ok)
        self.assertTrue(any("never changed" in line for line in lines))

    def test_mode_switch_levels_are_not_adaptive(self):
        """The Deck, 2026-12-11: Steam set its level on entry, then nothing in Game Mode."""
        out = adaptive([(10, 8, 409000)], game=False) + adaptive([(4, 8, 159000), (20, 1, 159000),
                                                                   (20, 2000, 159000)])
        for s in out[40:]:
            s["t"] += 0                                     # already consecutive
        ok, lines = ft.adaptive_verdict(out)
        self.assertFalse(ok)
        self.assertIn("0 brightness changes in Game Mode", " ".join(lines))
        self.assertTrue(any("never changed in Game Mode" in line for line in lines))

    def test_too_short(self):
        self.assertFalse(ft.adaptive_verdict([])[0])


class Trace(unittest.TestCase):
    SENSOR = "/sys/devices/platform/AMDI0010:00/i2c-0/i2c-PRP0001:01/iio:device0/in_illuminance_raw"

    def test_summary(self):
        lines = [
            f'56327 13:48:01.100000 pread64(45<{self.SENSOR}>, "\\x31\\x35\\x34\\x0a", 32, 0) = 4',
            f'56327 13:48:01.600000 pread64(45<{self.SENSOR}>, "\\x33\\x0a", 32, 0) = 2',
            '56330 13:48:02.000000 pwrite64(50</dev/drm_dp_aux0>, "\\x87\\xc9\\x06\\x00", 4, 800) = 4',
            '56330 13:48:02.100000 write(51</sys/class/backlight/amdgpu_bl0/brightness>, "\\x32\\x30\\x30", 3) = 3',
            '56330 13:48:02.200000 pwrite64(50</dev/drm_dp_aux0>, "\\x01", 1, 814) = -1 EIO (Input/output error)',
        ]
        out = ft.trace_summary(lines)
        self.assertIn("read  in_illuminance_raw: 2 times, 13:48:01.100000 to 13:48:01.600000; values 154, 3", out)
        self.assertIn("write drm_dp_aux0: 1 times, 13:48:02.000000 to 13:48:02.000000; values 0x320: 87 c9 06 00", out)
        self.assertIn("write brightness: 1 times, 13:48:02.100000 to 13:48:02.100000; values 200", out)

    def test_seek_then_write(self):
        lines = ['70419 14:51:15.056300 lseek(50</dev/drm_dp_aux0>, 800, SEEK_SET) = 800',
                 '70419 14:51:15.056465 write(50</dev/drm_dp_aux0>, "\\xd0\\xe5\\x07\\x00", 4) = 4',
                 '70419 14:51:15.057000 lseek(50</dev/drm_dp_aux0>, 814, SEEK_SET) = 814',
                 '70419 14:51:15.057410 write(50</dev/drm_dp_aux0>, "\\x01", 1) = 1']
        self.assertIn("write drm_dp_aux0: 2 times, 14:51:15.056465 to 14:51:15.057410; values 0x320: d0 e5 07 00, "
                      "0x32e: 01", ft.trace_summary(lines))

    def test_escaped_names(self):
        name = "".join(f"\\x{b:02x}" for b in b"/dev/drm_dp_aux0")
        out = ft.trace_summary([f'1 14:00:00.000001 write(5<{name}>, "\\x01", 1) = 1'])
        self.assertTrue(out[0].startswith("write drm_dp_aux0: 1 times"), out)

    def test_nothing(self):
        self.assertIn("never touched", ft.trace_summary(["13:48:01.1 openat(AT_FDCWD, \"/x\") = 3"])[0])

    def test_level_only_changes_count(self):
        """Steam writing DPCD 0x320 itself: the bridge level moves, sysfs doesn't."""
        out = adaptive(Adaptive.STEPS)
        for s in out:
            s["level"], s["brightness"] = s["brightness"], 192847
        ok, lines = ft.adaptive_verdict(out)
        self.assertTrue(ok, lines)
        self.assertIn("bridge level followed 0/0 changes", lines)


class Names(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(dv.parse_name(b"DeckSight Fix v3.3".ljust(32, b"\0")), "DeckSight Fix v3.3")
        self.assertIsNone(dv.parse_name(bytes(32)))                                  # unmapped / old build
        self.assertIsNone(dv.parse_name(b"\xa5" * 32))
        self.assertIsNone(dv.parse_name(b"DeckSight " + b"x" * 22))                   # no NUL
        self.assertIsNone(dv.parse_name(b"DeckSight v\0x".ljust(32, b"\0")))           # junk after the NUL
        self.assertIsNone(dv.parse_name(b"DeckSight \x01".ljust(32, b"\0")))

    def test_describe(self):
        self.assertEqual(dv.describe(0xFC, "DeckSight Fix v3.3"), "DeckSight Fix v3.3 (build 0xfc)")
        self.assertIn("Fix v3.2 (build 0xf9; this firmware has no name", dv.describe(0xF9))
        self.assertIn("unknown build", dv.describe(0x42))

    def test_read_live(self):
        class Mailbox:
            def read8(self, page, register):
                if (page, register) == (0x01, 0x99):
                    return 0xFC
                block = b"DeckSight Fix v3.3".ljust(32, b"\0")
                return block[register - 0x80] if page == 0x13 and 0x80 <= register < 0xA0 else 0
        self.assertEqual(dv.read_live(Mailbox()), (0xFC, "DeckSight Fix v3.3"))

    def test_every_tool_build_has_a_name(self):
        from decksight_lib import bridge
        self.assertEqual(dv.BUILDS[bridge.FIX_BUILD], "Fix v3.6")
        for build in bridge.NATIVE_BRIGHTNESS_BUILDS:
            self.assertNotIn(dv.build_name(build), ("unknown build", ""))

    @unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
    def test_same_as_the_builder(self):
        with open(STOCK, "rb") as f:
            stock = f.read()
        options = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                       follow_panel_enable=True, bridge_start=True, advertise_hbr2=True, panel_reads=True,
                       panel_dimming=False)
        data = bytes(ocm_patch.build(stock, version_build=0xFC, name="DeckSight Fix v3.3", **options).data)
        self.assertEqual(dv.find_name(data), "DeckSight Fix v3.3")
        self.assertEqual(ocm_patch.image_name(data), dv.find_name(data))
        self.assertEqual(dv.describe_image(data), "DeckSight Fix v3.3 (build 0xfc)")
        self.assertIsNone(dv.find_name(stock))
        self.assertEqual((dv.NAME_DPCD, dv.NAME_SIZE), (ocm_patch.NAME_TEXT - 0x1000, ocm_patch.NAME_SIZE))


if __name__ == "__main__":
    unittest.main()
