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


class CommandLine(unittest.TestCase):
    """main() must at least build its parser and run the offline commands."""

    def test_help_for_every_command(self):
        for argv in ([], ["dump"], ["verify"], ["write"], ["restore"], ["bios-restore-request"],
                     ["i2ec-status"], ["i2ec-survey"], ["check"], ["counters"], ["fix-status"], ["fix-off"], ["fix-on"], ["regtest"],
                     ["install-v3"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as raised:
                    with open(os.devnull, "w") as null:
                        saved, sys.stdout = sys.stdout, null
                        try:
                            tool.main(argv + ["--help"])
                        finally:
                            sys.stdout = saved
                self.assertEqual(raised.exception.code, 0)

    def test_restore_picks_the_newest_stock_backup(self):
        import tempfile
        if not os.path.exists(IMAGES["stock"]):
            self.skipTest("stock image not present")
        stock = tool.read_file(IMAGES["stock"])
        with tempfile.TemporaryDirectory() as home:
            folder = os.path.join(home, "decksight-bridge")
            os.makedirs(folder)
            older, fix = (os.path.join(folder, f"bridge-flash-01000-09000-{n}.bin") for n in ("1", "2"))
            with open(older, "wb") as f:
                f.write(stock)
            with open(fix, "wb") as f:                      # newer, but not stock: must be skipped
                f.write(image_with_crc(4))
            os.utime(older, (1, 1))
            saved = tool.owner
            tool.owner = lambda: (os.getuid(), os.getgid(), home)
            try:
                self.assertEqual(tool.stock_backup(), older)
            finally:
                tool.owner = saved

    def test_check_and_simulated_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "image.bin")
            with open(path, "wb") as f:
                f.write(image_with_crc(9))
            with open(os.devnull, "w") as null:
                saved, sys.stdout = sys.stdout, null
                try:
                    self.assertEqual(tool.main(["check", path]), 0)
                    self.assertEqual(tool.main(["write", path, "--simulate"]), 0)
                finally:
                    sys.stdout = saved


class Quiet:
    def __enter__(self):
        self.null = open(os.devnull, "w")
        self.saved, sys.stdout = sys.stdout, self.null

    def __exit__(self, *exc):
        sys.stdout = self.saved
        self.null.close()


class InstallV3(unittest.TestCase):
    """install-v3: the repository's image, the --build fallback, the Lua install
    and the parts that can run without the Deck's hardware."""

    def test_repository_image_is_fix_v3(self):
        image, _ = tool.fix_v3_image()
        self.assertEqual(tool.sha256(image), tool.FIX_V3_SHA256)
        self.assertEqual(image[0x102], tool.V33_BUILD)

    def test_fallback_images(self):
        for name, sha, build in (("decksight-fix-v3.2.bin", "c3dc08888d1131b2cf4563fb6ecd9aa3313b64da9f1e8d3312c41a0201f93448", 0xF9),
                                 ("decksight-fix-v3.1.bin", "26ed338b3ea2eda93332d9f8b80e0f5ab2cde71c64d893d3782b132092918a6a", 0xF8),
                                 ("decksight-fix-v3.bin", "198f13183f2cdb9c84331cf9dc4c5f156d96a58a5c97d1687a2809b4b74d2a8f", 0xEB)):
            image = tool.read_file(os.path.join(tool.REPO, "firmware", name))
            self.assertEqual((tool.sha256(image), image[0x102]), (sha, build), name)
            self.assertEqual(tool.check_image(image), [], name)

    def test_build_gives_the_same_bytes(self):
        if not os.path.exists(IMAGES["stock"]):
            self.skipTest("stock image not present")
        self.assertEqual(tool.fix_v3_image(build=True)[0], tool.fix_v3_image()[0])

    def test_refuses_a_changed_image(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "v3.bin")
            with open(path, "wb") as f:
                f.write(image_with_crc(5))                 # valid image, wrong SHA
            saved, tool.FIX_V3_IMAGE = tool.FIX_V3_IMAGE, path
            try:
                with self.assertRaises(SystemExit) as raised:
                    tool.fix_v3_image()
                self.assertIn("Refusing", str(raised.exception.code))
            finally:
                tool.FIX_V3_IMAGE = saved

    def test_simulate(self):
        with Quiet():
            self.assertEqual(tool.main(["install-v3", "--simulate"]), 0)

    def test_lua_install_keeps_the_old_script_once(self):
        import tempfile
        uid, gid = os.getuid(), os.getgid()
        new = tool.read_file(tool.FIX_V3_LUA)
        with tempfile.TemporaryDirectory() as home:
            self.assertIn("installed", tool.install_lua(uid, gid, home))     # no folder yet
            target = os.path.join(home, ".config", "gamescope", "scripts", "DeckSight.lua")
            self.assertEqual(tool.read_file(target), new)
            self.assertFalse(os.path.exists(target + tool.LUA_KEEP_SUFFIX))
            self.assertIn("already", tool.install_lua(uid, gid, home))
            with open(target, "wb") as f:
                f.write(b"-- mine\n")
            self.assertIn("kept", tool.install_lua(uid, gid, home))
            self.assertEqual(tool.read_file(target + tool.LUA_KEEP_SUFFIX), b"-- mine\n")
            with open(target, "wb") as f:
                f.write(b"-- later\n")
            tool.install_lua(uid, gid, home)                     # the first kept copy is never replaced
            self.assertEqual(tool.read_file(target + tool.LUA_KEEP_SUFFIX), b"-- mine\n")
            self.assertEqual(tool.read_file(target), new)

    def test_finds_brightness_wrangler(self):
        import tempfile
        saved, tool.service_active = tool.service_active, lambda name: False
        try:
            with tempfile.TemporaryDirectory() as home:
                self.assertNotIn("wrangler", [k for k, _ in tool.old_services(home)])
                os.makedirs(os.path.join(home, ".local", "bin"))
                open(os.path.join(home, ".local", "bin", "brightness-wrangler.sh"), "w").close()
                self.assertIn("wrangler", [k for k, _ in tool.old_services(home)])
        finally:
            tool.service_active = saved

    def test_no_backup_option(self):
        parser_args = []
        saved = tool.run_write
        tool.run_write = lambda image, **kw: parser_args.append(kw) or 0
        try:
            if os.path.exists(IMAGES["stock"]):
                tool.main(["restore", "--image", IMAGES["stock"], "--no-backup"])
                tool.main(["write", IMAGES["stock"]])
                self.assertEqual([kw["save_backup"] for kw in parser_args], [False, True])
        finally:
            tool.run_write = saved


R04_FD = os.path.join(os.path.dirname(HERE), "bios", "F7A0133_DeckSight_signed_r04.fd")


@unittest.skipUnless(os.path.exists(R04_FD), "r04 BIOS image not present")
class Recovery(unittest.TestCase):
    """--recovery against the real r04 EC code (tools/test_ec_takeover.py's
    emulator): a bridge whose firmware never reports ready leaves the EC
    looping in states 4/5; forcing 0x16 must make the tool's own Mailbox work."""

    @classmethod
    def setUpClass(cls):
        sys.path[:0] = [HERE, os.path.join(HERE, "bios")]
        import test_ec_takeover as emulator
        cls.emulator = emulator
        cls.code = emulator.load_ec_view()

    def setUp(self):
        self.saved = tool.service_active
        tool.service_active = lambda name: False

    def tearDown(self):
        tool.service_active = self.saved

    def broken_machine(self, seed):
        m = self.emulator.Machine(self.code, seed)
        m.registers[(1, 0x05)] = 0x00              # bridge never reports ready
        m.x[0x0FD2] = 0x03
        m.wait(2.0)
        return m

    def mailbox(self, machine):
        emulator = self.emulator

        class EmuPage(emulator.Page):               # the tool also uses slices
            def __getitem__(self, key):
                if isinstance(key, slice):
                    return bytes(super(EmuPage, self).__getitem__(a) for a in range(*key.indices(0x1000)))
                return super().__getitem__(key)

            def __setitem__(self, key, value):
                if isinstance(key, slice):
                    for a, v in zip(range(*key.indices(0x1000)), value):
                        super().__setitem__(a, v)
                else:
                    super().__setitem__(key, value)

        mailbox = tool.Mailbox.__new__(tool.Mailbox)
        mailbox._page = EmuPage(machine, spread=600)
        mailbox.ops = 0
        return mailbox

    def test_broken_bridge_loops_in_4_5(self):
        m = self.broken_machine(1)
        self.assertIn(m.x[0x0FD2], (0x04, 0x05))
        self.assertEqual(set(m.states[-20:]), {0x04, 0x05})

    def test_recovery_makes_the_mailbox_work(self):
        for seed in (1, 2, 3):
            with self.subTest(seed=seed):
                m = self.broken_machine(seed)
                mailbox = self.mailbox(m)
                with self.assertRaises(SystemExit):
                    tool.preflight(mailbox)                      # refuses without --recovery
                tool.preflight(mailbox, recovery=True)
                self.assertIn(m.x[0x0FD2], tool.IDLE_STATES)
                self.assertEqual(mailbox.read8(0x01, 0x05), 0x00)
                mailbox.write8(0x01, 0x10, 0x5A)
                self.assertEqual(m.registers[(1, 0x10)], 0x5A)
                m.wait(2.0)
                self.assertIn(m.x[0x0FD2], tool.IDLE_STATES)    # stays out of the loop

    def test_recovery_refuses_other_states(self):
        m = self.emulator.Machine(self.code, 4)
        m.x[0x0FD2] = 0x18                                    # EC failure state
        mailbox = self.mailbox(m)
        with self.assertRaises(SystemExit):
            tool.preflight(mailbox, recovery=True)
        self.assertEqual(m.x[0x0FD2], 0x18)


if __name__ == "__main__":
    unittest.main(verbosity=2)
