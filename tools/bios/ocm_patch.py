#!/usr/bin/env python3
"""Build DeckSight bridge (ANX OCM) firmware images from the stock image.

  python3 tools/bios/ocm_patch.py BASE OUT --version-build 0xD5 --audit

BASE is the stock 32 KB OCM image v1.06.04: the BIOS copy (FFS 9043a177-...)
or a dump of your own bridge (tools/decksight-bridge-flash.py dump); both are
byte-identical and checked by SHA-256. The image is not in the repo.

With no options the output is byte-identical to BASE. Every option is a named
patch that says exactly which bytes it changes; --audit lists them. The CRC-32
at 0x7FFC is recomputed last. Write the result with
tools/decksight-bridge-flash.py write OUT.

Patches:
  --version-build N   set header byte 0x102 (reported as bridge reg 0x01:0x99,
                      not visible to the host; 0x100/0x101 also go to DPCD
                      0x50A/0x50B, so they are left alone). Use it to tell our
                      images apart from stock: stock is 0x04.
  --probe-counters    diagnostic, no behaviour change: count Timer 0 ticks in
                      bridge regs 0x01:0xE0/0xE1 and main-loop passes in
                      0x01:0xE2/0xE3 (16-bit, little-endian). Reading them
                      twice (decksight-bridge-flash.py counters) gives the
                      real tick length and proves injected code runs.
"""

import argparse
import hashlib
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "bridge_flash", os.path.join(os.path.dirname(HERE), "decksight-bridge-flash.py"))
bridge_flash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge_flash)

STOCK_SHA256 = "ee18a7cee281ffc31587f989445ad49b16579b64a6519a5c625a39b293aba9cf"
OCM_SIZE = bridge_flash.OCM_SIZE
CRC_OFFSET = bridge_flash.CRC_OFFSET
VERSION_BUILD = 0x102
STOCK_USED_END = 0x3E12          # stock code/data ends here; 0xFF up to the CRC
FREE_START, FREE_END = 0x3E20, CRC_OFFSET


class PatchError(Exception):
    pass


class Image:
    """A stock image being patched. Every change is recorded for the audit."""

    def __init__(self, base: bytes):
        if len(base) != OCM_SIZE:
            raise PatchError(f"base is {len(base):#x} bytes, expected {OCM_SIZE:#x}")
        self.data = bytearray(base)
        self.changes = []            # (address, old bytes, new bytes, why)
        self.free = FREE_START

    def put(self, address, old: bytes, new: bytes, why):
        """Replace bytes at address, checking they are what we expect first."""
        if len(old) != len(new):
            raise PatchError(f"{why}: old/new length differ")
        current = bytes(self.data[address:address + len(old)])
        if current != old:
            raise PatchError(f"{why}: expected {old.hex(' ')} at {address:#06x}, found {current.hex(' ')}")
        if address + len(new) > CRC_OFFSET:
            raise PatchError(f"{why}: would overwrite the CRC")
        self.data[address:address + len(new)] = new
        self.changes.append((address, old, new, why))

    def place(self, source, why, symbols=None, align=1):
        """Assemble source into free space (which must still be 0xFF). Returns labels."""
        start = (self.free + align - 1) // align * align
        code, labels = asm8051.assemble(source, start, symbols)
        if start + len(code) > FREE_END:
            raise PatchError(f"{why}: out of free space")
        self.put(start, b"\xff" * len(code), code, why)
        self.free = start + len(code)
        return labels

    def finish(self) -> bytes:
        crc = bridge_flash.ocm_crc(bytes(self.data[:CRC_OFFSET]))
        old = bytes(self.data[CRC_OFFSET:])
        new = crc.to_bytes(4, "big")
        if old != new:
            self.data[CRC_OFFSET:] = new
            self.changes.append((CRC_OFFSET, old, new, "CRC-32"))
        problems = bridge_flash.check_image(bytes(self.data))
        if problems:
            raise PatchError("built image failed validation: " + "; ".join(problems))
        return bytes(self.data)


def check_base(base: bytes, allow_other=False):
    digest = hashlib.sha256(base).hexdigest()
    if digest != STOCK_SHA256 and not allow_other:
        raise PatchError(f"base SHA-256 {digest} is not the stock v1.06.04 image")
    return digest


