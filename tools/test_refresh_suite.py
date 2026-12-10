#!/usr/bin/env python3
"""Offline tests for display/decksight-refresh-suite.py (no hardware)."""
import importlib.util
import os
import random
import struct
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("refresh_suite", os.path.join(HERE, "display", "decksight-refresh-suite.py"))
rs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rs)

RATES = list(range(40, 91))


def flip_event(sec, usec, seq, kind=rs.DRM_EVENT_FLIP_COMPLETE):
    return rs.FLIP_EVENT.pack(kind, rs.FLIP_EVENT.size, 0, sec, usec, seq, 1)


def panel(**values):
    out = {f"{c:02x}": "00" for c, _ in rs.READS}
    out.update({"0a": "08", "0f": "40"})
    out.update({k: v for k, v in values.items()})
    return {"values": out, "done": len(rs.READS), "silent": 0}


def hold(index, hz=60, **extra):
    h = {"index": index, "hz": hz, "off_on": False, "faults": [], "flips": 100, "missed": 0,
         "measured_hz": float(hz), "link": {"link_ok": True, "lane_status": [7, 7]}, "kernel": []}
    h.update(extra)
    return h


class Plan(unittest.TestCase):
    def test_starts_with_the_big_jumps_and_never_repeats(self):
        plan = rs.make_plan(RATES, 30, 5, random.Random(1))
        rates = [p["hz"] for p in plan]
        self.assertEqual(rates[:4], [90, 40, 60, 90])
        self.assertEqual(len(plan), 30)
        self.assertTrue(all(a != b for a, b in zip(rates, rates[1:])))
        self.assertTrue(set(rates) <= set(RATES))

    def test_off_on_every_fifth(self):
        plan = rs.make_plan(RATES, 12, 5, random.Random(1))
        self.assertEqual([i + 1 for i, p in enumerate(plan) if p["off_on"]], [5, 10])
        self.assertFalse(any(p["off_on"] for p in rs.make_plan(RATES, 12, 0, random.Random(1))))

    def test_subset_without_60_and_short_plans(self):
        self.assertEqual([p["hz"] for p in rs.make_plan([45, 50], 3, 0, random.Random(2))], [50, 45, 50])
        self.assertEqual(len(rs.make_plan(RATES, 1, 0, random.Random(2))), 1)

    def test_seed_repeats(self):
        self.assertEqual(rs.make_plan(RATES, 20, 5, random.Random(7)), rs.make_plan(RATES, 20, 5, random.Random(7)))


class Flips(unittest.TestCase):
    def test_parse_skips_other_events(self):
        data = flip_event(10, 500000, 7) + flip_event(1, 0, 3, kind=0x01) + flip_event(10, 511111, 8)
        self.assertEqual(rs.parse_flip_events(data), [(10.5, 7), (10.511111, 8)])

    def test_stats_rate_and_missed(self):
        stats = rs.FlipStats()
        period = 1 / 90
        for seq in (0, 1, 2, 4, 5):                  # vblank 3 not flipped
            stats.add(100 + seq * period, seq)
        self.assertAlmostEqual(stats.hz(), 90, places=6)
        self.assertEqual((stats.flips, stats.missed), (5, 1))
        self.assertAlmostEqual(stats.max_gap, 2 * period)
        self.assertIsNone(rs.FlipStats().hz())


