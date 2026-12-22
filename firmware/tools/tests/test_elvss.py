import argparse
import os
import random
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from decksight_lib import brightness_steps as bs, elvss_test as et, panel_write  # noqa: E402


class Parts(unittest.TestCase):
    """The parts against a pretend panel and a pretend person."""

    def setUp(self):
        t = self.t = {"now": 0.0, "scene": None, "level": 0, "offset": None, "sets": []}

        class Screen:
            def prepare(self, scene):
                return scene

            def show(self, scene):
                t["scene"] = scene

        class Levels:
            def send(self, value):
                t["level"] = value & 0x1FFF

        class Offset:
            def set(self, value):
                t["offset"] = value
                t["sets"].append(value)
                t["level"] = 0x0700
                return True
        self.screen, self.levels, self.offset = Screen(), Levels(), Offset()

    def sleep(self, seconds):
        self.t["now"] += seconds

    def clock(self):
        return self.t["now"]

    def white(self):
        return self.t["scene"]["background"] == (255, 255, 255)

    def call(self, part, keys, **more):
        rows = []
        part(self.screen, self.offset, self.levels, keys, rows, self.clock, self.sleep, **more)
        return rows

    def test_light(self):
        """Typed digits and the D-pad both give a reading; a drift cancels; the real change is found."""
        factor, queue, done = {et.OFF: 1.0, et.SMALL: 1.0, et.LARGE: 0.94}, [], [0]

        def keys():
            text = str(self.t["scene"]["items"])
            if "METER READS" in text and not queue and done[0] != len(self.t["sets"]):
                done[0] = len(self.t["sets"])
                self.assertEqual(self.t["level"], et.LEVEL)
                nits = round(420 * factor[self.t["offset"]] * (1 - 0.003 * done[0]))
                queue.extend([["up"], ["back"]] if done[0] == 1 else [])
                queue.extend([[f"d{d}"] for d in str(nits)] if done[0] > 1 else [["back"]] * 2)
                if done[0] == 1:                # wiped the nudged number: type it
                    queue.extend([[f"d{d}"] for d in str(nits)])
                queue.append(["enter"])
            return queue.pop(0) if queue else []
        rows = self.call(et.light, keys)
        self.assertEqual([r["offset"] for r in rows], list(et.LIGHT_ORDER))
        text = "\n".join(et.summarise({"light": rows}))
        self.assertRegex(text, r"84: [+-]0\.\d%.*same light")
        self.assertRegex(text, r"88: -[56]\.\d%.*dimmer")

    def test_light_noise_gives_no_verdict(self):
        rng = random.Random(1)
        rows = [{"offset": o, "sent": True, "reading": round(440 + rng.uniform(-40, 40))} for o in et.LIGHT_ORDER]
        self.assertIn("too noisy to say", "\n".join(et.summarise({"light": rows})))

    def test_first_run_reads_as_dimmer(self):
        """2026-12-19's readings: 84 can't be judged, 88 is dimmer."""
        rows = [{"offset": o, "sent": True, "reading": r} for o, r in zip(
            et.LIGHT_ORDER, (350, 380, 390, 340, 380, 360, 380, 360, 380, 370, 380, 330, 350))]
        text = et.summarise({"light": rows})
        self.assertIn("too noisy", text[1])
        self.assertIn("dimmer", text[2])

    def test_gain(self):
        """Each offset at its own level. 6% more light shows through a meter that reads in tens, +/- 4%."""
        for real, verdict in ((1.06, ": brighter"), (0.94, ": dimmer")):
            rng, asked, queue, seen = random.Random(3), [0], [], set()

            def keys():
                if "METER READS" in str(self.t["scene"]["items"]) and asked[0] != len(self.t["sets"]):
                    asked[0] = len(self.t["sets"])
                    seen.add((self.t["offset"], self.t["level"]))
                    nits = 400 * (real if self.t["offset"] == et.LARGE else 1) * rng.uniform(0.96, 1.04)
                    queue.extend([f"d{d}"] for d in str(round(nits, -1))[:3])
                    queue.append(["enter"])
                return queue.pop(0) if queue else []
            self.t["sets"].clear()
            rows = self.call(et.gain, keys)
            self.assertEqual(seen, set(et.GAIN_LEVELS.items()))
            self.assertEqual(len(rows), 21)
            self.assertIn(verdict, et.summarise({"gain": rows})[1])

    def test_edge(self):
        """Presses on white, and late ones in the dark second, both find the level; every offset gets its own."""
        limits = {et.OFF: 0x0A88, et.SMALL: 0x0B30, et.LARGE: 0x0FFF}
        for late in (False, True):
            with self.subTest(late=late):
                seen = [None]

                def keys():
                    over = self.t["level"] > limits[self.t["offset"]]
                    if self.white() and over:
                        seen[0] = len(self.t["sets"])
                        return [] if late else ["enter"]
                    if late and not self.white() and seen[0] == len(self.t["sets"]):
                        seen[0] = None
                        return ["enter"]
                    return []
                rows = self.call(et.edge, keys)
                self.assertEqual([r["offset"] for r in rows], list(et.EDGE_ORDER))
                for r in rows:
                    if r["offset"] == et.LARGE:
                        self.assertEqual((r["good"], r["bars"]), (et.EDGE_TO, None))
                    else:
                        self.assertLessEqual(r["good"], limits[r["offset"]])
                        self.assertGreater(r["bars"], limits[r["offset"]])
                        self.assertEqual(r["bars"] - r["good"], et.EDGE_STEP)
                self.assertLess(self.t["now"], 20 * 60)

    def test_colours(self):
        def keys():
            return ["compare" if self.t["offset"] == et.LARGE and self.t["level"] == et.DIM_LEVEL else "enter"]
        rows = self.call(et.colour_check, keys)
        self.assertEqual([r["normal"] for r in rows], [True] * 5 + [False])
        self.assertIn("88  0x0280  WRONG", "\n".join(et.summarise({"colours": rows})))

    def test_power(self):
        """A steady drift cancels; the last seconds of a hold count, not the first."""
        def battery():
            return 8.0 + self.t["now"] / 2000 - (0.25 if self.t["offset"] == et.LARGE else 0)
        rows = self.call(et.power, lambda: [], battery=battery, apu=lambda: 2.0)
        text = "\n".join(et.summarise({"power": rows}))
        self.assertIn("Deck: -0.25 W", text)
        self.assertIn("APU only: +0.00 W", text)
        with self.assertRaises(OSError):
            self.call(et.power, lambda: [], battery=lambda: None, apu=lambda: None)

    def test_sizes(self):
        """Edges first, then light 3% below each edge. An offset with no clean level is left out."""
        limits = {et.LARGE: 0x0B70, et.TEN: 0x0BD0, et.SIX: 0x0B00}
        shine, queue, asked, colour = {et.LARGE: 500, et.TEN: 540, et.SIX: 480}, [], [0], [0]
        for broken in (False, True):
            limits[et.SIX] = 0x0A00 if broken else 0x0B30

            def keys():
                text = str(self.t["scene"]["items"])
                if "LOOKS NORMAL" in text:
                    return ["enter"]
                if "METER READS" in text:
                    if not queue and asked[0] != len(self.t["sets"]):
                        asked[0] = len(self.t["sets"])
                        self.assertLess(self.t["level"], limits[self.t["offset"]])
                        queue.extend([[f"d{d}"] for d in str(shine[self.t["offset"]])] + [["enter"]])
                    return queue.pop(0) if queue else []
                return ["enter"] if self.white() and "EDGE" in text and self.t["level"] > limits[self.t["offset"]] else []
            rows = self.call(et.sizes, keys)
            text = "\n".join(et.summarise({"sizes": rows}))
            self.assertRegex(text, r"8A: \+8\.0%.*brighter")
            (self.assertNotRegex if broken else self.assertRegex)(text, r"86: -4\.0%.*dimmer")
            self.assertNotIn("WARNING", text)

    def test_sizes_light(self):
        queue, asked = [], [0]

        def keys():
            if "METER READS" in str(self.t["scene"]["items"]) and asked[0] != len(self.t["sets"]):
                asked[0] = len(self.t["sets"])
                self.assertEqual(self.t["level"], et.SIZES_LIGHT[self.t["offset"]])
                queue.extend([[f"d{d}"] for d in ("470" if self.t["offset"] == et.TEN else "450")] + [["enter"]])
            return queue.pop(0) if queue else []
        text = et.summarise({"sizes_light": self.call(et.sizes_light, keys)})
        self.assertRegex(text[1], r"8A: \+4\.4%.*: brighter")
        self.assertEqual(et.chosen(et.parse_args(["--sizes-light"])), ["sizes_light"])

    def run_acl(self, shine):
        sets, queue, asked = [], [], [0]
        self.offset.set = lambda value, extra=(), when="init": sets.append((value, extra, when)) or True

        def keys():
            if "METER READS" in str(self.t["scene"]["items"]):
                if not queue and asked[0] != len(sets):
                    asked[0] = len(sets)
                    self.assertEqual(self.t["level"], et.ACL_LEVEL)
                    queue.extend([[f"d{d}"] for d in str(shine(*sets[-1]))] + [["enter"]])
                return queue.pop(0) if queue else []
            return []
        rows = self.call(et.acl_check, keys)
        self.assertEqual([s[2] for s in sets], [w for *_, w in et.ACL_ORDER])
        self.assertTrue(self.offset.touched)
        return rows, "\n".join(et.summarise({"acl": rows}))

    def test_acl_does_nothing(self):
        rows, text = self.run_acl(lambda value, extra, when: 470)
        self.assertEqual(len(rows), len(et.ACL_ORDER))
        self.assertIn("still do nothing", text)

    def test_acl_that_works_is_found(self):
        rows, text = self.run_acl(lambda value, extra, when: 300 if extra[1] == et.mcl(1) else 470)
        self.assertRegex(text, r"MCL 1 +300  -36%")
        self.assertIn("Clearly dimmer (10% or more): MCL 1; MCL 1, after display on", text)

    def test_acl_eye(self):
        sets = []
        self.offset.set = lambda value, extra=(), when="init": sets.append((extra, when)) or True

        def keys():
            text = str(self.t["scene"]["items"])
            if "NOW:" in text and self.t["level"] == et.ACL_LEVEL:
                return ["compare" if sets[-1][0][1] == et.mcl(1) else "enter"]
            return []
        rows = self.call(et.acl_eye, keys)
        self.assertEqual(len(rows), 7)
        self.assertEqual(len(sets), 14)
        self.assertTrue(all(extra == (et.NO_ACL, et.NO_MCL) and when == "init" for extra, when in sets[::2]))
        text = "\n".join(et.summarise({"acl_eye": rows}))
        self.assertIn("Changed: MCL 1; MCL 1, after display on", text)
        self.assertEqual(et.chosen(et.parse_args(["--acl-eye"])), ["acl_eye"])
        canvas = argparse.Namespace(screen_rect=lambda *a: None, text=lambda *a: None)
        et.features.paint(canvas, et.white_greys("A"))

    def test_mcl_eye(self):
        self.offset.set = lambda value, extra=(), when="init": True
        for marks, verdict in ((lambda: ["compare"], "No real effect"), (None, "MCL 1 does something")):
            labels = iter(r[0] for r in et.MCL_EYE_ORDER)
            current = [None]

            def keys():
                if "NOW:" in str(self.t["scene"]["items"]) and self.t["level"] == et.ACL_LEVEL:
                    if current[0] is None:
                        current[0] = next(labels)
                    label, current[0] = current[0], None
                    return marks() if marks else ["compare" if label == et.MCL1[0] else "enter"]
                return []
            rows = self.call(dict(et.PARTS)["mcl_eye"], keys)
            self.assertEqual([r["label"] for r in rows], [r[0] for r in et.MCL_EYE_ORDER])
            self.assertIn(verdict, "\n".join(et.summarise({"mcl_eye": rows})))

    def test_hdr(self):
        sent = []
        script = iter([["up"], ["up"], ["enter"], ["enter"], ["wrctrl"], ["up"], ["up"], ["up"], ["enter"], ["enter"],
                       ["compare"], ["up"], ["enter"], ["enter"],
                       ["d3"], ["d5"], ["d0"], ["enter"],                       # a typed reading: box, HDR on
                       ["compare"], ["enter"], ["down"], ["enter"],             # a D-pad reading: full white, 345
                       ["enter"], ["compare"], ["quit"]])                       # A then X: cancelled

        def send(offset, writes):
            sent.append(writes)
            return True

        def keys():
            step = next(script)
            if step == ["quit"]:
                raise et.rs.Quit()
            return step
        rows = []
        with self.assertRaises(et.rs.Quit):
            et.hdr(self.screen, self.offset, self.levels, keys, rows, self.clock, self.sleep, send)
        self.assertEqual(sent, [et.HDR_OFF, et.HDR_ON, et.HDR_OFF])       # off first, on, off again at the end
        self.assertEqual([(r["hdr"], r["picture"], r["level"]) for r in rows],
                         [(False, "full white", 0x0B40), (True, "full white", 0x0BA0), (True, "box 25%", 0x0BC0),
                          (True, "box 25%", 0x0BC0), (True, "full white", 0x0BC0)])
        self.assertEqual([r.get("reading") for r in rows], [None, None, None, 350, 345])
        self.assertTrue(all(w != (0, 0x57, (0x08,)) for w in et.HDR_ON[:-1]))      # 57 08 only last, never alone
        text = "\n".join(et.summarise({"hdr": rows}))
        self.assertIn("holds higher with HDR on", text)
        self.assertIn("box 25%    0x0bc0    350 nits", text)
        canvas = argparse.Namespace(screen_rect=lambda *a: None, text=lambda *a: None)
        et.features.paint(canvas, et.box(0.5, "A"))
        self.assertEqual(et.chosen(et.parse_args(["--hdr"])), ["hdr"])

    def test_offsets_stay_in_bounds(self):
        self.assertEqual(max(v & 0x3F for v in et.NAMES), et.STOP)
        self.assertFalse(any(v & 0x40 for v in et.NAMES))       # the direction that adds load

    def run_limit(self, wrong=lambda value, level: False, shine=lambda value: 520 - 5 * (value & 0x3F),
                  watts=lambda: 9.0):
        queue, asked, seen = [], [0], []

        def keys():
            text, value = str(self.t["scene"]["items"]), self.t["offset"]
            if "LOOKS NORMAL" in text:
                seen.append((value, self.t["level"]))
                return ["compare" if wrong(value, self.t["level"]) else "enter"]
            if "METER READS" in text:
                if not queue and asked[0] != len(self.t["sets"]):
                    asked[0] = len(self.t["sets"])
                    self.assertEqual(self.t["level"], et.LIMIT_LEVEL)
                    queue.extend([[f"d{d}"] for d in str(shine(value))] + [["enter"]])
                return queue.pop(0) if queue else []
            return []
        self.t["sets"].clear()
        rows = self.call(et.limit, keys, battery=watts, apu=lambda: 2.0)
        return rows, seen, "\n".join(et.summarise({"limit": rows}))

    def test_limit_all_fine(self):
        begun = self.t["now"]
        rows, seen, text = self.run_limit()
        self.assertEqual([r["offset"] for r in rows], [et.TEN, *range(0x8B, 0x92), et.TEN])
        self.assertNotIn(et.TEN, {v for v, _ in seen})          # what passed before isn't judged again
        self.assertEqual([v for v, level in seen if level == et.DIM_LEVEL], [0x8B, 0x8C])
        self.assertIn("nothing looked wrong up to 91", text)
        self.assertLess(self.t["now"] - begun, 600)

    def test_limit_stops_at_the_first_problem(self):
        rows, _, text = self.run_limit(wrong=lambda v, level: v == 0x8C and level == et.DIM_LEVEL)
        self.assertEqual([r["offset"] for r in rows], [et.TEN, 0x8B, 0x8C, et.TEN])
        self.assertIsNone(rows[2]["bright"])
        self.assertIn("8C looked wrong", text)
        rows, _, text = self.run_limit(shine=lambda v: 300 if v >= 0x8D else 470)
        self.assertEqual(rows[-2]["offset"], 0x8D)

    def test_limit_on_the_charger(self):
        rows, _, text = self.run_limit(watts=lambda: None)
        self.assertTrue(all(r["watts"] is None for r in rows))

    def test_high(self):
        """An offset whose dim picture looks wrong is dropped, and so is the one above it."""
        limits = {0x8C: 0x0BE8, 0x8D: 0x0C08, 0x8E: 0x0BC8}
        for bad, left in ((None, [0x8C, 0x8D, 0x8E]), (0x8E, [0x8C, 0x8D]), (0x8D, [0x8C])):
            with self.subTest(bad=bad):
                def keys():
                    text, value = str(self.t["scene"]["items"]), self.t["offset"]
                    if "LOOKS NORMAL" in text:
                        return ["compare" if value == bad else "enter"]
                    return ["enter"] if self.white() and self.t["level"] > limits[value] else []
                rows = self.call(et.high, keys)
                edges = rows[0]["edge"]
                self.assertEqual([r["offset"] for r in edges], left + left[::-1])
                self.assertTrue(all(r["good"] <= limits[r["offset"]] < r["bars"] for r in edges))
                text = "\n".join(et.summarise({"high": rows}))
                self.assertIn("8C    0x0be0  0x0c00", text)
                self.assertNotIn("WARNING", text)

    def test_manual(self):
        """The person's keys do what they say, and every offset starts from the known level again."""
        trace, script = [], iter(["up", "up", "enter", "compare", "down", "enter", "compare", "up", "wrctrl", "enter", None])

        def keys():
            trace.append((self.t["offset"], self.t["level"], self.white()))
            key = next(script)
            if key is None:
                raise et.rs.Quit()
            return [key]
        rows = []
        with self.assertRaises(et.rs.Quit):
            et.manual(self.screen, self.offset, self.levels, keys, rows, self.clock, self.sleep)
        self.assertEqual([(r["offset"], r["picture"], r["level"]) for r in rows],
                         [(0x8A, "white", 0x0B80), (0x8A, "colours", 0x0260), (0x8B, "white", 0x0B40)])
        self.assertEqual(trace[4], (0x8A, 0x0280, False))
        self.assertEqual(trace[7], (0x8A, 0x0B80, True))            # white kept its own level
        self.assertIn("8A  colours  0x0260", "\n".join(et.summarise({"manual": rows})))

    def test_manual_steps(self):
        level = et.LIMIT_LEVEL
        for up, end in ((True, et.MANUAL_TOP), (False, et.MANUAL_BOTTOM), (True, et.MANUAL_TOP)):
            for count in range(400):
                new = et.manual_step(level, up)
                if new == level:
                    break
                self.assertEqual(new > level, up)
                level = new
            self.assertEqual(level, end)
            self.assertLess(count, 200)

    def test_power_all(self):
        """Drift and noise are there; 8A and 8B are equal, 8C saves 0.2 W."""
        rng, saves, begun = random.Random(5), {0x8A: 0, 0x8B: 0, 0x8C: 0.2}, self.t["now"]

        def battery():
            self.assertEqual(self.t["level"], et.ALL_LEVEL)
            return 9.5 - (self.t["now"] - begun) / 4000 - saves[self.t["offset"]] + rng.gauss(0, 0.1)
        rows = self.call(et.power_all, lambda: [], battery=battery, apu=lambda: 2.1)
        self.assertEqual(len(rows), 36)
        text = et.summarise({"power_all": rows})
        self.assertIn("12 full rounds", text[0])
        self.assertIn("no clear difference", text[2])
        self.assertRegex(text[3], r"-0\.(1|2)\d W against 8A.*: less")
        self.assertLess(self.t["now"] - begun, 25 * 60)
        self.assertIn("1 full rounds", et.summarise({"power_all": rows[:5]})[0])
        self.assertIn("no round", et.summarise({"power_all": rows[:2]})[1])

    def test_levels_stay_in_range(self):
        self.assertLess(et.LEVEL, 0x0A6A)
        self.assertLessEqual(et.EDGE_TO, 0x0D00)


