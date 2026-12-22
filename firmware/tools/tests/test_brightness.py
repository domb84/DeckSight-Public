#!/usr/bin/env python3
"""Offline tests for `decksight.py status` (decksight_lib/brightness.py); no hardware access."""

import os
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios")]
import ocm_patch  # noqa: E402
from decksight_lib import brightness as tool  # noqa: E402


class Bridge:
    """DPCD bytes shared by the AUX side and the mailbox side."""

    path = "fake"

    def __init__(self, build=0xFC, takes=True, dead=(), locked=False):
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
        self.assertEqual(tool.OLED_BIT & ocm_patch.SINK_CAP_OLED, tool.OLED_BIT)

    def fix33(self):
        bridge = Bridge(0xFC)
        for i, c in enumerate(b"DeckSight Fix v3.3"):
            bridge.mem[0x380 + i] = c
        bridge.mem[tool.SINK_CAP] = 0x13
        bridge.mem[0x001], bridge.mem[0x002] = 0x14, 0x82          # 2 lanes x 5.4 advertised
        bridge.mem[0x100], bridge.mem[0x101] = 0x14, 0x82
        return bridge

    def test_status_on_fix33_reads_only(self):
        bridge, lines = self.fix33(), []
        self.assertTrue(tool.status(bridge, bridge, lines.append))
        self.assertEqual((bridge.writes, bridge.reg_writes), ([], []))
        text = "\n".join(lines)
        self.assertIn("bridge firmware: DeckSight Fix v3.3 (build 0xfc)", text)
        self.assertIn("'DeckSight Fix v3.3'  (same)", text)
        self.assertIn("advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4", text)
        self.assertIn("(OLED: the driver uses AUX brightness)", text)

    def test_status_spots_a_difference(self):
        bridge = self.fix33()
        bridge.regs[0x10, 0x01] = 0x0A                            # the bridge disagrees on the link rate
        read8 = bridge.read8
        bridge.read8 = lambda page, register: 0x0A if (page, register) == (0x10, 0x01) else read8(page, register)
        self.assertFalse(tool.status(bridge, bridge, quiet))

    def test_sleep_counters(self):
        self.assertEqual(0x1000 + tool.SLEEPS, ocm_patch.SLEEP_COUNT)
        self.assertEqual(0x1000 + tool.SLEEPS + 1, ocm_patch.SLEEP_RESULT)
        for count, result, text in ((0, 0, "0 sent since the bridge powered up; last try 0x00 = none tried yet"),
                                    (3, 1, "3 sent since the bridge powered up; last try 0x01 = sent"),
                                    (2, 0x83, "last try 0x83 = skipped: no stable video")):
            with self.subTest(result=result):
                bridge, lines = self.fix33(), []
                bridge.mem[0x330], bridge.mem[0x331] = count, result
                self.assertTrue(tool.status(bridge, bridge, lines.append))
                self.assertIn(text, "\n".join(lines))
        self.assertEqual(set(tool.SLEEP_RESULTS) - {0, 1}, {0x81, 0x82, 0x83, 0x84, 0x85})

    def test_status_on_stock_only_names_it(self):
        bridge, lines = Bridge(0x04), []
        self.assertTrue(tool.status(bridge, bridge, lines.append))
        self.assertIn("stock Valve v1.06.04 (build 0x04", lines[0])
        self.assertIn("install it with", lines[1])
        self.assertEqual(len(lines), 2)

    def test_wake_counters(self):
        for release, text in ((0x15, "release 0x15 (FIFOs empty: the EC's packets were dropped)"),   # the Deck
                              (0x14, "release 0x14 (EC packets left queued)"),
                              (0x85, "RELEASED EARLY by something else")):
            with self.subTest(release=release):
                note = tool.wake_note(bytes((0, 0, 7, 0, 0, 0, 9, 1, 0, 1, release)))
                self.assertIn("bridge start-ups 1", note)
                self.assertIn(text, note)
        self.assertIn("release none yet", tool.wake_note(bytes(11)))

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
