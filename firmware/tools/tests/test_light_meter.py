import array
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import light_meter as lm  # noqa: E402

lm.MAXIMUM = lm.R04_MAXIMUM          # Fix v3.6's EDID, whatever this Deck runs


def ppm(w, h, values, channels=3, comment=True):
    data = array.array("H", values)
    if sys.byteorder == "little":
        data.byteswap()
    head = (b"P6" if channels == 3 else b"P5") + (b"\n# dcraw\n" if comment else b"\n") + f"{w} {h}\n65535\n".encode()
    return head + data.tobytes()


def image(w, h, rects, outside=0, channels=3):
    """A flat image with bright rectangles [((x0, y0, x1, y1), value)]."""
    out = []
    for y in range(h):
        for x in range(w):
            v = outside
            for (x0, y0, x1, y1), inside in rects:
                if x0 <= x < x1 and y0 <= y < y1:
                    v = inside
            out += [v] * channels
    return out


class Plan(unittest.TestCase):
    def test_counts_and_levels(self):
        self.assertEqual([len(lm.plan(n)) for n in (1, 2)], [6, 14])
        shots = lm.plan()
        self.assertEqual((shots[0].fraction, shots[0].patch, shots[0].level), (1.0, "square", 0x09E8))
        self.assertEqual(shots[-1].level, 0x0005)                       # ends at Fix v3.6's bottom
        levels = sorted({s.level for s in shots if s.patch == "square"}, reverse=True)
        self.assertEqual(len(levels), 10)
        for a, b in zip(levels, levels[1:]):
            self.assertLess(a / b, 2.6)                                  # about a doubling each step
        for n in (1, 2):
            mine = [s.level for s in shots if s.set == n and s.patch == "square"]
            self.assertEqual(mine, sorted(mine, reverse=True))

    def test_sets_overlap_and_tablet_slider_is_an_end(self):
        shots = lm.plan()
        both = {s.key for s in shots if s.set == 1} & {s.key for s in shots if s.set == 2}
        self.assertEqual(len(both), 3)
        self.assertEqual([slider for slider, _ in lm.SETS], ["all the way up", "all the way down"])


