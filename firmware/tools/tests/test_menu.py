import os
import sys
import os
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import menu  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class MenuTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved_results = menu.RESULTS
        menu.RESULTS = self.tmp.name
        self.clock = Clock()
        self.offset = [0.0]
        self.hw = menu.FakeHardware()
        self.app = menu.App(self.hw, clock=self.clock, offset=lambda: self.offset[0], session="test")
        self.adaptive = [None]                                   # Steam's saved switch, faked
        self.app.adaptive_setting = lambda: self.adaptive[0]
        self.kde = [None]                                        # `kscreen-doctor -o`, faked
        self.app.display_settings = lambda: self.kde[0]

    def tearDown(self):
        menu.RESULTS = self.saved_results
        self.tmp.cleanup()

    def run_test(self, cls):
        """Opens the test from the menu and starts it; returns it."""
        self.app.push(cls(self.app))
        self.assertIsInstance(self.app.top, menu.IntroScreen)
        self.app.button("A")
        self.assertIsInstance(self.app.top, cls)
        return self.app.top

    def result(self):
        self.assertIsInstance(self.app.top, menu.ResultScreen)
        with open(self.app.top.path) as f:
            return self.app.top, f.read()


class MenuNavigation(MenuTestCase):
    def test_moves_within_and_between_columns(self):
        m = self.app.top
        self.assertEqual(m.flat[m.index][1].key, "wake")
        m.on_button("up")                                   # wraps to the column's last item
        self.assertEqual(m.flat[m.index][1].key, "touch")
        m.on_button("right")
        self.assertEqual(m.flat[m.index][0], 1)
        m.on_button("left")
        self.assertEqual(m.flat[m.index][0], 0)

    def test_lists_only_game_mode_tests(self):
        keys = [it.key for _, it in self.app.top.flat]
        self.assertEqual(keys, ["wake", "refresh", "adaptive", "bars", "hdr", "steps", "power", "light", "touch",
                                "last", "exit"])
        self.assertTrue(all(it.make for _, it in self.app.top.flat))

    def test_every_no_root_item_opens_a_test(self):
        for _, it in [p for p in self.app.top.flat if p[1].make and p[1].key not in ("exit", "last")]:
            screen = it.make(self.app)
            self.assertIsInstance(screen, menu.Test, it.key)
            self.assertEqual(screen.key, it.key)

    def test_exit_restores_brightness(self):
        self.hw.backlight.set_fraction(0.1)
        m = self.app.top
        m.index = next(i for i, (_, it) in enumerate(m.flat) if it.key == "exit")
        m.on_button("A")
        self.assertFalse(self.app.running)
        self.assertEqual(self.hw.backlight.get(), menu.FakeBacklight.original)


class Bars(MenuTestCase):
    def test_rates_each_level_and_restores(self):
        t = self.run_test(menu.BarsTest)
        self.assertEqual(self.hw.backlight.get(), round(496000 * 0.40))
        for b in ["A", "A", "X"] + ["A"] * 7:
            self.app.button(b)
        screen, text = self.result()
        self.assertEqual(screen.headline, "Bars at 1 of 10 levels")
        self.assertIn("20% · 45% in Steam   white  BARS", text)
        self.assertEqual(self.hw.backlight.get(), menu.FakeBacklight.original)
        self.assertEqual(len(t.answers), 10)

    def test_y_changes_the_picture_and_b_stops(self):
        t = self.run_test(menu.BarsTest)
        self.app.button("Y")
        self.app.button("A")
        self.assertEqual(t.answers[0][1], "grey")
        self.app.button("B")
        self.assertEqual(self.result()[0].headline, "No bars at any level")

    def test_notes_when_game_mode_changes_the_brightness(self):
        t = self.run_test(menu.BarsTest)
        self.hw.backlight.value = 1234
        self.clock.t += 2
        t.tick(self.clock.t)
        self.app.button("B")
        _, text = self.result()
        self.assertIn("changed by something else", text)


class Steps(MenuTestCase):
    def test_steps_and_question(self):
        self.run_test(menu.StepsTest)
        self.app.button("up")
        self.app.button("up")
        self.assertEqual(self.hw.backlight.get(), round(496000 * 0.10))
        self.app.button("down")
        self.app.button("down")
        self.app.button("down")                             # already at the bottom: no change
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.Question)
        self.app.button("X")
        screen, text = self.result()
        self.assertEqual(screen.headline, "Some steps did not get brighter")
        self.assertIn("levels seen: 3 of 12", text)


