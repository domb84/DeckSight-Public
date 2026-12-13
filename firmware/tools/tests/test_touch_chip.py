#!/usr/bin/env python3
"""Offline tests for the touch chip's HID vendor packets (no hardware)."""
import os
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from decksight_lib import touch_chip as tc  # noqa: E402


class Packets(unittest.TestCase):
    def test_read_request_matches_fwupd(self):
        # fwupd FuStructFocalTouchReadRegisterReq: 06 FF FF 06 50 addr, then xor8(bytes 1..5) + 1
        p = tc.request(tc.READ_REGISTER, 0xA6)
        self.assertEqual(len(p), 64)
        self.assertEqual(p[:6], bytes([0x06, 0xFF, 0xFF, 0x06, 0x50, 0xA6]))
        self.assertEqual(p[6], (0xFF ^ 0xFF ^ 0x06 ^ 0x50 ^ 0xA6) + 1 & 0xFF)
        self.assertEqual(p[7:], bytes(57))

    def test_write_request(self):
        p = tc.request(tc.WRITE_REGISTER, 0x8B, 1)
        self.assertEqual(p[:7], bytes([0x06, 0xFF, 0xFF, 0x07, 0x51, 0x8B, 0x01]))
        self.assertEqual(p[7], tc.checksum(p, 7))

    def test_parse_reply(self):
        reply = bytearray([0x06, 0xFF, 0xFF, 0x07, 0x50, 0xA3, 0x35]).ljust(64, b"\0")
        reply[7] = tc.checksum(reply, 7)
        self.assertEqual(tc.parse(bytes(reply), tc.READ_REGISTER, 0xA3), 0x35)
        with self.assertRaises(tc.ChipError):
            tc.parse(bytes(reply), tc.READ_REGISTER, 0xA6)       # another register's reply
        reply[7] ^= 1
        with self.assertRaises(tc.ChipError):
            tc.parse(bytes(reply), tc.READ_REGISTER, 0xA3)       # bad checksum
        with self.assertRaises(tc.ChipError):
            tc.parse(bytes([0x01] + [0] * 63), tc.READ_REGISTER, 0xA3)   # a touch report

    def test_only_noise_mode_and_report_rate_are_writable(self):
        self.assertEqual(tc.WRITABLE, {0x8B: (0, 1), 0x88: (0x0A, 0x0C, 0x0E)})

    def test_write_refuses_anything_else(self):
        chip = tc.Chip.__new__(tc.Chip)
        chip.transact = lambda *a: self.fail("sent a refused write")
        for register, value in ((0x88, 0x05), (0x88, 0x10), (0xA6, 0), (0x8B, 2)):
            with self.subTest(register=register, value=value), self.assertRaises(tc.ChipError):
                chip.write(register, value)

    def test_report_rate_choices(self):
        with self.assertRaises(SystemExit):
            tc.main(["report-rate", "0x05"])


if __name__ == "__main__":
    unittest.main()
