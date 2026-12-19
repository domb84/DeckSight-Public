import argparse
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import abm_stats, auto_limit as al, auto_limit_check as ck, auto_limit_speed as sp  # noqa: E402

RAW = al.ocm_patch.RAW_MARK


class FakeAux:
    def __init__(self, level):
        self.mem, self.writes, self.fail = bytearray(0x400), [], False
        self.mem[0x32F] = 1
        self.driver(level)

    def driver(self, level):
        self.mem[0x320:0x324] = level.to_bytes(4, "little")

    def read(self, address, length):
        if self.fail:
            raise OSError("link down")
        return bytes(self.mem[address:address + length])

    def write(self, address, data):
        if self.fail:
            raise OSError("link down")
        self.mem[address:address + len(data)] = data
        if address == 0x320:
            self.writes.append(int.from_bytes(data, "little"))


class FakeRegs:
    base, mean, enabled = 0, 0.0, 0

    def read(self, dword):
        total = round(self.mean * al.PIXELS * 1023) if self.mean is not None else 0
        if dword == abm_stats.REGS["LS_PIXEL_COUNT"]:
            return 0 if self.mean is None else (total >> 32) << 24 | al.PIXELS
        return total & 0xFFFFFFFF

    def enable(self):
        self.enabled += 1


class Decide(unittest.TestCase):
    def settle(self, fraction, mean):
        limiter = al.Limiter()
        for _ in range(600):
            level = limiter.step(fraction, mean, 1 / 60)
        return level

    def test_known_pictures(self):
        self.assertEqual(self.settle(1.0, 1.0), al.SAFE)            # full white
        for white, edge in ((1.0, 507), (0.7, 646), (0.6, 717), (0.5, 800), (0.33, 1075)):   # measured on the Deck
            self.assertLess(al.light(self.settle(1.0, white)), edge * 0.9)
        self.assertGreater(al.light(self.settle(1.0, 0.26)), 1100)      # held for 2 min 22 s
        self.assertEqual(self.settle(1.0, 0.0), al.TOP)

    def test_low_slider_is_left_to_the_driver(self):
        self.assertIsNone(self.settle(0.65, 0.1))

    def test_never_above_the_limit_or_below_safe(self):
        for i in range(101):
            level = self.settle(1.0, i / 100)
            self.assertTrue(al.SAFE <= level <= al.TOP)
            if level > al.SAFE:
                self.assertLessEqual(al.light(level), al.LIMIT * (max(i, 1) / 100) ** al.SHAPE * 1.01)

    def test_down_at_once_up_slowly(self):
        limiter = al.Limiter()
        self.assertLess(limiter.step(1.0, 0.1, 1 / 60), 0x0BC0)     # starts from the safe level
        for _ in range(600):
            limiter.step(1.0, 0.1, 1 / 60)
        self.assertEqual(limiter.step(1.0, 1.0, 1 / 60), al.SAFE)

    def test_alternating_frames_stay_near_safe(self):
        """Full white and a 33% window on alternate frames at 60 fps, read at the loop's own rate."""
        limiter, levels = al.Limiter(), []
        for i in range(2400):
            t = i * al.POLL
            levels.append(limiter.step(1.0, 1.0 if int(t * 60) % 2 else 0.33, al.POLL))
        self.assertEqual(set(levels), {al.SAFE})

    def test_bad_reads_give_up(self):
        limiter = al.Limiter()
        limiter.step(1.0, 0.1, 1 / 60)
        self.assertEqual([limiter.step(1.0, None, 1 / 60) for _ in range(5)][2:], [al.SAFE] * 3)
        self.assertIsNone(al.Limiter().step(0.5, None, 1 / 60))

    def test_safe_covers_the_slider_below_the_boost(self):
        self.assertLessEqual(al.level_for(al.wanted_light(al.BOOST_FROM)), al.SAFE)
        self.assertLess(al.SAFE, al.DRIVER_TOP)


