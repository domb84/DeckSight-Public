#!/usr/bin/env python3
"""Checks for dis8051.py and ocm_source.py.

  python3 tools/bios/test_ocm_source.py

Image tests need the stock OCM (DECKSIGHT_OCM_STOCK, default
~/Dev/rea-work/bios/ocm_stock.bin) and are skipped without it.
"""

import hashlib
import os
import random
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
import asm8051  # noqa: E402
import dis8051  # noqa: E402
import ocm_annotations  # noqa: E402
import ocm_patch  # noqa: E402
import ocm_source  # noqa: E402
from decksight_lib import bridge  # noqa: E402

STOCK = os.environ.get("DECKSIGHT_OCM_STOCK") or bridge.stock_backup() or ""
FIX3_SHA256 = "fc2896e35b158d2612f7420c30c37f4e4366cdd777371c8f16190ac70e1a771f"


class RoundTrip(unittest.TestCase):
    def test_every_opcode_reassembles(self):
        rng = random.Random(5)
        for op in range(256):
            for _ in range(24):
                buf = bytearray(0x10000)
                pc = 0x1234
                buf[pc:pc + 3] = bytes([op, rng.randrange(256), rng.randrange(256)])
                insn = dis8051.decode(buf, pc)
                if insn.flow == "bad":
                    self.assertEqual(op, 0xA5)
                    continue
                code, _ = asm8051.assemble(insn.text(), pc)
                self.assertEqual(code, insn.raw, f"{insn.raw.hex()} -> {insn.text()!r}")

    def test_flow_classes(self):
        cases = {b"\x02\x12\x34": ("jump", [0x1234]), b"\x12\x12\x34": ("call", [0x1234]),
                 b"\x22": ("return", []), b"\x32": ("return", []), b"\x73": ("indirect", []),
                 b"\x60\x02": ("branch", [0x1004]), b"\x80\xfe": ("jump", [0x1000])}
        for raw, (flow, targets) in cases.items():
            buf = bytearray(0x10000)
            buf[0x1000:0x1000 + len(raw)] = raw
            insn = dis8051.decode(buf, 0x1000)
            self.assertEqual((insn.flow, insn.targets), (flow, targets), raw.hex())

FIX_V1_SHA256 = "c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc"   # fix4, as tested on the Deck
FIX_V2_SHA256 = "0eadeed18b6580e17e10044a25d5e09e54909f96ae6c6e108c170c0505f51998"   # 0xE3, as flashed on the Deck


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class StockSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()
        cls.source, cls.report = ocm_source.generate(cls.stock)

    def test_rebuilds_byte_identical(self):
        self.assertEqual(ocm_source.assemble(self.source), self.stock)

    def test_coverage_and_no_conflicts(self):
        self.assertEqual(self.report["conflicts"], [])
        self.assertGreaterEqual(self.report["code_bytes"] / self.report["used_bytes"], 0.96)

    def test_annotations_sit_on_instructions(self):
        analysis = ocm_source.Analysis(self.stock).run()
        misplaced = [hex(a) for a in ocm_annotations.FUNCTIONS if a not in analysis.insns]
        self.assertEqual(misplaced, [])

    def test_known_hook_points_are_code(self):
        analysis = ocm_source.Analysis(self.stock).run()
        for address in (ocm_patch.T0_ISR, ocm_patch.MAIN_LOOP_CALL, ocm_patch.VIDEO_STABLE_TAIL,
                        ocm_patch.PHY_IF_CFG_CALL, 0x064F, 0x2BB7):
            self.assertIn(address, analysis.insns, hex(address))

    def test_fix3_from_source(self):
        rebuilt = ocm_source.assemble(self.source)
        image = ocm_patch.build(rebuilt, version_build=0xD9, panel_restart=True)
        self.assertEqual(hashlib.sha256(bytes(image.data)).hexdigest(), FIX3_SHA256)

    def test_fix_v1_from_source(self):
        rebuilt = ocm_source.assemble(self.source)
        image = ocm_patch.build(rebuilt, version_build=0xDE, panel_restart=True, fast_restart=True)
        self.assertEqual(hashlib.sha256(bytes(image.data)).hexdigest(), FIX_V1_SHA256)

    def test_fix_v2_from_source(self):
        rebuilt = ocm_source.assemble(self.source)
        image = ocm_patch.build(rebuilt, version_build=0xE3, panel_restart=True, fast_restart=True,
                                native_brightness=True, advertise_oled=True, follow_panel_enable=True)
        self.assertEqual(hashlib.sha256(bytes(image.data)).hexdigest(), FIX_V2_SHA256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
