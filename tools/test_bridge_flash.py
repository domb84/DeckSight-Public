#!/usr/bin/env python3
"""Check decksight-bridge-flash.py against its simulated bridge.

  python3 tools/test_bridge_flash.py

The simulation (SimulatedBridge in the tool) models only what the BIOS driver
ANX7580OCMflash shows about the page 0x01 flash controller, plus SPI NOR
rules: write-enable latch, block protection, erase-before-program. It is not
the real hardware. The CRC checks use the extracted OCM images in
~/Dev/rea-work/bios/ when present.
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
PAGE = tool.PAGE


def image_with_crc(seed=1, blank_tail=0x3000):
    rng = random.Random(seed)
    body = bytearray(rng.randrange(256) for _ in range(tool.CRC_OFFSET))
    body[0] = 0x02
    body[tool.CRC_OFFSET - blank_tail:tool.CRC_OFFSET] = b"\xff" * blank_tail   # like real images
    return bytes(body) + tool.ocm_crc(bytes(body)).to_bytes(4, "big")


def random_flash(seed=7):
    return bytearray(random.Random(seed).randrange(256) for _ in range(tool.FLASH_LIMIT))


def rig(flash=None):
    bridge = tool.SimulatedBridge(flash if flash is not None else random_flash())
    return bridge, tool.SimulatedMailbox(bridge)


class Crc(unittest.TestCase):
    def test_real_images(self):
        found = False
        for name, path in IMAGES.items():
            if os.path.exists(path):
                found = True
                with self.subTest(name):
                    self.assertEqual(tool.check_image(tool.read_file(path)), [])
        if not found:
            self.skipTest("extracted OCM images not present")

    def test_known_value(self):
        if not os.path.exists(IMAGES["stock"]):
            self.skipTest("stock image not present")
        self.assertEqual(tool.ocm_crc(tool.read_file(IMAGES["stock"])[:tool.CRC_OFFSET]), 0xD95CC33C)

    def test_synthetic_and_corruption(self):
        good = image_with_crc()
        self.assertEqual(tool.check_image(good), [])
        bad = bytearray(good)
        bad[0x1234] ^= 1
        self.assertTrue(any("CRC" in p for p in tool.check_image(bytes(bad))))
        self.assertTrue(tool.check_image(good[:-1]))


class Reader(unittest.TestCase):
    def setUp(self):
        self.bridge, mailbox = rig()
        self.flash = bytes(self.bridge.flash)
        self.reader = tool.FlashReader(mailbox)

    def test_dump_ocm_region(self):
        self.assertEqual(self.reader.read(tool.OCM_BASE, tool.OCM_SIZE),
                         self.flash[tool.OCM_BASE:tool.OCM_END])

    def test_narrow_equals_wide(self):
        for address in (0x0, 0x1000, 0x8FE0):
            self.assertEqual(self.reader.read_chunk(address, wide=False),
                             self.reader.read_chunk(address, wide=True))

    def test_only_read_only_writes(self):
        self.reader.read(0x1000, 0x400, verify=True)
        for page, register, value in self.bridge.writes:
            allowed = tool.READ_ONLY_WRITES[page, register]
            if allowed is not None:
                self.assertIn(value, allowed)
        self.assertEqual({v for p, r, v in self.bridge.writes if r == tool.REG_COMMAND}, {tool.CMD_READ})

    def test_bios_register_order(self):
        self.reader.read_chunk(0x1020)
        self.assertEqual(self.bridge.writes, [(PAGE, 0x0F, 0x10), (PAGE, 0x10, 0x20), (PAGE, 0x31, 0x00),
                                              (PAGE, 0x32, 0x1F), (PAGE, 0x33, 0x02)])

    def test_reader_refuses_flash_writes(self):
        for register, value in ((tool.REG_COMMAND, 0x01), (tool.REG_COMMAND, 0x20), (tool.REG_COMMAND, 0x04),
                                (tool.REG_COMMAND, 0x40), (0x36, 0x06), (0x34, 0x00), (0x37, 0x20),
                                (0x4B, 0x01), (0x89, 0x40), (tool.REG_LENGTH, 0x00), (0x11, 0x00)):
            with self.subTest(register=hex(register), value=hex(value)):
                with self.assertRaises(PermissionError):
                    self.reader._write(register, value)
        with self.assertRaises(PermissionError):
            self.reader._write(tool.REG_MCU2, 0, page=tool.PAGE_MCU2)
        self.assertEqual(self.bridge.writes, [])

    def test_bounds(self):
        for address in (-32, 0x10000, 0xFFF0, 0x1001):
            with self.assertRaises(ValueError):
                self.reader.read_chunk(address)

    def test_waits_for_idle_before_reading_data(self):
        self.bridge.busy_polls = 5
        self.assertEqual(self.reader.read_chunk(0x2000), self.flash[0x2000:0x2020])

    def test_stuck_controller_times_out(self):
        self.bridge.read = lambda page, register: 0x00
        tool.IDLE_TIMEOUT, saved = 0.01, tool.IDLE_TIMEOUT
        try:
            with self.assertRaises(tool.FlashError):
                self.reader.read_chunk(0x1000)
        finally:
            tool.IDLE_TIMEOUT = saved


class Writer(unittest.TestCase):
    def setUp(self):
        self.bridge, self.mailbox = rig()
        self.before = bytes(self.bridge.flash)
        self.writer = tool.FlashWriter(self.mailbox)
        self.image = image_with_crc(3)

    def test_full_write(self):
        self.writer.write_image(self.image)
        flash = bytes(self.bridge.flash)
        self.assertEqual(flash[tool.OCM_BASE:tool.OCM_END], self.image)
        self.assertEqual(flash[:tool.OCM_BASE], self.before[:tool.OCM_BASE])      # first 4 KB untouched
        self.assertEqual(flash[tool.OCM_END:], self.before[tool.OCM_END:])        # nothing above either
        self.assertEqual(self.bridge.sr, tool.SR_PROTECT)                         # protection restored
        self.assertEqual(self.bridge.regs[tool.PAGE_MCU2, tool.REG_MCU2], 0x20)   # MCU control 2 restored
        self.assertEqual(self.bridge.regs[PAGE, tool.REG_WP] & 1, 0)

    def test_erases_exactly_the_ocm_sectors(self):
        self.writer.write_image(self.image)
        self.assertEqual(self.bridge.erased, list(range(tool.OCM_BASE, tool.OCM_END, tool.SECTOR)))
        self.assertTrue(all(tool.OCM_BASE <= a < tool.OCM_END for a in self.bridge.programmed))

    def test_every_write_is_allowed(self):
        self.writer.write_image(self.image)
        for page, register, value in self.bridge.writes:
            allowed = tool.FLASH_WRITES[page, register]
            if allowed is not None:
                self.assertIn(value, allowed, f"{page:#x}:{register:#x}={value:#x}")

    def test_halts_like_the_bios(self):
        self.writer.write_image(self.image)
        first = self.bridge.writes[:2]
        self.assertEqual(first[0][:2], (PAGE, tool.REG_MCU))
        self.assertTrue(first[0][2] & 0x40)
        self.assertEqual(first[1], (tool.PAGE_MCU2, tool.REG_MCU2, 0x00))

    def test_refuses_outside_ocm(self):
        for address in (0x0000, 0x0FE0, 0x9000, 0xF000):
            with self.assertRaises(PermissionError):
                self.writer.program_chunk(address, b"\0" * 32)
        for address in (0x0000, 0x9000, 0x1800):
            with self.assertRaises(PermissionError):
                self.writer.erase_sector(address)
        self.assertEqual(self.bridge.writes, [])

    def test_refuses_invalid_image(self):
        bad = bytearray(self.image)
        bad[100] ^= 0xFF
        with self.assertRaises(tool.FlashError):
            self.writer.write_image(bytes(bad))
        self.assertEqual(self.bridge.writes, [])

    def test_missing_unprotect_is_caught(self):
        self.writer.unprotect = lambda: None          # sequence bug: flash stays protected
        with self.assertRaises(tool.FlashError):
            self.writer.write_image(self.image)
        self.assertEqual(self.bridge.regs[tool.PAGE_MCU2, tool.REG_MCU2], 0x20)   # still resumed

    def test_rerun_after_failure_recovers(self):
        original = self.writer.program_chunk
        calls = {"n": 0}

        def flaky(address, data):
            calls["n"] += 1
            if calls["n"] == 300:
                raise tool.FlashError("simulated mailbox timeout")
            original(address, data)

        self.writer.program_chunk = flaky
        with self.assertRaises(tool.FlashError):
            self.writer.write_image(self.image)
        self.assertNotEqual(bytes(self.bridge.flash[tool.OCM_BASE:tool.OCM_END]), self.image)
        tool.FlashWriter(self.mailbox).write_image(self.image)                  # run it again
        self.assertEqual(bytes(self.bridge.flash[tool.OCM_BASE:tool.OCM_END]), self.image)

    def test_restore_stock_over_stock(self):
        if not os.path.exists(IMAGES["stock"]):
            self.skipTest("stock image not present")
        stock = tool.read_file(IMAGES["stock"])
        flash = random_flash()
        flash[tool.OCM_BASE:tool.OCM_END] = stock
        bridge, mailbox = rig(flash)
        tool.FlashWriter(mailbox).write_image(stock)
        self.assertEqual(bytes(bridge.flash[tool.OCM_BASE:tool.OCM_END]), stock)

    def test_simulate_command(self):
        self.assertEqual(tool.run_write(self.image, simulate_from=self.before[tool.OCM_BASE:tool.OCM_END]), 0)


class I2ecPath(unittest.TestCase):
    """The BIOS driver's transport, through a simulated SuperIO/D2/EC engine."""

    def setUp(self):
        self.bridge = tool.SimulatedBridge(random_flash(11))
        self.port = tool.SimulatedPort(self.bridge)
        self.before = bytes(self.bridge.flash)

    def test_dump(self):
        transport = tool.I2ecTransport(self.port)
        try:
            data = tool.FlashReader(transport).read(tool.OCM_BASE, 0x800)
        finally:
            transport.close()
        self.assertEqual(data, self.before[tool.OCM_BASE:tool.OCM_BASE + 0x800])
        self.assertFalse(self.port.acquired())

    def test_acquire_and_release_match_the_bios(self):
        tool.I2ecTransport(self.port).close()
        self.assertEqual(self.port.ec_writes, [(0x1060, 0x10), (0x1060, 0x80), (0xCE00, 0x01), (0xCC00, 0x80),
                                               (0xCC00, 0x00), (0xCE00, 0x00), (0x1060, 0x00)])

    def test_write_image(self):
        image = image_with_crc(5)
        transport = tool.I2ecTransport(self.port)
        try:
            tool.FlashWriter(transport).write_image(image)
        finally:
            transport.close()
        flash = bytes(self.bridge.flash)
        self.assertEqual(flash[tool.OCM_BASE:tool.OCM_END], image)
        self.assertEqual(flash[:tool.OCM_BASE], self.before[:tool.OCM_BASE])
        self.assertFalse(self.port.acquired())
        self.assertTrue(all(a in tool.EC_WRITABLE for a, _ in self.port.ec_writes))

    def test_ec_address_allowlist(self):
        ec = tool.I2ec(self.port)
        for address in (0x1063, 0x0FD2, 0x1600, 0x2000, 0xCEB0, 0xCE0C, 0x0000):
            with self.subTest(address=hex(address)):
                with self.assertRaises(PermissionError):
                    ec.write(address, 0)
        with self.assertRaises(PermissionError):
            ec.read(0x1600)
        self.assertEqual(self.port.ec_writes, [])

    def test_released_after_failure(self):
        self.port.fail_every = 1          # every transfer fails
        transport = tool.I2ecTransport(self.port)
        with self.assertRaises(tool.FlashError):
            try:
                tool.FlashReader(transport).read_chunk(0x1000)
            finally:
                transport.close()
        self.assertFalse(self.port.acquired())

    def test_retries_transient_failures(self):
        self.port.fail_every = 7
        transport = tool.I2ecTransport(self.port)
        try:
            data = tool.FlashReader(transport).read(tool.OCM_BASE, 0x400)
        finally:
            transport.close()
        self.assertEqual(data, self.before[tool.OCM_BASE:tool.OCM_BASE + 0x400])

    def test_recovery_gate(self):
        saved = tool.service_active
        tool.service_active = lambda name: False
        try:
            broken = tool.I2ecTransport(tool.SimulatedPort(self.bridge, display_state=0x05))
            try:
                with self.assertRaises(SystemExit):
                    tool.preflight(broken, "i2ec", recovery=False)
                tool.preflight(broken, "i2ec", recovery=True)      # allowed
                with self.assertRaises(SystemExit):
                    tool.preflight(broken, "mailbox")              # mailbox can't work there
            finally:
                broken.close()
        finally:
            tool.service_active = saved

    def test_simulate_command(self):
        self.assertEqual(tool.run_write(image_with_crc(6), simulate_from=self.before[tool.OCM_BASE:tool.OCM_END],
                                        kind="i2ec"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
