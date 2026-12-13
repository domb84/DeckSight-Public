#!/usr/bin/env python3
"""Offline tests for decksight-brightness.py (no hardware access).

  python3 tools/test_brightness.py
"""

import importlib.util
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "bios"))
import ocm_patch  # noqa: E402

spec = importlib.util.spec_from_file_location("brightness", os.path.join(HERE, "decksight-brightness.py"))
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


class Bridge:
    """DPCD bytes shared by the AUX side and the mailbox side."""

    path = "fake"

    def __init__(self, build=0xE1, takes=True, dead=(), locked=False):
        self.mem = {}
        self.regs = {(1, 0x99): build, (1, 0xB9): 0}
        self.takes, self.dead, self.writes, self.locked = takes, dead, [], locked
        self.reg_writes = []
        for register, value in zip((0x80, 0x84, 0x88, 0x8C, 0x90, 0x94, 0x98, 0x9C), (0x29, 0, 8, 0, 0, 0, 0, 0)):
            self.regs[0x31, register] = value

    def read(self, address, length):                       # AUX
        return bytes(self.mem.get(address + i, 0) for i in range(length))

    def write(self, address, data):
        if self.locked and (self.regs[0x31, 0x90], self.regs[0x31, 0x98]) != (0x18, 0x19):
            raise OSError(5, "Input/output error")          # what the Deck did
        self.writes.append((address, bytes(data)))
        for i, value in enumerate(data):
            if address + i not in self.dead:
                self.mem[address + i] = value
        if self.takes and self.mem.get(tool.CONTROL, 0) & 1:
            self.mem[tool.CONTROL] &= 0xFE

    def read8(self, page, register):                       # mailbox
        if page == tool.DPCD_PAGE:
            return self.mem.get(0x300 + register, 0)
        if page == 0x10:                                   # DPCD 0x000-0x0FF
            return self.mem.get(register, 0)
        return self.regs[page, register]

    def write8(self, page, register, value):
        self.reg_writes.append((page, register, value))
        self.regs[page, register] = value


def quiet(*_):
    pass


