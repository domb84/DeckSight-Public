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
    read, dsc, cancel, slices = False, None, False, None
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

    def test_e16_layout_matches_the_firmware(self):
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        self.assertEqual([(c, n) for c, n, _ in probe.DSC_READS_E21], list(ocm_patch.DSC_READS))
        self.assertLessEqual(sum(n for _, n, _ in probe.DSC_READS_E21), probe.BASELINE - probe.DATA)
        self.assertEqual(probe.REQ_BARS, ocm_patch.REQ_BARS)
        self.assertEqual(probe.OUR_PPS, ocm_patch.dsc_tables()[540][2:10])
        self.assertEqual(probe.OUR_PPS, ocm_patch.dsc_tables()[1080][2:10])
        self.assertEqual((probe.REQ_ONE_SLICE, probe.DSC_BITS), (ocm_patch.REQ_ONE_SLICE, ocm_patch.DSC_BITS))
        self.assertEqual(0x1300 | probe.SENT, ocm_patch.DSC_SENT)
        tables = ocm_patch.dsc_tables()
        self.assertEqual(probe.expected_pps(False), tables[540][2:])
        self.assertEqual(probe.expected_pps(True), tables[1080][2:])

    def test_e16_request_bits(self):
        bridge, out = FakeBridge(), []
        bridge.build = probe.DSC_BUILD
        args = Args()
        args.dsc, args.slices, args.read = "on", "1", True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x02 | 0x04 | 0x01)
        self.assertIn("drm_modecycle.py --dsc", "\n".join(out))
        args = Args()
        args.slices = "2"
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x03)
        args = Args()
        args.dsc = "off"                                    # the slice bit goes with it
        bridge.ram[0x3E] = 0x07
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x01)
        args = Args()
        args.cancel = True
        bridge.ram[0x3F] = 0x06                             # DSC on, one slice, running
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x06)
        args = Args()
        args.size = "720"                                   # E15's test isn't in E16
        with self.assertRaises(probe.ProbeError):
            probe.cmd_request(bridge, args, out.append)
        bridge.build = probe.SCALER_BUILD
        args = Args()
        args.slices = "1"
        with self.assertRaises(probe.ProbeError):
            probe.cmd_request(bridge, args, out.append)

    def test_e16_results(self):
        data = bytes.fromhex("01 03 9c 00 77 00 00 c0 00 2c 0fff 123456".replace(" ", ""))
        bridge = FakeBridge(request=0x02, status=0x03, data=data)
        bridge.ram[0x70:0x75] = bytes([0x05, 0x0D, 0x01, 0x01, 0x00])
        bridge.ram[probe.RAM_MARK] = probe.RAM_MARK_VALUE
        bridge.build = 0xF4                                  # E19/E20's reads (E21 reads others)
        out = []
        self.assertEqual(probe.cmd_results(bridge, Args(), out.append), 0)
        text = "\n".join(out)
        self.assertIn("compression ON", text)
        self.assertIn("bridge DSC encoder ON (two 540-wide slices)", text)
        self.assertIn("wakes with the panel commands 1, bridge switches 1, refused 0", text)
        self.assertIn("PAYLOAD FIFO FULL", text)
        self.assertIn("12 34 56", text)
        self.assertNotIn("WARNING", text)

    def test_e18_layout_matches_the_firmware(self):
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        self.assertEqual(0x1300 | probe.DETAIL, ocm_patch.DSC_ERRORS)
        packets = probe.DSC_PACKETS[0xF4]
        self.assertEqual(0x1300 | probe.DETAIL + len(packets), ocm_patch.DSC_DEBUG_AT)
        self.assertEqual(0x1300 | probe.DETAIL + 6, ocm_patch.DSC_DEBUG_AT)      # where E21 reads them
        self.assertLessEqual(ocm_patch.DSC_DEBUG_AT + len(probe.DEBUG_POINTS), 0x1300 | probe.RAM_MARK)
        self.assertEqual(probe.DSC_BUILD, 0xF6)
        self.assertNotIn(probe.DSC_BUILD, probe.DETAIL_BUILDS)                      # no per-packet reads

    def test_e21_bars_request(self):
        bridge, out = FakeBridge(), []
        bridge.build = 0xF5
        args = Args()
        args.bars, args.dsc, args.read = "on", "off", True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x08 | 0x01)
        self.assertIn("own colour bars", "\n".join(out))
        args = Args()
        args.dsc, args.slices = "on", "1"
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x08 | 0x04 | 0x02 | 0x01)
        args = Args()
        args.bars, args.dsc = "off", "off"
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x01)
        bridge.build = 0xF4
        args = Args()
        args.bars = "on"
        with self.assertRaises(probe.ProbeError):
            probe.cmd_request(bridge, args, out.append)

    def test_e22_timing_request(self):
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        self.assertEqual((probe.REQ_TIMING, probe.REQ_TIMING_SHIFT, probe.DSC_BITS),
                         (ocm_patch.REQ_TIMING, ocm_patch.REQ_TIMING_SHIFT, ocm_patch.DSC_BITS))
        bridge, out = FakeBridge(), []
        bridge.build = 0xF6
        args = Args()
        args.dsc, args.timing, args.read = "on", "events-exact", True
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x02 | 0x20 | 0x01)
        self.assertIn("events, lanes exactly 2x", "\n".join(out))
        args = Args()
        args.dsc = "off"                                     # the timing goes with DSC
        probe.cmd_request(bridge, args, out.append)
        self.assertEqual(bridge.ram[0x3E], 0x01)
        bridge.build = 0xF5
        args = Args()
        args.timing = "e19"
        with self.assertRaises(probe.ProbeError):
            probe.cmd_request(bridge, args, out.append)

    def test_e21_results(self):
        pps = bytes([0x11, 0x00, 0x00, 0x89, 0x30, 0x80, 0x07, 0x80])
        data = bytes([0x9C, 0x01, 0xC0, 0x03, 0x00, 0x03, 0x2C, 0x00]) + pps
        bridge = FakeBridge(request=0x0A, status=0x0B, data=data)
        bridge.ram[0x70:0x75] = bytes([0x15, 0x15, 0x01, 0x01, 0x00])
        bridge.ram[0x7B:0x7F] = bytes([0x00, 0x88, 0x88, 0x88])
        bridge.ram[probe.RAM_MARK] = probe.RAM_MARK_VALUE
        bridge.build = 0xF5
        out = []
        self.assertEqual(probe.cmd_results(bridge, Args(), out.append), 0)
        text = "\n".join(out)
        self.assertIn("bars ON", text)
        self.assertIn("DSI ERROR flagged", text)
        self.assertIn("OTP/registers same, booster/timing met, checksum same", text)
        self.assertIn("3 errors", text)
        self.assertIn("DSC 1.1, 8 bpc, 8 bpp, 1920 lines: = OUR PPS, the panel took it", text)
        self.assertIn("before the switch 0x00, after it 0x88", text)
        self.assertNotIn("C6 0x", text)

    def test_e18_results(self):
        bridge = FakeBridge(request=0x02, status=0x02)
        bridge.ram[0x70:0x75] = bytes([0x15, 0x05, 0x01, 0x01, 0x00])
        bridge.ram[0x75:0x7E] = bytes([0x00, 0x00, 0x01, 0x01, 0x02, 0x00, 0x88, 0x88, 0x88])
        bridge.ram[probe.RAM_MARK] = probe.RAM_MARK_VALUE
        bridge.build = 0xF2                                  # E18's layout
        out = []
        probe.cmd_results(bridge, Args(), out.append)
        text = "\n".join(out)
        self.assertIn("C6 0x00, C7 0x00, C8 0x01, C9 0x01, 07 01 0x02", text)
        self.assertIn("before the switch 0x00, after it 0x88, after the wake's DSC packets 0x88, "
                      "after its reads 0x88", text)
        bridge.ram[0x75:0x7F] = bytes([0x00, 0x00, 0x00, 0x00, 0x03, 0x00, 0x00, 0x88, 0x00, 0x00])
        bridge.build = 0xF3                                  # E19: + the 0x0A packet
        out = []
        probe.cmd_results(bridge, Args(), out.append)
        text = "\n".join(out)
        self.assertIn("C9 0x00, 0A PPS 0x03, 07 01 0x00", text)
        self.assertIn("before the switch 0x00, after it 0x88, after the wake's DSC packets 0x00", text)
        bridge.build = 0xF1                                  # E17 has neither
        out = []
        probe.cmd_results(bridge, Args(), out.append)
        self.assertNotIn("DSC_DEBUG_2", "\n".join(out))

    def debug_bridge(self, behaviour):
        """DSC_DEBUG_2 as a fake register: 'w1c' (clears, stays clear), 'returns' (clears,
        then the errors come back), 'stuck' (writes do nothing). Records every write."""
        bridge, writes, state = FakeBridge(status=0x03), [], {"value": 0x88, "reads": 0}
        bridge.build = probe.DSC_BUILD

        class Mailbox:
            def read8(self, page, register):
                assert (page, register) == probe.DSC_DEBUG_REG
                state["reads"] += 1
                if behaviour == "returns" and state["reads"] > 4:
                    state["value"] = 0x88
                return state["value"]

            def write8(self, page, register, value):
                writes.append((page, register, value))
                if behaviour == "w1c" or behaviour == "returns":
                    state["value"] &= ~value
        bridge.mailbox = Mailbox()
        return bridge, writes

    def test_dsc_debug_clears_and_watches(self):
        for behaviour, verdict in (("w1c", "stays clear"), ("returns", "COME BACK"), ("stuck", "can't be cleared")):
            with self.subTest(behaviour):
                bridge, writes = self.debug_bridge(behaviour)
                out = []
                self.assertEqual(probe.cmd_dsc_debug(bridge, Args(), out.append, sleep=lambda s: None), 0)
                text = "\n".join(out)
                self.assertIn(verdict, text)
                self.assertTrue(all((p, r) == probe.DSC_DEBUG_REG for p, r, _ in writes))   # the only register
                self.assertEqual(writes[0], (0x02, 0x7C, 0x88))
                self.assertEqual(len(writes), 2 if behaviour == "stuck" else 1)

    def test_dsc_debug_sees_a_live_status(self):
        bridge, writes = self.debug_bridge("stuck")
        values = iter([0x88, 0x88, 0x88, 0x88, 0x88, 0x00, 0x00, 0x88, 0x88, 0x88, 0x88, 0x88, 0x88])
        bridge.mailbox.read8 = lambda page, register: next(values)
        out = []
        probe.cmd_dsc_debug(bridge, Args(), out.append, sleep=lambda s: None)
        self.assertIn("LIVE status", "\n".join(out))

    def sweep_bridge(self, clean_h_blank=None):
        regs = {(0x01, 0xEF): 202, (0x01, 0xF0): 0, (0x20, 0xE8): 0xA8, (0x20, 0xEC): 0x01, (0x02, 0x7C): 0x88}
        writes = []
        bridge = FakeBridge(status=0x03)
        bridge.build = probe.DSC_BUILD

        class Mailbox:
            def read8(self, page, register):
                if (page, register) == (0x02, 0x7C):
                    h = regs[(0x01, 0xEF)] | regs[(0x01, 0xF0)] << 8
                    return 0x00 if h == clean_h_blank else 0x88
                return regs[(page, register)]

            def write8(self, page, register, value):
                assert (page, register) in regs and (page, register) != (0x02, 0x7C)
                writes.append((page, register, value))
                regs[(page, register)] = value
        bridge.mailbox = Mailbox()
        return bridge, regs, writes

    def test_dsc_sweep_finds_a_clean_value_and_puts_everything_back(self):
        bridge, regs, writes = self.sweep_bridge(clean_h_blank=168)
        out = []
        self.assertEqual(probe.cmd_dsc_sweep(bridge, Args(), out.append, sleep=lambda s: None), 0)
        text = "\n".join(out)
        self.assertIn("H_BLANK    168: DSC_DEBUG_2 00 00 00 00 00 00  <- CLEAN", text)
        self.assertIn("clean with: H_BLANK 168", text)
        self.assertEqual((regs[(0x01, 0xEF)], regs[(0x01, 0xF0)], regs[(0x20, 0xE8)], regs[(0x20, 0xEC)]),
                         (202, 0, 0xA8, 0x01))
        self.assertEqual({(p, r) for p, r, _ in writes}, {(0x01, 0xEF), (0x01, 0xF0), (0x20, 0xE8), (0x20, 0xEC)})

    def test_dsc_sweep_none_clean_and_refuses_without_dsc(self):
        bridge, regs, _ = self.sweep_bridge()
        out = []
        probe.cmd_dsc_sweep(bridge, Args(), out.append, sleep=lambda s: None)
        self.assertIn("no value made the encoder run clean", "\n".join(out))
        bridge, _, writes = self.sweep_bridge()
        bridge.ram[0x3F] = 0x01
        with self.assertRaises(probe.ProbeError):
            probe.cmd_dsc_sweep(bridge, Args(), [].append, sleep=lambda s: None)
        self.assertEqual(writes, [])

    def test_dsc_debug_needs_a_dsc_build(self):
        bridge, writes = self.debug_bridge("w1c")
        bridge.build = probe.SCALER_BUILD
        with self.assertRaises(probe.ProbeError):
            probe.cmd_dsc_debug(bridge, Args(), [].append, sleep=lambda s: None)
        self.assertEqual(writes, [])

    def test_no_results_yet(self):
        out = []
        self.assertEqual(probe.cmd_results(FakeBridge(request=1), Args(), out.append), 1)
        self.assertIn("wake the panel", out[-1])


if __name__ == "__main__":
    unittest.main()