class Loop(unittest.TestCase):
    """The whole loop with a fake clock: script maps a tick number to an action."""

    def run_loop(self, aux, regs, script, ticks, watch=False, sysfs=None):
        state = {"t": 100.0, "n": 0}
        sysfs = sysfs or {"v": 520000}
        panel = al.Panel(aux, lambda: sysfs["v"])

        def stop():
            state["n"] += 1
            if state["n"] in script:
                script[state["n"]]()
            return state["n"] > ticks

        def sleep(_):
            state["t"] += 1 / 60
        al.loop(argparse.Namespace(limit=al.LIMIT, watch=watch), regs, panel, 520000, [], stop,
                clock=lambda: state["t"], sleep=sleep, out=lambda *_, **__: None)
        return panel

    def test_boost_then_white(self):
        aux, regs = FakeAux(520000), FakeRegs()
        regs.mean = 0.1
        seen = []
        panel = self.run_loop(aux, regs, {400: lambda: (seen.append(aux.writes[-1]), setattr(regs, "mean", 1.0)),
                                          402: lambda: seen.append(aux.writes[-1])}, 420)
        self.assertEqual(seen, [RAW << 24 | al.TOP, RAW << 24 | al.SAFE])
        panel.release()
        self.assertEqual(aux.writes[-1], 520000)

    def test_slider_down_gives_control_back(self):
        aux, regs = FakeAux(520000), FakeRegs()
        self.run_loop(aux, regs, {200: lambda: aux.driver(200000)}, 260)
        self.assertEqual(int.from_bytes(aux.mem[0x320:0x324], "little"), 200000)
        # ours replaced the driver's write before it was read: sysfs tells
        aux, sysfs = FakeAux(520000), {"v": 520000}
        self.run_loop(aux, regs, {200: lambda: sysfs.update(v=100000)}, 260, sysfs=sysfs)
        self.assertEqual(aux.writes[-1], 100000)

    def test_lost_statistics_and_link(self):
        aux, regs = FakeAux(520000), FakeRegs()
        self.run_loop(aux, regs, {200: lambda: setattr(regs, "mean", None)}, 260)
        self.assertEqual(aux.writes[-1], RAW << 24 | al.SAFE)
        self.assertGreaterEqual(regs.enabled, 1)
        aux, regs = FakeAux(520000), FakeRegs()
        self.run_loop(aux, regs, {100: lambda: setattr(aux, "fail", True),
                                  200: lambda: (setattr(aux, "fail", False), aux.driver(520000))}, 500)
        self.assertEqual(aux.writes[-1], RAW << 24 | al.TOP)

    def test_watch_and_panel_off_send_nothing(self):
        aux = FakeAux(520000)
        self.run_loop(aux, FakeRegs(), {}, 200, watch=True)
        self.assertEqual(aux.writes, [])
        aux.mem[0x32F] = 0
        self.run_loop(aux, FakeRegs(), {}, 200)
        self.assertEqual(aux.writes, [])