class Drawing(unittest.TestCase):
    W, H, PITCH = 1080, 600, 1088 * 4

    def canvas(self):
        return rs.Canvas(bytearray(self.PITCH * self.H), self.W, self.H, self.PITCH)

    def px(self, c, x, y):
        at = y * self.PITCH + 4 * x
        b, g, r, _ = c.buf[at:at + 4]
        return (r, g, b)

    def test_background(self):
        c = self.canvas()
        self.assertEqual(self.px(c, 5, 5), (0, 0, 0))
        self.assertEqual(self.px(c, 5, rs.STRIP), (255, 0, 0))
        self.assertEqual(self.px(c, 5, self.H - 1), (128, 128, 128))
        self.assertEqual(self.px(c, 0, rs.BOX_Y), (0, 0, 0))   # gap before the first box
        gap = self.W // rs.BOXES
        self.assertEqual(self.px(c, (gap - rs.BOX_W) // 2, rs.BOX_Y), rs.BOX_OFF)

    def test_frames_erase_what_they_drew(self):
        c = self.canvas()
        clean = bytes(c.buf)
        ball = rs.Ball(self.W, self.H, rs.STRIP, c.ball_x_range())
        for n in range(50):
            pos = ball.step(1 / 60)
            c.frame(n, pos)
            self.assertEqual(self.px(c, *pos), rs.BALL)
        c.ball(c.ball_pos, erase=True)
        c.box(c.lit, rs.BOX_OFF)
        self.assertEqual(bytes(c.buf), clean)

    def test_ball_stays_inside(self):
        for flip in (False, True):
            c = rs.Canvas(bytearray(1088 * 4 * 1920), 1080, 1920, 1088 * 4, flip)
            lo, hi = c.ball_x_range()
            band = c.info_x
            ball = rs.Ball(1080, 1920, rs.STRIP, (lo, hi))
            for _ in range(5000):
                x, y = ball.step(1 / 40)
                self.assertTrue(lo <= x <= hi)
                self.assertTrue(x + rs.BALL_R < band[0] or x - rs.BALL_R >= band[1])
                self.assertTrue(rs.STRIP + rs.BALL_R <= y <= 1920 - rs.BALL_R - 1)


class InfoText(unittest.TestCase):
    W, H, PITCH = 1080, 1920, 1088 * 4

    def items(self, **kw):
        args = dict(hz=90, index=12, total=30, previous=40, off_on=True, clock_khz=199_584,
                    timings="H 8/16/16 V 3/14/43", build="0xf8", reads=True, note="YOU FLAGGED cross-feed AT 2.3 S")
        args.update(kw)
        return rs.info_items(**args)

    def test_every_character_is_in_the_font(self):
        for text, *_ in self.items():
            missing = {ch for ch in text.upper() if ch != " " and ch not in rs.FONT_ROWS}
            self.assertFalse(missing, text)

    def test_warm_up_is_labelled_and_drawable(self):
        items = self.items(hz=rs.WARM_UP_HZ, index=0, previous=None, off_on=False, note=None)
        self.assertIn("WARM-UP, NOT COUNTED", [t for t, *_ in items])
        for text, *_ in items:
            self.assertFalse({ch for ch in text.upper() if ch != " " and ch not in rs.FONT_ROWS}, text)

    def test_fits_the_band_and_the_screen(self):
        left = rs.STRIP + 30
        for text, scale, _, sx, sy in self.items():
            self.assertLessEqual(left + sx + rs.text_width(text, scale), self.H, text)
            self.assertLessEqual(sy + 7 * scale, rs.INFO_H, text)

    def test_legend_columns_dont_touch(self):
        for keys, meaning, _ in rs.REFRESH_LEGEND:
            self.assertLess(rs.text_width(keys, 3), 340 - 18, keys)
            self.assertLess(340 + rs.text_width(meaning, 3), 900 - 18, meaning)
        for keys, *_ in rs.WAKE_LEGEND:
            self.assertLess(rs.text_width(keys, 5), 540 - 30, keys)

    def test_both_screens_share_the_fault_buttons(self):
        self.assertEqual(rs.REFRESH_LEGEND[:2], rs.WAKE_LEGEND[1:3])
        self.assertEqual(rs.REFRESH_LEGEND[-1], rs.WAKE_LEGEND[-1])

    def test_text_lands_in_the_info_band_only(self):
        for flip in (False, True):
            c = rs.Canvas(bytearray(self.PITCH * self.H), self.W, self.H, self.PITCH, flip)
            before = bytes(c.buf)
            c.draw_info(self.items())
            after = bytes(c.buf)
            changed = [i for i in range(0, len(after), 4) if after[i:i + 4] != before[i:i + 4]]
            self.assertTrue(changed)
            x0, x1 = c.info_x
            for i in changed[::97]:
                y, x = divmod(i, self.PITCH)
                self.assertTrue(x0 <= x // 4 < x1 and y >= rs.STRIP, (flip, x // 4, y))
            c.draw_info(self.items(note=None))   # redraw clears the old note
            c.clear_info()
            self.assertEqual(bytes(c.buf), before)

    def test_orientation(self):
        """Screen top-left = framebuffer last column, first row; flipped = first column, last row."""
        c = rs.Canvas(bytearray(self.PITCH * self.H), self.W, self.H, self.PITCH)
        c.screen_rect(0, 0, 1, 1, (1, 2, 3))
        at = 0 * self.PITCH + 4 * (self.W - 1)
        self.assertEqual(bytes(c.buf[at:at + 4]), rs.pixel((1, 2, 3)))
        c = rs.Canvas(bytearray(self.PITCH * self.H), self.W, self.H, self.PITCH, flip=True)
        c.screen_rect(0, 0, 1, 1, (1, 2, 3))
        at = (self.H - 1) * self.PITCH
        self.assertEqual(bytes(c.buf[at:at + 4]), rs.pixel((1, 2, 3)))

    def test_frame_draws_pending_info_once(self):
        c = rs.Canvas(bytearray(self.PITCH * self.H), self.W, self.H, self.PITCH)
        items = self.items(note=None)
        c.info_wanted = items
        c.frame(0, (500, 900))
        self.assertIs(c.info_drawn, items)


class PanelValues(unittest.TestCase):
    def test_lengths_done_and_missing_replies(self):
        reads = ((0x05, 1), (0xA0, 2), (0x0A, 1))
        out = rs.panel_values(reads, bytes([1, 0x35, 0x12, 8]), bytes([1, 1, 0]), 3)
        self.assertEqual(out, {0x05: b"\x01", 0xA0: b"\x35\x12", 0x0A: None})
        self.assertEqual(rs.panel_values(reads, bytes(4), bytes([1, 1, 1]), 1)[0xA0], None)


class Judge(unittest.TestCase):
    def test_clean_run(self):
        holds = [{"index": 0, "hz": None, "off_on": False, "panel": panel()},
                 hold(1, 90, panel=panel()), hold(2, 40, panel=panel())]
        problems, notes = rs.judge(holds)
        self.assertEqual((problems, notes), ([], []))
        lines = rs.summary_lines({"started": "t", "duration": 60, "build": "0xf8", "timings": "x",
                                  "switches": 2, "switches_done": 2, "hold": 8}, holds, problems, notes)
        self.assertIn("RESULT: PASS, nothing found", lines)

    def test_errors_are_put_against_the_rate(self):
        holds = [{"index": 0, "hz": None, "off_on": False, "panel": panel(**{"05": "02"})},
                 hold(1, 90, panel=panel(**{"05": "81", "0e": "01"})),
                 hold(2, 40, panel=panel(**{"0f": "c0"}), faults=[("cross-feed", 0.4)]),
                 hold(3, 60, panel={"error": "no panel wake since the request (still requested)"})]
        problems, notes = rs.judge(holds)
        text = "\n".join(problems)
        self.assertIn("1 DSI error (overflowed) at 90 Hz (switch 1)", text)
        self.assertIn("DSI error (0E) at 90 Hz", text)
        self.assertIn("0Fh = c0 at 40 Hz (switch 2) (was 40 at the desktop before the test)", text)
        self.assertIn("cross-feed at 40 Hz (switch 2), 0.4 s in", text)
        self.assertIn("no panel wake", text)
        self.assertNotIn("desktop before the test", " ".join(p for p in problems if "DSI" in p))
        self.assertTrue(any("2 DSI errors at the desktop before the test" in n for n in notes))

    def test_link_kernel_rate_and_host_misses(self):
        holds = [{"index": 0, "hz": None, "off_on": False},
                 hold(1, 90, link={"link_ok": False, "lane_status": [7, 1]}, measured_hz=60.0,
                      kernel=["amdgpu: [drm] *ERROR* dc_link timeout"]),
                 hold(2, 40, missed=3, kernel=["[drm] something informational"], panel=panel())]
        problems, notes = rs.judge(holds, final_ok=False)
        text = "\n".join(problems)
        self.assertIn("eDP link not locked", text)
        self.assertIn("measured 60.00 Hz at 90 Hz", text)
        self.assertIn("kernel error message", text)
        self.assertTrue(any("3 frame(s) not flipped" in n for n in notes))
        self.assertTrue(any("informational" in n for n in notes))
        self.assertTrue(any("no panel read covers 90 Hz" in n for n in notes))
        self.assertTrue(any("wasn't collected" in n for n in notes))
        holds[2].pop("panel")                    # a run without reads doesn't list every rate
        self.assertFalse(any("no panel read" in n for n in rs.judge(holds)[1]))

    def test_summary_table(self):
        holds = [{"index": 0, "hz": None, "off_on": False, "panel": panel()},
                 hold(1, 90, off_on=True, panel=panel(**{"05": "01"}), faults=[("static", 1.0)])]
        lines = rs.summary_lines({"started": "t", "duration": 9, "build": "0xf8", "timings": "x",
                                  "switches": 5, "switches_done": 1, "hold": 8, "stopped": "stopped with a key"},
                                 holds, *rs.judge(holds))
        row = [l for l in lines if l.startswith(" 1 ")][0]
        self.assertIn("off/on", row)
        self.assertIn("01 08 00 40 00 00", row)
        self.assertIn("static", row)
        self.assertIn("stopped early", lines[1])
        self.assertIn("RESULT: 2 problem(s)", lines)


class Today(unittest.TestCase):
    """2026-12-07: 90 -> 40 Hz broke the panel link; the run must stop at the first sign."""

    def test_stop_signs(self):
        self.assertIsNone(rs.link_broken(panel()))
        self.assertIsNone(rs.link_broken({"error": "no panel wake"}))
        self.assertIn("overflowed", rs.link_broken(panel(**{"05": "80"})))
        self.assertIn("didn't answer 5", rs.link_broken(dict(panel(), silent=5)))

    def test_hdcp_notice_is_harmless_and_symbol_errors_count(self):
        holds = [{"index": 0, "hz": None, "off_on": False},
                 hold(1, 40, kernel=["[drm] Failed to add display topology, DTM TA is not initialized."],
                      link={"link_ok": True, "symbol_errors": [4027, 4027]})]
        problems, notes = rs.judge(holds)
        self.assertEqual(problems, ["eDP symbol errors [4027, 4027] at 40 Hz (switch 1)"])


class WakeTest(unittest.TestCase):
    def test_upper_95(self):
        self.assertAlmostEqual(rs.upper_95(0, 20), 0.168, places=3)     # the "rule of three"-ish bound
        self.assertAlmostEqual(rs.upper_95(1, 20), 0.249, places=3)
        self.assertEqual(rs.upper_95(0, 0), 1.0)
        self.assertEqual(rs.upper_95(3, 3), 1.0)

    def test_summary(self):
        wakes = [{"index": 1, "label": "ok", "slept": 6.2, "link": {"link_ok": True}, "kernel": []},
                 {"index": 2, "label": "cross-feed", "slept": 6.1, "link": {"link_ok": False},
                  "kernel": ["[drm] Failed to add display topology, DTM TA is not initialized."]},
                 {"index": 3, "slept": 6.0, "link": {"link_ok": True}, "kernel": []}]
        lines = rs.wake_summary({"started": "t", "duration": 60, "build": "0xf8", "wakes": 20, "sleep": 6,
                                 "stopped": "stopped by you"}, wakes)
        text = "\n".join(lines)
        self.assertIn("2/20 wakes labelled", text)
        self.assertIn("stopped early (stopped by you)", text)
        self.assertIn("RESULT: 1 fault(s) in 2 wakes (50%)", text)
        self.assertIn("faults: 1 cross-feed", text)
        self.assertIn("eDP link not locked/aligned after wake(s) [2]", text)
        self.assertNotIn("DTM TA", text)

    def run_wake_test(self, labels, slept=6.3, n=5, build="0xf9"):
        import tempfile
        import types
        from unittest import mock
        clock = [1000.0]
        calls, shown = [], []
        labels = iter(labels)

        def run(cmd, **kw):
            calls.append(cmd[0])
            if cmd[0] == "rtcwake":
                clock[0] += slept
            return types.SimpleNamespace(returncode=0 if cmd[0] != "systemctl" else 3, stdout="", stderr="")

        class FakeScreen:
            def __init__(self, folder):
                pass

            def show(self, card):
                shown.append(card)

            def alive(self):
                return True

            def close(self):
                shown.append("closed")
        fake_repro = types.SimpleNamespace(aux_device=lambda: "/dev/null",
                                           KernelLog=lambda: types.SimpleNamespace(new=lambda: []),
                                           snapshot=lambda dev: {"decoded": {"link_ok": True}})
        fake_inputs = types.SimpleNamespace(fds={}, flush=lambda: None)
        bridge = bytes([2, 1, 0, 0, 2, 0, 0, 0, 0, 1, 0, 1, 0x15])       # E25 after a wake: started by the bridge

        class FakeWatch:
            def __init__(self, path, limit=5.0):
                self.samples = [(10.0, bridge)]

            def run(self):
                pass
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(sys.modules, {"greencast_repro": fake_repro, "drm_modecycle": types.SimpleNamespace()}), \
                mock.patch.object(rs.subprocess, "run", run), \
                mock.patch.object(rs.time, "time", lambda: clock[0]), \
                mock.patch.object(rs.time, "sleep", lambda t: None), \
                mock.patch.object(rs, "user_home", lambda: home), \
                mock.patch.object(rs, "Inputs", lambda mc: fake_inputs), \
                mock.patch.object(rs, "WakeScreen", FakeScreen), \
                mock.patch.object(rs, "BridgeWatch", FakeWatch), \
                mock.patch.object(rs, "read_build", lambda: build), \
                mock.patch.object(rs, "wait_wake_label", lambda inputs: next(labels)), \
                mock.patch.object(rs.importlib.util, "spec_from_file_location", side_effect=OSError), \
                mock.patch("builtins.print"):
            rs.wake_test(types.SimpleNamespace(wake_test=n, sleep_seconds=6, wake_settle=3))
            folder = os.path.join(home, rs.SUITE_DIR)
            name = [f for f in os.listdir(folder) if f.endswith("-summary.txt")][0]
            with open(os.path.join(folder, name)) as f:
                return f.read(), calls, shown

    def test_loop(self):
        text, calls, shown = self.run_wake_test(["ok", "cross-feed", "ok", "quit"])
        self.assertEqual(calls.count("rtcwake"), 4)
        self.assertIn("RESULT: 1 fault(s) in 3 wakes", text)
        self.assertIn("stopped early (stopped by you)", text)
        self.assertEqual(shown[-1], "closed")                # the window always goes
        self.assertEqual(len([c for c in shown if c != "closed"]), 4)

    def test_all_wakes(self):
        text, calls, _ = self.run_wake_test(["ok"] * 3, n=3)
        self.assertIn("RESULT: 0 fault(s) in 3 wakes (0%)", text)
        self.assertIn("bridge 0x15", text)                   # started by the bridge, queues empty
        self.assertIn("bridge start-up: 3 of 3 wakes, the EC's packets dropped every time", text)
        self.assertNotIn("stopped early", text)

    def test_no_sleep_stops(self):
        text, calls, shown = self.run_wake_test([], slept=0.1)
        self.assertEqual(calls.count("rtcwake"), 3)          # retried before giving up
        self.assertIn("didn't sleep", text)
        self.assertIn("no wakes labelled", text)
        self.assertEqual(shown[-1], "closed")

    def test_buttons_and_keys(self):
        key = lambda code: rs.wake_event_label(rs.EV_KEY, code, 1)
        self.assertEqual([key(c) for c in (28, 304, 46, 103, 308, 31, 108, 307, 24, 106, 1, 16, 305)],
                         ["ok", "ok", "cross-feed", "cross-feed", "cross-feed", "static", "static", "static",
                          "other", "other", "quit", "quit", "quit"])
        self.assertIsNone(key(116))                          # the power button (waking the Deck) is ignored
        self.assertIsNone(rs.wake_event_label(rs.EV_KEY, 28, 0))   # key release
        self.assertEqual(rs.wake_event_label(rs.EV_ABS, rs.ABS_HAT0Y, -1), "cross-feed")
        self.assertEqual(rs.wake_event_label(rs.EV_ABS, rs.ABS_HAT0Y, 1), "static")
        self.assertEqual(rs.wake_event_label(rs.EV_ABS, rs.ABS_HAT0X, 1), "other")
        self.assertIsNone(rs.wake_event_label(rs.EV_ABS, rs.ABS_HAT0X, 0))

    def test_card(self):
        for build, started in (("?", None), ("0xf9", "bridge 0x14 QUEUED")):
            card = rs.wake_card(20, 20, "cross-feed", 12, 19, build, started)
            self.assertLessEqual(card.extent, rs.CARD_W)
            self.assertEqual(card.missing, set())
        card = rs.wake_card(20, 20, "cross-feed", 12, 19)
        self.assertLessEqual(card.extent, rs.CARD_W)
        self.assertEqual(card.missing, set())
        for text, *_ in rs.WAKE_LEGEND:
            self.assertFalse({ch for ch in text if ch != " " and ch not in rs.FONT_ROWS})
        px = lambda x, y: tuple(card.buf[3 * (y * card.w + x):3 * (y * card.w + x) + 3])
        self.assertEqual([px(100 + 384 * n, 900) for n in range(5)], rs.BANDS)
        self.assertEqual(px(5, 5), (0, 0, 0))
        png = card.png()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        import zlib
        at = png.index(b"IDAT")
        size = int.from_bytes(png[at - 4:at], "big")
        self.assertEqual(len(zlib.decompress(png[at + 4:at + 4 + size])), (3 * rs.CARD_W + 1) * rs.CARD_H)

class Timing(unittest.TestCase):
    @staticmethod
    def counters(sleeps=0, asleep=0, wakes=0, ec=0, hold=0, starts=0, release=0):
        return bytes([sleeps, 0, 0, asleep, wakes, 0, 0, 0, 0, ec, hold, starts, release])

    def test_refresh_change(self):
        c = self.counters
        samples = [(100.000, c()), (100.300, c(sleeps=1, asleep=1)), (100.700, c(sleeps=1, wakes=1))]
        out = rs.switch_timing(samples, t_start=100.0, t_mode=100.0, t_mode_done=100.120)
        self.assertEqual(out["modeset_ms"], 120)
        self.assertEqual(out["dark_from_ms"], round((0.300 - rs.SLEEP_TAIL_S) * 1000))
        self.assertEqual(out["picture_ms"], round((0.700 + rs.WAKE_TABLE_S) * 1000))
        self.assertEqual(out["dark_ms"], out["picture_ms"] - out["dark_from_ms"])
        self.assertEqual((out["picture_ms"], out["dark_ms"]), (886, 763))   # 700 + 186; 886 - (300 - 177)

    def test_no_counters_moved(self):
        out = rs.switch_timing([(1.0, self.counters())], 1.0, 1.0, 1.05)
        self.assertEqual(out, {"modeset_ms": 50})
        self.assertIsNone(rs.switch_timing([], 1.0, 1.0, 1.05))

    def test_summary_lines(self):
        holds = [{"index": 0, "hz": None, "off_on": False},
                 hold(1, 90, timing={"picture_ms": 800, "dark_ms": 500}),
                 hold(2, 40, timing={"picture_ms": 1000, "dark_ms": 600}),
                 hold(3, 60, off_on=True, timing={"picture_ms": 1900, "dark_ms": 1700})]
        text = "\n".join(rs.timing_lines(holds))
        self.assertIn("rate switches: picture back 900 ms on average after the change began (slowest 1000 ms, "
                      "40 Hz, switch 2); panel dark 550 ms on average (500-600)", text)
        self.assertIn("off/on switches: picture back 1900 ms", text)
        self.assertEqual(rs.timing_lines([holds[0]]), [])

    def test_wake_start_up(self):
        c = self.counters
        done = [(5.2, c(ec=1, starts=1, release=0x15))]
        info = rs.wake_start_up(done, 5.0, "0xf9")
        self.assertEqual((info["bridge_starts"], info["release"], info["first_look_ms"]), (1, 0x15, 200))
        self.assertNotIn("picture_ms", info)
        self.assertEqual(rs.start_up_text(info), "bridge 0x15")
        held = [(5.1, c(ec=1, hold=2)), (5.4, c(ec=1, starts=1, release=0x15))]
        info = rs.wake_start_up(held, 5.0, "0xf9")
        self.assertEqual(info["picture_ms"], round((0.4 + rs.START_TABLE_S) * 1000))
        queued = rs.wake_start_up([(5.2, c(ec=1, starts=1, release=0x14))], 5.0, "0xf9")
        self.assertEqual(rs.start_up_text(queued), "bridge 0x14 QUEUED")
        self.assertEqual(rs.start_up_text(rs.wake_start_up([(5.2, c(ec=1))], 5.0, "0xf8")), "EC x1")
        self.assertEqual(rs.start_up_text(rs.wake_start_up([(5.2, c(ec=1))], 5.0, "0xf9")), "EC only")
        self.assertEqual(rs.start_up_text(None), "?")

    def test_watch_reads_the_span_and_keeps_changes(self):
        import tempfile
        with tempfile.NamedTemporaryFile() as f:
            f.write(bytes(0x330) + self.counters(sleeps=3, release=0x15) + bytes(16))
            f.flush()
            watch = rs.BridgeWatch(f.name, limit=0.05)
            watch.run()
        self.assertEqual(len(watch.samples), 1)              # unchanged: one sample
        self.assertEqual(watch.samples[0][1], self.counters(sleeps=3, release=0x15))
        short = rs.BridgeWatch("/dev/null", limit=0.05)
        short.run()
        self.assertEqual(short.samples, [])
        self.assertGreater(short.errors, 0)


if __name__ == "__main__":
    unittest.main()
