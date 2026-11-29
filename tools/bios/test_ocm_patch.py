#!/usr/bin/env python3
"""Checks for asm8051.py and ocm_patch.py.

  python3 tools/bios/test_ocm_patch.py

Image tests need the stock OCM at ~/Dev/rea-work/bios/ocm_stock.bin (or set
DECKSIGHT_OCM_STOCK) and are skipped without it. The assembler's encodings were
also cross-checked against Rizin's 8051 disassembler (84 instruction forms).
"""

import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402
import ocm_patch  # noqa: E402
from ec8051 import Cpu  # noqa: E402

STOCK = os.environ.get("DECKSIGHT_OCM_STOCK", "/home/deck/Dev/rea-work/bios/ocm_stock.bin")


class Assembler(unittest.TestCase):
    def test_known_encodings(self):
        # Byte sequences taken from the stock OCM and EC images.
        cases = {
            "mov dptr, #0x0149": "90 01 49",
            "movx a, @dptr": "e0",
            "mov r7, a": "ff",
            "anl 0x07, #0x03": "53 07 03",
            "lcall 0x2af3": "12 2a f3",
            "mov 0x2e, #0x5a": "75 2e 5a",
            "movc a, @a+dptr": "93",
            "mov dptr, #0xc034": "90 c0 34",
            "orl a, #0x40": "44 40",
            "ret": "22",
            "pop dpl": "d0 82",
        }
        for source, expected in cases.items():
            with self.subTest(source):
                code, _ = asm8051.assemble(source, 0x1000)
                self.assertEqual(code.hex(" "), expected)

    def test_labels_and_relative_jumps(self):
        code, labels = asm8051.assemble("""
        top:    jnb   acc.7, top
                cjne  a, #0x16, skip
                sjmp  top
        skip:   ret
        """, 0x3E20)
        self.assertEqual(labels, {"top": 0x3E20, "skip": 0x3E28})
        self.assertEqual(code.hex(" "), "30 e7 fd b4 16 02 80 f8 22")

    def test_forward_ljmp_and_data(self):
        code, labels = asm8051.assemble("ljmp end\n db 1, 2\n dw 0x1234\nend: ret", 0x4000)
        self.assertEqual(code.hex(" "), "02 40 07 01 02 12 34 22")

    def test_rejects(self):
        for bad in ("sjmp far\n db " + ",".join(["0"] * 200) + "\nfar: ret",
                    "mov a, #0x1ff", "frob a", "mov a, nosuchlabel"):
            with self.subTest(bad[:20]):
                with self.assertRaises(asm8051.AsmError):
                    asm8051.assemble(bad, 0x3E20)

    def test_runs_in_the_emulator(self):
        # Sum xdata[0x100..0x103] into xdata[0x200].
        code, _ = asm8051.assemble("""
                mov   dptr, #0x0100
                mov   r7, #4
                clr   a
                mov   r6, a
        loop:   movx  a, @dptr
                add   a, r6
                mov   r6, a
                inc   dptr
                djnz  r7, loop
                mov   dptr, #0x0200
                mov   a, r6
                movx  @dptr, a
                ret
        """, 0x0000)
        cpu = Cpu(code + b"\xff" * (0x10000 - len(code)))
        cpu.sfr[0x81] = 0x60
        cpu.xdata[0x100:0x104] = bytes([1, 2, 3, 4])
        cpu.call(0x0000)
        self.assertEqual(cpu.xdata[0x200], 10)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class Builder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    def test_baseline_is_byte_identical(self):
        image = ocm_patch.build(self.stock)
        self.assertEqual(bytes(image.data), self.stock)
        self.assertEqual(image.changes, [])

    def test_version_build_changes_one_byte_and_the_crc(self):
        image = ocm_patch.build(self.stock, version_build=0xD5)
        data = bytes(image.data)
        diffs = [i for i in range(len(data)) if data[i] != self.stock[i]]
        self.assertEqual(diffs[0], 0x102)
        self.assertTrue(all(d == 0x102 or d >= ocm_patch.CRC_OFFSET for d in diffs))
        self.assertEqual(data[0x102], 0xD5)
        self.assertEqual(data[0x100:0x102], self.stock[0x100:0x102])     # DPCD-visible bytes untouched
        self.assertEqual(ocm_patch.bridge_flash.check_image(data), [])

    def test_free_space_is_blank(self):
        self.assertEqual(set(self.stock[ocm_patch.STOCK_USED_END:ocm_patch.CRC_OFFSET]), {0xFF})

    def test_place_and_put_guards(self):
        image = ocm_patch.Image(self.stock)
        labels = image.place("entry: mov a, #1\n ret", "test routine")
        self.assertEqual(labels["entry"], ocm_patch.FREE_START)
        with self.assertRaises(ocm_patch.PatchError):
            image.put(0x0000, b"\x00", b"\x01", "wrong old bytes")       # stock byte 0 is 0x02
        with self.assertRaises(ocm_patch.PatchError):
            image.put(ocm_patch.CRC_OFFSET, b"\xd9", b"\x00", "crc")
        with self.assertRaises(ocm_patch.PatchError):
            image.place("db " + ",".join(["0"] * 0x5000), "too big")

    def _cpu(self, data):
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF                     # the firmware's own stack pointer
        return cpu

    def test_probe_counters_layout(self):
        image = ocm_patch.build(self.stock, probe_counters=True)
        data = bytes(image.data)
        diffs = {i for i in range(len(data)) if data[i] != self.stock[i]}
        hook = ocm_patch.FREE_START
        allowed = {0x0C, 0x0D, 0x382E, 0x382F} | set(range(hook, image.free)) | set(range(0x7FFC, 0x8000))
        self.assertLessEqual(diffs, allowed)
        self.assertEqual(data[0x0B:0x0E], bytes([0x02, hook >> 8, hook & 0xFF]))
        self.assertEqual(ocm_patch.bridge_flash.check_image(data), [])

    def test_t0_hook_adds_no_stack_and_keeps_registers(self):
        data = bytes(ocm_patch.build(self.stock, probe_counters=True).data)
        cpu = self._cpu(data)
        seen = {}
        cpu.hooks[ocm_patch.T0_ISR] = lambda c: seen.setdefault("sp", c.sfr[0x81])
        cpu.iram[ocm_patch.TICK_RAW] = 0xFF
        cpu.a, cpu.sfr[0xD0], cpu.dptr = 0x5A, 0x81, 0x1234
        sp = cpu.sfr[0x81]
        cpu.call(ocm_patch.T0_VECTOR)
        self.assertEqual(seen["sp"], sp + 2)                    # only the call frame itself
        self.assertEqual(cpu.iram[ocm_patch.TICK_RAW], 0x00)   # wrapped
        self.assertEqual((cpu.a, cpu.sfr[0xD0], cpu.dptr), (0x5A, 0x81, 0x1234))

    def test_loop_hook_counts_ticks_and_passes(self):
        image = ocm_patch.Image(self.stock)
        labels = ocm_patch.patch_probe_counters(image)
        data = image.finish()
        cpu = self._cpu(data)
        calls = []
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: calls.append(c.sfr[0x81])
        cpu.xdata[0x01E0:0x01E4] = bytes([0xF8, 0x00, 0xFF, 0x00])
        cpu.iram[ocm_patch.TICK_SEEN], cpu.iram[ocm_patch.TICK_RAW] = 250, 5     # 11 ticks, wrapped
        cpu.call(labels["loop_hook"])
        self.assertEqual(calls, [0xEF + 2])        # original still called, at its stock stack depth
        self.assertEqual(cpu.xdata[0x01E0] | cpu.xdata[0x01E1] << 8, 0xF8 + 11)
        self.assertEqual(cpu.xdata[0x01E2] | cpu.xdata[0x01E3] << 8, 0x100)    # carry into high byte
        self.assertEqual(cpu.iram[ocm_patch.TICK_SEEN], 5)

    def test_rejects_other_base(self):
        other = bytearray(self.stock)
        other[0x200] ^= 1
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(bytes(other))


if __name__ == "__main__":
    unittest.main(verbosity=2)