class LightMeter(MenuTestCase):
    def setUp(self):
        super().setUp()
        from decksight_lib import light_meter as lm
        saved, lm.MAXIMUM = lm.MAXIMUM, lm.R04_MAXIMUM     # Fix v3.6's EDID, whatever this Deck runs
        self.addCleanup(setattr, lm, "MAXIMUM", saved)

    def test_walks_every_shot_and_set(self):
        from decksight_lib import light_meter as lm
        t = self.run_test(menu.LightMeterTest)
        self.assertEqual((t.phase, self.hw.backlight.get()), ("setup", 496000))
        self.app.button("A")                                     # tablet photographed
        shots = lm.plan()
        seen = []
        while self.app.top is t:
            if t.phase == "set":
                self.assertEqual(t.shot.set, len({s.set for s in shots[:t.index + 1]}))
                self.app.button("A")
                continue
            self.assertEqual(self.hw.backlight.get(), t.shot.value)
            seen.append(t.shot.number)
            self.app.button("A")
        self.assertEqual(seen, [s.number for s in shots])
        screen, text = self.result()
        self.assertEqual(screen.headline, "Done: 14 photos (2 sets)")
        self.assertIn("decksight.py light-meter PHOTO", text)
        self.assertEqual(self.hw.backlight.get(), menu.FakeBacklight.original)

    def test_back_and_skip_the_last_set(self):
        from decksight_lib import light_meter as lm
        t = self.run_test(menu.LightMeterTest)
        self.app.button("A")
        self.app.button("A")
        self.app.button("X")                                     # back to shot 1
        self.assertEqual((t.index, self.hw.backlight.get()), (0, 496000))
        while not (t.phase == "set" and t.shot.set == len(lm.SETS)):
            self.app.button("A")
        self.app.button("Y")
        screen, text = self.result()
        self.assertEqual(screen.headline, f"Done: {len(lm.plan(1))} photos (1 set)")

    KDE = """Output: 1 DP-1 enabled connected
	Automatic brightness: supported, enabled
	Allow EDR: always
Output: 2 eDP-1 f73c
	HDR: incapable
	Color profile source: EDID
	Brightness control: supported, set to 33% and dimming to 100%
	Allow EDR: always
	Automatic brightness: supported, enabled
"""

    def test_kde_settings_that_change_white_are_refused(self):
        problems = menu.kde_display_problems(self.KDE)
        self.assertEqual(len(problems), 3)
        self.assertIn("Automatic brightness", problems[0])
        self.assertIn("Allow EDR to Never", problems[1])
        self.assertIn("Built-in", problems[2])
        good = self.KDE.split("Output: 2")[0] + "Output: 2 eDP-1 x\n\tColor profile source: sRGB\n" \
            "\tAllow EDR: never\n\tAutomatic brightness: supported, disabled\n\tdimming to 100%\n"
        self.assertEqual(menu.kde_display_problems(good), [])     # the external screen's settings don't count
        self.assertEqual(menu.kde_display_problems(None), [])
        self.kde[0] = self.KDE
        self.app.push(menu.LightMeterTest(self.app))
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.MessageScreen)
        self.assertIn("Allow EDR", self.app.top.message)
        self.app.pop()
        self.kde[0] = good
        self.run_test(menu.LightMeterTest)

    def test_stop_and_adaptive_brightness(self):
        self.app.session = "Game Mode"
        self.adaptive[0] = True
        self.app.push(menu.LightMeterTest(self.app))
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.MessageScreen)
        self.adaptive[0] = False
        self.app.pop()
        t = self.run_test(menu.LightMeterTest)
        self.app.button("A")
        self.app.button("A")
        self.app.button("B")
        screen, text = self.result()
        self.assertEqual(screen.headline, f"Stopped after 1 of {len(t.shots)} shots")
        self.assertIn("incomplete", text)


