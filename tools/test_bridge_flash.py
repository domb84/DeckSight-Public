#!/usr/bin/env python3
"""Check decksight-bridge-flash.py against a simulated bridge flash controller.

  python3 tools/test_bridge_flash.py

The simulation models only what the BIOS driver ANX7580OCMflash shows about
the page 0x01 flash controller (address 0x31/0x0F/0x10, length 0x32, command
0x33, idle bit 0x05.7, read data 0x60..0x7F). The CRC checks use the extracted
OCM images in ~/Dev/rea-work/bios/ when present.
"""

import importlib.util
import os
import random
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "bridge_flash", os.path.join(HERE, "decksight-bridge-flash.py"))
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

IMAGES = {
    "stock": "/home/deck/Dev/rea-work/bios/ocm_stock.bin",
    "galileo": "/home/deck/Dev/rea-work/bios/ocm_galileo.bin",
}


class FakeBridge:
    """Page 0x01 flash controller over a byte array."""

    def __init__(self, flash, busy_polls=2):
        self.flash = flash
        self.regs = {tool.REG_STATUS: 0xF2}
        self.busy_polls = busy_polls
        self.busy = 0
        self.writes = []

    def write(self, register, value):
        self.writes.append((register, value))
        self.regs[register] = value
        if register == tool.REG_COMMAND:
            if value == tool.CMD_READ:
                address = (self.regs[tool.REG_ADDR_HI] << 16 | self.regs[tool.REG_ADDR_MID] << 8
                           | self.regs[tool.REG_ADDR_LO])
                length = self.regs[tool.REG_LENGTH] + 1
                for i in range(length):
                    self.regs[tool.REG_READ_DATA + i] = self.flash[address + i]
            self.busy = self.busy_polls

    def read(self, register):
        if register == tool.REG_STATUS:
            if self.busy:
                self.busy -= 1
                return 0x72          # bit 7 clear while the command runs
            return 0xF2
        return self.regs.get(register, 0)


class FakeMailbox:
    def __init__(self, bridge, state=0x16):
        self.bridge = bridge
        self.state = state

    def display_state(self):
        return self.state

    def read8(self, slave, register):
        assert slave == tool.PAGE
        return self.bridge.read(register)

    def read32(self, slave, register):
        return bytes(self.read8(slave, register + i) for i in range(4))

    def write8(self, slave, register, value):
        assert slave == tool.PAGE
        self.bridge.write(register, value)


def image_with_crc(seed=1):
    rng = random.Random(seed)
    body = bytearray(rng.randrange(256) for _ in range(tool.CRC_OFFSET))
    body[0] = 0x02
    return bytes(body) + tool.ocm_crc(bytes(body)).to_bytes(4, "big")


class Crc(unittest.TestCase):
    def test_real_images(self):
        found = False
        for name, path in IMAGES.items():
            if not os.path.exists(path):
                continue
            found = True
            with open(path, "rb") as f:
                data = f.read()
            with self.subTest(name):
                self.assertEqual(tool.check_image(data), [])
        if not found:
            self.skipTest("extracted OCM images not present")

    def test_known_value(self):
        # Stock OCM tail, independent of the image file being present.
        if os.path.exists(IMAGES["stock"]):
            with open(IMAGES["stock"], "rb") as f:
                self.assertEqual(tool.ocm_crc(f.read()[:tool.CRC_OFFSET]), 0xD95CC33C)

    def test_synthetic_and_corruption(self):
        good = image_with_crc()
        self.assertEqual(tool.check_image(good), [])
        bad = bytearray(good)
        bad[0x1234] ^= 1
        self.assertTrue(any("CRC" in p for p in tool.check_image(bytes(bad))))
        self.assertTrue(tool.check_image(good[:-1]))


class Reader(unittest.TestCase):
    def setUp(self):
        self.flash = bytearray(random.Random(7).randrange(256) for _ in range(0x10000))
        self.bridge = FakeBridge(self.flash)
        self.reader = tool.FlashReader(FakeMailbox(self.bridge))

    def test_dump_ocm_region(self):
        data = self.reader.read(tool.OCM_BASE, tool.OCM_SIZE)
        self.assertEqual(data, bytes(self.flash[tool.OCM_BASE:tool.OCM_BASE + tool.OCM_SIZE]))

    def test_narrow_equals_wide(self):
        for address in (0x0, 0x1000, 0x8FE0):
            self.assertEqual(self.reader.read_chunk(address, wide=False),
                             self.reader.read_chunk(address, wide=True))

    def test_only_read_only_writes(self):
        self.reader.read(0x1000, 0x400, verify=True)
        for register, value in self.bridge.writes:
            self.assertIn(register, tool.READ_ONLY_WRITES)
            allowed = tool.READ_ONLY_WRITES[register]
            if allowed is not None:
                self.assertIn(value, allowed)
        commands = {v for r, v in self.bridge.writes if r == tool.REG_COMMAND}
        self.assertEqual(commands, {tool.CMD_READ})

    def test_bios_register_order(self):
        self.reader.read_chunk(0x1020)
        self.assertEqual(self.bridge.writes, [(0x0F, 0x10), (0x10, 0x20), (0x31, 0x00),
                                              (0x32, 0x1F), (0x33, 0x02)])

    def test_refuses_dangerous_writes(self):
        for register, value in ((tool.REG_COMMAND, 0x01), (tool.REG_COMMAND, 0x20),
                                (tool.REG_COMMAND, 0x04), (tool.REG_COMMAND, 0x40),
                                (0x36, 0x06), (0x34, 0x00), (0x37, 0x20), (0x4B, 0x01),
                                (0x89, 0x40), (tool.REG_LENGTH, 0x00)):
            with self.subTest(register=hex(register), value=hex(value)):
                with self.assertRaises(PermissionError):
                    self.reader._write(register, value)
        self.assertEqual(self.bridge.writes, [])

    def test_bounds(self):
        for address in (-32, 0x10000, 0xFFF0, 0x1001):
            with self.assertRaises(ValueError):
                self.reader.read_chunk(address)

    def test_waits_for_idle_before_reading_data(self):
        self.bridge.busy_polls = 5
        self.assertEqual(self.reader.read_chunk(0x2000), bytes(self.flash[0x2000:0x2020]))

    def test_stuck_controller_times_out(self):
        self.bridge.read = lambda register: 0x00
        tool.IDLE_TIMEOUT, saved = 0.01, tool.IDLE_TIMEOUT
        try:
            with self.assertRaises(TimeoutError):
                self.reader.read_chunk(0x1000)
        finally:
            tool.IDLE_TIMEOUT = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