class Speed(unittest.TestCase):
    def test_jump_times(self):
        flips = [(1.0, 1, sp.WHITE), (2.0, 86, sp.WINDOW), (4.0, 256, sp.WHITE)]
        reads = [(1.005, 0.33), (1.014, 1.0), (2.1, 0.33), (4.02, 1.0)]
        sends = [(1.016, al.SAFE), (3.0, al.TOP), (4.022, al.SAFE)]
        rows = sp.jump_times(flips, reads, sends)
        self.assertEqual([[None if v is None else round(v) for v in r] for r in rows], [[14, 16], [20, 22]])
        self.assertIn("lower level sent", "\n".join(sp.summarise(
            {"jumps": {"flips": flips, "reads": reads, "sends": sends}})))

    def test_probe_bridge(self):
        class Aux:
            due = 0.0

            def write(self, address, data):
                if address == 0x32E:
                    self.due = sp.time.monotonic() + 0.003

            def read(self, address, length):
                return bytes([sp.time.monotonic() < self.due])
        aux = Aux()
        with unittest.mock.patch.multiple(sp, QUIET_MS=(0, 8), QUIET_TURNS=1):
            out = sp.probe_bridge(aux, sp.bp.Levels(aux))
        self.assertEqual(out["rows"], [(0, 1, 0), (8, 0, 0)])
        self.assertTrue(2 < out["busy_ms"] < 20)
        self.assertIn("within  8 ms: 1 of 1", "\n".join(sp.summarise({"bridge": out})))

    def test_bridge_state(self):
        class Box:
            regs, loops = {(0x01, 0xBE): 0xA5, (0xC0, 0x04): 1, (0xC0, 0x74): 0x15}, 0

            def read8(self, page, register):
                self.loops += 1
                return self.loops & 0xFF if (page, register) == (0x01, 0xBC) else self.regs.get((page, register), 0)
        box = Box()
        state = sp.bridge_state(box)
        self.assertEqual(sp.explain(state), "blocked by: panel restart state 0xa5 (needs 00 or a4)")
        box.regs.update({(0x01, 0xBE): 0, (0xC0, 0x74): 0x04})
        self.assertEqual(sp.explain(sp.bridge_state(box)), "blocked by: command queue never empty")
        box.regs[(0xC0, 0x74)] = 0x05
        self.assertIn("nothing readable", sp.explain(sp.bridge_state(box)))
        text = "\n".join(sp.summarise({"desktop": state, "bridge60": {"rows": [(1, 1, 1)], "busy_ms": None, "hz": 60,
                                                                     "state": state}}))
        self.assertIn("60 Hz", text)
        self.assertIn("restart state a5", text)

    def test_alternating(self):
        flips = [(i / 85, i, i % 2) for i in range(170)]
        reads = [(i / 240, 1.0 if int(i / 240 * 85) % 2 else 0.33) for i in range(480)]
        out = sp.alternating(flips, reads, [(0.1, al.SAFE)])
        self.assertEqual((out["missed_flips"], out["highest"], out["sent"]), (0, al.SAFE, 0))
        self.assertAlmostEqual(out["hz"], 85, 1)
        self.assertGreaterEqual(out["changes_seen"], out["frames"] - 3)