class Power(MenuTestCase):
    def test_refuses_while_charging(self):
        self.hw.charging = True
        self.app.push(menu.PowerTest(self.app))
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.MessageScreen)

    def test_averages_each_level(self):
        t = self.run_test(menu.PowerTest)
        for i in range(len(t.LEVELS)):
            self.hw.watts = 5.0 + i
            while t.index == i and self.app.top is t:
                self.clock.t += 0.5
                t.tick(self.clock.t)
        screen, text = self.result()
        self.assertIn("Full brightness costs 4.0 W", screen.headline)
        self.assertIn("100% · 100% in Steam    9.00 W", text)

    def test_stops_when_plugged_in(self):
        t = self.run_test(menu.PowerTest)
        self.clock.t += 5
        t.tick(self.clock.t)
        self.hw.charging = True
        self.clock.t += 1
        t.tick(self.clock.t)
        _, text = self.result()
        self.assertIn("the charger was plugged in", text)


class Adaptive(MenuTestCase):
    def test_verdict(self):
        follows = [(i, 200 if i < 5 or i > 10 else 5, 0.5 if i < 6 or i > 11 else 0.2) for i in range(16)]
        self.assertIn("it followed", menu.adaptive_verdict(follows))
        flat = [(i, 200 if i < 5 or i > 10 else 5, 0.5) for i in range(16)]
        self.assertIn("barely moved", menu.adaptive_verdict(flat))
        uncovered = [(i, 200, 0.5) for i in range(16)]
        self.assertIn("never halved", menu.adaptive_verdict(uncovered))
        self.assertIn("too short", menu.adaptive_verdict(follows[:3]))

    def test_logs_and_never_writes_the_brightness(self):
        t = self.run_test(menu.AdaptiveTest)
        for i in range(20):
            self.hw.lux_value = 200 if i < 6 or i > 12 else 3
            self.hw.backlight.value = 300000 if i < 7 or i > 13 else 100000
            self.clock.t += 0.3
            t.tick(self.clock.t)
        self.app.button("A")
        self.app.button("A")
        screen, text = self.result()
        self.assertEqual(screen.headline, "Adaptive brightness follows the sensor")
        self.assertIn("it followed", text)


class FakeRate:
    def __init__(self):
        self.hz = 85.0

    def read(self):
        return self.hz, 1956


class Refresh(MenuTestCase):
    def start(self):
        self.rate = FakeRate()
        self.app.push(menu.RefreshTest(self.app, rate_reader=self.rate))
        self.app.button("A")
        return self.app.top

    def run_for(self, t, seconds):
        for _ in range(int(seconds / 0.25)):
            self.clock.t += 0.25
            t.tick(self.clock.t)

    def test_follows_the_panel_rate(self):
        t = self.start()
        self.run_for(t, 2)
        self.assertEqual(t.rate, 85)
        self.app.button("A")
        self.rate.hz = 60.0002
        self.run_for(t, 0.5)
        self.assertEqual(t.rate, 85)                    # not steady yet
        self.run_for(t, 1.5)
        self.assertEqual(t.rate, 60)
        self.app.button("Y")
        self.app.button("B")
        screen, text = self.result()
        self.assertEqual(screen.headline, "1 problem ratings")
        self.assertIn(" 85 Hz  good", text)
        self.assertIn(" 60 Hz  colour cast", text)
        self.assertIn("rate changes seen: 1", text)
        self.assertIn("panel now 60.00 Hz (1956 lines)", text)

    def test_a_blip_is_not_a_rate(self):
        t = self.start()
        self.run_for(t, 2)
        self.rate.hz = 40.0
        self.run_for(t, 0.5)
        self.rate.hz = 85.0
        self.run_for(t, 2)
        self.assertEqual(t.rates, [85])

    def test_no_rating_before_a_rate_is_known(self):
        t = self.start()
        self.app.button("A")
        self.assertEqual(t.ratings, [])


class Touch(unittest.TestCase):
    def test_portrait_chip_maps_upright(self):
        t = menu.Touch.__new__(menu.Touch)
        t.w, t.h, t.xmax, t.ymax, t.swap = 1280, 720, 1080, 1920, True
        self.assertEqual(t.map_point(1080, 0), (0, 0))          # chip x max = top of the picture
        self.assertEqual(t.map_point(0, 1920), (1280, 720))


