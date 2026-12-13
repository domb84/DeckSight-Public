#!/usr/bin/env python3
"""Offline tests for decksight-panel-read.py (no hardware)."""
import importlib.util
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("panel_read", os.path.join(HERE, "decksight-panel-read.py"))
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)
sys.path.insert(0, os.path.join(HERE, "bios"))
import ocm_patch  # noqa: E402


class FakeAux:
    def __init__(self, ram, aux_writes_work=True):
        self.ram, self.works = ram, aux_writes_work

    def read(self, address, n):
        return bytes(self.ram[(address & 0xFF) + i] for i in range(n))

    def write(self, address, data):
        if self.works or address == pr.REQUEST:
            self.ram[address & 0xFF:(address & 0xFF) + len(data)] = data


class FakeMailbox:
    def __init__(self, ram):
        self.ram = ram

    def read8(self, page, register):
        assert page == pr.PAGE
        return self.ram[register]

    def write8(self, page, register, value):
        assert page == pr.PAGE
        self.ram[register] = value


class FakeBridge(pr.Bridge):
    def __init__(self, aux_writes_work=True):
        self.mem = bytearray(0x100)
        self.mem[pr.RAM_MARK] = pr.RAM_MARK_VALUE
        self.aux, self.mailbox, self.build = FakeAux(self.mem, aux_writes_work), FakeMailbox(self.mem), pr.BUILD


class PanelRead(unittest.TestCase):
    def test_layout_matches_the_firmware(self):
        self.assertEqual(pr.BUILD, 0xF8)
        self.assertEqual((pr.PAGE << 8 | pr.DATA, pr.PAGE << 8 | pr.DATA_END, pr.PAGE << 8 | (pr.LIST & 0xFF),
                          pr.PAGE << 8 | pr.COUNTS, pr.PAGE << 8 | pr.BASELINE, pr.PAGE << 8 | pr.DONE),
                         (ocm_patch.READS_DATA, ocm_patch.READS_DATA_END, ocm_patch.READS_LIST,
                          ocm_patch.READS_COUNTS, ocm_patch.READS_BASELINE, ocm_patch.READS_DONE))
        self.assertEqual((pr.MAX_COMMANDS, pr.MAX_BYTES), (ocm_patch.READS_MAX, 32))
        self.assertEqual(pr.PRESETS["status"], ocm_patch.DEFAULT_READS)
        self.assertEqual(pr.RAM_MARK_VALUE, ocm_patch.RAM_MARK_VALUE)

    def test_presets_fit_and_are_allowed(self):
        for name, reads in pr.PRESETS.items():
            with self.subTest(name):
                pr.check_list(reads)
                self.assertTrue(all(c in pr.ALLOWED for c, _ in reads))

    def test_parse_list(self):
        self.assertEqual(pr.parse_list(["0A", "a0:27", "52"]), ((0x0A, 1), (0xA0, 27), (0x52, 2)))
        for bad in (["B0"], ["0A:0"], ["0A:33"], ["A0", "A0"], ["xx"], [], ["0A"] * 9):
            with self.subTest(bad), self.assertRaises(pr.ReadError):
                pr.parse_list(bad)

    def test_no_manufacturer_or_write_commands_allowed(self):
        for cmd in (0x01, 0x10, 0x11, 0x28, 0x29, 0x51, 0x53, 0x9F, 0xFD, 0xB4, 0xC6, 0x4F, 0x95):
            self.assertNotIn(cmd, pr.ALLOWED)

    def test_request_writes_list_and_bit(self):
        for works, how in ((True, "AUX"), (False, "mailbox")):
            with self.subTest(how):
                b, lines = FakeBridge(works), []

                class A:
                    preset, commands = None, ["0A", "A0:27"]
                pr.cmd_request(b, A, lines.append)
                self.assertEqual(bytes(b.mem[0x60:0x70]), bytes([0x0A, 1, 0xA0, 27]).ljust(16, b"\0"))
                self.assertEqual(b.mem[0x3E], 1)
                self.assertIn(how, lines[0])

    def test_results_decoding(self):
        b, lines = FakeBridge(), []
        b.mem[0x60:0x68] = bytes([0x0A, 1, 0xA0, 27, 0x0F, 1, 0, 0])
        b.mem[0x40:0x40 + 29] = bytes([0x9C]) + bytes([0x35, 0x12]) + bytes(25) + bytes([0xC0])
        b.mem[pr.DONE], b.mem[0x3F], b.mem[0x70:0x73] = 3, 0x01, bytes([1, 7, 1])
        self.assertEqual(pr.cmd_results(b, None, lines.append), 0)
        text = "\n".join(lines)
        self.assertIn("3 of 3 commands read", text)
        self.assertIn("ICNA3512", text)
        self.assertIn("booster on", text)
        self.assertIn("booster/timing met", text)

    def test_results_before_any_read(self):
        b, lines = FakeBridge(), []
        self.assertEqual(pr.cmd_results(b, None, lines.append), 1)


if __name__ == "__main__":
    unittest.main()