class Check(unittest.TestCase):
    """Both parts against a fake clock, screen and panel that shows bars above an edge."""

    EDGE = 507.0                    # nits at full white where bars start

    def setUp(self):
        t = self.t = {"now": 0.0, "white": 0.0, "bufs": [0.0, 0.0], "front": 0, "level": 0}
        test = self

        class Screen:
            def prepare(self, scene):
                back = 1 - t["front"]
                rects = [i for i in scene["items"] if i[0] == "rect"]
                t["bufs"][back] = ((scene["background"][0] / 255) ** 2.2 or
                                   sum(r[3] * r[4] for r in rects) / al.PIXELS)
                return back

            def show(self, buffer):
                t["front"], t["white"] = buffer, t["bufs"][buffer]

            def bounce(self, percent, colour=(255, 255, 255)):
                t["white"] = percent / 100 * (colour[0] / 255) ** 2.2
                return lambda seconds: None

        class Levels:
            def send(self, value):
                t["level"] = value & 0x1FFF

        class Regs(FakeRegs):
            def read(self, dword):
                self.mean = t["white"]
                return super().read(dword)
        self.screen, self.levels, self.regs = Screen(), Levels(), Regs()
        self.pressed = lambda: al.light(t["level"]) * t["white"] ** -al.SHAPE > test.EDGE

        def sleep(seconds):
            t["now"] += max(seconds, 0.001)
        self.clock = lambda: t["now"]
        self.patches = [unittest.mock.patch.object(ck.time, "sleep", sleep),
                        unittest.mock.patch.object(ck.time, "monotonic", self.clock),
                        unittest.mock.patch.object(ck, "watts", lambda: 12.0)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_find(self):
        rows = []
        ck.find(self.screen, self.levels, self.regs, self.pressed, rows, ck.time.sleep, self.clock)
        self.assertEqual([r["white"] for r in rows], list(ck.FIND_WHITE))
        for r in rows:
            self.assertLessEqual(al.light(r["good"]) * r["mean"] ** -al.SHAPE, self.EDGE * 1.001)
            self.assertGreater(al.light(r["bars"]) * r["mean"] ** -al.SHAPE, self.EDGE * 0.999)
        self.assertLess(self.t["now"], 420)
        text = "\n".join(ck.summarise({"find": rows}))
        self.assertIn("suggested limit", text)
        self.assertNotIn("must come down", text)

    def test_check_clean_and_with_bars(self):
        for edge, expected in ((507.0, "no bars reported in 8 of 8"), (380.0, "bars in")):
            with self.subTest(edge=edge):
                type(self).EDGE, rows = edge, []
                self.addCleanup(setattr, type(self), "EDGE", 507.0)
                ck.check(self.screen, sp.Service(self.regs, self.levels, None),
                         self.pressed, rows, self.clock)
                self.assertEqual(len(rows), len(ck.CHECK))
                self.assertIn(expected, "\n".join(ck.summarise({"check": rows})))
                if edge == 507.0:
                    self.assertEqual(rows[5]["levels"], [al.SAFE, al.SAFE])
                    self.assertEqual(rows[0]["levels"][1], al.TOP)

    def test_jumps(self):
        """A panel that latches bars at once when overloaded, until the light is low for 0.3 s."""
        state = {"bars": False, "low": None}

        def pressed():
            load = al.light(self.t["level"]) * self.t["white"] ** -al.SHAPE
            if load > 700:
                state.update(bars=True, low=None)
            elif load < 250:
                state["low"] = state["low"] or self.t["now"]
                if self.t["now"] - state["low"] > 0.3:
                    state["bars"] = False
            else:
                state["low"] = None
            return state["bars"] and self.t["now"] - self.t.get("shown", 0) > 1.0    # you need a second to react
        rows, show = [], self.screen.show

        def shown(buffer):
            show(buffer)
            self.t["shown"] = self.t["now"]
            if self.t["white"] * al.light(self.t["level"]) > 700:
                state.update(bars=True, low=None)
        self.screen.show = shown
        ck.jumps(self.screen, self.levels, self.regs, pressed, rows, self.clock, ck.time.sleep)
        bad = {name: sum(r["bars"] is not None for r in rows if r["name"] == name) for name, _, _ in ck.JUMPS}
        self.assertEqual(list(bad.values()), [0, 3, 0])
        self.assertIn("3 of 3", "\n".join(ck.summarise({"jumps": rows})))

    def test_greys(self):
        """A panel that carries 340 nits over the whole screen at 1000 and 400 at 900."""
        carries = {1000: 340, 900: 400}

        def pressed():
            peak = al.light(self.t["level"])
            full = self.t["white"] > 0.27 or peak < 600
            limit = min(carries.items(), key=lambda kv: abs(kv[0] - peak))[1]
            return full and peak >= 600 and peak * self.t["white"] > limit
        rows = []
        ck.greys(self.screen, self.levels, pressed, rows, self.clock, ck.time.sleep)
        good = {peak: max(r["nits"] for r in rows if r["peak"] == peak and r["bars"] is None) for peak, _ in ck.GREYS}
        self.assertEqual(good, {1000.0: 330, 900.0: 390})
        self.assertEqual(sum(r["again"] for r in rows), 4)
        self.assertLess(self.t["now"], 240)
        text = ck.summarise({"greys": rows})
        self.assertEqual(text[2].split(), ["900", "390", "-", "0", "of", "2"])
        self.assertEqual(text[3].split(), ["1000", "330", "360", "0", "of", "2"])

    def test_fade(self):
        """Off and on get the same trials; bars in the fake come at the slider's 100% with fading off only."""
        state = {"on": None}

        class Fading:
            def set(self, on):
                state["on"] = on
                return True

        def pressed():
            return not state["on"] and self.t["white"] > 0.9 and self.t["level"] == al.DRIVER_TOP
        rows = []
        ck.fade(self.screen, Fading(), self.levels, self.regs, pressed, rows, self.clock, ck.time.sleep)
        self.assertEqual(len(rows), len(ck.FADE_ROUNDS) * len(ck.FADE_WAYS))
        text = ck.summarise({"fade": rows})
        self.assertEqual(text[2].split()[-6:], ["3", "of", "3", "0", "of", "3"])
        self.assertEqual(text[3].split()[-6:], ["0", "of", "3", "0", "of", "3"])
        self.assertLess(self.t["now"], 300)

    def test_fading_restart(self):
        """The value goes to the wake list, the screen goes off and on, and the list is cleared at the end."""
        calls, count = [], [5]
        drm = argparse.Namespace(drmModeSetCrtc=lambda fd, crtc, fb, *rest: calls.append(("crtc", fb)) or 0)
        mode = __import__("ctypes").c_uint32(0)
        mc = argparse.Namespace(drm=drm, make_mode=lambda *a: mode, H_ACTIVE=1080, V_ACTIVE=1920)
        fake_rs = argparse.Namespace(Screen=lambda *a: argparse.Namespace(front=0, bufs=[{"fb": 77, "canvas": None}]))
        with unittest.mock.patch.object(ck.features, "paint", lambda *a: None):
            display = ck.features.Display(fake_rs, mc, 1, 2, 3, False, {}, 85, None, True)      # the real class
        calls.clear()
        from decksight_lib import panel_write

        def counted(writer):
            count[0] += 1
            return count[0]
        with unittest.mock.patch.object(panel_write, "send_list", lambda w, writes: calls.append(("list", writes))), \
                unittest.mock.patch.object(panel_write, "sent_count", counted), \
                unittest.mock.patch.object(ck.sp, "level_taken", lambda aux, levels: True):
            fading = ck.Fading(None, display, 85, self.levels, None, argparse.Namespace(enable=lambda: None))
            self.assertTrue(fading.set(True))
            fading.restore()
        self.assertEqual(calls, [("list", [(0, 0x53, (0xE8,))]), ("crtc", 0), ("crtc", 77),
                                 ("list", []), ("crtc", 0), ("crtc", 77)])

    def test_max_white(self):
        """Finds a panel's edge to within the fine step, backs off when warm, and survives one wrong press."""
        for name, edge, warm_edge, wrong in (("plain", 0x0A90, 0x0A90, None), ("warm is lower", 0x0A90, 0x0A70, None),
                                             ("one wrong press", 0x0A90, 0x0A90, 1), ("all good", 0x0FFF, 0x0FFF, None)):
            with self.subTest(name):
                rows, begun = [], self.t["now"]

                def pressed():
                    if wrong is not None and len(rows) == wrong and rows[-1]["bars"] is None:
                        return True
                    limit = warm_edge if rows and rows[-1]["kind"] == "long" else edge
                    return self.t["white"] > 0.9 and self.t["level"] > limit
                ck.max_white(self.screen, self.levels, pressed, rows, self.clock, ck.time.sleep)
                level, limit = rows[-1]["level"], min(warm_edge, ck.MAX_BAD)
                self.assertLessEqual(level, limit)
                self.assertGreater(level, limit - ck.MAX_FINE - ck.MAX_BACK)
                self.assertIn("long runs. With", "\n".join(ck.summarise({"max": rows})))
                self.assertLess(self.t["now"] - begun, 300)
        rows = []
        ck.max_white(self.screen, self.levels, lambda: self.t["white"] > 0.9, rows, self.clock, ck.time.sleep)
        self.assertIn("no level is proven", "\n".join(ck.summarise({"max": rows})))

    def test_max_white_narrow(self):
        """Between 0x0A90 and 0x0AA0: the exact level, long runs only, and nothing outside the range."""
        for edge, expected in ((2711, 2711), (2704, 2704), (2719, 2719), (2600, None)):
            with self.subTest(edge=edge):
                rows, begun = [], self.t["now"]
                ck.max_white(self.screen, self.levels,
                             lambda: self.t["white"] > 0.9 and self.t["level"] > edge,
                             rows, self.clock, ck.time.sleep, floor=0x0A90, ceiling=0x0AA0)
                self.assertEqual({r["kind"] for r in rows}, {"long"})
                self.assertTrue(all(0x0A90 <= r["level"] < 0x0AA0 for r in rows))
                text = "\n".join(ck.summarise({"max": rows}))
                if expected:
                    self.assertEqual(rows[-1]["level"], expected)
                    self.assertIn(f"RESULT: {expected:#06x}", text)
                else:
                    self.assertIn("no level is proven", text)
                self.assertLess(self.t["now"] - begun, 130)

    def test_max_white_down_from(self):
        """20 s runs from 0x0A9D: one level down at each failure until three in a row are clean."""
        rows, begun = [], self.t["now"]
        ck.max_white(self.screen, self.levels, lambda: self.t["white"] > 0.9 and self.t["level"] > 0x0A9A,
                     rows, self.clock, ck.time.sleep, down_from=0x0A9D)
        self.assertEqual([r["level"] for r in rows], [0x0A9D, 0x0A9C, 0x0A9B, 0x0A9A, 0x0A9A, 0x0A9A])
        self.assertIn("RESULT: 0x0a9a (about 509 nits) held 3 long runs", "\n".join(ck.summarise({"max": rows})))
        self.assertAlmostEqual(self.t["now"] - begun, 3 * 20 + 3 * 3, delta=8)

    def test_drawn(self):
        """Every picture averages DRAWN_AVERAGE at most, and only the panel's edge decides about bars."""
        for edge, bars in ((370.0, 0), (340.0, 6)):
            with self.subTest(edge=edge):
                worst, rows = [0.0], []

                def pressed():
                    average = al.light(self.t["level"]) * self.t["white"]
                    worst[0] = max(worst[0], average)
                    return average > edge
                ck.drawn(self.screen, self.levels, pressed, rows, self.clock, ck.time.sleep)
                self.assertEqual(len(rows), len(ck.DRAWN))
                self.assertLessEqual(worst[0], ck.DRAWN_AVERAGE * 1.01)
                self.assertGreater(worst[0], ck.DRAWN_AVERAGE * 0.97)
                self.assertEqual(sum(r["bars"] is not None for r in rows), bars)
                self.assertIn("swaps 26/100", "\n".join(ck.summarise({"drawn": rows})))

    def test_real_screen_bounces_cleanly(self):
        """Screen.bounce on two small buffers: whatever is shown is exactly one box, also after another picture."""
        from decksight_lib import bounce_test as bt
        from tests.test_bounce import Grid
        with unittest.mock.patch.multiple(bt, SW=40, SH=24, SPEED=(37, 23)):
            grids = [Grid(40, 24), Grid(40, 24)]
            screen = argparse.Namespace(front=0, bufs=[{"canvas": g} for g in grids])
            flipper = argparse.Namespace(want=0, error=None)
            real = ck.Screen(argparse.Namespace(screen=screen), flipper)

            def paint(canvas, scene):
                canvas.screen_rect(0, 0, 40, 24, scene["background"])
                for item in scene["items"]:
                    canvas.screen_rect(*item[1:])
            with unittest.mock.patch.object(ck.features, "paint", paint):
                for percent in (50, 20, 70):
                    w, h = bt.box_size(percent)
                    step = real.bounce(percent)
                    for i in range(100):
                        if i % 3:                   # the flip completes late now and then
                            screen.front = flipper.want
                            px = grids[screen.front].px
                            lit = [(x, y) for y in range(24) for x in range(40) if px[y][x]]
                            x0, y0 = min(lit)[0], min(y for _, y in lit)
                            self.assertEqual(sorted(lit), sorted((x, y) for x in range(x0, x0 + w) for y in range(y0, y0 + h)))
                        step(i / 10)

    def test_steps_start_where_auto_limit_is(self):
        self.assertEqual(ck.find_steps(100)[0], al.SAFE)
        self.assertTrue(all(len(ck.find_steps(p)) <= 12 for p in ck.FIND_WHITE))


class Histogram(unittest.TestCase):
    def test_packed_bins(self):
        white = [0] * 23 + [530841600]                              # read on the Deck
        self.assertEqual(abm_stats.bins(white), [0] * 31 + [2073600])


if __name__ == "__main__":
    unittest.main()