class Hdr(unittest.TestCase):
    def test_video_levels(self):
        from decksight_lib import hdr_video
        self.assertAlmostEqual(hdr_video.pq(10000), 1.0, places=6)
        self.assertAlmostEqual(hdr_video.pq(100), 0.5081, places=3)      # ST 2084 reference point
        self.assertAlmostEqual(hdr_video.srgb(hdr_video.SDR_WHITE), 1.0)
        self.assertAlmostEqual(hdr_video.srgb(1000), 1.0)                # SDR clips above its white
        self.assertLess(hdr_video.pq(800), hdr_video.pq(1000))           # HDR keeps climbing

    def test_menu_lists_one_hdr_test(self):
        self.assertIn(menu.HdrVideoTest, menu.TEST_CLASSES)
        self.assertEqual(menu.HdrVideoTest.title, "HDR vs SDR")
        self.assertFalse(hasattr(menu, "HdrTest"))


class HdrBrightness(MenuTestCase):
    class Video(menu.HdrVideoTest):
        def play(self):
            self.played = self.report.get("brightness_at_start")

    def test_waits_until_brightness_leaves_room_for_the_boost(self):
        self.hw.backlight.value = 300000                              # 60%: a 3x boost would hit the top
        t = self.Video(self.app)
        self.app.push(t)
        self.app.button("A")                                          # start from the intro
        self.assertIsInstance(self.app.top, menu.BrightnessGate)
        gate = self.app.top
        gate.tick(self.clock.t)
        self.assertFalse(hasattr(t, "played"))
        self.hw.backlight.value = 148800                              # 30%
        for _ in range(8):
            self.clock.t += 0.25
            gate.tick(self.clock.t)
        self.assertAlmostEqual(t.played, 0.3, places=2)
        self.assertIs(self.app.top, t)

    def test_shows_steams_slider_position(self):
        self.assertEqual(menu.slider_percent(123295 / 496000), 50)     # measured: slider 50% writes 123295
        self.assertEqual(menu.slider_percent(menu.HdrVideoTest.BRIGHTNESS_MAX), 57)

    def test_low_brightness_starts_straight_away(self):
        self.hw.backlight.value = 99200                               # 20%
        t = self.run_test(self.Video)
        self.assertAlmostEqual(t.played, 0.2, places=2)


class HdrVideoWait(MenuTestCase):
    class Proc:
        def __init__(self):
            self.code, self.signals, self.terminated = None, [], False

        def poll(self):
            return self.code

        def send_signal(self, sig):
            self.signals.append(sig)

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.code = -9

    def setUp(self):
        super().setUp()
        self.hw.backlight.value = 99200
        self.test = menu.HdrVideoTest(self.app)
        self.test.report, self.test.before = {}, {"brightness_at_start": 0.2}
        self.proc = self.Proc()
        self.front = [False]
        self.app.window_active = lambda: self.front[0]
        self.wait = menu.VideoWait(self.app, self.test, self.proc)
        self.app.push(self.wait)

    def tick_for(self, seconds):
        for _ in range(int(seconds / 0.25)):
            self.clock.t += 0.25
            self.wait.tick(self.clock.t)

    def test_menu_in_front_from_the_start_is_not_trusted(self):
        self.front[0] = True                    # is_active might never change under Game Mode
        self.tick_for(5)
        self.assertEqual(self.proc.signals, [])

    def test_reopens_the_video_once_it_lost_focus(self):
        self.tick_for(1)                        # video in front
        self.front[0] = True                    # menu came to the front
        self.tick_for(2)
        self.assertEqual(len(self.proc.signals), 1)
        self.front[0] = False
        self.proc.code = 0
        self.tick_for(0.5)
        self.assertIsInstance(self.app.top, menu.Question)
        self.assertEqual(self.test.report["menu_reopened_video"], 1)

    def test_b_stops_a_stuck_player(self):
        self.app.button("B")
        self.tick_for(5)
        self.assertFalse(self.proc.terminated)  # the player ends itself on B and saves its report
        self.tick_for(2)
        self.assertTrue(self.proc.terminated)
        self.tick_for(4)                        # it ignored the stop: killed
        self.assertNotIsInstance(self.app.top, menu.VideoWait)