class Tests(unittest.TestCase):
    def test_matches_the_firmware(self):
        self.assertEqual(0x1000 + tool.SINK_CAP, ocm_patch.SINK_CAP)
        self.assertEqual(0x1000 + tool.LEVEL, ocm_patch.BL_LEVEL)
        self.assertEqual(0x1000 + tool.CONTROL, ocm_patch.BL_CONTROL)
        self.assertEqual(tool.MAX_MILLINITS, ocm_patch.MAX_NITS * 1000)
        self.assertEqual((tool.BL_OFF, tool.OLED_BIT & ocm_patch.SINK_CAP_OLED), (ocm_patch.BL_OFF, tool.OLED_BIT))

    def test_percent_limits(self):
        self.assertEqual(tool.millinits(100), 496_000)
        for bad in (0, -5, 101, float("nan")):
            with self.assertRaises(tool.BrightnessError):
                tool.millinits(bad)

    def test_status_writes_nothing(self):
        bridge = Bridge()
        self.assertTrue(tool.status(bridge, bridge, quiet))
        self.assertEqual(bridge.writes, [])

    def test_regtest_restores_and_never_requests_a_level(self):
        bridge = Bridge(build=0xDE, takes=False)
        bridge.mem.update({0x320: 7, 0x32F: 0x40})
        before = dict(bridge.mem)
        self.assertTrue(tool.regtest(bridge, bridge, quiet))
        self.assertEqual({k: v for k, v in bridge.mem.items() if v}, before)
        self.assertFalse(any(a <= tool.CONTROL < a + len(d) and d[tool.CONTROL - a] & 1 for a, d in bridge.writes))

    def test_regtest_reports_a_register_that_does_not_hold(self):
        self.assertFalse(tool.regtest(*[Bridge(dead=(0x322,))] * 2, quiet))

    def test_regtest_refuses_if_in_use(self):
        for address, value in ((tool.SINK_CAP, 0x13), (tool.CONTROL, 1)):
            bridge = Bridge()
            bridge.mem[address] = value
            with self.assertRaises(tool.BrightnessError):
                tool.regtest(bridge, bridge, quiet)
            self.assertEqual(bridge.writes, [])

    def test_refused_writes_are_reported_for_every_register(self):
        bridge, lines = Bridge(build=0xDE, locked=True), []
        self.assertFalse(tool.regtest(bridge, bridge, lines.append))
        self.assertEqual(len(lines), len(tool.REGTEST))
        for line in lines:
            self.assertIn("AUX access failed (Input/output error)", line)
            self.assertIn("original value in place", line)

    def test_failed_restore_does_not_hide_the_result(self):
        class Stuck(Bridge):
            def write(self, address, data):
                if self.writes:
                    raise OSError(5, "Input/output error")
                super().write(address, data)
        bridge, lines = Stuck(takes=False), []
        self.assertFalse(tool.regtest(bridge, bridge, lines.append))
        self.assertTrue(any("could not restore" in line for line in lines))
        self.assertTrue(any("NOT RESTORED" in line for line in lines))

    def test_unlock_then_regtest(self):
        bridge = Bridge(build=0xDE, locked=True)
        self.assertTrue(tool.unlock(bridge, quiet))
        self.assertEqual(bridge.reg_writes, [(0x31, 0x90, 0x18), (0x31, 0x94, 0), (0x31, 0x98, 0x19), (0x31, 0x9C, 0)])
        self.assertTrue(tool.regtest(bridge, bridge, quiet))
        bridge.reg_writes.clear()
        self.assertTrue(tool.unlock(bridge, quiet))         # already set: no more writes
        self.assertEqual(bridge.reg_writes, [])

    def test_unlock_refuses_an_unexpected_layout(self):
        bridge = Bridge(build=0xDE)
        bridge.regs[0x31, 0x88] = 0x55
        with self.assertRaises(tool.BrightnessError):
            tool.unlock(bridge, quiet)
        self.assertEqual(bridge.reg_writes, [])

    def test_zones_writes_nothing_and_matches_the_firmware(self):
        bridge = Bridge()
        self.assertEqual(tool.zones(bridge, quiet), [0x29, 0x08, 0, 0])
        self.assertEqual(bridge.reg_writes + bridge.writes, [])
        ours = [(0x3100 + r, v) for (low, high), value in zip(tool.ZONE_REGISTERS[2:], tool.BRIGHTNESS_ZONES)
                for r, v in ((low, value), (high, 0))]
        self.assertEqual(tuple(ours), ocm_patch.DPCD_ZONES)

    def test_set_writes_the_level_then_the_request(self):
        bridge = Bridge()
        self.assertTrue(tool.set_level(bridge, bridge, 50, quiet, quiet))
        self.assertEqual(bridge.writes, [(0x320, (248_500).to_bytes(4, "little") + b"\0\0"), (0x32E, b"\x01")])
        self.assertFalse(tool.set_level(*[Bridge(takes=False)] * 2, 50, quiet, quiet))

    def test_set_only_on_the_test_firmware(self):
        for build in (0x04, 0xDE, 0xDF, 0xE0, 0xE2, 0xE3, 0xE4, 0xE5):
            bridge = Bridge(build)
            with self.assertRaises(tool.BrightnessError):
                tool.set_level(bridge, bridge, 50, quiet, quiet)
            self.assertEqual(bridge.writes, [])

    def test_order_only_on_e6_and_reads_back(self):
        for build in (0xDE, 0xE3, 0xE5):
            bridge = Bridge(build)
            with self.assertRaises(tool.BrightnessError):
                tool.set_order(bridge, bridge, "B", quiet)
            self.assertEqual(bridge.writes, [])
        bridge = Bridge(0xE6)
        self.assertTrue(tool.set_order(bridge, bridge, "B", quiet))
        self.assertTrue(tool.set_order(bridge, bridge, "A", quiet))
        self.assertEqual(bridge.writes, [(0x332, b"\x01"), (0x332, b"\x00")])
        self.assertFalse(tool.set_order(*[Bridge(0xE6, dead=(0x332,))] * 2, "B", quiet))

    def test_status_shows_the_wake_counters_on_e6(self):
        bridge = Bridge(0xE6)
        for i, v in enumerate((1, 0, 3, 4, 2)):
            bridge.mem[0x332 + i] = v
        lines = []
        tool.glob.glob, saved = (lambda pattern: []), tool.glob.glob
        try:
            tool.status(bridge, bridge, lines.append)
        finally:
            tool.glob.glob = saved
        self.assertIn("(order B, asleep 0; wakes A 3, B 4; full restarts 2)", "\n".join(lines))
        bridge = Bridge(0xE7)
        for i, v in enumerate((1, 1, 0, 5, 2, 3)):
            bridge.mem[0x332 + i] = v
        lines = []
        tool.glob.glob = lambda pattern: []
        try:
            tool.status(bridge, bridge, lines.append)
        finally:
            tool.glob.glob = saved
        self.assertIn("(asleep 1; wakes 5; full restarts 2; safety-net wakes 3)", "\n".join(lines))
        bridge = Bridge(0xE8)
        for i, v in enumerate((0, 1, 6, 0, 2, 1, 4)):
            bridge.mem[0x332 + i] = v
        lines = []
        tool.glob.glob = lambda pattern: []
        try:
            tool.status(bridge, bridge, lines.append)
        finally:
            tool.glob.glob = saved
        self.assertIn("(asleep 1; wakes 6; full restarts 2; safety-net wakes 1; light resets 4)", "\n".join(lines))
        bridge = Bridge(0xE9)
        for i, v in enumerate((0, 0, 7, 0, 3, 0, 9, 2)):
            bridge.mem[0x332 + i] = v
        lines = []
        tool.glob.glob = lambda pattern: []
        try:
            tool.status(bridge, bridge, lines.append)
        finally:
            tool.glob.glob = saved
        self.assertIn("(asleep 0; wakes 7; EC start-ups 2; restarts not sent 3; safety-net wakes 0; light resets 9)",
                      "\n".join(lines))
        bridge = Bridge(0xEB)
        for i, v in enumerate((0, 0, 7, 0, 3, 0, 9, 2)):
            bridge.mem[0x332 + i] = v
        bridge.mem[0x33D] = 1
        bridge.mem[0x001], bridge.mem[0x002], bridge.mem[0x100], bridge.mem[0x101] = 0x14, 0xC2, 0x14, 0x82
        lines = []
        tool.glob.glob = lambda pattern: []
        try:
            tool.status(bridge, bridge, lines.append)
        finally:
            tool.glob.glob = saved
        text = "\n".join(lines)
        self.assertIn("(asleep 0; wakes 7; EC start-ups 2; restarts not sent 3; safety-net wakes 0; light resets 9)", text)
        self.assertIn("(advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4; put back 1 times)", text)
        for build, release, text in (
                (0xEA, 0x05, "release 0x05 (FIFOs empty: the EC's packets were dropped);"),
                (0xF9, 0x15, "release 0x15 (FIFOs empty: the EC's packets were dropped);"),   # the Deck, read FIFO bit
                (0xF9, 0x14, "release 0x14 (EC packets left queued);"),
                (0xEA, 0x80, "release 0x80 (EC packets left queued), RELEASED EARLY by something else;")):
            bridge = Bridge(build)
            for i, v in enumerate((0, 0, 7, 0, 0, 0, 9, 1, 0, 1, release)):
                bridge.mem[0x332 + i] = v
            lines = []
            tool.glob.glob = lambda pattern: []
            try:
                tool.status(bridge, bridge, lines.append)
            finally:
                tool.glob.glob = saved
            self.assertIn(f"(EC start-ups 1; bridge start-ups 1; hold none; {text} asleep 0; wakes 7; "
                          "restarts not sent 0; safety-net wakes 0; light resets 9)", "\n".join(lines))

    def watch(self, bridge, states, seconds=3.0):
        clock, lines = [0.0], []
        feed = iter(states)
        current = [next(feed)]

        def now():
            return clock[0]

        def display_state():
            clock[0] += 0.1
            current[0] = next(feed, current[0])
            return current[0]

        bridge.display_state = display_state
        ok = tool.watch(bridge, (0x16, 0x19), seconds, lines.append, now,
                        lambda s: clock.__setitem__(0, clock[0] + s))
        return ok, lines

    def make_watchable(self):
        bridge = Bridge(0xE2)
        for _, page, register in tool.WATCH:
            if page != tool.DPCD_PAGE:
                bridge.regs[page, register] = 0
        bridge.regs[0xC0, 0x74] = tool.FIFO_EMPTY
        return bridge

    def test_watch_only_reads_and_logs_changes(self):
        bridge = self.make_watchable()
        reads, original = [0], bridge.read8

        def read8(page, register):
            reads[0] += 1
            if reads[0] > 100:
                bridge.regs[0xC0, 0x74] = 0x01
            return original(page, register)
        bridge.read8 = read8
        ok, lines = self.watch(bridge, [0x16])
        self.assertTrue(ok)
        self.assertEqual(bridge.writes + bridge.reg_writes, [])
        self.assertEqual(sum("panel commands waiting" in line for line in lines), 1 + 0)
        self.assertIn("finished", lines[-1])
        self.assertLess(len(lines), 8)                       # changes only, not every sample

    def test_watch_never_uses_the_mailbox_while_the_ec_is_busy(self):
        bridge = self.make_watchable()

        def read8(page, register):
            self.fail("mailbox used while the EC was busy")
        bridge.read8 = read8
        ok, lines = self.watch(bridge, [0x1C])
        self.assertFalse(ok)
        self.assertIn("busy: not reading", lines[0])

    def test_switch(self):
        bridge = Bridge(0xE3)
        self.assertTrue(tool.switch(bridge, tool.BL_OFF, quiet))
        self.assertEqual(bridge.regs[1, 0xB9], 0xD2)
        with self.assertRaises(tool.BrightnessError):
            tool.switch(Bridge(0xDE), tool.BL_OFF, quiet)

    def test_finds_only_the_internal_panel(self):
        saved = tool.glob.glob
        try:
            tool.glob.glob = lambda pattern: ["/sys/class/drm/card0-eDP-1/drm_dp_aux0"]
            self.assertEqual(tool.find_aux(), "/dev/drm_dp_aux0")
            for found in ([], ["a", "b"]):
                tool.glob.glob = lambda pattern, found=found: found
                with self.assertRaises(tool.BrightnessError):
                    tool.find_aux()
        finally:
            tool.glob.glob = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
