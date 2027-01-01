#!/usr/bin/env python3
"""Offline tests for decksight-panel-read.py (no hardware)."""
import os
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
from decksight_lib import panel_read as pr  # noqa: E402
import ocm_patch  # noqa: E402
HERE = TOOLS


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
        self.assertEqual(pr.parse_list(["0A", "a0:26", "52"]), ((0x0A, 1), (0xA0, 26), (0x52, 5)))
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


class GroupReads(unittest.TestCase):
    """E29: manufacturer reads on group 1 or 7 (9F n from DPCD 0x37D)."""

    def test_layout_matches_the_firmware(self):
        self.assertEqual(pr.PAGE << 8 | (pr.GROUP & 0xFF), ocm_patch.READS_PAGE)
        self.assertEqual(pr.GROUP_BUILDS, (0xFD, 0xFE, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE))   # E29, Fix v3.5, E33, E34, Fix v3.6, E35, E36, E37

    def test_group_lists_only_ayns_registers(self):
        written = {(g, c): len(p) for _, w in ocm_patch.WRITE_PRESETS for g, c, p in w}
        for key, length in written.items():                  # every register AYN writes can be read
            self.assertEqual(pr.MANUFACTURER[key][0], length)
        self.assertTrue({g for g, _ in pr.MANUFACTURER} <= {1, 2, 5, 7, 10, 12, 14, 15})   # 5: BC Control 2, 10: SPR/MACL, 12: IRC, 14: AYN image enhancement
        for group, reads in pr.GROUP_PRESETS.values():         # every preset is on the list
            self.assertEqual(reads[0], pr.FIRST)                    # the throwaway first read
            self.assertTrue(all((group, c) in pr.MANUFACTURER for c, _ in reads[1:]))
        self.assertEqual(pr.parse_list(["B2", "D3", "CB"], 7), ((0xB2, 7), (0xD3, 15), (0xCB, 7)))
        for items, group in ((["B2"], 0), (["B6"], 7), (["11"], 7), (["B2"], 2), (["CE"], 4)):
            with self.subTest(items=items, group=group), self.assertRaises(pr.ReadError):
                pr.parse_list(items, group)
        for group, reads in pr.GROUP_PRESETS.values():
            pr.check_list(reads)

    def test_request_sets_the_group_on_e29_only(self):
        b, lines = FakeBridge(), []
        b.build = 0xFD

        class A:
            preset, commands, group = "pwm", [], 0
        pr.cmd_request(b, A, lines.append)
        self.assertEqual(b.mem[pr.GROUP & 0xFF], 7)
        self.assertEqual(bytes(b.mem[0x60:0x68]), bytes([0x0A, 1, 0xB2, 7, 0xD3, 15, 0xCB, 7]))

        class Plain:
            preset, commands, group = None, ["0A"], 0
        pr.cmd_request(b, Plain, lines.append)
        self.assertEqual(b.mem[pr.GROUP & 0xFF], 0)          # back to 9F 00
        b2 = FakeBridge()
        b2.build = 0xFC
        with self.assertRaises(pr.ReadError):
            pr.cmd_request(b2, A, lines.append)

    def test_irc_and_macl_presets_on_build_ce(self):
        self.assertNotIn(4, {g for g, _ in pr.MANUFACTURER})
        expected = {
            "irc-1": (12, ((0x0A, 1), (0xB7, 7), (0xBF, 7), (0xC0, 1), (0xC1, 1), (0xC2, 6), (0xC3, 3), (0xC4, 4))),
            "irc-2": (12, ((0x0A, 1), (0xC5, 2), (0xC6, 18), (0xD0, 2), (0xD1, 2), (0xD3, 5))),
            "irc-be": (2, ((0x0A, 1), (0xBE, 16))),
            "macl": (10, ((0x0A, 1), (0xB2, 6), (0xB5, 6))),
        }
        for name, (group, reads) in expected.items():
            with self.subTest(name):
                b, lines = FakeBridge(), []
                b.build = 0xCE

                class A:
                    preset, commands, group, skip = name, [], 0, 0
                pr.cmd_request(b, A, lines.append)
                self.assertEqual(b.mem[pr.GROUP & 0xFF], group)
                self.assertEqual(bytes(b.mem[0x60:0x70]), pr.encode(reads))
                self.assertEqual(b.mem[pr.REQUEST & 0xFF], pr.READ_BIT)
        self.assertEqual(pr.skip_list(["C6:31"], 12, 18), ((0x0A, 1), (0xC6, 31)))


