#!/usr/bin/env python3
"""Offline tests for decksight-link-check.py's parsing and arithmetic."""

import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("link_check", os.path.join(HERE, "decksight-link-check.py"))
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)
spec = importlib.util.spec_from_file_location("hbr2", os.path.join(HERE, "decksight-hbr2-test.py"))
hbr2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hbr2)


class LinkCheck(unittest.TestCase):
    def test_mode_from_dri_state(self):
        text = ('crtc[80]: crtc-0\n\tenable=1\n\tactive=1\n'
                '\tmode: "1080x1920": 80 198200 1080 1128 1160 1240 1920 1923 1937 1998 0x48 0xa\n')
        self.assertEqual(lc.parse_mode(text), (80, 198200, 1240, 1998))
        self.assertIsNone(lc.parse_mode("crtc[80]: crtc-0\n\tenable=0\n"))

    def test_80_hz_does_not_fit_2_lanes_of_hbr_at_8_bpc(self):
        capacity = lc.link_capacity_gbps(0x0A, 2)
        self.assertAlmostEqual(capacity, 4.32)
        self.assertGreater(lc.needed_gbps(198200, 8), capacity)      # 4.76 Gbps
        self.assertLess(lc.needed_gbps(198200, 6), capacity)         # 3.57 Gbps
        self.assertEqual(round(lc.max_rate_hz(capacity, 24, 1240, 1998)), 73)
        self.assertEqual(round(lc.max_rate_hz(lc.link_capacity_gbps(0x14, 2), 24, 1240, 1998)), 145)

    def test_dsi_lane_rate_from_hline(self):
        # HLINE 931 byte clocks per 1240-pixel line at 148.65 MHz (60 Hz)
        self.assertAlmostEqual(lc.dsi_lane_gbps(931, 148650, 1240), 0.893, places=3)

    def test_never_reads_registers_that_clear_or_hang(self):
        self.assertFalse({offset for offset, _ in lc.DSI_REGISTERS} & lc.NEVER_DSI)
        for start, count, _ in lc.BRIDGE_PAGE1:
            self.assertFalse(set(range(start, start + count)) & set(range(0x80, 0x90)))


class Hbr2Test(unittest.TestCase):
    def test_link_settings_parse(self):
        text = "Current:  2  0xa  16  Verified:  2  0xa  16  Reported:  2  0xa  16  Preferred:  0  0x0  0"
        self.assertEqual(hbr2.current_link(text), (2, 0x0A))
        self.assertEqual(hbr2.current_link("Current:  2  0x14  16  Verified: ..."), (2, 0x14))
        self.assertIsNone(hbr2.current_link("nothing"))

    def test_lane_status(self):
        self.assertTrue(hbr2.lanes_ok(bytes([0x77, 0x00, 0x01]), 2))     # as read on the Deck
        self.assertFalse(hbr2.lanes_ok(bytes([0x77, 0x00, 0x01]), 4))
        self.assertFalse(hbr2.lanes_ok(bytes([0x17, 0x00, 0x01]), 2))    # lane 1: no equalisation
        self.assertFalse(hbr2.lanes_ok(bytes([0x77, 0x00, 0x00]), 2))    # not aligned
        self.assertTrue(hbr2.lanes_ok(bytes([0x77, 0x77, 0x01]), 4))

    def test_symbol_error_counts(self):
        self.assertEqual(hbr2.symbol_errors(bytes([0, 0, 0, 0x80, 5, 0x80, 0, 0]), 2), [0, 0])
        self.assertEqual(hbr2.symbol_errors(bytes([3, 0x80, 0x10, 0x81, 0, 0, 0, 0]), 2), [3, 0x110])


if __name__ == "__main__":
    unittest.main()