class Photo(unittest.TestCase):
    def test_ppm(self):
        w, h, ch, px = lm.parse_ppm(ppm(3, 2, list(range(18))))
        self.assertEqual((w, h, ch, list(px)), (3, 2, 3, list(range(18))))
        w, h, ch, px = lm.parse_ppm(ppm(2, 1, [1, 65535], channels=1, comment=False))
        self.assertEqual((ch, list(px)), (1, [1, 65535]))
        with self.assertRaises(lm.LightMeterError):
            lm.parse_ppm(b"P6\n1 1\n255\n\0\0\0")

    def test_finds_the_tablet_and_the_square_not_the_reflections(self):
        w, h = 400, 300
        tablet, square = (20, 40, 180, 260), (260, 120, 320, 180)
        spots = [((350, 10, 354, 14), 60000), ((300, 20, 303, 23), 60000)]       # lamps in the glass
        px = image(w, h, [(tablet, 30000), (square, 40000)] + spots, outside=300)
        big, small = lm.regions(w, h, 3, px, 2)
        self.assertTrue(20 <= big[0] and big[2] <= 182 and 40 <= big[1] and big[3] <= 262)
        self.assertTrue(258 <= small[0] and small[2] <= 322)
        box = lm.inner(small, 0.5)
        self.assertEqual(lm.box_mean(w, 3, px, box, 1), (40000, 0))
        with self.assertRaises(lm.LightMeterError):
            lm.regions(w, h, 3, image(w, h, [(tablet, 30000)]), 2)          # the square is missing

    def test_a_dim_tablet_is_still_found(self):
        w, h = 400, 300
        px = image(w, h, [((20, 40, 180, 260), 600), ((260, 120, 320, 180), 40000)], outside=20)
        self.assertEqual(len(lm.regions(w, h, 3, px, 2)), 2)

    def test_stripes_and_clipping(self):
        w, h = 40, 64
        px = []
        for y in range(h):
            v = 20000 if (y // 16) % 2 else 10000                  # PWM stripes from a rolling shutter
            px += [v] * (w * 3)
        _, spread = lm.box_mean(w, 3, px, (0, 0, w, h), 1)
        self.assertGreater(spread, lm.BANDING_LIMIT)
        self.assertEqual(lm.clipped_share(w, 3, [65535] * (w * h * 3), (0, 0, w, h)), 1.0)
        self.assertEqual(lm.clipped_share(w, 3, px, (0, 0, w, h)), 0.0)

    def test_read_photo(self):
        w, h = 400, 300
        tablet, square = (20, 40, 180, 260), (260, 120, 320, 180)
        xyz = ppm(w, h, image(w, h, [(tablet, 30000), (square, 15000)]))
        raw = ppm(w, h, image(w, h, [(tablet, 65535), (square, 20000)]))         # the tablet clipped in raw
        outs = {True: xyz, False: raw}
        with mock.patch.object(lm, "decode", lambda path, xyz: lm.parse_ppm(outs[xyz])):
            sq, tab = lm.find_screens("x.dng")
            ph = lm.read_photo("x.dng", sq, tab)
        self.assertEqual((ph.deck.y, ph.tablet.y, ph.ratio), (15000, 30000, 0.5))
        self.assertTrue(ph.tablet.clipped)
        self.assertFalse(ph.usable)
        self.assertEqual(ph.problem(), "tablet clipped")

    def test_screens_are_found_again_after_the_phone_moves(self):
        w, h = 400, 300
        px = image(w, h, [((20, 40, 180, 260), 30000), ((260, 120, 320, 180), 15000)])
        moved = image(w, h, [((50, 30, 210, 250), 30000), ((290, 110, 350, 170), 15000)])   # the phone moved
        outs = {"a": ppm(w, h, px), "b": ppm(w, h, moved)}
        with mock.patch.object(lm, "decode", lambda path, xyz: lm.parse_ppm(outs[path])):
            sq, tab = lm.find_screens("a")
            ph = lm.read_photo("b", sq, tab)
        self.assertEqual((ph.deck.y, ph.tablet.y, ph.problem()), (15000, 30000, ""))   # found again

    def test_the_black_screen_is_subtracted(self):
        w, h = 400, 300
        tablet, square = (20, 40, 180, 260), (260, 120, 300, 160)
        dim = image(w, h, [((200, 0, 400, 300), 100), (tablet, 30000), (square, 1000)])   # glow 100
        dark = image(w, h, [((200, 0, 400, 300), 300), (tablet, 30000), (square, 1000)])  # glow 300
        first = image(w, h, [(tablet, 30000), (square, 15000)])
        outs = {"a": ppm(w, h, first), "b": ppm(w, h, dim), "c": ppm(w, h, dark)}
        with mock.patch.object(lm, "decode", lambda path, xyz: lm.parse_ppm(outs[path])):
            sq, tab = lm.find_screens("a")
            b = lm.read_photo("b", sq, tab)
            c = lm.read_photo("c", sq, tab)
            full = lm.read_photo("b", sq, tab, full=True)
        self.assertAlmostEqual(b.ratio, 900 / 30000)
        self.assertTrue(b.usable)
        self.assertEqual(c.problem(), "square too dark")         # under 5x the glow beside it
        self.assertAlmostEqual(full.ratio, 1000 / 30000)        # full white: nothing to subtract


class Scene:
    """A simulated Deck, tablet and iPhone: Deck light = peak * (level / top) ** gamma (full
    white dimmer), the tablet at `full` nits in set 1 and `low` nits in set 2. The phone scales
    every photo by its own whim (it does), which must cancel."""

    def __init__(self, peak=620.0, gamma=1.4, full_white=0.85, full=500.0, low=3.0):
        self.peak, self.gamma, self.full_white, self.full, self.low = peak, gamma, full_white, full, low

    def nits(self, shot):
        light = self.peak * (shot.level / 0x09E8) ** self.gamma
        return light * (self.full_white if shot.patch == "full" else 1)

    def photo(self, shot, whim=1.0):
        deck, tablet = self.nits(shot), (self.full if shot.set == 1 else self.low)
        gain = 0.85 * 65535 / max(deck, tablet) * whim            # the phone exposes for the brightest
        r = lambda nits: lm.Reading(min(nits * gain, 65535), 0.01, nits * gain >= 65535)
        return lm.Photo(f"p{shot.number}.dng", r(deck), r(tablet))


class Analysis(unittest.TestCase):
    def run_scene(self, scene, sets=2, whims=(1.0, 0.7, 0.9)):
        shots = lm.plan(sets)
        photos = [scene.photo(s, whims[i % len(whims)]) for i, s in enumerate(shots)]
        return shots, photos, lm.analyse(shots, photos, 500)

    def test_recovers_peak_curve_full_white_and_the_dim_tablet(self):
        scene = Scene()
        shots, photos, (lines, rows) = self.run_scene(scene)
        text = "\n".join(lines)
        self.assertIn("PEAK (white square, 10% of the screen, top level): 620 nits", text)
        self.assertIn("(85% of the square)", text)
        self.assertIn("level ^ 1.40", text)
        self.assertIn("the tablet at its minimum = 3.00 nits, from 3 repeated level(s) agreeing within 0.0%", text)
        self.assertNotIn("warning", text)
        for shot, ph, nits in rows:
            if nits is not None:
                self.assertAlmostEqual(nits / scene.nits(shot), 1, places=6)

    def test_a_straight_line_and_a_steep_curve(self):
        for gamma in (1.0, 2.2):
            _, _, (lines, _) = self.run_scene(Scene(gamma=gamma))
            self.assertIn(f"level ^ {gamma:.2f}", "\n".join(lines))

    def test_set_1_alone_gives_the_peak(self):
        _, _, (lines, _) = self.run_scene(Scene(), sets=1)
        self.assertIn("620 nits", "\n".join(lines))

    def test_a_changed_tablet_mid_set_is_flagged(self):
        scene = Scene()
        shots = lm.plan()
        photos = [scene.photo(s) for s in shots]
        photos[7].tablet.y *= 0.6                                 # someone nudged the slider after shot 7
        lines, _ = lm.analyse(shots, photos, 500)
        self.assertIn("warning: set 2's repeated levels disagree", "\n".join(lines))

    def test_too_dark_levels_are_left_out(self):
        scene = Scene(gamma=2.2, low=40.0)                          # tablet minimum far above the bottom
        shots, photos, (lines, rows) = self.run_scene(scene)
        dark = [ph for s, ph, nits in rows if nits is None]
        self.assertTrue(dark and all("too dark" in ph.problem() for ph in dark))

    def test_no_join_is_an_error(self):
        scene = Scene()
        shots = lm.plan()
        photos = [scene.photo(s) for s in shots]
        for s, ph in zip(shots, photos):
            if s.set == 2 and s.key in {x.key for x in shots if x.set == 1}:
                ph.deck.clipped = True
        with self.assertRaises(lm.LightMeterError):
            lm.analyse(shots, photos, 500)


class Command(unittest.TestCase):
    def test_counts_photos(self):
        with self.assertRaises(SystemExit) as e:
            lm.main(["a.dng", "b.dng"])
        self.assertIn("6 (1 set) or 14 (2 sets)", str(e.exception))

    def test_check_and_end_to_end(self):
        scene = Scene()
        shots = lm.plan()
        by_path = {f"p{s.number:02}.dng": scene.photo(s, (1.0, 0.6)[s.number % 2]) for s in shots}
        paths = sorted(by_path)
        with mock.patch.object(lm, "find_screens", lambda path: ((0, 0, 1, 1), (0, 0, 1, 1))), \
                mock.patch.object(lm, "read_photo", lambda path, sq, tab, full=False: by_path[path]):
            lines = lm.check(paths[:2])
            self.assertIn("1.000x", lines[1])
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(lm, "RESULTS", tmp), \
                    mock.patch("sys.stdout"):
                self.assertEqual(lm.main(paths), 0)
                names = sorted(os.listdir(tmp))
                self.assertTrue(names[0].endswith("-light-meter.csv") and names[1].endswith("-light-meter.txt"))
                with open(os.path.join(tmp, names[0])) as f:
                    csv = f.read().splitlines()
        self.assertEqual(len(csv), len(shots) + 1)
        self.assertTrue(csv[1].startswith("1,1,square,1.0,496000,2536,"))


if __name__ == "__main__":
    unittest.main()