class Reconnect(unittest.TestCase):
    def test_a_keyboard_that_comes_back_is_opened_again(self):
        import tempfile
        from decksight_lib import refresh as rs
        with tempfile.TemporaryDirectory() as folder:
            pad, keyboard = (os.path.join(folder, n) for n in ("event1", "event2"))
            for path in (pad, keyboard):
                open(path, "w").close()
            def open_inputs():
                return {os.open(p, os.O_RDONLY): p for p in sorted(rs.glob.glob(os.path.join(folder, "event*")))}
            real = rs.glob.glob
            with unittest.mock.patch.object(rs.glob, "glob", lambda p: real(p.replace("/dev/input", folder))), \
                    unittest.mock.patch("builtins.print"):
                inputs = rs.Inputs(argparse.Namespace(open_inputs=open_inputs))
                lost = next(fd for fd, p in inputs.fds.items() if p == keyboard)
                before = set(inputs.fds)
                inputs.watch()
                self.assertEqual(set(inputs.fds), before)
                os.rename(keyboard, os.path.join(folder, "old"))        # unplugged (its inode stays taken)
                del inputs.fds[lost]                                    # read_events forgets it
                open(keyboard, "w").close()                             # and back under the same name
                inputs.next_look = 0
                inputs.watch()
                self.assertEqual(sorted(inputs.fds.values()), [pad, keyboard])
                for fd in [*inputs.fds, lost]:
                    os.close(fd)