def patch_version_build(image: Image, value: int):
    if not 0 <= value <= 0xFF:
        raise PatchError("--version-build must be a byte")
    old = bytes(image.data[VERSION_BUILD:VERSION_BUILD + 1])
    if old[0] != value:
        image.put(VERSION_BUILD, old, bytes([value]), f"version build byte {old[0]:#04x} -> {value:#04x}")


# Hook points in the stock image (see BRIDGE-FIRMWARE.md).
T0_VECTOR = 0x000B               # ljmp 0x29f9 (Timer 0 ISR: reloads 0xE5A2, counts soft timers)
T0_ISR = 0x29F9
MAIN_LOOP_CALL = 0x382D          # lcall 0x3779 inside "0x382a: lcall 0x3057; lcall 0x3779; sjmp 0x382a"
MAIN_LOOP_TARGET = 0x3779
TICK_COUNTER = 0x01E0            # page 0x01 regs 0xE0..0xE3: unused by the OCM and the EC table
LOOP_COUNTER = 0x01E2


def _redirect(image: Image, at, target, new_target, opcode, why):
    old = bytes([opcode, target >> 8, target & 0xFF])
    image.put(at, old, bytes([opcode, new_target >> 8, new_target & 0xFF]), why)


TICK_RAW, TICK_SEEN = 0x1E, 0x1F   # internal RAM, bank 3 R6/R7: the firmware never uses bank 3


def patch_probe_counters(image: Image):
    """Adds no stack anywhere: the Timer 0 hook only does `inc 0x1e` (no
    flags, no registers) and the main-loop hook ends in a tail jump, so the
    stock routines run at their original depth (the stack is only 0xF0-0xFF).
    The main loop folds the 8-bit count into 16-bit counters in bridge regs
    0x01:0xE0..0xE3."""
    labels = image.place(f"""
    t0_hook:    inc   {TICK_RAW:#04x}
                ljmp  {T0_ISR:#06x}

    loop_hook:  mov   a, {TICK_RAW:#04x}
                mov   r6, a                 ; ticks now (8-bit)
                clr   c
                subb  a, {TICK_SEEN:#04x}   ; ticks since the last pass, mod 256
                mov   {TICK_SEEN:#04x}, r6
                mov   r7, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, r7
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
                mov   dptr, #{LOOP_COUNTER:#06x}
                movx  a, @dptr
                add   a, #1
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
                ljmp  {MAIN_LOOP_TARGET:#06x}       ; tail call: 0x3779 runs at its stock stack depth
    """, "probe counters: Timer 0 tick and main-loop counters")
    _redirect(image, T0_VECTOR, T0_ISR, labels["t0_hook"], 0x02, "Timer 0 vector -> tick counter hook")
    _redirect(image, MAIN_LOOP_CALL, MAIN_LOOP_TARGET, labels["loop_hook"], 0x12,
              "main loop call -> loop counter hook")
    return labels


def build(base: bytes, version_build=None, probe_counters=False, allow_other_base=False) -> Image:
    check_base(base, allow_other_base)
    image = Image(base)
    if version_build is not None:
        patch_version_build(image, version_build)
    if probe_counters:
        patch_probe_counters(image)
    image.finish()
    return image


def audit(image: Image) -> str:
    lines = []
    for address, old, new, why in image.changes:
        lines.append(f"  {address:#06x}+{len(new):<4} {why}")
        if len(new) <= 8:
            lines.append(f"            {old.hex(' ')} -> {new.hex(' ')}")
    return "\n".join(lines) if lines else "  no changes (byte-identical to the base)"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base", help="stock OCM image (32 KB)")
    parser.add_argument("output")
    parser.add_argument("--version-build", type=lambda t: int(t, 0), help="header byte 0x102")
    parser.add_argument("--probe-counters", action="store_true", help="diagnostic tick/loop counters")
    parser.add_argument("--audit", action="store_true", help="list every changed byte range")
    args = parser.parse_args(argv)
    with open(args.base, "rb") as f:
        base = f.read()
    try:
        image = build(base, version_build=args.version_build, probe_counters=args.probe_counters)
    except PatchError as error:
        sys.exit(f"error: {error}")
    data = bytes(image.data)
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"{args.output}: {bridge_flash.describe_image(data)}")
    print(f"  SHA-256 {hashlib.sha256(data).hexdigest()}")
    if args.audit:
        print("Changes:")
        print(audit(image))
    return 0


if __name__ == "__main__":
    sys.exit(main())