class PanelWrite(unittest.TestCase):
    def test_osc_value_parsing(self):
        from decksight_lib import panel_write as pw
        self.assertEqual(pw.parse_osc("03"), 0x03)
        self.assertEqual(pw.parse_osc("0x52"), 0x52)
        self.assertEqual(pw.parse_osc("f"), 0x0F)
        for bad in ("", "123", "zz", "1,2"):
            with self.subTest(bad=bad), self.assertRaises(pw.WriteError):
                pw.parse_osc(bad)

    def test_osc_rejects_bad_value_before_sudo(self):
        from decksight_lib import panel_write as pw
        with self.assertRaises(SystemExit) as caught:
            pw.main(["osc", "123"])
        self.assertIn("give CE as hex", str(caught.exception))

    def test_experiments_fit_alone_and_are_sourced(self):
        from decksight_lib import panel_write as pw
        for name, (writes, source, lasts) in pw.EXPERIMENTS.items():
            with self.subTest(name):
                ocm_patch.encode_writes(writes, ocm_patch.TESTS_LIST_MAX)
                self.assertTrue(source and lasts)
        self.assertEqual(pw.EXPERIMENTS["hf3"][0], ((0, 0x48, (0x33,)),))

    def test_irc_gc_packing_chunks_and_dry_run(self):
        from decksight_lib import panel_write as pw
        self.assertEqual(pw.pack_flat_gc_table(0x7FF), bytes((0x77, 0xFF, 0xFF)) * 18)
        self.assertEqual(pw.pack_flat_gc_table(0x3FF), bytes((0x33, 0xFF, 0xFF)) * 18)
        self.assertEqual(pw.pack_flat_gc_table(0x300), bytes((0x33, 0x00, 0x00)) * 18)
        self.assertEqual(pw.pack_flat_gc_table(0x200), bytes((0x22, 0x00, 0x00)) * 18)
        for bad in (-1, 0x800, True):
            with self.subTest(bad=bad), self.assertRaises(pw.WriteError):
                pw.pack_flat_gc_table(bad)
        chunks = pw.irc_table_chunks(0xC6, 0x3FF)
        self.assertEqual(len(chunks), 4)
        self.assertEqual([c[0][2][0] for c in chunks], [0, 15, 30, 45])
        self.assertEqual(sum(len(c[1][2]) for c in chunks), 54)
        for off, chunk in zip((0, 15, 30, 45), chunks):
            self.assertEqual(chunk[0], (12, 0x9B, (off,)))
            self.assertEqual(chunk[-1], (12, 0x9B, (0,)))
            ocm_patch.encode_writes(chunk, ocm_patch.TESTS_LIST_MAX)
        for name in ("irc-gc-only", "irc-gc-poc", "irc-gc-poc-dbv2"):
            self.assertIn(name, pw.EXPERIMENTS)
            ocm_patch.encode_writes(pw.EXPERIMENTS[name][0], ocm_patch.TESTS_LIST_MAX)
        self.assertEqual(pw.main(["irc-load", "--enable", "--dry-run"]), 0)

    def test_layout_matches_the_firmware(self):
        from decksight_lib import panel_write as pw
        self.assertEqual([pr.PAGE << 8 | (a & 0xFF) for a in (pw.SELECT, pw.LIST, pw.SENT)],
                         [ocm_patch.WRITES_SELECT, ocm_patch.WRITES_LIST, ocm_patch.WRITES_SENT])

    def test_entries_only_for_the_presets_registers(self):
        from decksight_lib import panel_write as pw
        self.assertEqual(pw.parse_entry("7:B2:04,10,08,0C,04,00,C4"),
                         (7, 0xB2, (0x04, 0x10, 0x08, 0x0C, 0x04, 0x00, 0xC4)))
        for bad in ("7:B2:04,10", "7:B4:10,00,00,03,10", "2:ED:00,30", "F:CE:22", "7:B2", "x"):
            with self.subTest(bad), self.assertRaises(pw.WriteError):
                pw.parse_entry(bad)

    def test_list_round_trip(self):
        from decksight_lib import panel_write as pw
        writes = [pw.parse_entry("7:B2:04,10,08,0C,04,00,C4"), pw.parse_entry("1:B3:00,E0,40,10,A8,00")]
        raw = ocm_patch.encode_writes(writes, ocm_patch.WRITES_LIST_MAX)
        self.assertEqual(pw.decode_list(raw), writes)
        with self.assertRaises(ocm_patch.PatchError):         # B2 + D3 + CB: 30 bytes, over 29
            ocm_patch.encode_writes(dict(ocm_patch.WRITE_PRESETS)["odin-90-pwm"], ocm_patch.WRITES_LIST_MAX)


if __name__ == "__main__":
    unittest.main()
