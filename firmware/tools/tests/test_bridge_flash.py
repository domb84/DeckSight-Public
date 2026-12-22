#!/usr/bin/env python3
"""Check decksight-bridge-flash.py against its simulated bridge.

  python3 firmware/tools/tests/test_bridge_flash.py

The simulation (SimulatedBridge in the tool) models only what the BIOS driver
ANX7580OCMflash shows about the page 0x01 flash controller, plus SPI NOR
rules: write-enable latch, block protection, erase-before-program. It is not
the real hardware. The CRC and image checks use your stock backup in ~/decksight-bridge/ (or the
file named by DECKSIGHT_OCM_STOCK) and, if DECKSIGHT_OCM_GALILEO names one,
Valve's OLED Deck bridge firmware. They are skipped without them.
"""

import os
import random
import sys
import unittest
import unittest.mock

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
from decksight_lib import bridge as tool  # noqa: E402
import decksight  # noqa: E402
HERE = TOOLS

IMAGES = {
    "stock": os.environ.get("DECKSIGHT_OCM_STOCK") or tool.stock_backup() or "",
    "galileo": os.environ.get("DECKSIGHT_OCM_GALILEO", ""),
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
        import decksight
        for argv in ([], ["install"], ["status"], ["backup"], ["restore"], ["write"], ["bios-restore-request"],
                     ["test"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as raised:
                    with open(os.devnull, "w") as null:
                        saved, sys.stdout = sys.stdout, null
                        try:
                            decksight.main(argv + ["--help"])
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

    def test_simulated_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "image.bin")
            with open(path, "wb") as f:
                f.write(image_with_crc(9))
            with open(os.devnull, "w") as null:
                saved, sys.stdout = sys.stdout, null
                try:
                    import decksight
                    self.assertEqual(decksight.main(["write", path, "--simulate"]), 0)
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
        self.assertEqual(image[0x102], tool.FIX_BUILD)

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
            self.assertEqual(decksight.main(["install", "--simulate"]), 0)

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
                decksight.main(["restore", "--image", IMAGES["stock"], "--no-backup"])
                decksight.main(["write", IMAGES["stock"]])
                self.assertEqual([kw["save_backup"] for kw in parser_args], [False, True])
        finally:
            tool.run_write = saved


R04_FD = os.path.join(tool.REPO, "bios", "F7A0133_DeckSight_signed_r04.fd")


@unittest.skipUnless(os.path.exists(R04_FD), "r04 BIOS image not present")
class Recovery(unittest.TestCase):
    """--recovery against the real r04 EC code (tests/ec_machine.py's
    emulator): a bridge whose firmware never reports ready leaves the EC
    looping in states 4/5; forcing 0x16 must make the tool's own Mailbox work."""

    @classmethod
    def setUpClass(cls):
        import ec_machine as emulator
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



class ProgressBar(unittest.TestCase):
    class Out:
        def __init__(self, tty=True, broken=False):
            self.text, self.tty, self.broken = "", tty, broken

        def isatty(self):
            return self.tty

        def write(self, text):
            if self.broken:
                raise BrokenPipeError
            self.text += text

        def flush(self):
            pass

    def write(self, out, pace=1.0):
        """A simulated flash whose clock runs `pace` times the measured seconds per mailbox operation."""
        flash = bytearray(b"\xff" * tool.FLASH_LIMIT)
        mailbox = tool.SimulatedMailbox(tool.SimulatedBridge(flash))
        image, lines = tool.read_file(tool.FIX_V3_IMAGE), []
        clock = lambda: mailbox.ops * tool.SECONDS_PER_OP * pace
        bar = tool.Progress(tool.write_plan(image), clock, out)

        def progress(*args):
            bar(*args)
            ops = bar.before[args[0]] + bar.steps[args[0]][args[1] * (len(bar.steps[args[0]]) - 1) // args[2]]
            lines.append((clock(), ops / bar.total, bar.left(ops, clock())))
        with unittest.mock.patch.object(tool.time, "sleep", lambda s: None):
            tool.FlashWriter(mailbox).write_image(image, progress=progress)
        self.assertEqual(bytes(mailbox.bridge.flash[tool.OCM_BASE:tool.OCM_END]), image)
        return clock(), lines

    def test_time_left_is_right(self):
        for pace in (1.0, 1.4):                             # as measured, and a slower Deck
            out = self.Out()
            end, lines = self.write(out, pace)
            shares = [share for _, share, _ in lines]
            self.assertEqual(shares, sorted(shares))        # never goes backwards
            self.assertEqual(shares[-1], 1.0)
            for now, share, left in lines:
                if share > 0.06:
                    self.assertAlmostEqual(left, end - now, delta=0.06 * end)
            self.assertIn("Checking", out.text)
            self.assertIn("100%  done in", out.text)

    def test_log_file_gets_few_lines(self):
        out = self.Out(tty=False)
        self.write(out)
        self.assertNotIn("\r", out.text)
        self.assertLessEqual(out.text.count("\n"), 11)

    def test_closed_terminal_does_not_stop_the_write(self):
        self.write(self.Out(broken=True))

    def test_operation_counts(self):
        image = tool.read_file(tool.FIX_V3_IMAGE)
        mailbox = tool.SimulatedMailbox(tool.SimulatedBridge(bytearray(b"\xff" * tool.FLASH_LIMIT), busy_polls=0))
        writer, counts = tool.FlashWriter(mailbox), []
        writer.halt_mcu()
        writer.unprotect()
        for step in (lambda: writer.read_chunk(0x1000), lambda: writer.program_chunk(0x1000, image[:32]),
                     lambda: writer.erase_sector(0x1000)):
            before = mailbox.ops
            step()
            counts.append(mailbox.ops - before)
        self.assertEqual(counts, [tool.OPS_READ_CHUNK, tool.OPS_PROGRAM_CHUNK, tool.OPS_ERASE_SECTOR])

    def test_backup(self):
        out, now = self.Out(), [0.0]
        bar = tool.Progress(tool.read_plan(tool.OCM_SIZE), lambda: now[0], out)
        for done in range(tool.CHUNK, tool.OCM_SIZE + 1, tool.CHUNK):
            now[0] += 0.076
            bar(done, tool.OCM_SIZE)
        self.assertIn("Reading", out.text)
        self.assertIn("done in 1:18", out.text)


class ShutdownGuard(unittest.TestCase):
    """A shutdown, sleep or closed terminal must not cut a flash off half-way (2026-12-22:
    a shutdown from the Steam menu did: root `poweroff` skips inhibitor locks and
    SteamOS kills programs after 10 s)."""

    def test_command_runs_in_a_scope_shutdown_waits_for(self):
        argv = ["/usr/bin/python3", "decksight.py", "write", "x.bin"]
        command = tool.guard_command(argv, have=lambda name: True)
        self.assertEqual(command[:2], ["systemd-run", "--scope"])
        for setting in ("TimeoutStopSec=infinity", "KillSignal=SIGCONT", "SendSIGKILL=no", "SendSIGHUP=no"):
            self.assertIn(setting, command)
        at = command.index("systemd-inhibit")
        self.assertTrue(any("shutdown" in a and "sleep" in a and "handle-power-key" in a for a in command[at:]))
        self.assertIn("--mode=block", command[at:])
        self.assertEqual(command[-len(argv):], argv)

    def test_without_systemd_tools_it_runs_as_it_is(self):
        argv = ["python3", "decksight.py", "write"]
        self.assertIsNone(tool.guard_command(argv, have=lambda name: False))
        only_lock = tool.guard_command(argv, have=lambda name: name == "systemd-inhibit")
        self.assertEqual(only_lock[0], "systemd-inhibit")

    def test_runs_guarded_only_once(self):
        with unittest.mock.patch.dict(os.environ, {tool.GUARD_ENV: "1"}), \
                unittest.mock.patch("os.execvpe") as execvpe:
            tool.inhibit_sleep()
        execvpe.assert_not_called()
        with unittest.mock.patch.dict(os.environ, {tool.GUARD_ENV: ""}), \
                unittest.mock.patch("os.execvpe") as execvpe, \
                unittest.mock.patch.object(tool.shutil, "which", lambda name: "/usr/bin/" + name):
            tool.inhibit_sleep()
        self.assertEqual(execvpe.call_args[0][0], "systemd-run")
        self.assertEqual(execvpe.call_args[0][2][tool.GUARD_ENV], "1")

    def supplies(self, **entries):
        import tempfile
        root = tempfile.mkdtemp()
        for name, values in entries.items():
            os.makedirs(os.path.join(root, name))
            for key, value in values.items():
                with open(os.path.join(root, name, key), "w") as f:
                    f.write(value + "\n")
        return root

    def test_low_battery_without_the_charger_refuses(self):
        low = self.supplies(ACAD={"type": "Mains", "online": "0"}, BAT1={"type": "Battery", "capacity": "12"})
        self.assertIn("12%", tool.power_problem(low))
        charging = self.supplies(ACAD={"type": "Mains", "online": "1"}, BAT1={"type": "Battery", "capacity": "5"})
        self.assertIsNone(tool.power_problem(charging))
        fine = self.supplies(ACAD={"type": "Mains", "online": "0"}, BAT1={"type": "Battery", "capacity": "20"})
        self.assertIsNone(tool.power_problem(fine))
        self.assertIsNone(tool.power_problem(os.path.join(fine, "missing")))

    def test_signals_during_the_write_wait_for_it(self):
        import signal
        before = signal.getsignal(signal.SIGTERM)
        finished = []
        with tool.FlashGuard() as guard:
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGINT)
            finished.append("write")                    # still running after both signals
        self.assertEqual(finished, ["write"])
        self.assertEqual(guard.pending, [signal.SIGTERM, signal.SIGINT])
        self.assertIs(signal.getsignal(signal.SIGTERM), before)
        with self.assertRaisesRegex(SystemExit, "SIGTERM after the write"):
            guard.stop_if_asked()
        with tool.FlashGuard() as quiet:
            pass
        quiet.stop_if_asked()                            # nothing came: carry on

    def test_warning_names_the_time_and_the_power_button(self):
        image = bytes(tool.OCM_SIZE)
        self.assertRegex(tool.flash_minutes(image), r"^about \d+ minutes?$")
        self.assertIn("hold the power button", tool.FLASH_WARNING)


if __name__ == "__main__":
    unittest.main(verbosity=2)
