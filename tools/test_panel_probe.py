#!/usr/bin/env python3
"""Checks for decksight-panel-probe.py with a fake bridge (no hardware)."""

import importlib.util
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("probe", os.path.join(HERE, "decksight-panel-probe.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class FakeBridge:
    """DPCD 0x33E/0x33F over AUX and page 0x13 over the mailbox share one RAM."""

    def __init__(self, request=0, status=0, data=b"", counts=b""):
        self.ram = bytearray(0x100)
        self.ram[0x3E], self.ram[0x3F] = request, status
        self.ram[0x40:0x40 + len(data)] = data
        self.ram[0x60:0x60 + len(counts)] = counts
        bridge = self

        class Aux:
            def read(self, address, length):
                return bytes(bridge.ram[address & 0xFF:(address & 0xFF) + length])

            def write(self, address, data):
                bridge.ram[address & 0xFF:(address & 0xFF) + len(data)] = data
        self.aux = Aux()

    def page13(self, register, length):
        return bytes(self.ram[register:register + length])

    def state(self):
        return self.ram[0x3E], self.ram[0x3F]


class Args:
    read, dsc, cancel = False, None, False
    size = commands = gram = scaler = window = None


class PanelProbe(unittest.TestCase):
    def test_layout_matches_the_firmware(self):
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        self.assertEqual([(c, n) for c, n, _ in probe.READS], list(ocm_patch.PROBE_READS))
        self.assertEqual((0x1300 | probe.REQUEST & 0xFF, 0x1300 | probe.STATUS & 0xFF),
                         (ocm_patch.PROBE_REQUEST, ocm_patch.PROBE_STATUS))
        self.assertEqual((0x1300 | probe.DATA, 0x1300 | probe.BASELINE, 0x1300 | probe.COUNTS),
                         (ocm_patch.PROBE_DATA, ocm_patch.PROBE_BASELINE, ocm_patch.PROBE_COUNTS))
        self.assertEqual(sum(n for _, n, _ in probe.READS), 26)

    def test_request_keeps_the_other_bit(self):
        bridge, out = FakeBridge(request=0x02, status=0x02), []
        args = Args()
        args.read = True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x03)
        args = Args()
        args.dsc = "off"
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x01)
        args = Args()
        args.cancel = True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x02)       # keeps DSC as it is now, drops the read

    def test_results_split_by_count(self):
        data = bytes.fromhex("123456 41 42 43 01020300 00000000 08 00 77 00 00 c0 00 00 0fff 2c 00".replace(" ", ""))
        counts = bytes([3, 1, 1, 1, 4] + [1] * 8 + [2, 1, 1])
        out, bridge = [], FakeBridge(status=0x11, data=data, counts=counts)
        bridge.build = 0xEC                                   # E12's meaning of the counts
        self.assertEqual(probe.cmd_results(bridge, Args(), out.append), 0)
        text = "\n".join(out)
        self.assertIn("A1 DDB start", text)
        self.assertIn("01 02 03 00", text)
        self.assertIn("got 4 of 8", text)
        self.assertIn("sleep-out off", text)                # 0x08: normal mode only (asleep)
        self.assertIn("24 bpp", text)
        self.assertIn("1 with no reply shown", text)

    def test_e13_results_show_every_byte_and_the_baseline(self):
        data = bytes.fromhex("123456 41 42 43 0102030000000000 08 00 77 00 00 c0 00 00 0fff 2c 00".replace(" ", ""))
        bridge = FakeBridge(status=0xF1, data=data)
        bridge.ram[0x5A:0x5E] = b"\x9c\x00\x00\x00"
        bridge.build = 0xED
        out = []
        probe.cmd_results(bridge, Args(), out.append)
        text = "\n".join(out)
        self.assertIn("9c 00 00 00", text)
        self.assertIn("01 02 03 00 00 00 00 00", text)
        self.assertIn("24 bpp", text)
        self.assertIn("status bit: 0 of 2 words", text)

    def test_scan_never_touches_the_unsafe_registers(self):
        reads = []

        class Mailbox:
            def read8(self, page, register):
                reads.append((page, register))
                return register

            def read32(self, page, register):
                reads.append((page, register))
                return bytes(4)
        values = probe.scan(Mailbox())
        self.assertFalse([r for p, r in reads if p == 0x01 and 0x80 <= r <= 0x8F])
        self.assertFalse([r for p, r in reads if p == 0xC0 and r in (0x70, 0xBC, 0xC0)])
        self.assertEqual(values["02:80"], 0x80)
        self.assertNotIn("22:90", values)
        reads.clear()
        values = probe.scan(Mailbox(), input_pages=True)
        self.assertEqual((values["20:60"], values["22:90"]), (0x60, 0x90))
        self.assertFalse([r for p, r in reads if p == 0xC0 and r in (0x70, 0xBC, 0xC0)])
        self.assertEqual(probe.diff_scans({"02:80": 0, "DSI:F0": 0}, {"02:80": 0, "DSI:F0": 1}),
                         [("DSI:F0", 0, 1)])

    def test_e14_layout_matches_the_firmware(self):
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        self.assertEqual([(c, n) for c, n, _ in probe.SCALER_READS], list(ocm_patch.SCALER_READS))
        self.assertLessEqual(sum(n for _, n, _ in probe.SCALER_READS), probe.BASELINE - probe.DATA)
        self.assertEqual(0x1300 | probe.SENT, ocm_patch.SCALER_SENT)
        self.assertEqual((probe.REQ_COMMANDS, probe.REQ_720, probe.REQ_GRAM, probe.REQ_WINDOW, probe.UPSCALE_SHIFT),
                         (ocm_patch.REQ_COMMANDS, ocm_patch.REQ_720, ocm_patch.REQ_GRAM, ocm_patch.REQ_WINDOW,
                          ocm_patch.REQ_UPSCALE_SHIFT))
        self.assertEqual(probe.UPSCALE_PARAMS, ocm_patch.UPSCALE_PARAMS)
        self.assertEqual([probe.UPSCALE_PARAMS[probe.UPSCALE[k]] for k in ("off", "12", "11", "10")],
                         [0x00, 0x12, 0x11, 0x10])

    def test_e14_request_bits(self):
        bridge, out = FakeBridge(request=0x02, status=0x02), []
        bridge.build = probe.SCALER_BUILD
        args = Args()
        args.size, args.gram, args.scaler, args.read = "720", "on", "12", True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x02 | 0x08 | 0x40 | 0x10 | 0x04 | 0x01)
        self.assertIn("48 02, 42 12", "\n".join(out))
        self.assertIn("--size 720x1280", "\n".join(out))
        args = Args()
        args.scaler, args.gram, args.size, args.window = "off", "off", "full", "on"
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x02 | 0x04 | 0x80 | 0x01)
        args = Args()
        args.cancel = True
        bridge.ram[0x3F] = 0x0A                             # DSC on, 720 output running
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x0A)

    def test_e14_options_refused_on_e13(self):
        bridge = FakeBridge()
        bridge.build = probe.READS_FIXED
        args = Args()
        args.size = "720"
        with self.assertRaises(probe.ProbeError):
            probe.cmd_request(bridge, args, lambda _: None)

    def test_e14_results(self):
        data = bytes.fromhex("12 02 9c 00 77 00 00 c0 00 2c 0000 0fff 010203 123456".replace(" ", ""))
        bridge = FakeBridge(request=0x1C, status=0x0D, data=data)
        bridge.ram[0x70:0x76] = bytes([0x02, 0x12, 0x01, 0x15, 0x03, 0x01])
        bridge.build = probe.SCALER_BUILD
        out = []
        self.assertEqual(probe.cmd_results(bridge, Args(), out.append), 0)
        text = "\n".join(out)
        self.assertIn("48 02, 42 12, window 720x1280", text)
        self.assertIn("scaler ON, mode 2", text)
        self.assertIn("video through GRAM", text)
        self.assertIn("sleep-out on", text)
        self.assertIn("output 720x1280", text)
        self.assertIn("01 02 03", text)
        self.assertIn("WARNING: the results area doesn't hold data", text)   # no marker in this fake
        bridge.ram[probe.RAM_MARK] = probe.RAM_MARK_VALUE
        out.clear()
        probe.cmd_results(bridge, Args(), out.append)
        self.assertNotIn("WARNING", "\n".join(out))

    def test_no_results_yet(self):
        out = []
        self.assertEqual(probe.cmd_results(FakeBridge(request=1), Args(), out.append), 1)
        self.assertIn("wake the panel", out[-1])


if __name__ == "__main__":
    unittest.main()