class Sending(unittest.TestCase):
    def test_only_the_smaller_voltages(self):
        sent, count = [], [0]
        offset = et.Offset.__new__(et.Offset)
        offset.writer = offset.aux = offset.levels = None
        offset.blink = lambda: sent.append("blink")

        def counted(writer):
            count[0] += 1
            return count[0]
        with unittest.mock.patch.object(panel_write, "send_list", lambda w, writes: sent.append(writes)), \
                unittest.mock.patch.object(panel_write, "sent_count", counted), \
                unittest.mock.patch.object(et.sp, "level_taken", lambda aux, levels: True):
            self.assertTrue(offset.set(et.LARGE))
            self.assertRaises(ValueError, offset.set, 0xC4)
            offset.restore()
        self.assertEqual(sent, [[(0, 0x51, (9, 0, 0, 0, 0x88))], "blink", [(0, 0x51, (9, 0, 0, 0, 0))], "blink", []])

    def test_acl_rows_send_everything_and_put_it_back(self):
        sent, slots = [], []
        offset = et.Offset.__new__(et.Offset)
        offset.writer = offset.aux = offset.levels = None
        offset.blink = lambda: None
        with unittest.mock.patch.object(panel_write, "send_list", lambda w, writes: sent.append(writes)), \
                unittest.mock.patch.object(panel_write, "set_when", lambda w, name: slots.append(name)), \
                unittest.mock.patch.object(panel_write, "sent_count", lambda w: len(sent)), \
                unittest.mock.patch.object(et.sp, "level_taken", lambda aux, levels: True):
            offset.touched = True
            self.assertTrue(offset.set(0x8B, (et.acl(3, 1023), et.mcl(64)), "after-display-on"))
            offset.restore()
        self.assertEqual(sent[0], [(0, 0x51, (9, 0, 0, 0, 0x8B)), (0, 0x55, (0xC3, 0xFF)), (0, 0x5D, (0x00, 0x40))])
        self.assertEqual(sent[1:], [[(0, 0x51, (9, 0, 0, 0, 0)), (0, 0x55, (0, 0)), (0, 0x5D, (0, 0))],
                                    [(0, 0x51, (9, 0, 0, 0, 0))], []])
        self.assertEqual(slots, ["after-display-on", "init"])
        self.assertEqual(et.mcl(1), (0, 0x5D, (0, 1)))

    def test_acl_rows_fit_and_baselines_turn_acl_off(self):
        ocm_patch = panel_write.ocm_patch
        for label, acl, mcl, when in et.ACL_ORDER:
            ocm_patch.encode_writes([(0, 0x51, (9, 0, 0, 0, 0x8B)), acl, mcl], ocm_patch.TESTS_LIST_MAX)
            self.assertIn(when, panel_write.WHEN_NAMES)
            if label.startswith("8B only"):
                self.assertEqual((acl, mcl), (et.NO_ACL, et.NO_MCL))

    def test_a_press_counts_once(self):
        last, now = {}, [0.0]
        self.assertTrue(et.fresh("enter", last, lambda: now[0]))
        now[0] = 0.02
        self.assertFalse(et.fresh("enter", last, lambda: now[0]))
        now[0] = 1.0
        self.assertTrue(et.fresh("enter", last, lambda: now[0]))
        self.assertTrue(et.fresh("d4", last, lambda: now[0]))
        self.assertTrue(et.fresh("d4", last, lambda: now[0]))

    def test_gamepad_a_is_a_press(self):
        self.assertEqual(bs.KEYS[304], "enter")

    def test_arguments(self):
        self.assertEqual(et.chosen(et.parse_args([])), ["light", "colours", "edge"])
        self.assertEqual(et.chosen(et.parse_args(["--power"])), ["power"])

    def test_scenes_draw(self):
        canvas = argparse.Namespace(screen_rect=lambda *a: None, text=lambda *a: None)
        for scene in (et.full((255, 255, 255), "A", "B"), et.colours("X")):
            et.features.paint(canvas, scene)


if __name__ == "__main__":
    unittest.main()