class HdrStatusLine(unittest.TestCase):
    def test_works_out_steams_setting_from_the_backlight(self):
        from decksight_lib.hdr_video import Configured
        c = Configured(0.321)
        self.assertAlmostEqual(c.update("hdr", 0.321)[0], 0.321)        # boost not applied yet
        level, boost, capped = c.update("hdr", 0.963)
        self.assertAlmostEqual(level, 0.321)
        self.assertAlmostEqual(boost, 3.0)
        self.assertTrue(c.update("hdr", 1.0)[2])                          # capped: setting kept
        self.assertAlmostEqual(c.update("sdr", 0.25)[0], 0.25)
        self.assertEqual(Configured.text("hdr", 0.321, 1.0, 3.1, True),
                         "Brightness 57% in Steam · 100% backlight · boost hit the top")


class AdaptiveSetting(MenuTestCase):
    def test_reads_steams_saved_switch(self):
        with tempfile.NamedTemporaryFile("w", suffix=".vdf", delete=False) as f:
            f.write('"InstallConfigStore"\n{\n\t"AdaptiveBrightnessEnabled"\t\t"1"\n}\n')
        self.addCleanup(os.remove, f.name)
        self.assertIs(menu.steam_adaptive_setting(f.name), True)
        with open(f.name, "w") as g:
            g.write('"AdaptiveBrightnessEnabled"\t\t"0"')
        self.assertIs(menu.steam_adaptive_setting(f.name), False)
        self.assertIsNone(menu.steam_adaptive_setting(f.name + ".missing"))

    def test_adaptive_test_waits_for_it_to_be_on(self):
        self.adaptive[0] = False
        self.app.push(menu.AdaptiveTest(self.app))
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.AdaptiveGate)
        self.adaptive[0] = True
        self.clock.t += 1
        self.app.top.tick(self.clock.t)
        self.assertIsInstance(self.app.top, menu.AdaptiveTest)

    def test_hdr_test_waits_for_it_to_be_off(self):
        self.hw.backlight.value = 99200                          # brightness already fine
        self.adaptive[0] = True
        self.app.push(menu.HdrVideoTest(self.app))
        self.app.button("A")
        self.assertIsInstance(self.app.top, menu.BrightnessGate)

    def test_both_values(self):
        self.assertEqual(menu.steam_pct(0.40), "63% in Steam")


class Wake(MenuTestCase):
    def test_asks_after_each_wake(self):
        t = self.run_test(menu.WakeTest)
        self.app.button("A")                                # no wake yet: ignored
        self.assertEqual(t.wakes, [])
        for i, b in enumerate(["A", "X", "A"]):
            self.offset[0] += 5.0
            self.clock.t += 6
            t.tick(self.clock.t)
            self.assertTrue(t.waiting)
            self.app.button(b)
            self.assertFalse(t.waiting)
        self.app.button("B")
        screen, text = self.result()
        self.assertEqual(screen.headline, "1 bad wakes of 3")
        self.assertIn("2 good, 0 colour cast, 1 static", text)
        self.assertIn("wake  2  asleep     5 s  static", text)

    def test_stops_after_twenty(self):
        t = self.run_test(menu.WakeTest)
        for _ in range(t.ROUNDS):
            self.offset[0] += 4.0
            t.tick(self.clock.t)
            self.app.button("A")
        self.assertEqual(self.result()[0].headline, "20 wakes, all good")


class Buttons(unittest.TestCase):
    def test_the_same_button_from_two_devices_counts_once(self):
        b = menu.Buttons.__new__(menu.Buttons)
        b.fds, b.last = {}, {}
        out = []
        b._emit(out, "A", 1.0)
        b._emit(out, "A", 1.05)
        b._emit(out, "A", 1.5)
        self.assertEqual(out, ["A", "A"])

    def test_steam_button_codes(self):
        self.assertEqual([menu.KEYS[c] for c in (304, 305, 307, 308)], ["A", "B", "X", "Y"])


@unittest.skipUnless(__import__("importlib").util.find_spec("cairo") and
                     __import__("importlib").util.find_spec("gi"), "needs pycairo and PyGObject")
class Drawing(unittest.TestCase):
    def test_every_screen_draws(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = menu.snapshot(tmp, 640, 360)
            self.assertGreater(len(paths), 10)
            self.assertTrue(all(os.path.getsize(p) > 0 for p in paths))


if __name__ == "__main__":
    unittest.main()
