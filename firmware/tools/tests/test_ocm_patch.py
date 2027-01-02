#!/usr/bin/env python3
"""Checks for asm8051.py and ocm_patch.py.

  python3 firmware/tools/tests/test_ocm_patch.py

Image tests need the stock bridge firmware: your stock backup in ~/decksight-bridge/
(from 'decksight.py backup'), or a file named by DECKSIGHT_OCM_STOCK. They are
skipped without it. The assembler's encodings were
also cross-checked against Rizin's 8051 disassembler (84 instruction forms).
"""

import hashlib
import os
import random
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
HERE = os.path.join(TOOLS, "bios")
import asm8051  # noqa: E402
import ocm_patch  # noqa: E402
from decksight_lib import bridge  # noqa: E402
from ec8051 import Cpu  # noqa: E402

STOCK = os.environ.get("DECKSIGHT_OCM_STOCK") or bridge.stock_backup() or ""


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
        cpu.xdata[ocm_patch.TICK_COUNTER:ocm_patch.TICK_COUNTER + 2] = bytes([0xF8, 0x00])
        cpu.xdata[ocm_patch.LOOP_COUNTER:ocm_patch.LOOP_COUNTER + 2] = bytes([0xFF, 0x00])
        cpu.iram[ocm_patch.TICK_SEEN], cpu.iram[ocm_patch.TICK_RAW] = 250, 5     # 11 ticks, wrapped
        cpu.call(labels["loop_hook"])
        self.assertEqual(calls, [0xEF + 2])        # original still called, at its stock stack depth
        self.assertEqual(cpu.xdata[ocm_patch.TICK_COUNTER] | cpu.xdata[ocm_patch.TICK_COUNTER + 1] << 8, 0xF8 + 11)
        self.assertEqual(cpu.xdata[ocm_patch.LOOP_COUNTER] | cpu.xdata[ocm_patch.LOOP_COUNTER + 1] << 8, 0x100)    # carry into high byte
        self.assertEqual(cpu.iram[ocm_patch.TICK_SEEN], 5)

    def test_rejects_other_base(self):
        other = bytearray(self.stock)
        other[0x200] ^= 1
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(bytes(other))


class _LoggedXdata(bytearray):
    """XDATA that records DSI page writes (with the tick count) and can
    pretend page-1 fix registers are not storage."""

    def __init__(self, size, clock, ignore=()):
        super().__init__(size)
        self.clock, self.ignore, self.log = clock, set(ignore), []

    def __setitem__(self, address, value):
        if isinstance(address, int):
            if address in self.ignore:
                return
            if 0xC000 <= address <= 0xC0FF:
                self.log.append((self.clock(), address & 0xFF, value))
        super().__setitem__(address, value)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class PanelRestart(unittest.TestCase):
    """--panel-restart on the emulator, with a simulated Timer 0 interrupt."""

    FAST = False
    SETTLE_MS = ocm_patch.SETTLE_MS

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            stock = f.read()
        image = ocm_patch.Image(stock)
        cls.labels = ocm_patch.patch_panel_restart(image, cls.FAST)
        cls.data = image.finish()

    def machine(self, instructions_per_tick=40, ignore=()):
        cpu = Cpu(self.data + b"\xff" * (0x10000 - len(self.data)))
        cpu.sfr[0x81] = 0xEF
        state = {"ticks": 0, "n": 0, "max_sp": 0xEF}

        def tick(c):
            state["n"] += 1
            state["max_sp"] = max(state["max_sp"], c.sfr[0x81])
            if state["n"] % instructions_per_tick == 0:
                state["ticks"] += 1
                c.iram[ocm_patch.TICK_RAW] = state["ticks"] & 0xFF   # what the T0 hook does
        cpu.on_instruction = tick
        cpu.xdata = _LoggedXdata(0x10000, lambda: state["ticks"], ignore)
        cpu.xdata[0xC034] = 0x00          # video mode
        cpu.xdata[0xC004] = 0x01          # DSI host running
        cpu.xdata[0xC074] = 0x05          # generic FIFOs empty
        cpu.xdata.log.clear()
        return cpu, state

    @staticmethod
    def registers(log):
        """Group byte writes into 32-bit DSI register writes (low byte first)."""
        out, pending = [], {}
        for ticks, address, value in log:
            base, offset = address & ~3, address & 3
            pending.setdefault(base, [None] * 4)[offset] = value
            if offset == 3:
                b = pending.pop(base)
                out.append((ticks, base, b[0] | b[1] << 8 | b[2] << 16 | b[3] << 24))
        return out

    def test_table_is_the_proven_sequence_with_display_on_moved(self):
        proven = [(s[1], s[2]) if s[0] == "write" else (0xAA, round(s[1] * 1000))
                  for s in ocm_patch._restart_steps()]
        self.assertEqual(ocm_patch.proven_records(), proven)
        # the boot service's sequence: display off, wait, sleep in, 150 ms, command mode,
        # ..., then video mode with the DSI host held in reset around the switch
        self.assertEqual(proven[:6], [(0x70, 0x28), (0x6C, 0x0139), (0xAA, 64),
                                      (0x70, 0x10), (0x6C, 0x0139), (0xAA, 150)])
        self.assertEqual(proven[6], (0x34, 1))
        self.assertEqual(proven[-4:], [(0x04, 0), (0xAA, 5), (0x34, 0), (0x04, 1)])
        records = ocm_patch.restart_records(self.FAST)
        if self.FAST:                  # only these two waits differ
            proven = [(r, {64: 20, 150: 108}.get(v, v)) if r == 0xAA else (r, v) for r, v in proven]
        on = ocm_patch.DISPLAY_ON
        # the only change: display-on removed from inside the init, appended after video + a delay
        self.assertEqual(records[:-2], [r for r in proven if r != on])
        self.assertEqual(records[-2:], [(0xAA, ocm_patch.DISPLAY_ON_DELAY_MS), on])
        video = records.index((0x34, 0))
        self.assertLess(video, records.index(on))       # display-on only after video mode
        self.assertLess(records.index((0x04, 1)), records.index(on))

    def test_restart_writes_exactly_the_proven_sequence(self):
        cpu, state = self.machine()
        cpu.call(self.labels["restart"], 20_000_000)
        writes = self.registers(cpu.xdata.log)
        records = ocm_patch.restart_records(self.FAST)
        expected = [r for r in records if r[0] != 0xAA] + [(0x34, 0), (0x04, 1)]
        self.assertEqual([(r, v) for _, r, v in writes], expected)
        # every stated delay lasted at least DELAY_SCALE ticks per ms
        i = 0
        for register, value in records:
            if register != 0xAA:
                i += 1
            else:
                gap = writes[i][0] - writes[i - 1][0]
                self.assertGreaterEqual(gap, value * ocm_patch.DELAY_SCALE)
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 4)       # restart + wait_tick, fold is a tail jump

    def test_restart_refuses_outside_video_mode(self):
        for mode, power in ((0x01, 0x01), (0x00, 0x00)):
            with self.subTest(mode=mode, power=power):
                cpu, _ = self.machine()
                cpu.xdata[0xC034], cpu.xdata[0xC004] = mode, power
                cpu.xdata.log.clear()
                cpu.call(self.labels["restart"], 100_000)
                self.assertEqual(cpu.xdata.log, [])
                self.assertTrue(cpu.xdata[ocm_patch.REASON] & 0x80)

    def test_vs_hook_keeps_stock_behaviour_and_registers(self):
        cpu, _ = self.machine()
        for n in range(8):
            cpu.set_reg(n, 0x10 + n)
        cpu.sfr[0xF0] = 0x77
        cpu.call(self.labels["vs_hook"], 10_000)
        self.assertEqual(cpu.xdata[0xA044] & 1, 1)                 # EC interrupt still raised
        self.assertEqual([cpu.reg(n) for n in range(8)], [0x10 + n for n in range(8)])
        self.assertEqual(cpu.sfr[0xF0], 0x77)
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0xA1)

    def run_loop(self, cpu, state, passes, step_ticks=5, events=None, restarts=None):
        """Call the main-loop hook repeatedly; time advances step_ticks per
        pass. events: {pass: callable}. Restart calls are recorded, not run."""
        restarts = [] if restarts is None else restarts
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.hooks[self.labels["restart"]] = lambda c: restarts.append(
            (state["ticks"], c.xdata[ocm_patch.REASON]))
        cpu.on_instruction = None
        for n in range(passes):
            if events and n in events:
                events[n](cpu)
            state["ticks"] += step_ticks
            cpu.iram[ocm_patch.TICK_RAW] = state["ticks"] & 0xFF
            cpu.call(self.labels["loop_hook"], 100_000)
        return restarts

    def arm(self, cpu):
        cpu.call(self.labels["vs_hook"], 10_000)

    STEP = 5                                                        # ticks per simulated loop pass

    @classmethod
    def passes(cls, ms):
        return ms * ocm_patch.DELAY_SCALE // cls.STEP + 2

    def test_mode_change_restarts_after_settle(self):
        cpu, state = self.machine()
        self.run_loop(cpu, state, 2)                                # start the counters
        armed_at = state["ticks"]
        self.arm(cpu)
        restarts = self.run_loop(cpu, state, self.passes(self.SETTLE_MS))
        self.assertEqual(len(restarts), 1)
        at, reason = restarts[0]
        settle = self.SETTLE_MS * ocm_patch.DELAY_SCALE
        self.assertTrue(settle <= at - armed_at <= settle + 2 * self.STEP)
        self.assertEqual(reason, 0x01)
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0xA4)          # cooling down
        self.run_loop(cpu, state, self.passes(ocm_patch.COOLDOWN_MS))
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0x00)          # then idle

    def test_waits_for_the_ecs_own_init(self):
        cpu, state = self.machine()
        self.run_loop(cpu, state, 2)
        self.arm(cpu)
        ec_cmd = lambda c: c.xdata.__setitem__(0xC034, 1)
        ec_video = lambda c: c.xdata.__setitem__(0xC034, 0)
        events = {6: ec_cmd, 24: ec_video}                          # +30 and +120 ticks, like the emulated EC
        restarts = self.run_loop(cpu, state, 24 + self.passes(ocm_patch.POST_EC_MS) + 5, events=events)
        self.assertEqual(len(restarts), 1)
        at, reason = restarts[0]
        self.assertEqual(reason, 0x02)
        back = 2 * 5 + 24 * 5 + 5
        self.assertGreaterEqual(at - back, ocm_patch.POST_EC_MS * ocm_patch.DELAY_SCALE)

    def test_gives_up_if_the_ec_never_finishes(self):
        cpu, state = self.machine()
        self.run_loop(cpu, state, 2)
        self.arm(cpu)
        restarts = self.run_loop(cpu, state, self.passes(ocm_patch.EC_TIMEOUT_MS) + 5,
                                 events={3: lambda c: c.xdata.__setitem__(0xC034, 1)})
        self.assertEqual(restarts, [])
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0x00)

    def test_switched_off(self):
        cpu, state = self.machine()
        cpu.xdata[ocm_patch.ENABLE] = ocm_patch.DISABLED
        self.arm(cpu)
        self.assertEqual(self.run_loop(cpu, state, 400), [])

    def test_no_rearm_during_cooldown(self):
        cpu, state = self.machine()
        self.run_loop(cpu, state, 2)
        self.arm(cpu)
        restarts = self.run_loop(cpu, state, self.passes(self.SETTLE_MS))
        self.assertEqual(len(restarts), 1)
        self.arm(cpu)                                               # e.g. caused by the restart itself
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0xA4)
        self.run_loop(cpu, state, self.passes(ocm_patch.COOLDOWN_MS) + self.passes(self.SETTLE_MS),
                      restarts=restarts)
        self.assertEqual(len(restarts), 1)                          # the arm during cooldown was ignored

    def test_fail_safe_if_registers_are_not_storage(self):
        regs = range(ocm_patch.ENABLE, ocm_patch.REASON + 1)
        cpu, state = self.machine(ignore=regs)
        self.run_loop(cpu, state, 2)
        self.arm(cpu)
        self.assertEqual(self.run_loop(cpu, state, 2000), [])

    def test_loop_stack_depth_with_a_real_restart(self):
        cpu, state = self.machine()
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        # arm, then move the 16-bit tick counter past the settle deadline (one
        # pass can only fold up to 255 ticks) and run one pass for real
        self.arm(cpu)
        later = self.SETTLE_MS * ocm_patch.DELAY_SCALE + 1
        cpu.xdata[ocm_patch.TICK_COUNTER], cpu.xdata[ocm_patch.TICK_COUNTER + 1] = later & 0xFF, later >> 8
        cpu.iram[ocm_patch.TICK_SEEN] = cpu.iram[ocm_patch.TICK_RAW]
        cpu.xdata.log.clear()
        cpu.call(self.labels["loop_hook"], 20_000_000)
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 6)             # hook + restart + wait_tick


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class FastPanelRestart(PanelRestart):
    """Every --panel-restart test again with --fast-restart (fix4)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship
    FAST = True
    SETTLE_MS = ocm_patch.FAST_SETTLE_MS

    def test_sleep_and_total_times(self):
        cpu, _ = self.machine(instructions_per_tick=400)    # 40 exaggerates code time
        cpu.call(self.labels["restart"], 20_000_000)
        writes = self.registers(cpu.xdata.log)
        at = {}
        payload = None
        for ticks, register, value in writes:
            if register == 0x70:
                payload = value
            elif register == 0x6C:
                code = payload if payload is not None and value == 0x0139 else value >> 8 & 0xFF
                at.setdefault(code, ticks)
                payload = None
        tick_ms = 1.13
        self.assertGreaterEqual((at[0x11] - at[0x10]) * tick_ms, 120)   # sleep-in -> sleep-out
        self.assertGreaterEqual((at[0x29] - at[0x11]) * tick_ms, 120)   # sleep-out -> display-on
        black = (at[0x29] - at[0x28]) * tick_ms
        self.assertLess(black, 300)
        self.assertLess(black + self.SETTLE_MS * tick_ms, 400)
        print(f"\n  fix4: black {black:.0f} ms, stable video to display-on "
              f"{black + self.SETTLE_MS * tick_ms:.0f} ms, sleep-in to sleep-out "
              f"{(at[0x11] - at[0x10]) * tick_ms:.0f} ms, sleep-out to display-on "
              f"{(at[0x29] - at[0x11]) * tick_ms:.0f} ms")

    def test_needs_panel_restart(self):
        with open(STOCK, "rb") as f:
            stock = f.read()
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(stock, fast_restart=True)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class NativeBrightness(PanelRestart):
    """Every --panel-restart test again with brightness built in, plus its own."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship
    FAST = True
    SETTLE_MS = ocm_patch.FAST_SETTLE_MS

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True)
        cls.data = image.finish()

    def ready(self):
        """A machine whose panel link is ready and idle."""
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.iram[ocm_patch.STREAM_STABLE] = 1
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        return cpu, state

    @staticmethod
    def request(cpu, millinits):
        for k in range(4):
            cpu.xdata[ocm_patch.BL_LEVEL + k] = millinits >> (8 * k) & 0xFF
        cpu.xdata[ocm_patch.BL_CONTROL] = 1

    def run_pass(self, cpu):
        cpu.xdata.log.clear()
        cpu.call(self.labels["loop_hook"], 100_000)
        return self.levels(cpu)

    def levels(self, cpu):
        """Panel levels sent: (payload, header) pairs decoded from DCS 0x51."""
        out, payload = [], None
        for _, register, value in self.registers(cpu.xdata.log):
            if register & 0xFF == 0x70:
                payload = value
            elif register & 0xFF == 0x6C and value == 0x0339 and payload is not None and payload & 0xFF == 0x51:
                out.append((payload >> 8 & 0xFF) << 8 | payload >> 16 & 0xFF)
        return out

    def test_table_is_bounded_and_rises(self):
        table = ocm_patch.brightness_table()
        self.assertEqual(len(table), ocm_patch.BL_TABLE_ENTRIES)
        self.assertEqual((table[0], table[-1]), (0x280, 0x900))
        self.assertEqual(table, sorted(table))
        self.assertTrue(all(0x280 <= v <= 0x900 for v in table))

    def test_levels_reach_the_panel_and_are_limited(self):
        table = ocm_patch.brightness_table()
        for millinits in (1, 1000, 5000, 60_000, 150_000, 248_000, 495_999, 496_000, 512_000,
                          524_287, 524_288, 1_000_000, 0xFFFFFF, 0x1000000, 0xFFFFFFFF):
            with self.subTest(millinits=millinits):
                cpu, _ = self.ready()
                self.request(cpu, millinits)
                expected = table[min(millinits >> 9, len(table) - 1)]
                self.assertEqual(self.run_pass(cpu), [expected])
                self.assertTrue(0x280 <= expected <= 0x900)
                self.assertEqual(cpu.xdata[ocm_patch.BL_CONTROL] & 1, 0)
                self.assertEqual(self.run_pass(cpu), [])         # sent once only
        self.assertEqual(table[496_000 >> 9], 0x900)             # full brightness is really full

    def test_level_zero_never_changes_the_panel(self):
        cpu, _ = self.ready()
        self.request(cpu, 0)
        self.assertEqual(self.run_pass(cpu), [])

    def test_nothing_without_a_request(self):
        cpu, _ = self.ready()
        self.request(cpu, 100_000)
        cpu.xdata[ocm_patch.BL_CONTROL] = 0xFE                   # every bit except "new level"
        self.assertEqual(self.run_pass(cpu), [])

    def test_waits_until_it_is_safe_then_sends(self):
        def set_x(address, value):
            return lambda c: c.xdata.__setitem__(address, value)
        blocked = {
            "no stable video": (lambda c: c.iram.__setitem__(ocm_patch.STREAM_STABLE, 0),
                                lambda c: c.iram.__setitem__(ocm_patch.STREAM_STABLE, 1)),
            "command mode": (set_x(0xC034, 1), set_x(0xC034, 0)),
            "host in reset": (set_x(0xC004, 0), set_x(0xC004, 1)),
            "payload FIFO busy": (set_x(0xC074, 0x01), set_x(0xC074, 0x05)),
            "command FIFO busy": (set_x(0xC074, 0x04), set_x(0xC074, 0x05)),
            "switched off": (set_x(ocm_patch.ENABLE, ocm_patch.BL_OFF), set_x(ocm_patch.ENABLE, 0)),
        }
        for name, (block, unblock) in blocked.items():
            with self.subTest(name):
                cpu, _ = self.ready()
                self.request(cpu, 200_000)
                block(cpu)
                self.assertEqual(self.run_pass(cpu), [])
                self.assertEqual(cpu.xdata[ocm_patch.BL_CONTROL] & 1, 1)   # still pending
                unblock(cpu)
                self.assertEqual(self.run_pass(cpu), [ocm_patch.brightness_table()[200_000 >> 9]])

    def test_waits_while_the_ec_may_be_using_the_panel(self):
        for state_value in (0xA1, 0xA2, 0xA3):
            with self.subTest(state=hex(state_value)):
                cpu, _ = self.ready()
                self.request(cpu, 200_000)
                cpu.xdata[ocm_patch.STATE] = state_value
                if state_value == 0xA2:
                    cpu.xdata[0xC034] = 1                          # EC still in command mode
                cpu.xdata[ocm_patch.DEADLINE] = 200                # not expired
                self.assertEqual(self.run_pass(cpu), [])
                self.assertEqual(cpu.xdata[ocm_patch.STATE], state_value)
                self.assertEqual(cpu.xdata[ocm_patch.BL_CONTROL] & 1, 1)
        cpu, _ = self.ready()
        self.request(cpu, 200_000)
        cpu.xdata[ocm_patch.STATE] = 0xA4                          # cooldown: allowed
        cpu.xdata[ocm_patch.DEADLINE] = 200
        self.assertEqual(len(self.run_pass(cpu)), 1)

    def test_update_that_arrives_mid_send_is_not_lost(self):
        cpu, _ = self.ready()
        self.request(cpu, 100_000)
        test, fired = self, []

        class Racing(type(cpu.xdata)):
            def __getitem__(self, a):
                value = super().__getitem__(a)
                if a == ocm_patch.BL_LEVEL + 3 and not fired:     # last byte of the level read
                    fired.append(1)
                    test.request(self_cpu, 400_000)
                return value
        self_cpu = cpu
        cpu.xdata.__class__ = Racing
        table = ocm_patch.brightness_table()
        self.assertEqual(self.run_pass(cpu), [table[100_000 >> 9]])
        self.assertTrue(fired)
        self.assertEqual(self.run_pass(cpu), [table[400_000 >> 9]])

    def restart_codes(self, cpu):
        """(code, level or None) for every DCS command in a restart."""
        out, payload = [], []
        for _, register, value in self.registers(cpu.xdata.log):
            if register & 0xFF == 0x70:
                payload.append(value)
            elif register & 0xFF == 0x6C:
                data = b"".join(v.to_bytes(4, "little") for v in payload)
                out.append((data[0] if payload else value >> 8 & 0xFF, data[1:3] if payload else b""))
                payload = []
        return out

    def test_restart_sends_the_level_just_before_display_on(self):
        cpu, _ = self.machine(instructions_per_tick=400)
        self.request(cpu, 150_000)
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        codes = self.restart_codes(cpu)
        level = ocm_patch.brightness_table()[150_000 >> 9]
        self.assertEqual(codes[-2:], [(0x51, level.to_bytes(2, "big")), (0x29, b"")])
        writes = [(r & 0xFF, v) for _, r, v in self.registers(cpu.xdata.log)]
        video = len(writes) - 1 - next(i for i, w in enumerate(reversed(writes[:-2])) if w == (0x34, 0)) - 2
        self.assertLess(video, writes.index((0x6C, 0x2905)))       # after video restarts
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 1)

    def test_restart_without_a_level_is_exactly_fix_v1(self):
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.call(self.labels["restart"], 40_000_000)
        ours = [(r, v) for _, r, v in self.registers(cpu.xdata.log) if r & 0xFF in (0x04, 0x34, 0x6C, 0x70)]
        v1 = FastPanelRestart("test_needs_panel_restart")
        FastPanelRestart.setUpClass()
        other, _ = v1.machine(instructions_per_tick=400)
        other.call(FastPanelRestart.labels["restart"], 40_000_000)
        theirs = [(r, v) for _, r, v in self.registers(other.xdata.log) if r & 0xFF in (0x04, 0x34, 0x6C, 0x70)]
        self.assertEqual(ours, theirs)

    def test_stack_with_a_brightness_update(self):
        cpu, state = self.ready()
        self.request(cpu, 300_000)
        self.assertEqual(len(self.run_pass(cpu)), 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 6)
        cpu, state = self.machine(instructions_per_tick=400)
        self.request(cpu, 300_000)
        cpu.call(self.labels["restart"], 40_000_000)
        self.assertLessEqual(state["max_sp"], 0xEF + 4)

    def init(self, advertise):
        image = ocm_patch.build(self.stock, panel_restart=True, fast_restart=True,
                                native_brightness=True, advertise_oled=advertise)
        data = bytes(image.data)
        self.assertEqual(data[ocm_patch.INIT_CALL], 0x12)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)                   # unknown RAM at power-up
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        return cpu

    def test_start_up_clears_levels_and_only_advertises_when_asked(self):
        for advertise in (False, True):
            with self.subTest(advertise=advertise):
                cpu = self.init(advertise)
                self.assertEqual(bytes(cpu.xdata[0x1320:0x132F]), bytes(15))
                self.assertEqual(cpu.xdata[0x132F], 0xA5)           # panel-enable register untouched
                self.assertEqual(cpu.xdata[0x131F], 0xA5)
                self.assertEqual(cpu.xdata[ocm_patch.SINK_CAP], 0x13 if advertise else 0xA5)
                self.assertEqual(cpu.xdata[0x5010], 0xFF)           # the stock routine still ran
                # Galileo's zones 2 and 3 (0x300-0x33F); everything else on the page untouched
                self.assertEqual([cpu.xdata[a] for a in (0x3190, 0x3194, 0x3198, 0x319C)], [0x18, 0, 0x19, 0])
                changed = {a for a in range(0x3100, 0x3200) if cpu.xdata[a] != 0xA5}
                self.assertEqual(changed, {0x3190, 0x3194, 0x3198, 0x319C})

    def test_advertising_comes_before_waiting_for_the_ec(self):
        # 0x2046 is the loop that waits for the EC's table (HPD rises after it)
        self.assertLess(ocm_patch.INIT_CALL, 0x2046)
        self.assertEqual(self.stock[0x2046:0x2049], b"\x90\x0a\x3c")

    def test_option_dependencies(self):
        for options in ({"native_brightness": True}, {"panel_restart": True, "advertise_oled": True}):
            with self.subTest(options), self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, **options)

    # The inherited table tests describe restarts without a level record.
    def test_table_is_the_proven_sequence_with_display_on_moved(self):
        plain = ocm_patch.restart_records(True)
        records = ocm_patch.restart_records(True, True)
        self.assertEqual([r for r in records if r[0] != ocm_patch.BL_RECORD], plain)
        self.assertEqual(records[-2:], [(ocm_patch.BL_RECORD, 0), ocm_patch.DISPLAY_ON])


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class RawBrightness(NativeBrightness):
    """--brightness-raw (E35): 0x5A00hhll in DPCD 0x320 sends level hhll as-is.
    Only its own tests run here (the inherited ones are switched off below)."""

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, raw=True)
        cls.data = image.finish()

    def test_raw_levels_go_straight_to_the_panel(self):
        for level in (0x0280, 0x0900, 0x0940, 0x09C0, 0x0A00, 0x0A05, 0x1FFF):
            with self.subTest(level=hex(level)):
                cpu, _ = self.ready()
                self.request(cpu, ocm_patch.RAW_MARK << 24 | level)
                self.assertEqual(self.run_pass(cpu), [level])
                self.assertEqual(self.run_pass(cpu), [])         # sent once only

    def test_raw_keeps_13_bits(self):
        cpu, _ = self.ready()
        self.request(cpu, ocm_patch.RAW_MARK << 24 | 0xFFFF)
        self.assertEqual(self.run_pass(cpu), [0x1FFF])

    def test_driver_levels_still_use_the_table(self):
        table = ocm_patch.brightness_table()
        for millinits in (1000, 150_000, 496_000, 0x1000000, 0x5B000A00):
            with self.subTest(millinits=millinits):
                cpu, _ = self.ready()
                self.request(cpu, millinits)
                self.assertEqual(self.run_pass(cpu), [table[min(millinits >> 9, len(table) - 1)]])

    def test_without_the_option_raw_values_clamp(self):
        image = ocm_patch.Image(self.stock)
        plain = ocm_patch.patch_panel_restart(image, True, True)
        saved = type(self).labels, type(self).data
        type(self).labels, type(self).data = plain, image.finish()
        try:
            cpu, _ = self.ready()
            self.request(cpu, ocm_patch.RAW_MARK << 24 | 0x0A00)
            self.assertEqual(self.run_pass(cpu), [ocm_patch.brightness_table()[-1]])
        finally:
            type(self).labels, type(self).data = saved

    def test_needs_native_brightness(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, brightness_raw=True)


for _name in dir(NativeBrightness):
    if _name.startswith("test") and _name not in RawBrightness.__dict__:
        setattr(RawBrightness, _name, None)


class FollowPanelEnable(NativeBrightness):
    """Every earlier test again with --follow-panel-enable, plus replays of
    the Deck's own timing (watch-20261129-220211.log)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    RESTART_TICKS = 252

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.e2 = (cls.data, cls.labels)
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True)
        cls.data = image.finish()

    def machine(self, *args, **kwargs):
        cpu, state = super().machine(*args, **kwargs)
        cpu.xdata[ocm_patch.PANEL_ENABLE] = 1               # what start-up sets
        cpu.xdata.log.clear()
        return cpu, state

    def replay(self, events, end_ms, firmware=None):
        """Run the main loop through timed events. A restart blocks the loop for
        RESTART_TICKS, as on the Deck: the driver's register writes still land
        during it, but the firmware only sees "video stable" afterwards.
        Returns restarts as (start ms, end ms, reason)."""
        saved = self.data, self.labels
        if firmware:
            self.data, self.labels = firmware
        try:
            cpu, state = self.machine()
            cpu.on_instruction = None
            cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
            restarts, stable, queue = [], [], sorted(events, key=lambda e: e[0])

            def apply_until(ticks):
                while queue and queue[0][0] / 1.13 <= ticks:
                    ms, kind = queue.pop(0)
                    if kind == "stable":
                        stable.append(ms)
                    elif kind in ("video-stop", "video-start"):    # the stock "stream stable" flag
                        cpu.iram[ocm_patch.STREAM_STABLE] = int(kind == "video-start")
                    else:
                        address, value = {"on": (ocm_patch.PANEL_ENABLE, 1), "off": (ocm_patch.PANEL_ENABLE, 0),
                                          "ec-start": (0xC034, 1), "ec-end": (0xC034, 0)}[kind]
                        cpu.xdata[address] = value

            def restart(c):
                c.xdata[ocm_patch.ASLEEP] = 0        # what rs_go does (unused before --wake-after-sleep)
                c.xdata[0xC034] = 0                  # what rs_end does: video mode
                c.xdata[ocm_patch.HOLD] = 0          # what a held restart does (unused before E10)
                c.xdata[0xC004] = 1                  # rs_end: host running
                begin = state["ticks"]
                state["ticks"] += self.RESTART_TICKS
                apply_until(state["ticks"])
                restarts.append((begin * 1.13, state["ticks"] * 1.13, c.xdata[ocm_patch.REASON]))
                # the real restart folds its ticks into the counter as it waits
                count = c.xdata[ocm_patch.TICK_COUNTER] | c.xdata[ocm_patch.TICK_COUNTER + 1] << 8
                count = (count + self.RESTART_TICKS) & 0xFFFF
                c.xdata[ocm_patch.TICK_COUNTER], c.xdata[ocm_patch.TICK_COUNTER + 1] = count & 0xFF, count >> 8
                c.iram[ocm_patch.TICK_RAW] = c.iram[ocm_patch.TICK_SEEN] = state["ticks"] & 0xFF
            cpu.hooks[self.labels["restart"]] = restart

            def one_tick(c):          # wait_tick: time passes, events still happen
                state["ticks"] += 1
                apply_until(state["ticks"])
                c.iram[ocm_patch.TICK_RAW] = state["ticks"] & 0xFF
            cpu.hooks[self.labels["wait_tick"]] = one_tick
            self.cpu = cpu
            while state["ticks"] * 1.13 < end_ms:
                state["ticks"] += 1
                apply_until(state["ticks"])
                cpu.iram[ocm_patch.TICK_RAW] = state["ticks"] & 0xFF
                while stable:
                    stable.pop()
                    cpu.call(self.labels["vs_hook"], 10_000)
                cpu.call(self.labels["loop_hook"], 100_000)
            self.final_state = cpu.xdata[ocm_patch.STATE]
            return restarts
        finally:
            self.data, self.labels = saved

    @staticmethod
    def desktop_switch(second_stable):
        # ms from the recording's 29.6 s; the first "stable" is when A1 was seen
        return [(131, "off"), (1443, "on"), (1493, "off"), (1535, "stable"), (1985, "on"),
                (second_stable, "stable")]

    def test_recorded_desktop_switch_fails_on_e2_and_recovers_now(self):
        # 252 ticks: normal restart. 292: level and display-on both wait 20
        # ticks for FIFOs that can't empty without video. 340: margin.
        failed_on_e2 = 0
        for ticks in (252, 292, 340):
            self.RESTART_TICKS = ticks
            for second in range(2050, 2901, 50):
                with self.subTest(restart_ticks=ticks, second_stable=second):
                    events = self.desktop_switch(second)
                    old = self.replay(events, 6000, self.e2)
                    self.assertLess(old[0][0], 1985)         # E2 always restarts for the dead video
                    cooldown_ends = old[0][1] + ocm_patch.COOLDOWN_MS * 1.13
                    if second < cooldown_ends - 5:
                        self.assertEqual(len(old), 1)        # E2 ignores the second video: black
                        failed_on_e2 += 1
                    elif second > cooldown_ends + 5:
                        self.assertEqual(len(old), 2)        # after its cooldown E2 does recover
                    ours = self.replay(events, 6000)
                    self.assertEqual(len(ours), 1)           # exactly one, for the second video
                    start, _, reason = ours[0]               # (2050-2604 ms is what the recording allows)
                    self.assertGreaterEqual(start, second + 100)
                    self.assertEqual((reason, self.final_state), (1, 0))
        self.assertGreater(failed_on_e2, 25)                 # the replay really reproduces the fault

    def test_video_later_than_the_fallback_still_gets_its_own_restart(self):
        # Later than anything recorded: before, during and after the fallback restart.
        fallback = 1985 + ocm_patch.FOLLOW_MS * 1.13
        for ticks in (252, 340):
            self.RESTART_TICKS = ticks
            for second in range(int(fallback) - 60, int(fallback) + 1500, 40):
                with self.subTest(restart_ticks=ticks, second_stable=second):
                    ours = self.replay(self.desktop_switch(second), 9000)
                    self.assertGreaterEqual(ours[-1][0], second)
                    self.assertLessEqual(len(ours), 2)       # no loop
                    self.assertEqual(self.final_state, 0)

    def test_a_restart_that_causes_video_stable_cannot_loop(self):
        # Worst case: every restart makes the bridge report "video stable" again.
        for events in ([(100, "stable")], [(100, "off"), (700, "stable"), (760, "on")]):
            first = self.replay(events, 12_000)
            echoes = [(end + 20, "stable") for _, end, _ in first]
            second = self.replay(events + echoes, 12_000)
            echoes = [(end + 20, "stable") for _, end, _ in second]
            final = self.replay(events + echoes, 12_000)
            self.assertLessEqual(len(final), 2)
            self.assertEqual(self.final_state, 0)

    def test_ordinary_switch_is_as_quick_as_before(self):
        for gap in (50, 100, 300):                           # panel enabled before "stable"
            events = [(100, "off"), (700, "on"), (700 + gap, "stable")]
            old, ours = self.replay(events, 4000, self.e2), self.replay(events, 4000)
            self.assertEqual(len(ours), 1)
            self.assertAlmostEqual(ours[0][0], old[0][0], delta=3)

    def test_enable_after_stable_still_restarts_once(self):
        ours = self.replay([(100, "off"), (700, "stable"), (760, "on")], 5000)
        self.assertEqual([r[2] for r in ours], [3])          # fallback, about 1.1 s after "on"
        self.assertTrue(760 + 1100 <= ours[0][0] <= 760 + 1160)
        self.assertEqual(self.final_state, 0)

    def test_off_during_a_restart_or_cooldown_gets_another_restart(self):
        for off in (250, 400, 500, 700, 950):                # restart runs about 213-498 ms, then cooldown
            with self.subTest(off=off):
                events = [(100, "stable"), (off, "off"), (off + 500, "on"), (off + 600, "stable")]
                ours = self.replay(events, 6000)
                self.assertEqual(len(ours), 2)
                self.assertGreater(ours[-1][0], off + 600)
                self.assertEqual(self.final_state, 0)

    def test_repeated_off_and_on_ends_with_a_good_restart(self):
        events, t = [], 100
        for _ in range(6):
            events += [(t, "off"), (t + 450, "on"), (t + 540, "stable")]
            t += 620
        ours = self.replay(events, t + 4000)
        last_stable = max(ms for ms, kind in events if kind == "stable")
        self.assertGreater(ours[-1][0], last_stable)
        for begin, end, _ in ours[-1:]:
            self.assertFalse([e for e in events if e[1] == "off" and begin <= e[0] <= end])
        self.assertEqual(self.final_state, 0)

    def test_never_starts_a_restart_while_the_panel_is_off(self):
        ours = self.replay([(100, "off"), (200, "stable"), (900, "stable")], 20_000)
        self.assertEqual(ours, [])
        self.assertEqual(self.final_state, 0xA5)             # still waiting
        ours = self.replay([(100, "off"), (200, "stable"), (15_000, "on"), (15_100, "stable")], 18_000)
        self.assertEqual(len(ours), 1)
        self.assertGreater(ours[0][0], 15_100)

    def test_restart_never_triggers_itself(self):
        ours = self.replay([(100, "stable")], 30_000)
        self.assertEqual(len(ours), 1)
        self.assertEqual(self.final_state, 0)

    def test_boot_without_the_driver_signal_is_unchanged(self):
        events = [(100, "stable"), (130, "ec-start"), (220, "ec-end")]
        old, ours = self.replay(events, 4000, self.e2), self.replay(events, 4000)
        self.assertEqual(len(ours), 1)
        self.assertEqual(ours[0][2], 2)                      # after the EC's own init
        self.assertAlmostEqual(ours[0][0], old[0][0], delta=3)

    def test_wake_with_the_panel_off_waits_for_the_ec_and_the_driver(self):
        # the driver has the panel off while the EC sets it up
        events = [(50, "off"), (100, "stable"), (130, "ec-start"), (220, "ec-end"), (900, "on")]
        ours = self.replay(events, 5000)
        self.assertEqual(len(ours), 1)
        self.assertGreater(ours[0][0], 900)
        self.assertEqual(self.final_state, 0)

    def test_start_up_sets_panel_enable_only_with_the_option(self):
        for follow in (False, True):
            image = ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                    advertise_oled=True, follow_panel_enable=follow)
            data = bytes(image.data)
            cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
            cpu.sfr[0x81] = 0xEF
            cpu.xdata = bytearray(b"\xa5" * 0x10000)
            cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
            self.assertEqual(cpu.xdata[ocm_patch.PANEL_ENABLE], 1 if follow else 0xA5)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, native_brightness=True, follow_panel_enable=True)


class BrightnessCurve(unittest.TestCase):
    """KWin 6.7.3's EDR sums against a panel whose light follows level ** G."""

    @staticmethod
    def white_change(table, slider, panel_gamma):
        """How much normal white changes when EDR is fully on (1.0 = none)."""
        def light(b):
            return table[min(int(1000 + 495_000 * b) >> 9, len(table) - 1)] ** panel_gamma
        headroom = min(1.04 / (0.04 + slider), 3.0)
        raised = min((0.04 + slider) * headroom - 0.04, 1.0)
        return light(raised) / light(slider) / headroom

    def test_bounded_rising_and_reaches_both_limits(self):
        for gamma in (None, 1.0, 1.8, 2.2, 3.0):
            table = ocm_patch.brightness_table(gamma)
            self.assertEqual(len(table), ocm_patch.BL_TABLE_ENTRIES)
            self.assertEqual(table, sorted(table))
            self.assertEqual(max(table), 0x900)
            self.assertGreaterEqual(min(table), 0x280)
            # the floor is reached unless the curve never goes that low (3.0: 0x30A)
            self.assertEqual(min(table) == 0x280, gamma is None or self.unlimited(0, gamma) <= 0x280)
            self.assertEqual(table[496_000 >> 9], 0x900)

    def test_test_levels_only_above_the_driver_range(self):
        for gamma in (None, 2.2):
            plain = ocm_patch.brightness_table(gamma)
            test = ocm_patch.brightness_table(gamma, test_levels=True)
            last_driver = ocm_patch.MAX_NITS * 1000 >> 9
            self.assertEqual(test[:last_driver + 1], plain[:last_driver + 1])   # everyday brightness unchanged
            for entry, level, _ in ocm_patch.TEST_LEVELS:
                self.assertEqual(test[ocm_patch.test_level_millinits(entry) >> 9], level)
                self.assertGreater(ocm_patch.test_level_millinits(entry), ocm_patch.MAX_NITS * 1000)
            self.assertTrue(all(v <= ocm_patch.DBV_PANEL_MAX or v == ocm_patch.R03_LEVEL for v in test))
            self.assertEqual(test[-1], 0x900)                                   # clamped values land on 0x0900

    @staticmethod
    def unlimited(slider, gamma):
        """The level the curve would use without the 0x280 floor."""
        return 0x900 * ((0.04 + slider) / 1.04) ** (1 / gamma)

    def test_matching_curve_keeps_white_steady(self):
        for gamma in (1.8, 2.2):
            table = ocm_patch.brightness_table(gamma)
            # where the floor keeps the panel brighter than the curve asks, it can't match
            checked = [p for p in range(5, 101, 5) if self.unlimited(p / 100, gamma) >= 0x280]
            self.assertEqual(checked[0], 5 if gamma == 2.2 else 10)
            for percent in checked:
                with self.subTest(gamma=gamma, slider=percent):
                    self.assertAlmostEqual(self.white_change(table, percent / 100, gamma), 1.0, delta=0.02)

    def test_v2_line_makes_white_brighter_on_a_gamma_panel(self):
        # what the user saw at 40%; a panel with linear light would go dimmer
        line = ocm_patch.brightness_table()
        self.assertGreater(self.white_change(line, 0.4, 2.2), 1.4)
        self.assertLess(self.white_change(line, 0.4, 1.0), 0.8)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class GammaBrightnessImage(unittest.TestCase):
    OPTIONS = dict(version_build=0xE4, panel_restart=True, fast_restart=True, native_brightness=True,
                   advertise_oled=True, follow_panel_enable=True)

    def setUp(self):
        with open(STOCK, "rb") as f:
            self.stock = f.read()

    def test_only_the_table_differs_from_the_line(self):
        line = bytes(ocm_patch.build(self.stock, **self.OPTIONS).data)
        curve = bytes(ocm_patch.build(self.stock, brightness_gamma=2.2, **self.OPTIONS).data)
        as_bytes = lambda table: b"".join(v.to_bytes(2, "big") for v in table)
        at = line.index(as_bytes(ocm_patch.brightness_table()))
        size = 2 * ocm_patch.BL_TABLE_ENTRIES
        self.assertEqual(curve[at:at + size], as_bytes(ocm_patch.brightness_table(2.2)))
        outside = [i for i in range(len(line)) if line[i] != curve[i] and not at <= i < at + size]
        self.assertTrue(all(i >= ocm_patch.CRC_OFFSET for i in outside))

    def test_option_limits(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, brightness_gamma=2.2)
        for gamma in (0.5, 3.5):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, brightness_gamma=gamma, **self.OPTIONS)

    def test_test_levels_need_native_brightness(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, brightness_test_levels=True)

    def test_brightness_max_line(self):
        table = ocm_patch.brightness_table(top=0x0A00)
        self.assertEqual((table[0], table[-1]), (0x280, 0x0A00))
        self.assertEqual(table, sorted(table))
        self.assertEqual(ocm_patch.brightness_table(top=ocm_patch.DBV_MAX), ocm_patch.brightness_table())
        for top in (0x8FF, ocm_patch.DBV_HBM1_SAFE + 1, 0x0FFF):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.brightness_table(top=top)
        with self.assertRaisesRegex(ocm_patch.PatchError, "needs --hbm1"):      # 53 61 caps the panel at 0x0A00
            ocm_patch.build(self.stock, brightness_max=0x0A01, **self.OPTIONS)

    def test_brightness_min_line(self):
        table = ocm_patch.brightness_table(top=0x09E8, bottom=0x0005)
        self.assertEqual((table[0], table[-1]), (0x0005, 0x09E8))
        self.assertEqual(table, sorted(table))
        self.assertEqual(ocm_patch.brightness_table(), ocm_patch.brightness_table(bottom=ocm_patch.DBV_MIN))
        for bad in (0, ocm_patch.DBV_MIN + 1):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.brightness_table(bottom=bad)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, brightness_min=5)                 # needs --native-brightness

    def test_brightness_max_changes_only_the_table(self):
        plain = bytes(ocm_patch.build(self.stock, **self.OPTIONS).data)
        high = bytes(ocm_patch.build(self.stock, brightness_max=0x0A00, **self.OPTIONS).data)
        as_bytes = lambda table: b"".join(v.to_bytes(2, "big") for v in table)
        at = plain.index(as_bytes(ocm_patch.brightness_table()))
        size = 2 * ocm_patch.BL_TABLE_ENTRIES
        self.assertEqual(high[at:at + size], as_bytes(ocm_patch.brightness_table(top=0x0A00)))
        outside = [i for i in range(len(plain)) if plain[i] != high[i] and not at <= i < at + size]
        self.assertTrue(all(i >= ocm_patch.CRC_OFFSET for i in outside))
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, brightness_max=0x0A00)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, brightness_max=0x0B00, **self.OPTIONS)

    def test_test_levels_change_only_the_top_of_the_table(self):
        plain = ocm_patch.build(self.stock, **self.OPTIONS).data
        test = ocm_patch.build(self.stock, brightness_test_levels=True, **self.OPTIONS).data
        first = min(e for e, _, _ in ocm_patch.TEST_LEVELS)
        table = bytes(plain).find(bytes(v for x in ocm_patch.brightness_table()[:64] for v in (x >> 8, x & 0xFF)))
        self.assertGreater(table, 0)
        changed = [i for i in range(len(plain)) if plain[i] != test[i]]
        self.assertTrue(changed)
        self.assertTrue(all(table + 2 * first <= i < table + 2 * ocm_patch.BL_TABLE_ENTRIES
                            or i >= ocm_patch.CRC_OFFSET for i in changed))


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class ElvssOffset(unittest.TestCase):
    """--elvss-offset (E40): the wake's 51 09 00 00 00 00 carries the offset as its fifth byte, nothing else changes."""

    def setUp(self):
        with open(STOCK, "rb") as f:
            self.stock = f.read()

    def test_the_wake_51_carries_it(self):
        plain = ocm_patch.restart_records(True, True, ocm_patch.HBM1)
        records = ocm_patch.restart_records(True, True, ocm_patch.HBM1, 0x8B)
        at = plain.index(ocm_patch.WAKE_51[0])
        self.assertEqual(records[at + 1], (ocm_patch.GEN_PLD_DATA, 0x8B00))
        self.assertEqual([i for i, (a, b) in enumerate(zip(plain, records)) if a != b], [at + 1])
        self.assertIn((ocm_patch.GEN_PLD_DATA, 0x8B00), ocm_patch.wake_records(True, True, True, True, ocm_patch.HBM1, 0x8B))

    def test_only_the_small_offsets(self):
        for bad in (0x83, 0x8D, 0x8F, 0xC4, 0xC8, 0x00):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.restart_records(True, True, ocm_patch.HBM1, bad)
        with self.assertRaisesRegex(ocm_patch.PatchError, "needs --hbm1"):
            ocm_patch.build(self.stock, **dict(bridge.V36_OPTIONS, elvss_offset=0x8B))

    def test_e40_is_fix_v37_plus_the_offset(self):
        v37 = ocm_patch.build(self.stock, **bridge.V37_OPTIONS).finish()
        same = ocm_patch.build(self.stock, **dict(bridge.V37_OPTIONS, elvss_offset=0x8B)).finish()
        changed = [i for i in range(len(v37)) if v37[i] != same[i] and i < ocm_patch.CRC_OFFSET]
        self.assertEqual(len(changed), 3)                    # one byte in each of the three wake tables
        self.assertTrue(all(same[i] == 0x8B and v37[i] == 0 for i in changed))
        e40 = ocm_patch.build(self.stock, **bridge.E40_OPTIONS).finish()
        self.assertEqual(e40.count(bytes([0x70, 0x51, 0x09, 0, 0, 0x70, 0, 0x8B, 0, 0])), 3)
        self.assertEqual(bridge.check_image(e40), [])


class SleepOnPanelOff(FollowPanelEnable):
    """Every --follow-panel-enable test again with early sleep, plus its own."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True)
        cls.data = image.finish()

    def machine(self, *args, **kwargs):
        cpu, state = super().machine(*args, **kwargs)
        cpu.iram[ocm_patch.STREAM_STABLE] = 1
        cpu.xdata.log.clear()
        return cpu, state

    def commands(self):
        """(tick, DCS command) for every short write sent outside a restart."""
        return [(ticks, value >> 8 & 0xFF) for ticks, register, value in self.registers(self.cpu.xdata.log)
                if register & 0xFF == 0x6C and value & 0xFF == 0x05]

    def test_idle_off_sleeps_the_panel_then_the_next_video_restarts_it(self):
        restarts = self.replay([(100, "off"), (600, "on"), (700, "stable")], 4000)
        sent = self.commands()
        self.assertEqual([c for _, c in sent], [0x28, 0x10])
        (t_off, _), (t_sleep, _) = sent
        self.assertLess(t_off * 1.13, 100 + 10)                  # within a few ms of the signal
        self.assertGreaterEqual(t_sleep - t_off, ocm_patch.DISPLAY_OFF_TICKS)
        self.assertLess(t_sleep * 1.13, 100 + 100)               # inside the 0.1-0.15 s window
        self.assertEqual((self.cpu.xdata[ocm_patch.SLEEP_COUNT], self.cpu.xdata[ocm_patch.SLEEP_RESULT]), (1, 1))
        self.assertEqual(len(restarts), 1)
        self.assertGreater(restarts[0][0], 700)
        self.assertEqual(self.final_state, 0)

    def test_recorded_desktop_switch_sleeps_once(self):
        restarts = self.replay(self.desktop_switch(2300), 6000)
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])    # only for the first "off"
        self.assertEqual(len(restarts), 1)
        self.assertGreaterEqual(restarts[0][0], 2300 + 100)

    def test_cooldown_off_also_sleeps(self):
        restarts = self.replay([(100, "stable"), (700, "off"), (1300, "on"), (1400, "stable")], 6000)
        first_end = restarts[0][1]
        self.assertTrue(first_end < 700 < first_end + ocm_patch.COOLDOWN_MS * 1.13)   # "off" is in A4
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
        self.assertEqual(len(restarts), 2)

    def test_never_while_the_ec_may_be_busy(self):
        for events in ([(100, "stable"), (150, "off")],                          # A1
                       [(100, "stable"), (130, "ec-start"), (180, "off")],       # A2
                       [(100, "stable"), (130, "ec-start"), (220, "ec-end"), (250, "off")]):  # A3
            with self.subTest(events=events):
                self.replay(events, 3000)
                self.assertEqual(self.commands(), [])

    def test_fix_off_behaves_exactly_like_v2(self):
        events = [(100, "off"), (600, "on"), (700, "stable"), (1500, "off"), (2100, "on")]
        original = FollowPanelEnable.machine

        def disabled(test, *a, **k):
            cpu, state = original(test, *a, **k)
            cpu.xdata[ocm_patch.ENABLE] = ocm_patch.DISABLED
            return cpu, state
        FollowPanelEnable.machine = disabled
        try:
            ours = self.replay(events, 5000)
            ours_state, ours_sent = self.final_state, self.commands()
            follow = FollowPanelEnable("test_restart_never_triggers_itself")
            FollowPanelEnable.setUpClass()
            v2 = follow.replay(events, 5000)
        finally:
            FollowPanelEnable.machine = original
        self.assertEqual(ours_sent, [])
        self.assertEqual((len(ours), ours_state), (len(v2), follow.final_state))

    def test_each_failed_check_sends_nothing_and_says_why(self):
        cases = {0x81: lambda c: c.xdata.__setitem__(0xC034, 1),
                 0x82: lambda c: c.xdata.__setitem__(0xC004, 0),
                 0x83: lambda c: c.iram.__setitem__(ocm_patch.STREAM_STABLE, 0),
                 0x84: lambda c: c.xdata.__setitem__(0xC074, 0x01)}
        for result, block in cases.items():
            with self.subTest(result=hex(result)):
                cpu, state = self.machine(instructions_per_tick=400)
                block(cpu)
                cpu.xdata[ocm_patch.PANEL_ENABLE] = 0
                cpu.xdata.log.clear()
                cpu.call(self.labels["panel_sleep"], 2_000_000)
                self.assertEqual(cpu.xdata[ocm_patch.SLEEP_RESULT], result)
                self.assertEqual(cpu.xdata[ocm_patch.SLEEP_COUNT], 0)
                sent = [v for _, r, v in self.registers(cpu.xdata.log) if r & 0xFF == 0x6C]
                self.assertEqual(sent, [])

    def test_queue_that_stops_emptying_after_display_off_stops_there(self):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.xdata[ocm_patch.PANEL_ENABLE] = 0
        cpu.xdata.log.clear()

        class Stuck(type(cpu.xdata)):
            sent = False

            def __setitem__(self, address, value):
                super().__setitem__(address, value)
                if address == 0xC06D and value == 0x28:
                    type(self).sent = True
                    bytearray.__setitem__(self, 0xC074, 0x00)

            def __getitem__(self, address):
                return 0x00 if address == 0xC074 and type(self).sent else super().__getitem__(address)
        cpu.xdata.__class__ = Stuck
        cpu.call(self.labels["panel_sleep"], 5_000_000)
        sent = [v >> 8 & 0xFF for _, r, v in self.registers(cpu.xdata.log) if r & 0xFF == 0x6C]
        self.assertEqual((sent, cpu.xdata[ocm_patch.SLEEP_RESULT]), ([0x28], 0x85))

    def test_stack_while_sleeping(self):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.xdata[ocm_patch.PANEL_ENABLE] = 0
        cpu.call(self.labels["loop_hook"], 5_000_000)
        self.assertEqual(cpu.xdata[ocm_patch.SLEEP_RESULT], 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 6)

    def test_start_up_clears_the_counters_and_v2_is_unchanged(self):
        options = dict(panel_restart=True, fast_restart=True, native_brightness=True,
                       advertise_oled=True, follow_panel_enable=True)
        data = bytes(ocm_patch.build(self.stock, sleep_on_panel_off=True, **options).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual((cpu.xdata[ocm_patch.SLEEP_COUNT], cpu.xdata[ocm_patch.SLEEP_RESULT]), (0, 0))
        self.assertEqual(cpu.xdata[0x1332], 0xA5)
        v2 = bytes(ocm_patch.build(self.stock, version_build=0xE3, **options).data)
        self.assertEqual(hashlib.sha256(v2).hexdigest(),
                         "0eadeed18b6580e17e10044a25d5e09e54909f96ae6c6e108c170c0505f51998")
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, sleep_on_panel_off=True, panel_restart=True)


class WakeAfterSleep(SleepOnPanelOff):
    """Every early-sleep test again with --wake-after-sleep, plus its own: after
    our own sleep the restart only wakes the panel (order A or B)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True)
        cls.data = image.finish()

    def run_restart(self, asleep, order=0):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.xdata[ocm_patch.ASLEEP], cpu.xdata[ocm_patch.WAKE_ORDER] = asleep, order
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        self.max_sp = state["max_sp"]
        return cpu, [(r & 0xFF, v) for _, r, v in self.registers(cpu.xdata.log)]

    @staticmethod
    def dcs(writes):
        """DCS commands in order: short writes carry it in the header, long
        writes (0x39) in the first payload byte written to 0x70 before."""
        out, payload = [], 0
        for r, v in writes:
            if r == 0x70:
                payload = v
            elif r == 0x6C and v & 0xFF in (0x05, 0x15):
                out.append(v >> 8 & 0xFF)
            elif r == 0x6C and v & 0xFF == 0x39:
                out.append(payload & 0xFF)
        return out

    def counters(self, cpu):
        return [cpu.xdata[a] for a in (ocm_patch.ASLEEP, ocm_patch.WAKES_A, ocm_patch.WAKES_B,
                                       ocm_patch.FULL_RESTARTS)]

    def test_order_a_only_wakes_and_never_resets_the_link(self):
        cpu, writes = self.run_restart(asleep=1, order=0)
        self.assertNotIn(0x28, self.dcs(writes))
        self.assertNotIn(0x10, self.dcs(writes))
        self.assertEqual(self.dcs(writes)[:2], [0x9C, 0x11])            # unlock, then sleep out
        self.assertEqual(self.dcs(writes)[-1], 0x29)
        self.assertEqual([w for w in writes if w[0] == 0x04], [(0x04, 1)])   # only rs_end's: no 0
        self.assertEqual(self.counters(cpu), [0, 1, 0, 0])
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 1)
        self.assertLessEqual(self.max_sp, 0xEF + 4)

    def test_order_b_wakes_with_the_link_reset_as_video_starts(self):
        cpu, writes = self.run_restart(asleep=1, order=1)
        self.assertEqual(self.dcs(writes)[:2], [0x9C, 0x11])
        self.assertNotIn(0x10, self.dcs(writes))
        resets = [i for i, w in enumerate(writes) if w == (0x04, 0)]
        self.assertEqual(len(resets), 1)
        self.assertEqual(writes[resets[0] + 1:resets[0] + 3], [(0x34, 0), (0x04, 1)])
        self.assertEqual(self.counters(cpu), [0, 0, 1, 0])

    def test_wake_b_is_the_full_restart_without_its_first_part(self):
        _, full = self.run_restart(asleep=0)
        _, wake_b = self.run_restart(asleep=1, order=1)
        start = full.index((0x34, 1))
        self.assertEqual(full[start:], wake_b[wake_b.index((0x34, 1)):])
        self.assertEqual(self.dcs(full)[:4], [0x28, 0x10, 0x9C, 0x11])

    def test_awake_panel_gets_v2s_full_restart(self):
        cpu, writes = self.run_restart(asleep=0, order=1)
        self.assertEqual(self.counters(cpu), [0, 0, 0, 1])
        v2 = FollowPanelEnable("test_restart_never_triggers_itself")
        FollowPanelEnable.setUpClass()
        other, _ = v2.machine(instructions_per_tick=400)
        other.call(FollowPanelEnable.labels["restart"], 40_000_000)
        self.assertEqual(writes, [(r & 0xFF, v) for _, r, v in v2.registers(other.xdata.log)])

    def restarts_seen(self, events, end_ms):
        """Replay, noting whether the panel was asleep when each restart began."""
        seen, original = [], self.replay

        hooks = {}
        real_hooks_setitem = None

        def capture(c):
            seen.append(c.xdata[ocm_patch.ASLEEP])
            c.xdata[ocm_patch.ASLEEP] = 0                    # what rs_go does
            hooks["restart"](c)
        # wrap the replay's restart hook once it is installed
        from types import MethodType
        labels = self.labels

        class Hooks(dict):
            def __setitem__(d, key, value):
                if key == labels["restart"]:
                    hooks["restart"] = value
                    value = capture
                super().__setitem__(key, value)
        original_machine = self.machine

        def machine(*a, **k):
            cpu, state = original_machine(*a, **k)
            cpu.hooks = Hooks(cpu.hooks)
            return cpu, state
        self.machine = machine
        try:
            restarts = original(events, end_ms)
        finally:
            del self.machine
        return restarts, seen

    def test_recorded_desktop_switch_is_one_sleep_and_one_wake(self):
        for second in range(2050, 2901, 150):
            with self.subTest(second_stable=second):
                restarts, asleep = self.restarts_seen(self.desktop_switch(second), 6000)
                self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
                self.assertEqual((len(restarts), asleep), (1, [1]))
                (t_sleep, _) = self.commands()[1]
                self.assertGreaterEqual(restarts[0][0] - t_sleep * 1.13, 120)   # sleep in -> out

    def test_the_ecs_own_init_means_awake(self):
        events = [(100, "off"), (600, "on"), (700, "stable"), (730, "ec-start"), (820, "ec-end")]
        restarts, asleep = self.restarts_seen(events, 4000)
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
        self.assertEqual([r[2] for r in restarts], [2])
        self.assertEqual(asleep, [0])                       # full restart after the EC's init

    def test_video_without_an_off_first_is_a_full_restart(self):
        restarts, asleep = self.restarts_seen([(100, "stable")], 3000)
        self.assertEqual((len(restarts), asleep), (1, [0]))

    def test_backup_restart_while_asleep_is_a_wake(self):
        restarts, asleep = self.restarts_seen([(100, "off"), (600, "on")], 4000)
        self.assertEqual([r[2] for r in restarts], [3])
        self.assertEqual(asleep, [1])

    def test_start_up_clears_everything_and_older_builds_are_unchanged(self):
        options = dict(panel_restart=True, fast_restart=True, native_brightness=True,
                       advertise_oled=True, follow_panel_enable=True, sleep_on_panel_off=True)
        data = bytes(ocm_patch.build(self.stock, wake_after_sleep=True, **options).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x1337]), [0] * 7)
        self.assertEqual(cpu.xdata[0x1337], 0xA5)
        for order, value in (("A", 0), ("B", 1)):
            image = bytes(ocm_patch.build(self.stock, wake_after_sleep=True, wake_order=order, **options).data)
            cpu = Cpu(image + b"\xff" * (0x10000 - len(image)))
            cpu.sfr[0x81] = 0xEF
            cpu.xdata = bytearray(b"\xa5" * 0x10000)
            cpu.call(image[ocm_patch.INIT_CALL + 1] << 8 | image[ocm_patch.INIT_CALL + 2], 10_000)
            self.assertEqual(list(cpu.xdata[0x1330:0x1337]), [0, 0, value, 0, 0, 0, 0])
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, wake_order="B", **options)
        e5 = bytes(ocm_patch.build(self.stock, version_build=0xE5, **options).data)
        self.assertEqual(hashlib.sha256(e5).hexdigest()[:8], "b010f464")
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, wake_after_sleep=True, panel_restart=True, fast_restart=True,
                            native_brightness=True, follow_panel_enable=True)


class ProperWake(WakeAfterSleep):
    """--proper-wake: every earlier test again, plus order B from start-up,
    Linux's waits and the safety net that never leaves the panel asleep."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True)
        cls.data = image.finish()

    def replay_with_skips(self, events, end_ms, skips):
        """Replay where restart number i (from 0) is skipped (as rs_skip does:
        nothing sent, panel still asleep) if i is in skips."""
        calls, labels, original_machine = [0], self.labels, self.machine
        hooks = {}

        def capture(c):
            i = calls[0]
            calls[0] += 1
            if i in skips:
                c.xdata[ocm_patch.REASON] |= 0x80
                return
            c.xdata[ocm_patch.ASLEEP] = 0
            hooks["restart"](c)

        class Hooks(dict):
            def __setitem__(d, key, value):
                if key == labels["restart"]:
                    hooks["restart"] = value
                    value = capture
                super().__setitem__(key, value)

        def machine(*a, **k):
            cpu, state = original_machine(*a, **k)
            cpu.hooks = Hooks(cpu.hooks)
            return cpu, state
        self.machine = machine
        try:
            restarts = self.replay(events, end_ms)
        finally:
            del self.machine
        return restarts, calls[0]

    def test_start_up_selects_order_b(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, proper_wake=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x1339]), [0, 0, 1, 0, 0, 0, 0, 0, 0xA5])
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                            advertise_oled=True, follow_panel_enable=True, proper_wake=True, wake_order="B")

    def test_linux_waits(self):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.xdata[ocm_patch.ASLEEP], cpu.xdata[ocm_patch.WAKE_ORDER] = 1, 1
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        writes = self.registers(cpu.xdata.log)
        out = next(i for i, (_, r, v) in enumerate(writes) if r & 0xFF == 0x6C and v == 0x1105)
        self.assertGreaterEqual(writes[out + 1][0] - writes[out][0], ocm_patch.LINUX_SLEEP_OUT_MS)
        self.replay([(100, "off")], 1000)
        (t_off, _), (t_sleep, _) = self.commands()
        self.assertGreaterEqual(t_sleep - t_off, ocm_patch.LINUX_DISPLAY_OFF_TICKS)
        self.assertGreaterEqual((t_sleep - t_off) * 1.13, 50)

    def test_a_skipped_wake_is_retried_until_the_panel_is_awake(self):
        for skips in ({0}, {0, 1}, {0, 1, 2, 3}):
            with self.subTest(skips=skips):
                events = [(100, "off"), (600, "on"), (700, "stable")]
                restarts, calls = self.replay_with_skips(events, 9000, skips)
                self.assertEqual(calls, len(skips) + 1)
                self.assertEqual(self.cpu.xdata[ocm_patch.ASLEEP], 0)
                self.assertEqual(self.cpu.xdata[ocm_patch.RETRY_WAKES], len(skips))
                self.assertEqual(self.cpu.xdata[ocm_patch.REASON], 4)
                self.assertEqual(self.final_state, 0)

    def test_safety_net_waits_while_the_driver_wants_the_panel_off(self):
        restarts, calls = self.replay_with_skips([(100, "off"), (600, "on"), (700, "stable"), (750, "off")],
                                                 6000, {0})
        self.assertEqual(self.cpu.xdata[ocm_patch.ASLEEP], 1)      # off: asleep is right
        self.assertEqual(self.cpu.xdata[ocm_patch.RETRY_WAKES], 0)

    def test_random_timelines_never_end_asleep_while_wanted_on(self):
        import random
        rng = random.Random(7)
        for case in range(60):
            events, now, on = [], 50, True
            for _ in range(rng.randint(1, 6)):
                now += rng.randint(20, 900)
                kind = rng.choice(("off", "on", "stable", "stable"))
                events.append((now, kind))
                on = {"off": False, "on": True}.get(kind, on)
            if not on:
                events.append((now + rng.randint(20, 400), "on"))
            skips = {i for i in range(8) if rng.random() < 0.3}
            with self.subTest(case=case, events=events, skips=skips):
                self.replay_with_skips(events, now + 6000, skips)
                self.assertEqual(self.cpu.xdata[ocm_patch.ASLEEP], 0)


class ValveWake(ProperWake):
    """--valve-wake: every earlier test again, plus the OLED Deck's design:
    command mode while asleep, a PWR_UP-only reset at video start while
    asleep, and a wake with no extra reset."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True)
        cls.data = image.finish()

    def dsi_writes(self, cpu):
        return [(r & 0xFF, v) for _, r, v in self.registers(cpu.xdata.log)]

    def test_video_start_reset_is_light_only_while_asleep(self):
        for site in ocm_patch.VIDEO_EVENT_RESETS:
            self.assertEqual(self.data[site:site + 3],
                             bytes([0x12, self.labels["light_reset"] >> 8, self.labels["light_reset"] & 0xFF]))
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.xdata[ocm_patch.ASLEEP] = 1
        cpu.xdata.log.clear()
        cpu.call(self.labels["light_reset"], 100_000)
        self.assertEqual(self.dsi_writes(cpu), [(0x04, 0), (0x04, 1)])
        self.assertEqual(cpu.xdata[ocm_patch.LIGHT_RESETS], 1)
        for asleep, enable in ((0, 0), (1, ocm_patch.DISABLED)):
            with self.subTest(asleep=asleep, enable=enable):
                cpu, _ = self.machine(instructions_per_tick=400)
                cpu.hooks[0x3DAB] = lambda c: None          # busy delay
                cpu.hooks[0x1BB5] = lambda c: None          # debug print
                cpu.xdata[ocm_patch.ASLEEP], cpu.xdata[ocm_patch.ENABLE] = asleep, enable
                cpu.xdata[0x0149] = 0x00                    # one DSI host
                cpu.xdata.log.clear()
                cpu.call(self.labels["light_reset"], 3_000_000)
                regs = {r for r, _ in self.dsi_writes(cpu)}
                self.assertTrue({0x04, 0xA0, 0x94} <= regs, regs)   # stock dsi_host_reset
                self.assertEqual(cpu.xdata[ocm_patch.LIGHT_RESETS], 0)

    def test_sleep_ends_in_command_mode_120_ms_after_sleep_in(self):
        self.replay([(100, "off")], 1000)
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
        t_sleep = self.commands()[1][0]
        mode = [(tick, r, v) for tick, r, v in self.registers(self.cpu.xdata.log) if r & 0xFF == 0x34]
        self.assertEqual([v for _, _, v in mode], [1])
        self.assertGreaterEqual((mode[0][0] - t_sleep) * 1.13, 120)
        self.assertEqual(self.cpu.xdata[ocm_patch.ASLEEP], 1)

    def test_wake_from_command_mode_has_no_extra_reset(self):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.xdata[ocm_patch.ASLEEP], cpu.xdata[0xC034] = 1, 1
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        writes = self.dsi_writes(cpu)
        self.assertEqual(self.dcs(writes)[:2], [0x9C, 0x11])
        self.assertEqual(self.dcs(writes)[-1], 0x29)
        self.assertNotIn((0x04, 0), writes)
        self.assertEqual(cpu.xdata[0xC034], 0)
        self.assertEqual(cpu.xdata[ocm_patch.WAKES_A], 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 4)
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.xdata[0xC034] = 1                               # awake + command mode: someone else's
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        self.assertEqual(self.dsi_writes(cpu), [])

    def test_the_ecs_own_init_means_awake(self):
        # The EC only inits after the bridge powers up (ASLEEP cleared), so
        # command mode while awake still means the EC.
        restarts, asleep = self.restarts_seen([(100, "stable"), (130, "ec-start"), (220, "ec-end")], 3000)
        self.assertEqual([r[2] for r in restarts], [2])
        self.assertEqual(asleep, [0])

    def test_command_mode_while_asleep_is_not_the_ec(self):
        restarts, asleep = self.restarts_seen([(100, "off"), (600, "on"), (700, "stable")], 4000)
        self.assertEqual([r[2] for r in restarts], [1])
        self.assertEqual(asleep, [1])

    def test_start_up_clears_through_the_light_reset_counter(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_wake=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x133A]), [0] * 9 + [0xA5])
        for bad in (dict(proper_wake=True), dict(wake_order="B"), dict(sleep_on_panel_off=True)):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                advertise_oled=True, follow_panel_enable=True, valve_wake=True, **bad)


class ValveOnly(ValveWake):
    """--valve-only (E9): every earlier test that still applies, plus: the
    light reset at every video start, and none of v2's restarts."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True)
        cls.data = image.finish()

    def assert_awake_restart_sends_nothing(self):
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        self.assertEqual(self.dsi_writes(cpu), [])
        self.assertEqual(cpu.xdata[ocm_patch.FULL_RESTARTS], 1)
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 0)

    # v2's full restart is gone: a restart asked for while awake sends nothing
    def test_awake_panel_gets_v2s_full_restart(self):
        self.assert_awake_restart_sends_nothing()

    def test_restart_writes_exactly_the_proven_sequence(self):
        self.assert_awake_restart_sends_nothing()

    def test_restart_without_a_level_is_exactly_fix_v1(self):
        self.assert_awake_restart_sends_nothing()

    def test_restart_sends_the_level_just_before_display_on(self):
        cpu, _ = self.machine(instructions_per_tick=400)
        self.request(cpu, 150_000)
        cpu.xdata[ocm_patch.ASLEEP] = 1                     # only wakes send anything now
        cpu.xdata.log.clear()
        cpu.call(self.labels["restart"], 40_000_000)
        codes = self.restart_codes(cpu)
        level = ocm_patch.brightness_table()[150_000 >> 9]
        self.assertEqual(codes[-2:], [(0x51, level.to_bytes(2, "big")), (0x29, b"")])

    def test_wake_b_is_the_full_restart_without_its_first_part(self):
        _, wake_b = self.run_restart(asleep=1, order=1)     # table still built, unused (order is A)
        self.assertEqual(self.dcs(wake_b)[:2], [0x9C, 0x11])

    def test_loop_stack_depth_with_a_real_restart(self):
        cpu, state = self.machine()
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.xdata[ocm_patch.ASLEEP] = 1
        self.arm(cpu)
        later = self.SETTLE_MS * ocm_patch.DELAY_SCALE + 1
        cpu.xdata[ocm_patch.TICK_COUNTER], cpu.xdata[ocm_patch.TICK_COUNTER + 1] = later & 0xFF, later >> 8
        cpu.iram[ocm_patch.TICK_SEEN] = cpu.iram[ocm_patch.TICK_RAW]
        cpu.call(self.labels["loop_hook"], 20_000_000)
        self.assertEqual(cpu.xdata[ocm_patch.RESTARTS], 1)
        self.assertLessEqual(state["max_sp"], 0xEF + 6)

    def test_video_start_reset_is_light_only_while_asleep(self):
        # E9: light at every video start, asleep or not; stock only with fix-off
        for asleep in (0, 1):
            cpu, _ = self.machine(instructions_per_tick=400)
            cpu.xdata[ocm_patch.ASLEEP] = asleep
            cpu.xdata.log.clear()
            cpu.call(self.labels["light_reset"], 100_000)
            self.assertEqual(self.dsi_writes(cpu), [(0x04, 0), (0x04, 1)])
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.hooks[0x3DAB] = lambda c: None
        cpu.hooks[0x1BB5] = lambda c: None
        cpu.xdata[ocm_patch.ENABLE] = ocm_patch.DISABLED
        cpu.xdata[0x0149] = 0x00
        cpu.xdata.log.clear()
        cpu.call(self.labels["light_reset"], 3_000_000)
        self.assertTrue({0x04, 0xA0, 0x94} <= {r for r, _ in self.dsi_writes(cpu)})

    def test_ec_start_ups_are_counted_and_get_no_restart(self):
        events = [(100, "stable"), (130, "ec-start"), (220, "ec-end")]
        restarts, asleep = self.restarts_seen(events, 3000)
        self.assertEqual(self.cpu.xdata[ocm_patch.EC_STARTS], 1)
        self.assertEqual(asleep, [0])        # the restart is asked for, and sends nothing (above)

    def test_start_up_clears_through_the_ec_counter(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x133B]), [0] * 10 + [0xA5])
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                            advertise_oled=True, follow_panel_enable=True, valve_only=True, valve_wake=True)


class WakeFixes(ValveOnly):
    """--wake-fixes (E42): every E9 test, plus the review's sleep/wake fixes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   wake_fixes=True)
        cls.data = image.finish()

    def test_never_while_the_ec_may_be_busy(self):
        # E42: A1 now sleeps (below); an off during the EC's init (A2) or its pause (A3)
        # sleeps the panel only once the EC is done and the pause is over
        pause_end = 220 + ocm_patch.POST_EC_MS * 1.13
        for events in ([(100, "stable"), (130, "ec-start"), (180, "off"), (220, "ec-end")],
                       [(100, "stable"), (130, "ec-start"), (220, "ec-end"), (250, "off")]):
            with self.subTest(events=events):
                self.replay(events, 3000)
                sent = self.commands()
                self.assertEqual([c for _, c in sent], [0x28, 0x10])
                self.assertGreaterEqual(sent[0][0] * 1.13, pause_end - 5)

    def test_off_in_the_settle_window_sleeps_and_the_next_video_wakes(self):
        """The review's S1: off 60 ms after "video stable", video stops, on, video back."""
        events = [(100, "stable"), (160, "off"), (400, "video-stop"), (1000, "on"),
                  (1300, "video-start"), (1300, "stable")]
        restarts, asleep = self.restarts_seen(events, 4000)
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
        t_off = self.commands()[0][0] * 1.13
        self.assertTrue(160 <= t_off < 160 + 20)                 # straight away, video still running
        self.assertEqual((self.cpu.xdata[ocm_patch.SLEEP_COUNT], self.cpu.xdata[ocm_patch.SLEEP_RESULT]), (1, 1))
        self.assertEqual(asleep, [1])                            # one restart: a real wake, after video
        self.assertGreater(restarts[0][0], 1300)

    def test_a_skipped_sleep_is_retried_while_off(self):
        """A sleep skipped at the off (FIFO busy, result 0x84) is sent once the FIFO empties."""
        cpu, _ = self.machine()
        cpu.on_instruction = None
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.hooks[self.labels["wait_tick"]] = lambda c: None
        cpu.xdata[ocm_patch.PANEL_ENABLE] = 0
        cpu.xdata[0xC074] = 0x01                                   # FIFO busy: the first try skips
        cpu.call(self.labels["loop_hook"], 2_000_000)
        self.assertEqual(cpu.xdata[ocm_patch.SLEEP_RESULT], 0x84)
        self.assertEqual(cpu.xdata[ocm_patch.STATE], 0xA5)
        self.assertEqual(cpu.xdata[ocm_patch.ASLEEP], 0)
        cpu.xdata[0xC074] = 0x05
        cpu.call(self.labels["loop_hook"], 2_000_000)              # A5: tried again
        self.assertEqual((cpu.xdata[ocm_patch.SLEEP_RESULT], cpu.xdata[ocm_patch.ASLEEP]), (1, 1))
        self.assertEqual(cpu.xdata[ocm_patch.SLEEP_COUNT], 1)
        cpu.xdata.log.clear()
        cpu.call(self.labels["loop_hook"], 2_000_000)              # asleep: nothing more
        self.assertEqual(self.dsi_writes(cpu), [])

    def test_no_backup_wake_without_video(self):
        """The review's S2: off, sleep, video stops, on, video only 1.4 s later."""
        events = [(100, "off"), (300, "video-stop"), (600, "on"), (2000, "video-start"), (2000, "stable")]
        restarts, asleep = self.restarts_seen(events, 5000)
        self.assertEqual([c for _, c in self.commands()], [0x28, 0x10])
        self.assertEqual(len(restarts), 1)
        self.assertGreater(restarts[0][0], 2000)                 # the video's own wake, not a backup one
        self.assertEqual(asleep, [1])

    def test_backup_wakes_still_come_with_video(self):
        """Video stable but its event missed: the A6 safety net (or A5's fallback) still wakes the panel."""
        events = [(100, "off"), (600, "on")]                     # video never stops, no new event
        restarts, asleep = self.restarts_seen(events, 4000)
        self.assertEqual(asleep, [1])
        self.assertIn(restarts[0][2], (3, 4))

    def test_needs_the_valve_only_design(self):
        with self.assertRaisesRegex(ocm_patch.PatchError, "--wake-fixes"):
            ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                            advertise_oled=True, follow_panel_enable=True, wake_fixes=True)

    def test_e42_is_e41_plus_the_wake_fixes(self):
        e42 = ocm_patch.build(self.stock, **bridge.E42_OPTIONS).finish()
        self.assertEqual(bridge.check_image(e42), [])
        self.assertEqual(e42[0x102], 0xCD)
        self.assertEqual(e42.count(bytes([0x70, 0x51, 0x09, 0, 0, 0x70, 0, 0x8B, 0, 0])), 3)


class AdvertiseHbr2(ValveOnly):
    """--valve-only --advertise-hbr2 (E11): every E9 test, plus the eDP link
    capability put back to 2 x 5.4 Gbps after the EC writes 2 x 2.7."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   False, True)
        cls.data = image.finish()

    def loop_pass(self, cpu):
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.call(self.labels["loop_hook"], 200_000)

    def test_main_loop_puts_back_hbr2_after_the_ec_writes_hbr(self):
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.xdata[0x1001], cpu.xdata[0x1002] = 0x0A, 0x82            # what the EC writes
        self.loop_pass(cpu)
        self.assertEqual((cpu.xdata[0x1001], cpu.xdata[0x1002]), ocm_patch.HBR2_CAPS)
        self.assertEqual(cpu.xdata[ocm_patch.CAPS_FIXES], 2)
        self.loop_pass(cpu)                                           # nothing to do now
        self.assertEqual(cpu.xdata[ocm_patch.CAPS_FIXES], 2)
        cpu.xdata[0x1001] = 0x0A                                      # the EC again (next power-up)
        self.loop_pass(cpu)
        self.assertEqual((cpu.xdata[0x1001], cpu.xdata[0x1002], cpu.xdata[ocm_patch.CAPS_FIXES]),
                         (0x14, 0xC2, 3))

    def test_caps_are_fixed_even_while_the_state_machine_is_busy(self):
        for state in (0xA1, 0xA2, 0xA3, 0xA5, 0xA6):
            with self.subTest(state=state):
                cpu, _ = self.machine(instructions_per_tick=400)
                cpu.xdata[ocm_patch.STATE] = state
                cpu.xdata[0x1001], cpu.xdata[0x1002] = 0x0A, 0x82
                self.loop_pass(cpu)
                self.assertEqual((cpu.xdata[0x1001], cpu.xdata[0x1002]), ocm_patch.HBR2_CAPS)

    def test_start_up_clears_the_caps_counter(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True,
                                     advertise_hbr2=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x133B]), [0] * 10 + [0xA5])
        self.assertEqual(cpu.xdata[ocm_patch.CAPS_FIXES], 0)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                            advertise_oled=True, follow_panel_enable=True, advertise_hbr2=True)

    def test_only_the_two_caps_bytes_and_the_counter_change(self):
        e9 = ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                             advertise_oled=True, follow_panel_enable=True, valve_only=True)
        e11 = ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                              advertise_oled=True, follow_panel_enable=True, valve_only=True, advertise_hbr2=True)
        self.assertNotEqual(bytes(e9.data), bytes(e11.data))
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.xdata[0x1001], cpu.xdata[0x1002] = 0x0A, 0x82
        cpu.xdata.log.clear()
        self.loop_pass(cpu)
        touched = {address for _, address, _ in cpu.xdata.log if address < 0xC000}
        self.assertTrue(touched <= {0x1001, 0x1002, ocm_patch.CAPS_FIXES,
                                    ocm_patch.TICK_COUNTER, ocm_patch.TICK_COUNTER + 1,
                                    ocm_patch.LOOP_COUNTER, ocm_patch.LOOP_COUNTER + 1}, touched)


class BridgeStart(ValveOnly):
    """--bridge-start (E10): every E9 test (nothing is held unless armed at
    power-up), plus the bridge owning the panel start-up."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    HOLD = 0
    WRCTRL = ocm_patch.WRCTRL_R04[1]                # 53 69, as r04 sends it

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True)
        cls.data = image.finish()

    def machine(self, *args, **kwargs):
        cpu, state = super().machine(*args, **kwargs)
        cpu.xdata[ocm_patch.HOLD] = self.HOLD
        if self.HOLD == 2:
            cpu.xdata[0xC004] = 0                           # host held in reset
        cpu.xdata.log.clear()
        return cpu, state

    def test_first_video_start_holds_the_host_off(self):
        self.HOLD = 1
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.call(self.labels["light_reset"], 100_000)
        self.assertEqual(self.dsi_writes(cpu), [(0x04, 0)])           # no release
        self.assertEqual((cpu.xdata[ocm_patch.HOLD], cpu.xdata[ocm_patch.LIGHT_RESETS]), (2, 0))
        cpu.call(self.labels["light_reset"], 100_000)                 # a recalculation while held
        self.assertEqual(self.dsi_writes(cpu), [(0x04, 0)])
        self.assertEqual(cpu.xdata[ocm_patch.HOLD], 2)

    def test_fix_off_at_the_first_video_start_is_stock(self):
        self.HOLD = 1
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.hooks[0x3DAB] = lambda c: None
        cpu.hooks[0x1BB5] = lambda c: None
        cpu.xdata[ocm_patch.ENABLE] = ocm_patch.DISABLED
        cpu.xdata[0x0149] = 0x00
        cpu.xdata.log.clear()
        cpu.call(self.labels["light_reset"], 3_000_000)
        self.assertTrue({0x04, 0xA0, 0x94} <= {r for r, _ in self.dsi_writes(cpu)})
        self.assertEqual(cpu.xdata[ocm_patch.HOLD], 0)
        self.assertEqual(cpu.xdata[0xC004], 1)

    def test_release_is_command_mode_then_host_then_the_proven_start(self):
        self.HOLD = 2
        cpu, state = self.machine(instructions_per_tick=400)
        cpu.call(self.labels["restart"], 40_000_000)
        writes = self.dsi_writes(cpu)
        self.assertEqual(writes[:2], [(0x34, 1), (0x04, 1)])         # no video before the init
        v2 = FollowPanelEnable("test_restart_never_triggers_itself")
        FollowPanelEnable.setUpClass()
        other, _ = v2.machine(instructions_per_tick=400)
        other.call(FollowPanelEnable.labels["restart"], 40_000_000)
        expected = [(r & 0xFF, v) for _, r, v in v2.registers(other.xdata.log)]
        r04 = (ocm_patch.GEN_HDR, ocm_patch.WRCTRL_R04[1])
        if self.WRCTRL != r04[1]:                         # E26: the same start with 53 61
            self.assertEqual(expected.count(r04), 1)
            expected[expected.index(r04)] = (ocm_patch.GEN_HDR, self.WRCTRL)
        self.assertEqual(writes[2:], expected)
        self.assertEqual(self.dcs(writes)[:4], [0x28, 0x10, 0x9C, 0x11])
        self.assertEqual(self.dcs(writes)[-1], 0x29)
        x = cpu.xdata
        self.assertEqual((x[ocm_patch.HOLD], x[ocm_patch.BRIDGE_STARTS], x[ocm_patch.RELEASE_STATUS]), (0, 1, 5))
        self.assertEqual((x[ocm_patch.FULL_RESTARTS], x[ocm_patch.RESTARTS]), (0, 1))
        self.assertEqual((x[0xC034], x[0xC004]), (0, 1))
        self.assertLessEqual(state["max_sp"], 0xEF + 4)
        cpu, _ = self.machine(instructions_per_tick=400)
        cpu.xdata[0xC004] = 1                               # something released it early
        cpu.call(self.labels["restart"], 40_000_000)
        self.assertEqual(cpu.xdata[ocm_patch.RELEASE_STATUS], 0x85)

    def test_power_up_gets_one_start_after_the_ec(self):
        self.HOLD = 2
        events = [(100, "stable"), (130, "ec-start"), (220, "ec-end")]
        restarts = self.replay(events, 4000)
        self.assertEqual([r[2] for r in restarts], [2])
        self.assertGreater(restarts[0][0], 220)
        self.assertEqual(self.cpu.xdata[ocm_patch.EC_STARTS], 1)
        self.assertEqual((self.cpu.xdata[ocm_patch.HOLD], self.final_state), (0, 0))

    def test_a_late_ec_is_still_waited_for(self):
        events = [(100, "stable"), (700, "ec-start"), (800, "ec-end")]
        self.assertEqual([r[2] for r in self.replay(events, 4000)][0], 1)    # E9 would give up at ~213 ms
        self.HOLD = 2
        restarts = self.replay(events, 4000)
        self.assertEqual([r[2] for r in restarts], [2])
        self.assertGreater(restarts[0][0], 800)

    def test_no_ec_start_ends_the_hold_after_the_ec_timeout(self):
        self.HOLD = 2
        restarts = self.replay([(100, "stable")], 5000)
        self.assertEqual([r[2] for r in restarts], [1])
        self.assertTrue(100 + ocm_patch.EC_TIMEOUT_MS <= restarts[0][0] <= 100 + 1.2 * ocm_patch.EC_TIMEOUT_MS)
        self.assertEqual(self.cpu.xdata[ocm_patch.HOLD], 0)

    def test_an_ec_that_never_finishes_ends_the_hold(self):
        self.HOLD = 2
        restarts = self.replay([(100, "stable"), (130, "ec-start")], 5000)
        self.assertEqual([r[2] for r in restarts], [5])
        self.assertEqual((self.cpu.xdata[ocm_patch.HOLD], self.final_state), (0, 0))

    def test_no_video_stable_ends_the_hold(self):
        self.HOLD = 2
        restarts = self.replay([], 5000)
        self.assertEqual([r[2] for r in restarts], [5])
        self.assertTrue(ocm_patch.HOLD_MS <= restarts[0][0] <= 1.2 * ocm_patch.HOLD_MS)
        self.assertEqual((self.cpu.xdata[ocm_patch.HOLD], self.final_state), (0, 0))
        restarts = self.replay([(1500, "stable"), (1530, "ec-start"), (1620, "ec-end")], 5000)
        self.assertEqual([r[2] for r in restarts], [2])               # A7 hands over to A1

    def test_driver_off_during_the_hold_still_ends_with_one_start(self):
        self.HOLD = 2
        events = [(50, "off"), (100, "stable"), (130, "ec-start"), (220, "ec-end"), (900, "on")]
        restarts = self.replay(events, 5000)
        self.assertEqual(len(restarts), 1)
        self.assertGreater(restarts[0][0], 900)
        self.assertEqual((self.cpu.xdata[ocm_patch.HOLD], self.final_state), (0, 0))

    def test_random_power_up_timelines_never_end_held(self):
        rng = random.Random(10)
        for n in range(60):
            self.HOLD = 2
            events, t = [], rng.randrange(0, 400)
            if rng.random() < 0.8:
                events.append((t, "stable"))
            if rng.random() < 0.8:
                t += rng.randrange(5, 900)
                events.append((t, "ec-start"))
                if rng.random() < 0.9:
                    events.append((t + rng.randrange(50, 300), "ec-end"))
            for _ in range(rng.randrange(0, 3)):
                t += rng.randrange(50, 1500)
                events.append((t, rng.choice(["off", "on", "stable"])))
            events.append((t + 100, "on"))
            with self.subTest(n=n, events=events):
                restarts = self.replay(events, t + 6000)
                self.assertGreaterEqual(len(restarts), 1)
                self.assertEqual(self.cpu.xdata[ocm_patch.HOLD], 0)
                self.assertEqual(self.cpu.xdata[ocm_patch.BRIDGE_STARTS], 0)   # hook stands in for restart

    def test_start_up_arms_the_hold_and_clears_its_counters(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, bridge_start=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x133E]), [0] * 10 + [1, 0, 0, 0xA5])
        for bad in (dict(valve_only=True), dict(valve_wake=True)):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                advertise_oled=True, follow_panel_enable=True, bridge_start=True, **bad)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class _PanelXdata(_LoggedXdata):
    """_LoggedXdata plus a panel that answers DCS reads: the DSI host's read
    FIFO (0xC070-0xC073, popped when 0xC073 is read) and CMD_PKT_STATUS bit 4."""

    def __init__(self, size, clock, replies, status_works=True):
        super().__init__(size, clock)
        self.replies, self.fifo, self.max_return, self.reads = replies, [], 1, []
        self.status_works = status_works          # False: bit 4 stays "empty", as seen on the Deck (E12)

    def __setitem__(self, address, value):
        super().__setitem__(address, value)
        if address == 0xC06F:                     # header complete (last byte)
            kind, param = self[0xC06C], self[0xC06D]
            if kind == 0x37:
                self.max_return = param
            elif kind == 0x06:
                self.reads.append(param)
                data = bytes(self.replies.get(param, b""))[:self.max_return]
                self.fifo += [data[i:i + 4].ljust(4, b"\0") for i in range(0, len(data), 4)]

    def __getitem__(self, address):
        if isinstance(address, int):
            if address == 0xC074:
                return 0x05 | (0x10 if not self.fifo or not self.status_works else 0)
            if 0xC070 <= address <= 0xC073:
                if not self.fifo:
                    return 0
                value = self.fifo[0][address - 0xC070]
                if address == 0xC073:
                    self.fifo.pop(0)
                return value
        return super().__getitem__(address)


class PanelProbe(AdvertiseHbr2):
    """--panel-probe (E12, reads fixed in E13): every E11 test (nothing happens without a request),
    plus the on-request panel reads and the DSC output switch."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    REPLIES = {0x04: b"\x12\x34\x56", 0xDA: b"\x41", 0xDB: b"\x42", 0xDC: b"\x43",
               0xA1: bytes(range(0x81, 0x89)), 0x0A: b"\x08", 0x0B: b"\x00", 0x0C: b"\x77",
               0x0D: b"\x00", 0x0E: b"\x00", 0x0F: b"\xc0", 0x05: b"\x00", 0x03: b"\x00",
               0x52: b"\x0f\xff", 0x54: b"\x2c", 0x56: b"\x00"}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   False, True, True)
        cls.data = image.finish()

    def probe_machine(self, replies=None, request=0x01, asleep=1, state=0xA1, enable=0, status_works=True):
        import decksight_panel as panel
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES if replies is None else replies, status_works)
        x[:] = cpu.xdata
        x.log.clear()
        cpu.xdata = x
        t = panel.ocm_table(panel.BASELINE_R04.ocm)[:-2]
        for r, v in zip(t[::2], t[1::2]):
            x[0x100 + r] = v
        x[0x0149] = 0x00                                    # one DSI host
        cpu.hooks[0x3DAB] = lambda c: None                  # busy delay
        cpu.hooks[0x1BB5] = lambda c: None                  # debug print
        cpu.call(0x0666, 3_000_000)                         # the EC table into IRAM, as at power-up
        for routine in (0x0103, 0x213F, 0x2AF3):            # and a video start (dsi_setup writes the
            cpu.call(routine, 3_000_000)                    # timing only once timing_recalc has run)
        x[0xC034], x[0xC004] = 1, 1                         # asleep: command mode (ours), host running
        x[ocm_patch.ASLEEP], x[ocm_patch.STATE], x[ocm_patch.ENABLE] = asleep, state, enable
        x[ocm_patch.PANEL_ENABLE] = 1
        x[ocm_patch.DEADLINE], x[ocm_patch.DEADLINE + 1] = 0x00, 0x70   # far ahead: no wake this pass
        x[ocm_patch.PROBE_REQUEST] = request
        x.log.clear()
        st["max_sp"] = 0xEF
        return cpu, st

    def probe_pass(self, cpu, limit=20_000_000):
        cpu.hooks[ocm_patch.MAIN_LOOP_TARGET] = lambda c: None
        cpu.call(self.labels["loop_hook"], limit)

    def expected_data(self, replies):
        out, counts = b"", []
        for cmd, n in ocm_patch.PROBE_READS:
            got = bytes(replies.get(cmd, b""))[:n]
            out += got.ljust(n, b"\0")
            counts.append((len(got) + 3) // 4)            # FIFO words that arrived
        return out, counts

    def test_reads_every_command_in_order_and_stores_the_replies(self):
        cpu, st = self.probe_machine()
        self.probe_pass(cpu)
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.PROBE_READS])
        writes = self.dsi_writes(cpu)
        self.assertEqual(writes[0], (0x34, 1))
        headers = [v for r, v in writes if r == 0x6C]
        self.assertEqual(headers, [h for c, n in ocm_patch.PROBE_READS for h in (n << 8 | 0x37, c << 8 | 0x06)])
        self.assertNotIn((0x04, 0), writes)                 # no host pulse when every reply was complete
        data, counts = self.expected_data(self.REPLIES)
        self.assertEqual(len(data), 26)
        self.assertEqual(bytes(x[0x1340:0x1340 + 26]), data)
        self.assertEqual(list(x[0x1360:0x1370]), counts)
        self.assertEqual((x[ocm_patch.PROBE_STATUS], x[ocm_patch.PROBE_REQUEST]), (0x01, 0x00))
        self.assertEqual(x[ocm_patch.STATE], 0xA1)          # the wake still comes, from the state machine
        self.assertEqual(x[0xC034], 1)                      # command mode until then
        self.assertLessEqual(st["max_sp"], 0xEF + 6)
        before = len(x.log)
        self.probe_pass(cpu)                                  # done: the next pass does nothing
        self.assertEqual(len(x.log), before)

    def test_short_reply_keeps_the_layout_and_is_counted(self):
        replies = {**self.REPLIES, 0xA1: b"\x01\x02\x03"}
        cpu, _ = self.probe_machine(replies)
        self.probe_pass(cpu)
        x = cpu.xdata
        data, _ = self.expected_data(replies)
        self.assertEqual(bytes(x[0x1340:0x1340 + 26]), data)
        self.assertEqual(x[0x1364], 1)          # one word arrived; the second read finds nothing (0 here)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0x01)

    def test_silent_panel_gives_up_after_34_ticks_per_command(self):
        cpu, st = self.probe_machine({})
        start = st["ticks"]
        self.probe_pass(cpu, 60_000_000)
        x = cpu.xdata
        took = st["ticks"] - start
        n = len(ocm_patch.PROBE_READS)
        words = sum((size + 3) // 4 for _, size in ocm_patch.PROBE_READS)
        self.assertGreaterEqual(took, words * ocm_patch.READ_TICKS)
        self.assertLess(took, words * (ocm_patch.READ_TICKS + 3) + 10)
        self.assertEqual(list(x[0x1360:0x1370]), [0] * n)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0xF1)   # 15 at most
        self.assertEqual(x[ocm_patch.PROBE_REQUEST], 0)

    def test_status_bit_that_never_moves_still_gets_the_data(self):
        # E12 on the Deck: "read FIFO empty" stayed set, so nothing was read.
        # Galileo reads the word anyway after 34 polls; E13 does too.
        cpu, st = self.probe_machine(status_works=False)
        start = st["ticks"]
        self.probe_pass(cpu, 60_000_000)
        x = cpu.xdata
        data, _ = self.expected_data(self.REPLIES)
        self.assertEqual(bytes(x[0x1340:0x1340 + 26]), data)
        self.assertEqual(list(x[0x1360:0x1370]), [0] * len(ocm_patch.PROBE_READS))
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0xF1)
        words = sum((n + 3) // 4 for _, n in ocm_patch.PROBE_READS)
        self.assertGreaterEqual(st["ticks"] - start, words * ocm_patch.READ_TICKS)
        self.assertEqual(self.dsi_writes(cpu)[-2:], [(0x04, 0), (0x04, 1)])   # host's read state reset

    def test_data_register_is_kept_from_before_the_first_read(self):
        cpu, _ = self.probe_machine()
        cpu.xdata.fifo.append(b"\x9c\x00\x00\x00")          # left over from an earlier read
        self.probe_pass(cpu)
        self.assertEqual(bytes(cpu.xdata[0x135A:0x135E]), b"\x9c\x00\x00\x00")
        data, _ = self.expected_data(self.REPLIES)
        self.assertEqual(bytes(cpu.xdata[0x1340:0x1340 + 26]), data)

    def test_nothing_unless_asleep_in_a1_with_the_fix_on(self):
        for kwargs in (dict(asleep=0), dict(state=0xA5), dict(state=0xA4), dict(enable=ocm_patch.DISABLED),
                       dict(request=0x00)):
            with self.subTest(**kwargs):
                cpu, _ = self.probe_machine(**kwargs)
                cpu.xdata[0xC034] = 0 if kwargs.get("asleep") == 0 else 1
                cpu.xdata.log.clear()
                self.probe_pass(cpu, 2_000_000)
                self.assertEqual(cpu.xdata.reads, [])
                self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)

    def stock_route(self, dsc):
        """What the stock firmware does with the EC's DSC flag: f_0666, DSI
        set-up, timing, host reset (then command mode, as the probe leaves it)."""
        cpu, _ = self.probe_machine(request=0)
        x = cpu.xdata
        x[0x01B1] = x[0x01B1] & ~2 | (2 if dsc else 0)
        for routine in (0x0666, 0x0103, 0x213F, 0x2AF3):
            cpu.call(routine, 3_000_000)
        x[0xC034] = 1
        return cpu

    def assert_same_as_stock(self, cpu, dsc):
        ref = self.stock_route(dsc)
        skip = {0x1001, 0x1002, ocm_patch.CAPS_FIXES,             # E11's caps, put back every pass
                ocm_patch.PROBE_REQUEST, ocm_patch.PROBE_STATUS, ocm_patch.TICK_COUNTER, ocm_patch.TICK_COUNTER + 1,
                ocm_patch.LOOP_COUNTER, ocm_patch.LOOP_COUNTER + 1}
        diff = [hex(a) for a in range(0x10000) if a not in skip and cpu.xdata[a] != ref.xdata[a]]
        self.assertEqual(diff, [])
        self.assertEqual(bytes(cpu.iram[0x77:0xC2]), bytes(ref.iram[0x77:0xC2]))

    def test_dsc_on_and_off_match_the_stock_route(self):
        cpu, st = self.probe_machine(request=0x02)
        self.probe_pass(cpu)
        x = cpu.xdata
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0x02)
        self.assertEqual(x.reads, [])
        self.assertEqual((x[0x01B1] & 2, cpu.iram[0x9A], cpu.iram[0x9D]), (2, 2, 2))
        self.assertEqual((x[0xC0F0], x[0x0148], x[0x7010] & 0x40), (1, 0x15, 0))
        self.assertEqual((x[0xC034], x[0xC004]), (1, 1))
        self.assertLessEqual(st["max_sp"], 0xEF + 8)       # stock reaches dsi_setup at +12
        self.assert_same_as_stock(cpu, True)
        x[ocm_patch.PROBE_REQUEST] = 0x00
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0x00)
        self.assertEqual((x[0x01B1] & 2, cpu.iram[0x9A], cpu.iram[0x9D]), (0, 1, 1))
        self.assertEqual((x[0xC0F0], x[0x0148]), (0, 0))
        self.assert_same_as_stock(cpu, False)

    def test_dsc_and_reads_together(self):
        cpu, _ = self.probe_machine(request=0x03)
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0x03)
        self.assertEqual(cpu.xdata.reads, [c for c, _ in ocm_patch.PROBE_READS])

    def test_start_up_clears_the_probe_area(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True,
                                     advertise_hbr2=True, panel_probe=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x1330:0x133B]), [0] * 10 + [0xA5])
        self.assertEqual(list(cpu.xdata[0x133D:0x1370]), [0] * 0x33)
        self.assertEqual(cpu.xdata[0x1370], 0xA5)

    def test_needs_e11_and_leaves_e11_and_e9_unchanged(self):
        common = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                      follow_panel_enable=True, valve_only=True)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_probe=True, **common)
        e9 = ocm_patch.build(self.stock, version_build=0xE9, **common).data
        e11 = ocm_patch.build(self.stock, version_build=0xEB, advertise_hbr2=True, **common).data
        self.assertEqual(hashlib.sha256(bytes(e9)).hexdigest()[:8], "a5993e7b")
        self.assertEqual(hashlib.sha256(bytes(e11)).hexdigest()[:8], "198f1318")


class PanelScaler(AdvertiseHbr2):
    """--panel-scaler (E14): every E11 test (nothing happens without a request), plus the
    720x1280 output switch in the asleep-A1 hook, and the test commands and reads inside
    the wake, right after its own 48 03."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    REPLIES = {0x43: b"\x12", 0x49: b"\x02", 0x0A: b"\x9c", 0x0B: b"\x00", 0x0C: b"\x77", 0x0D: b"\x00",
               0x0E: b"\x00", 0x0F: b"\xc0", 0x05: b"\x00", 0x54: b"\x2c", 0x56: b"\x00\x00",
               0x52: b"\x0f\xff", 0x45: b"\x01\x02\x03", 0x04: b"\x12\x34\x56"}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   False, True, True, True)
        cls.data = image.finish()
        e11 = ocm_patch.Image(cls.stock)
        cls.e11_labels = ocm_patch.patch_panel_restart(e11, True, True, True, None, True, True, True, True, True,
                                                       False, True)
        cls.e11 = e11.finish()

    probe_pass = PanelProbe.probe_pass

    # -- the size switch (asleep, video back, before the wake) ---------------

    def hook_machine(self, request, status=0):
        cpu, st = PanelProbe.probe_machine(self, {}, request=request)
        cpu.xdata[ocm_patch.PROBE_STATUS] = status
        return cpu, st

    def stock_route(self, width, height):
        """The stock firmware with this size in the EC table: f_0666, DSI set-up,
        timing, host reset (then command mode, as the switch leaves it)."""
        cpu, _ = PanelProbe.probe_machine(self, {}, request=0)
        x = cpu.xdata
        x[0x01A0], x[0x01A1], x[0x01A8], x[0x01A9] = width & 0xFF, width >> 8, height & 0xFF, height >> 8
        for routine in (0x0666, 0x3712, 0x213F, 0x0103, 0x2AF3):    # 0x2078 (0x01:B1 = 0x44: bit 6 set)
            cpu.call(routine, 3_000_000)
        x[0xC034] = 1
        return cpu

    def assert_same_as_stock(self, cpu, width, height):
        ref = self.stock_route(width, height)
        skip = {0x1001, 0x1002, ocm_patch.CAPS_FIXES, ocm_patch.PROBE_REQUEST, ocm_patch.PROBE_STATUS,
                ocm_patch.TICK_COUNTER, ocm_patch.TICK_COUNTER + 1, ocm_patch.LOOP_COUNTER,
                ocm_patch.LOOP_COUNTER + 1, ocm_patch.SCALER_SENT + 5}
        diff = [hex(a) for a in range(0x10000) if a not in skip and cpu.xdata[a] != ref.xdata[a]]
        self.assertEqual(diff, [])
        self.assertEqual(bytes(cpu.iram[0x77:0xC2]), bytes(ref.iram[0x77:0xC2]))

    def test_size_switch_matches_the_stock_route_both_ways(self):
        cpu, st = self.hook_machine(ocm_patch.REQ_720)
        x = cpu.xdata
        self.assertEqual(x[0x01B1] & 0x40, 0x40)            # so f_3712 runs, as at 0x2078
        ec = [x[a] for a in (0x01A0, 0x01A1, 0x01A8, 0x01A9)]
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_720)
        self.assertEqual(ec, [0x38, 0x04, 0x80, 0x07])    # 1080x1920, the only size switched from
        self.assertEqual(x[ocm_patch.SCALER_SENT + 5], 1)
        self.assertEqual(x.reads, [])                       # E14 reads only inside the wake
        self.assertEqual((x[0xC034], x[0xC004]), (1, 1))
        self.assertEqual(int.from_bytes(bytes(x[0xC03C:0xC040]), "little"), 720)    # VID_PKT_SIZE
        self.assertEqual(int.from_bytes(bytes(x[0xC060:0xC064]), "little"), 1280)   # VID_VACTIVE
        # timing_recalc nests 6 deep. Stock calls it at this same depth at every power-up:
        # main 0x3827 lcall video_init (next to 0x382D, the call our loop hook replaces), then 0x2089
        self.assertLessEqual(st["max_sp"], 0xEF + 10)
        self.assert_same_as_stock(cpu, 720, 1280)
        before = len(x.log)
        self.probe_pass(cpu)                                # done: the next pass does nothing
        self.assertEqual(len(x.log), before)
        x[ocm_patch.PROBE_REQUEST] = 0
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual([x[a] for a in (0x01A0, 0x01A1, 0x01A8, 0x01A9)], ec)
        self.assertEqual(int.from_bytes(bytes(x[0xC03C:0xC040]), "little"), 1080)
        self.assert_same_as_stock(cpu, 1080, 1920)

    def test_size_switch_only_asleep_in_a1_with_the_fix_on(self):
        for kwargs in (dict(asleep=0), dict(state=0xA4), dict(enable=ocm_patch.DISABLED)):
            with self.subTest(**kwargs):
                cpu, _ = PanelProbe.probe_machine(self, {}, request=ocm_patch.REQ_720, **kwargs)
                self.probe_pass(cpu, 2_000_000)
                self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)
                self.assertEqual(cpu.xdata[0x01A0], 1080 & 0xFF)

    def test_dsc_and_size_together(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_720 | ocm_patch.REQ_DSC)
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], ocm_patch.REQ_720 | ocm_patch.REQ_DSC)
        self.assertEqual(cpu.xdata[0xC0F0], 1)

    # -- the wake ------------------------------------------------------------

    def wake(self, request, status=0, replies=None):
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES if replies is None else replies)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.PROBE_REQUEST], x[ocm_patch.PROBE_STATUS] = request, status
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        return cpu, st

    def headers(self, cpu):
        return [v for r, v in self.dsi_writes(cpu) if r == 0x6C]

    def test_no_request_wakes_exactly_like_e11(self):
        cpu, _ = self.wake(0)
        ref = Cpu(self.e11 + b"\xff" * (0x10000 - len(self.e11)))
        ref.sfr[0x81] = 0xEF
        ref.xdata = _LoggedXdata(0x10000, lambda: 0)
        ref.xdata[0xC074], ref.xdata[0xC004] = 0x05, 0x01
        ref.xdata[ocm_patch.ASLEEP], ref.xdata[0xC034] = 1, 1
        ref.xdata.log.clear()
        ref.call(self.e11_labels["restart"], 80_000_000)
        self.assertEqual(self.dsi_writes(cpu), self.dsi_writes(ref))
        self.assertEqual(cpu.xdata.reads, [])
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)

    def test_commands_come_right_after_the_wakes_48_03(self):
        for upscale in range(4):
            for gram in (0, ocm_patch.REQ_GRAM):
                with self.subTest(upscale=upscale, gram=gram):
                    request = ocm_patch.REQ_COMMANDS | gram | upscale << ocm_patch.REQ_UPSCALE_SHIFT
                    cpu, st = self.wake(request)
                    h = self.headers(cpu)
                    i = h.index(0x034815)
                    mode = 0x02 if gram else 0x03
                    self.assertEqual(h[i + 1:i + 3], [0x48 << 8 | 0x15 | mode << 16,
                                                      0x42 << 8 | 0x15 | ocm_patch.UPSCALE_PARAMS[upscale] << 16])
                    self.assertEqual(h[i + 3], 0x695315)            # then the wake goes on: 53 69
                    self.assertEqual(h[-1], 0x2905)                 # ... to display on
                    x = cpu.xdata
                    self.assertEqual(list(x[0x1370:0x1373]), [mode, ocm_patch.UPSCALE_PARAMS[upscale], 0])
                    self.assertEqual(x[0x1374], 1)
                    self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_COMMANDS)
                    self.assertEqual(x[ocm_patch.PROBE_REQUEST], request)   # stays: sent at every wake
                    self.assertEqual(x[0xC034], 0)                  # video mode at the end, as always
                    self.assertLessEqual(st["max_sp"], 0xEF + 8)

    def test_window_follows_the_output_size(self):
        for status, (cols, rows), sent in ((0, (1079, 1919), 2), (ocm_patch.REQ_720, (719, 1279), 1)):
            with self.subTest(status=status):
                cpu, _ = self.wake(ocm_patch.REQ_COMMANDS | ocm_patch.REQ_WINDOW, status)
                w = self.dsi_writes(cpu)
                i = w.index((0x6C, 0x004215))                    # 42 00
                self.assertEqual(w[i + 1:i + 7], [
                    (0x70, 0x2A | (cols >> 8) << 24), (0x70, cols & 0xFF), (0x6C, 0x0539),
                    (0x70, 0x2B | (rows >> 8) << 24), (0x70, rows & 0xFF), (0x6C, 0x0539)])
                self.assertEqual(w[i + 7], (0x6C, 0x695315))
                self.assertEqual(cpu.xdata[0x1372], sent)

    def test_reads_inside_the_wake_after_the_commands(self):
        request = ocm_patch.REQ_READ | ocm_patch.REQ_COMMANDS | 1 << ocm_patch.REQ_UPSCALE_SHIFT
        cpu, st = self.wake(request, ocm_patch.REQ_720)
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.SCALER_READS])
        h = self.headers(cpu)
        first_read = h.index(0x0137)                         # max return size 1, for 43h
        self.assertEqual(h[first_read - 1], 0x124215)        # after 42 12
        self.assertLess(h.index(0x1105), first_read)         # after sleep out
        expected = b"".join(bytes(self.REPLIES[c])[:n].ljust(n, b"\0") for c, n in ocm_patch.SCALER_READS)
        self.assertEqual(len(expected), 20)
        self.assertEqual(bytes(x[0x1340:0x1340 + 20]), expected)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_READ | ocm_patch.REQ_COMMANDS | ocm_patch.REQ_720)
        self.assertEqual(x[ocm_patch.PROBE_REQUEST], request & ~ocm_patch.REQ_READ)
        self.assertEqual(h[-1], 0x2905)                       # the wake still finishes
        self.assertLessEqual(st["max_sp"], 0xEF + 8)          # +2 more from the main loop: +10, as
                                                               # stock's video_init -> timing_recalc

    def test_reads_alone_and_a_silent_panel(self):
        cpu, _ = self.wake(ocm_patch.REQ_READ, replies={})
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.SCALER_READS])
        self.assertEqual(x[ocm_patch.PROBE_STATUS], len(ocm_patch.SCALER_READS) << 4 | 1)
        self.assertEqual(self.headers(cpu)[-1], 0x2905)
        self.assertFalse([v for v in self.headers(cpu) if v & 0xFFFF == 0x4215])   # no commands asked for
        pulses = [v for _, v in self.dsi_writes(cpu) if _ == 0x04]
        self.assertEqual(pulses[:2], [0, 1])                 # the host's read state reset after the reads

    def test_dropping_commands_clears_their_status_bit(self):
        cpu, _ = self.wake(0, ocm_patch.REQ_COMMANDS | ocm_patch.REQ_720)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], ocm_patch.REQ_720)

    def test_test_record_follows_the_wakes_only_48(self):
        self.assertEqual(ocm_patch.TEST_AFTER, (0x6C, 0x034815))
        for order in (False, True):
            records = ocm_patch.wake_records(True, True, order, True)
            self.assertEqual(records.count(ocm_patch.TEST_AFTER), 1)

    def test_start_up_clears_the_scaler_area(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True,
                                     advertise_hbr2=True, panel_scaler=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x133D:0x137F]), [0] * 0x42)
        self.assertEqual(cpu.xdata[ocm_patch.RAM_MARK], ocm_patch.RAM_MARK_VALUE)
        self.assertEqual(cpu.xdata[0x1380], 0xA5)
        # zones 2-5: 0x300, 0x320, and (E15) 0x340, 0x360 as RAM
        self.assertEqual([cpu.xdata[a] for a in range(0x3190, 0x31B0, 4)], [0x18, 0, 0x19, 0, 0x1A, 0, 0x1B, 0])

    def test_size_switch_refused_unless_the_table_is_1080x1920(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_720 | ocm_patch.REQ_COMMANDS)
        x = cpu.xdata
        x[0x01A8] = 0x00                                    # some other height
        x.log.clear()
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(x[ocm_patch.PROBE_REQUEST], ocm_patch.REQ_COMMANDS)   # 720 dropped
        self.assertEqual(x[0x01A0], 0x38)
        self.assertEqual(self.dsi_writes(cpu), [])

    def test_nothing_depends_on_0x1340_being_ram(self):
        """E14 on the Deck: 0x1340-0x137F held nothing, and the wake lost its place.
        With that memory gone, the wake must still finish exactly as E11's does
        (plus the test packets), and the size must still go there and back."""
        class NoRam(_PanelXdata):
            def __setitem__(s, a, v):
                if isinstance(a, int) and 0x1340 <= a <= 0x137F:
                    return
                super().__setitem__(a, v)

            def __getitem__(s, a):
                if isinstance(a, int) and 0x1340 <= a <= 0x137F:
                    return 0
                return super().__getitem__(a)
        cpu, _ = self.machine(instructions_per_tick=400)
        x = NoRam(0x10000, lambda: 0, self.REPLIES)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.PROBE_REQUEST] = 0x5D                   # test 1: read, 48 02, 42 12, 720
        x[ocm_patch.PROBE_STATUS] = ocm_patch.REQ_720
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        h = [v for r, v in self.dsi_writes(cpu) if r == 0x6C]
        # and with no request at all (E14 lost every wake this way: black after boot and switches)
        plain, _ = self.machine(instructions_per_tick=400)
        z = NoRam(0x10000, lambda: 0, {})
        z[:] = plain.xdata
        plain.xdata = z
        z[ocm_patch.ASLEEP], z[0xC034] = 1, 1
        z.log.clear()
        plain.call(self.labels["restart"], 80_000_000)
        ref = Cpu(self.e11 + b"\xff" * (0x10000 - len(self.e11)))
        ref.sfr[0x81] = 0xEF
        ref.xdata = _LoggedXdata(0x10000, lambda: 0)
        ref.xdata[0xC074], ref.xdata[0xC004] = 0x05, 0x01
        ref.xdata[ocm_patch.ASLEEP], ref.xdata[0xC034] = 1, 1
        ref.call(self.e11_labels["restart"], 80_000_000)
        e11 = [v for r, v in self.dsi_writes(ref) if r == 0x6C]
        self.assertEqual(self.dsi_writes(plain), self.dsi_writes(ref))   # exactly E11's wake
        i = e11.index(0x034815) + 1
        ours = [v for v in h if v & 0xFF not in (0x37, 0x06)]
        self.assertEqual(ours, e11[:i] + [0x024815, 0x124215] + e11[i:])
        self.assertEqual(x[0xC034], 0)
        # the size switch, there and back, with nothing kept in that memory
        cpu, _ = PanelProbe.probe_machine(self, {}, request=ocm_patch.REQ_720)
        y = NoRam(0x10000, lambda: 0, {})
        y[:] = cpu.xdata
        cpu.xdata = y
        self.probe_pass(cpu)
        self.assertEqual([y[a] for a in (0x01A0, 0x01A1, 0x01A8, 0x01A9)], [0xD0, 0x02, 0x00, 0x05])
        y[ocm_patch.PROBE_REQUEST] = 0
        self.probe_pass(cpu)
        self.assertEqual([y[a] for a in (0x01A0, 0x01A1, 0x01A8, 0x01A9)], [0x38, 0x04, 0x80, 0x07])
        self.assert_same_as_stock(cpu, 1080, 1920)

    def test_e13_e11_and_e9_unchanged(self):
        common = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                      follow_panel_enable=True, valve_only=True)
        e13 = ocm_patch.build(self.stock, version_build=0xED, advertise_hbr2=True, panel_probe=True, **common).data
        self.assertEqual(hashlib.sha256(bytes(e13)).hexdigest()[:8], "6aaf28f5")
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_scaler=True, **common)          # needs E11's caps


class PanelDsc(AdvertiseHbr2):
    """--panel-dsc (E16): every E11 test (nothing happens without a request), plus
    the bridge's DSC encoder switched in the asleep-A1 hook, and the panel told
    inside the wake (C6, the PPS in C7-C9, compression on), then the reads."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    REPLIES = {0x03: b"\x01", 0x49: b"\x03", 0x0A: b"\x9c", 0x0B: b"\x00", 0x0C: b"\x77", 0x0D: b"\x00",
               0x0E: b"\x00", 0x0F: b"\xc0", 0x05: b"\x00", 0x54: b"\x2c", 0x52: b"\x0f\xff",
               0x04: b"\x12\x34\x56", 0xC5: b"\x01", 0x8F: b"\x00",
               0xA2: bytes([0x11, 0x00, 0x00, 0x89, 0x30, 0x80, 0x07, 0x80])}
    APPLY = (0x0666, 0x3712, 0x213F, 0x0103, 0x2DC5, 0x13C0, 0x2AF3)   # 0x2078's, + FIFO and PLL
    TRAINED = (0x14, 0x82)          # DPCD 0x100/0x101 as the driver trains the link: 5.4 Gbps, 2 lanes

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   False, True, True, dsc=True)
        cls.data = image.finish()
        e11 = ocm_patch.Image(cls.stock)
        cls.e11_labels = ocm_patch.patch_panel_restart(e11, True, True, True, None, True, True, True, True, True,
                                                       False, True)
        cls.e11 = e11.finish()
        cls.tables = ocm_patch.dsc_tables()

    probe_pass = PanelProbe.probe_pass

    # -- the switch (asleep, video back, before the wake) --------------------

    def hook_machine(self, request, status=0):
        cpu, st = PanelProbe.probe_machine(self, {}, request=request)
        cpu.xdata[ocm_patch.PROBE_STATUS] = status
        self.power_up(cpu)
        return cpu, st

    def power_up(self, cpu):
        """As on the Deck: 0x2DC5 runs once at power-up, before the link is
        trained (it sets 0x7010 bit 7 and the defaults), then the driver trains."""
        cpu.call(ocm_patch.INPUT_FIFO, 5_000_000)
        cpu.xdata[0x1100], cpu.xdata[0x1101] = self.TRAINED
        cpu.xdata.log.clear()

    @staticmethod
    def h_values(x):
        return [x[0x01A0 + 2 * i] | x[0x01A1 + 2 * i] << 8 for i in range(4)]

    def put_dsc(self, x, width, timing=0):
        """What E16 writes for DSC on, as plain data."""
        for address, value in ocm_patch._table_bytes(ocm_patch.DSC_TABLE):
            x[address] = value
        x[0x01EF], x[0x01F0] = ocm_patch.DSC_H_BLANK & 0xFF, ocm_patch.DSC_H_BLANK >> 8
        mode, factor = ocm_patch.DSC_TIMINGS[timing]                                  # E22 (0 = E20: burst)
        x[0x01B1] = x[0x01B1] & ~ocm_patch.TRANS_MASK | 0x02 | mode
        x[ocm_patch.LANE_FACTOR] = factor
        x[0x0140] |= 0x01
        x[0x0280:0x02F0] = self.tables[width][2:]

    BARS_APPLY = (0x0666, 0x3712, 0x213F, 0x0103, 0x32F7, 0x3DAB, 0x2AF3)   # 0x2078's with BIST (0x2094)

    def stock_route(self, width=None, after=None, bars=False, timing=0):
        """The stock routines on the table E16 leaves: DSC (width = slice width) or
        the EC's again (after = the DSC width it was on); E21: with VIDEO_BIST_MODE
        (bars), the stock video start's BIST branch instead of the input FIFO and PLL."""
        cpu, _ = PanelProbe.probe_machine(self, {}, request=0)
        x = cpu.xdata
        self.power_up(cpu)
        if width or after:
            self.put_dsc(x, width or after, timing)
        if not width:
            for address, value in ocm_patch._table_bytes(ocm_patch.DSC_PLAIN):
                x[address] = value
            x[0x01B1] = x[0x01B1] & ~(0x02 | ocm_patch.TRANS_MASK) | ocm_patch.TRANS_EVENTS
            x[ocm_patch.LANE_FACTOR] = ocm_patch.EC_LANE_FACTOR
            x[0x0140] &= ~0x01
        x[0xC0F0] = 0
        if bars:
            x[0x01B1] |= ocm_patch.VIDEO_BIST
            cpu.iram[ocm_patch.LANE_DSC_IRAM] = 1 if width else 0
            for routine in self.BARS_APPLY:
                if routine == 0x3DAB:
                    cpu.iram[7] = 10                 # R7 (bank 0): the stock wait
                cpu.call(routine, 5_000_000)
            x[0xC034] = 1
            return cpu
        for routine in self.APPLY:
            cpu.call(routine, 5_000_000)
            if routine == ocm_patch.INPUT_FIFO:     # E17 keeps its results, not its link write
                self.assertEqual((x[0x1100], x[0x1101]), (0x06, 0x82))
                x[0x1100], x[0x1101] = self.TRAINED
        x[0xC034] = 1
        return cpu

    def assert_same_as_stock(self, cpu, **route):
        ref = self.stock_route(**route)
        skip = {0x1001, 0x1002, ocm_patch.CAPS_FIXES, ocm_patch.PROBE_REQUEST, ocm_patch.PROBE_STATUS,
                ocm_patch.TICK_COUNTER, ocm_patch.TICK_COUNTER + 1, ocm_patch.LOOP_COUNTER,
                ocm_patch.LOOP_COUNTER + 1, *range(ocm_patch.DSC_SENT, ocm_patch.DSC_DEBUG_AT + 4),
                0xA000}   # E21: f_32F7 (bars) writes FF; so does every stock video start (f_3623 at 0x2007)
        diff = [hex(a) for a in range(0x10000) if a not in skip and cpu.xdata[a] != ref.xdata[a]]
        self.assertEqual(diff, [])
        self.assertEqual(bytes(cpu.iram[0x77:0xC2]), bytes(ref.iram[0x77:0xC2]))
        self.assertEqual(cpu.iram[0x61], ref.iram[0x61])

    def test_dsc_on_and_off_match_the_stock_routines(self):
        cpu, st = self.hook_machine(ocm_patch.REQ_DSC)
        x = cpu.xdata
        self.assertEqual(self.h_values(x), list(ocm_patch.DSC_PLAIN))       # the EC's table
        self.assertEqual((x[0x01B1] & 0x42, cpu.iram[0x61]), (0x40, 0))     # f_3712 runs; no DSC yet
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_DSC)
        self.assertEqual(self.h_values(x), list(ocm_patch.DSC_TABLE))
        self.assertEqual((x[0x01EF] | x[0x01F0] << 8, x[0x0140] & 1, x[0x01B1] & 2), (202, 1, 2))
        self.assertEqual(x[0x01B1] & ocm_patch.TRANS_MASK, ocm_patch.TRANS_BURST)     # E20: burst while DSC
        self.assertEqual((x[0xC038] & 3, x[0xC050] | x[0xC051] << 8), (2, 375))       # burst, 1.2 x 312
        self.assertEqual(x[0x20E8] | x[0x20EC] << 8, ocm_patch.THRESHOLDS[True])
        self.assertEqual(bytes(x[0x0280:0x02F0]), self.tables[540][2:])
        dsi = lambda off: int.from_bytes(bytes(x[0xC000 + off:0xC004 + off]), "little")
        self.assertEqual((dsi(0x3C), dsi(0xF0), x[0x0148], cpu.iram[0x61]), (360, 1, 0x15, 1))
        self.assertEqual((x[0xC034], x[0xC004]), (1, 1))                     # command mode until the wake
        self.assertEqual((x[ocm_patch.DSC_SENT + 3], x[ocm_patch.DSC_SENT + 4]), (1, 0))
        self.assertEqual(x.reads, [])
        self.assertLessEqual(st["max_sp"], 0xEF + 10)      # as stock's video_init -> timing_recalc
        self.assert_same_as_stock(cpu, width=540)
        before = len(x.log)
        self.probe_pass(cpu)                                # done: the next pass does nothing
        self.assertEqual(len(x.log), before)
        x[ocm_patch.PROBE_REQUEST] = 0
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(self.h_values(x), list(ocm_patch.DSC_PLAIN))
        self.assertEqual((x[0x0140] & 1, x[0x01B1] & 2, dsi(0xF0), dsi(0x3C), cpu.iram[0x61]), (0, 0, 0, 1080, 0))
        self.assertEqual((x[0x01B1] & ocm_patch.TRANS_MASK, dsi(0x38) & 3), (ocm_patch.TRANS_EVENTS, 1))   # back
        self.assertEqual(x[ocm_patch.DSC_SENT + 3], 2)
        self.assert_same_as_stock(cpu, after=540)

    def test_switch_never_touches_the_link(self):
        # E16 on the Deck: 0x2DC5 wrote DPCD 0x100/0x101 = 06 82 with the link up at 5.4 Gbps;
        # the eDP link dropped (2 x 1.62G, lanes not trained) and the panel stayed black
        for request in (ocm_patch.REQ_DSC, (ocm_patch.REQ_DSC | ocm_patch.REQ_ONE_SLICE)):
            with self.subTest(request=request):
                cpu, _ = self.hook_machine(request)
                x = cpu.xdata
                base = type(x)

                class Watched(base):                    # also notes every write to DPCD 0x100-0x1FF
                    def __setitem__(s, a, v):
                        if isinstance(a, int) and 0x1100 <= a <= 0x11FF:
                            s.link_writes.append(a)
                        base.__setitem__(s, a, v)
                x.__class__, x.link_writes = Watched, []
                dpcd = bytes(x[0x1000:0x1300])
                self.probe_pass(cpu)
                x[ocm_patch.PROBE_REQUEST] = 0
                self.probe_pass(cpu)
                self.assertEqual(x[ocm_patch.DSC_SENT + 3], 2)
                changed = [hex(0x1000 + i) for i, b in enumerate(dpcd)
                           if x[0x1000 + i] != b and 0x1000 + i not in (0x1001, 0x1002)]   # E11's caps
                self.assertEqual(changed, [])
                self.assertEqual(x.link_writes, [])
                self.assertEqual(cpu.iram[ocm_patch.LANE_DSC_IRAM], 0)

    def test_one_slice_and_a_slice_change_while_on(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_DSC | ocm_patch.REQ_ONE_SLICE)
        x = cpu.xdata
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], (ocm_patch.REQ_DSC | ocm_patch.REQ_ONE_SLICE))
        self.assertEqual(bytes(x[0x0280:0x02F0]), self.tables[1080][2:])
        self.assert_same_as_stock(cpu, width=1080)
        x[ocm_patch.PROBE_REQUEST] = ocm_patch.REQ_DSC      # two slices: only the PPS changes
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_DSC)
        self.assertEqual(bytes(x[0x0280:0x02F0]), self.tables[540][2:])
        self.assertEqual(x[ocm_patch.DSC_SENT + 3], 2)
        self.assert_same_as_stock(cpu, width=540)

    # -- E21: the bridge's own colour bars (VIDEO_BIST_MODE) ------------------

    def test_bars_alone_match_the_stock_bist_start(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_BARS)
        x = cpu.xdata
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_BARS)
        self.assertEqual(self.h_values(x), list(ocm_patch.DSC_PLAIN))        # the EC's table kept
        self.assertEqual((x[0x01B1] & 0x2E, x[0x0140] & 1), (0x24, 0))       # bars, events, no DSC
        self.assertEqual((cpu.iram[0x5D], x[ocm_patch.TEST_PATTERN_CTRL]), (0x20, ocm_patch.DISPLAY_BIST_EN))
        dsi = lambda off: int.from_bytes(bytes(x[0xC000 + off:0xC004 + off]), "little")
        self.assertEqual((dsi(0x3C), dsi(0x50), dsi(0xF0)), (1080, 931, 0))
        self.assertEqual((x[0xC034], x[0xC004]), (1, 1))
        self.assertEqual(x.reads, [])
        self.assert_same_as_stock(cpu, bars=True)
        x[ocm_patch.PROBE_REQUEST] = 0                       # bars off: the eDP input again
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual((x[0x01B1] & 0x20, cpu.iram[0x5D], x[ocm_patch.TEST_PATTERN_CTRL]), (0, 0, 0))
        self.assertEqual(x[ocm_patch.DSC_SENT + 3], 2)
        self.assert_same_as_stock(cpu)

    def test_bars_with_dsc_match_the_stock_bist_start(self):
        for width, bits in ((540, 0), (1080, ocm_patch.REQ_ONE_SLICE)):
            with self.subTest(width=width):
                request = ocm_patch.REQ_BARS | ocm_patch.REQ_DSC | bits
                cpu, _ = self.hook_machine(request)
                x = cpu.xdata
                self.probe_pass(cpu)
                self.assertEqual(x[ocm_patch.PROBE_STATUS], request)
                self.assertEqual(self.h_values(x), list(ocm_patch.DSC_TABLE))
                self.assertEqual((x[0x01B1] & 0x2E, x[0x0140] & 1), (0x2A, 1))   # bars, DSC, burst
                self.assertEqual(x[ocm_patch.TEST_PATTERN_CTRL], ocm_patch.DISPLAY_BIST_EN)
                self.assertEqual(bytes(x[0x0280:0x02F0]), self.tables[width][2:])
                self.assert_same_as_stock(cpu, width=width, bars=True)
                x[ocm_patch.PROBE_REQUEST] = ocm_patch.REQ_BARS               # DSC off, bars stay
                self.probe_pass(cpu)
                self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_BARS)
                self.assertEqual(self.h_values(x), list(ocm_patch.DSC_PLAIN))
                self.assert_same_as_stock(cpu, after=width, bars=True)
                x[ocm_patch.PROBE_REQUEST] = 0
                self.probe_pass(cpu)
                self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
                self.assertEqual(x[ocm_patch.DSC_SENT + 3], 3)
                self.assert_same_as_stock(cpu, after=width)

    def test_bars_with_dsc_tell_the_panel(self):
        request = ocm_patch.REQ_BARS | ocm_patch.REQ_DSC
        cpu, _ = self.hook_machine(request)
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS] & ocm_patch.REQ_DSC, ocm_patch.REQ_DSC)

    def test_dsc_timings_match_the_stock_routines(self):
        # E22: request bits 4-5 pick the transmit mode and the lane factor (0x01:9F) while DSC runs
        dsi = lambda x, off: int.from_bytes(bytes(x[0xC000 + off:0xC004 + off]), "little")
        expect = {0: (2, 375, 0x7B, 0x226), 1: (2, 375, 0x00, 0x226), 2: (1, 312, 0x00, 0x1A8), 3: (1, 312, 0x7B, 0x1A8)}
        for timing, (mode, hline, factor, threshold) in expect.items():
            with self.subTest(timing=timing):
                request = ocm_patch.REQ_DSC | timing << ocm_patch.REQ_TIMING_SHIFT
                cpu, _ = self.hook_machine(request)
                x = cpu.xdata
                self.assertEqual(x[ocm_patch.LANE_FACTOR], 0x7B)                # the EC's
                self.probe_pass(cpu)
                self.assertEqual(x[ocm_patch.PROBE_STATUS], request)
                self.assertEqual((dsi(x, 0x38) & 3, dsi(x, 0x50), x[ocm_patch.LANE_FACTOR]), (mode, hline, factor))
                self.assertEqual(x[0x20E8] | x[0x20EC] << 8, threshold)
                self.assert_same_as_stock(cpu, width=540, timing=timing)
                other = (timing + 2) % 4                                          # a timing change while on
                x[ocm_patch.PROBE_REQUEST] = ocm_patch.REQ_DSC | other << ocm_patch.REQ_TIMING_SHIFT
                self.probe_pass(cpu)
                self.assert_same_as_stock(cpu, width=540, timing=other)
                x[ocm_patch.PROBE_REQUEST] = 0
                self.probe_pass(cpu)
                self.assertEqual((x[ocm_patch.PROBE_STATUS], x[ocm_patch.LANE_FACTOR]), (0, 0x7B))
                self.assert_same_as_stock(cpu, after=540, timing=other)

    def test_lane_factor_matches_the_line_stretch(self):
        # timing 1: lanes and line both 1.2x; timing 2: both 1x (emulated through f_3387 / f_38F0)
        self.assertEqual(ocm_patch.DSC_TIMINGS[1], (ocm_patch.TRANS_BURST, 0))
        self.assertEqual(ocm_patch.DSC_TIMINGS[2], (ocm_patch.TRANS_EVENTS, 0))

    def test_refused_unless_the_ecs_lane_factor(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_DSC)
        cpu.xdata[ocm_patch.LANE_FACTOR] = 0x00
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(cpu.xdata[ocm_patch.DSC_SENT + 4], 1)

    def test_one_slice_bit_alone_does_nothing(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_ONE_SLICE)
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(self.dsi_writes(cpu), [])
        self.assertEqual(self.h_values(cpu.xdata), list(ocm_patch.DSC_PLAIN))

    def test_refused_unless_the_ecs_transmit_mode(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_DSC)
        cpu.xdata[0x01B1] = cpu.xdata[0x01B1] & ~ocm_patch.TRANS_MASK | ocm_patch.TRANS_BURST
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(cpu.xdata[ocm_patch.DSC_SENT + 4], 1)

    def test_refused_unless_the_ec_table(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_DSC | ocm_patch.REQ_READ)
        x = cpu.xdata
        x[0x01A2] = 0x87                                    # HFP 135: not the EC's table
        x.log.clear()
        self.probe_pass(cpu)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0)
        self.assertEqual(x[ocm_patch.PROBE_REQUEST], ocm_patch.REQ_READ)   # DSC dropped
        self.assertEqual(x[ocm_patch.DSC_SENT + 4], 1)
        self.assertEqual(self.dsi_writes(cpu), [])
        self.assertEqual((x[0x0140] & 1, x[0x01B1] & 2, x[0x01A0]), (0, 0, 0x38))

    def test_switch_only_asleep_in_a1_with_the_fix_on(self):
        for kwargs in (dict(asleep=0), dict(state=0xA4), dict(enable=ocm_patch.DISABLED)):
            with self.subTest(**kwargs):
                cpu, _ = PanelProbe.probe_machine(self, {}, request=ocm_patch.REQ_DSC, **kwargs)
                self.probe_pass(cpu, 2_000_000)
                self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)
                self.assertEqual(cpu.xdata[0x01A0], 1080 & 0xFF)

    def test_h_blank_follows_analogix(self):
        # DSC_setting: ((HFP + HSYNC + HBP) x 3 x panels) x 12 / 10 + 1, from the panel-side values
        self.assertEqual(ocm_patch.DSC_H_BLANK, (47 + 1 + 8) * 3 * 12 // 10 + 1)
        self.assertEqual(3 * sum(ocm_patch.DSC_TABLE), 1248)          # what the GPU must send per line
        self.assertEqual(3 * sum(ocm_patch.DSC_TABLE) % 4, 0)         # E18: a whole DSI byte clock per line (4 lanes)

    # -- the wake ------------------------------------------------------------

    def wake(self, request, status=0, replies=None, xdata=_PanelXdata):
        cpu, st = self.machine(instructions_per_tick=400)
        x = xdata(0x10000, lambda: st["ticks"], self.REPLIES if replies is None else replies)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.PROBE_REQUEST], x[ocm_patch.PROBE_STATUS] = request, status
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        return cpu, st

    def e11_wake(self):
        ref = Cpu(self.e11 + b"\xff" * (0x10000 - len(self.e11)))
        ref.sfr[0x81] = 0xEF
        ref.xdata = _LoggedXdata(0x10000, lambda: 0)
        ref.xdata[0xC074], ref.xdata[0xC004] = 0x05, 0x01
        ref.xdata[ocm_patch.ASLEEP], ref.xdata[0xC034] = 1, 1
        ref.xdata.log.clear()
        ref.call(self.e11_labels["restart"], 80_000_000)
        return self.dsi_writes(ref)

    @staticmethod
    def long_write(command, data):
        payload = bytes([command, *data])
        words = [(0x70, int.from_bytes(payload[i:i + 4].ljust(4, b"\0"), "little"))
                 for i in range(0, len(payload), 4)]
        return words + [(0x6C, len(payload) << 8 | 0x39)]

    ERROR_READ = []                 # E18-E20 read 05 after each packet (on page 1); E21 doesn't

    def dsc_packets(self, width):
        table = self.tables[width]
        out = self.long_write(0xC6, table[:2]) + self.ERROR_READ
        for cmd, first, count in ocm_patch.PPS_PANEL_PARTS:
            out += self.long_write(cmd, table[2 + first:2 + first + count]) + self.ERROR_READ
        out += self.pps_packet(width) + self.ERROR_READ
        return out + [(0x6C, 0x0107)] + self.ERROR_READ

    @staticmethod
    def pps_packet(width):
        """E19: the standard DSI PPS packet (type 0x0A) with all 128 PPS bytes."""
        import dsc_pps
        pps = dsc_pps.pack(dsc_pps.config_8bpp(width))
        assert len(pps) == 128
        words = [(0x70, int.from_bytes(pps[i:i + 4], "little")) for i in range(0, 128, 4)]
        return words + [(0x6C, 128 << 8 | 0x0A)]

    def test_no_dsc_wakes_exactly_like_e11(self):
        for request in (0, ocm_patch.REQ_DSC, (ocm_patch.REQ_DSC | ocm_patch.REQ_ONE_SLICE)):   # asked for, not switched yet
            with self.subTest(request=request):
                cpu, _ = self.wake(request)
                self.assertEqual(self.dsi_writes(cpu), self.e11_wake())
                self.assertEqual(cpu.xdata.reads, [])
                self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], 0)

    def test_dsc_commands_after_the_wakes_page_1_write(self):
        e11 = self.e11_wake()
        b4 = next(i for i in range(e11.index((0x6C, 0x019F15)) + 1, len(e11)) if e11[i][0] == 0x6C) + 1
        for status, width in ((ocm_patch.REQ_DSC, 540), ((ocm_patch.REQ_DSC | ocm_patch.REQ_ONE_SLICE), 1080)):
            with self.subTest(width=width):
                cpu, st = self.wake(status, status)
                self.assertEqual(self.dsi_writes(cpu), e11[:b4] + self.dsc_packets(width) + e11[b4:])
                x = cpu.xdata
                self.assertEqual(x[ocm_patch.DSC_SENT + 2], 1)
                self.assertEqual(x[ocm_patch.DSC_SENT + 1] & 0x08, 0)          # payload FIFO never full
                self.assertEqual((x[ocm_patch.PROBE_STATUS], x[ocm_patch.PROBE_REQUEST]), (status, status))
                self.assertEqual(x[0xC034], 0)                                  # video mode at the end
                self.assertLessEqual(st["max_sp"], 0xEF + 8)
        self.assertEqual(e11[b4], (0x34, 0))                    # the record sits right before video mode
        self.assertIn((0x70, 0x5A5AFD), e11[:b4])               # unlocked (FD 5A 5A) before it

    def test_panel_gets_chipones_split_of_the_pps(self):
        import test_dsc_pps
        table = self.tables[540]
        self.assertEqual(table[:2], bytes([0x11, 0x8A]))
        self.assertEqual(table[2:2 + 88], bytes(test_dsc_pps.CHIPONE_8BPP))
        self.assertEqual(self.tables[1080][:2], bytes([0x11, 0x88]))
        self.assertEqual([(first, count) for _, first, count in ocm_patch.PPS_PANEL_PARTS],
                         [(0, 32), (32, 32), (64, 24)])                 # C7, C8, C9: bytes 0-87

    def test_reads_after_the_dsc_commands(self):
        request = ocm_patch.REQ_READ | ocm_patch.REQ_DSC
        cpu, st = self.wake(request, ocm_patch.REQ_DSC)
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.DSC_READS])
        h = [v for r, v in self.dsi_writes(cpu) if r == 0x6C]
        page_0, first = h.index(ocm_patch.PAGE_0[1]), h.index(0x0A06)
        self.assertLess(h.index(0x0107), page_0)               # compression on, then 9F 00, the reads,
        self.assertLess(page_0, first)                         # then 9F 01 again (E21)
        self.assertEqual(h[h.index(0xA206) + 1], ocm_patch.PAGE_1[1])
        expected = b"".join(bytes(self.REPLIES[c])[:n].ljust(n, b"\0") for c, n in ocm_patch.DSC_READS)
        self.assertEqual(bytes(x[0x1340:0x1340 + len(expected)]), expected)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_READ | ocm_patch.REQ_DSC)
        self.assertEqual(x[ocm_patch.PROBE_REQUEST], ocm_patch.REQ_DSC)
        self.assertEqual(h[-1], 0x2905)
        self.assertLessEqual(st["max_sp"], 0xEF + 8)

    def test_reads_are_documented_and_fit(self):
        # E21: only commands in the ICNA3512 datasheet's command list (no 03h/0Ch/0Dh there)
        self.assertEqual([c for c, _ in ocm_patch.DSC_READS], [0x0A, 0x0E, 0x0F, 0x05, 0x8F, 0x49, 0x54, 0x0B, 0xA2])
        self.assertEqual(ocm_patch.DSC_READS[-1], (0xA2, 8))
        self.assertLessEqual(sum(n for _, n in ocm_patch.DSC_READS), ocm_patch.PROBE_BASELINE - ocm_patch.PROBE_DATA)
        self.assertEqual(ocm_patch.PAGE_0[1], 0x009F15)

    def test_reads_on_page_0_at_a_plain_wake_too(self):
        # the restore's wake (DSC off): what the panel counted while DSC video ran
        cpu, _ = self.wake(ocm_patch.REQ_READ, 0)
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.DSC_READS])
        h = [v for r, v in self.dsi_writes(cpu) if r == 0x6C]
        self.assertLess(h.index(ocm_patch.PAGE_0[1]), h.index(0x0A06))
        self.assertEqual(h[h.index(0xA206) + 1], ocm_patch.PAGE_1[1])
        self.assertNotIn(0x0107 , h[h.index(0x019F15) + 1:h.index(ocm_patch.PAGE_0[1])])   # no DSC packets

    def test_no_panel_reads_without_the_read_bit(self):
        replies = {**self.REPLIES, 0x05: b"\x07"}
        cpu, st = self.wake(ocm_patch.REQ_DSC, ocm_patch.REQ_DSC, replies=replies)
        x = cpu.xdata
        self.assertEqual(x.reads, [])
        self.assertEqual(list(x[ocm_patch.DSC_ERRORS:ocm_patch.DSC_ERRORS + 6]), [0] * 6)
        self.assertLess(ocm_patch.DSC_DEBUG_AT + 3, ocm_patch.RAM_MARK)
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_DSC)    # no short replies counted
        self.assertLessEqual(st["max_sp"], 0xEF + 8)

    def test_dsc_debug_sampled_in_the_wake(self):
        cpu, _ = self.wake(0)                                              # DSC off: nothing kept
        self.assertEqual(list(cpu.xdata[ocm_patch.DSC_DEBUG_AT:ocm_patch.DSC_DEBUG_AT + 4]), [0] * 4)
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.PROBE_REQUEST] = ocm_patch.REQ_READ | ocm_patch.REQ_DSC
        x[ocm_patch.PROBE_STATUS] = ocm_patch.REQ_DSC
        x[ocm_patch.DSC_DEBUG] = 0x88
        cpu.call(self.labels["restart"], 80_000_000)
        self.assertEqual(list(x[ocm_patch.DSC_DEBUG_AT:ocm_patch.DSC_DEBUG_AT + 4]), [0, 0, 0x88, 0x88])
        self.assertEqual(x[ocm_patch.DSC_DEBUG], 0x88)                     # read only, never written
        self.assertEqual(x[ocm_patch.PROBE_STATUS], ocm_patch.REQ_READ | ocm_patch.REQ_DSC)

    def test_dsc_debug_sampled_around_the_switch(self):
        cpu, _ = self.hook_machine(ocm_patch.REQ_DSC)
        cpu.xdata[ocm_patch.DSC_DEBUG] = 0x11
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], ocm_patch.REQ_DSC)
        self.assertEqual(cpu.xdata[ocm_patch.DSC_DEBUG_AT], 0x11)
        self.assertEqual(cpu.xdata[ocm_patch.DSC_DEBUG_AT + 1], 0x11)

    def test_nothing_depends_on_0x1340_being_ram(self):
        class NoRam(_PanelXdata):
            def __setitem__(s, a, v):
                if isinstance(a, int) and 0x1340 <= a <= 0x137F:
                    return
                super().__setitem__(a, v)

            def __getitem__(s, a):
                if isinstance(a, int) and 0x1340 <= a <= 0x137F:
                    return 0
                return super().__getitem__(a)
        e11 = self.e11_wake()
        b4 = next(i for i in range(e11.index((0x6C, 0x019F15)) + 1, len(e11)) if e11[i][0] == 0x6C) + 1
        cpu, _ = self.wake(ocm_patch.REQ_READ | ocm_patch.REQ_DSC, ocm_patch.REQ_DSC, xdata=NoRam)
        packets = [w for w in self.dsi_writes(cpu)                     # without the reads' own headers
                   if w[0] == 0x70 or w[0] == 0x6C and w[1] & 0xFF not in (0x37, 0x06)]
        pages = [(0x6C, ocm_patch.PAGE_0[1]), (0x6C, ocm_patch.PAGE_1[1])]   # E21: around the reads
        self.assertEqual(packets, [w for w in e11[:b4] + self.dsc_packets(540) + pages + e11[b4:]
                                   if w[0] == 0x70 or w[0] == 0x6C and w[1] & 0xFF not in (0x37, 0x06)])
        self.assertEqual(cpu.xdata[0xC034], 0)
        cpu, _ = self.wake(0, xdata=NoRam)
        self.assertEqual(self.dsi_writes(cpu), e11)

    def test_start_up_clears_the_results_area(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True,
                                     advertise_hbr2=True, panel_dsc=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(list(cpu.xdata[0x133D:0x137F]), [0] * 0x42)
        self.assertEqual(cpu.xdata[ocm_patch.RAM_MARK], ocm_patch.RAM_MARK_VALUE)

    def test_builds_and_leaves_e15_e13_e11_unchanged(self):
        common = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                      follow_panel_enable=True, valve_only=True)
        hashes = {"E11": (dict(version_build=0xEB, advertise_hbr2=True), "198f1318"),
                  "E13": (dict(version_build=0xED, advertise_hbr2=True, panel_probe=True), "6aaf28f5"),
                  "E15": (dict(version_build=0xEF, advertise_hbr2=True, panel_scaler=True), "0dbe6fe8")}
        for name, (extra, prefix) in hashes.items():
            with self.subTest(name):
                data = bytes(ocm_patch.build(self.stock, **common, **extra).data)
                self.assertEqual(hashlib.sha256(data).hexdigest()[:8], prefix)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_dsc=True, **common)                       # needs E11's caps
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_dsc=True, panel_scaler=True, advertise_hbr2=True, **common)


class PanelReads(AdvertiseHbr2):
    """--panel-reads (E24): every E11 test, plus the host-listed reads in E13's
    asleep-A1 hook (before the wake). The wake itself is E11's, request or not.
    E23 read inside the wake and brought the cross-feed fault back."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    REPLIES = {0xDA: b"\x41", 0xDB: b"\x42\x43\x44\x45", 0xDC: b"\x46", 0x0A: b"\x08", 0x0E: b"\x00",
               0x0F: b"\xc0", 0x05: b"\x00", 0x54: b"\x2c", 0xA0: bytes(range(0x35, 0x35 + 27))}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   False, True, True, reads=True)
        cls.data = image.finish()
        e11 = ocm_patch.Image(cls.stock)
        cls.e11_labels = ocm_patch.patch_panel_restart(e11, True, True, True, None, True, True, True, True, True,
                                                       False, True)
        cls.e11 = e11.finish()

    e11_wake = PanelDsc.e11_wake
    probe_pass = PanelProbe.probe_pass

    def asleep(self, request=ocm_patch.REQ_READ, reads=ocm_patch.DEFAULT_READS, replies=None):
        cpu, st = PanelProbe.probe_machine(self, self.REPLIES if replies is None else replies, request=request)
        x = cpu.xdata
        x[ocm_patch.READS_LIST:ocm_patch.READS_LIST + 16] = bytes(b for p in reads for b in p).ljust(16, b"\0")
        x[ocm_patch.READS_DATA:ocm_patch.READS_DATA_END] = b"\xee" * 32        # stale results
        x.log.clear()
        return cpu, st

    def test_wake_is_exactly_e11_with_or_without_a_request(self):
        for request in (0, ocm_patch.REQ_READ):
            with self.subTest(request=request):
                cpu, st = self.machine(instructions_per_tick=400)
                x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
                x[:] = cpu.xdata
                cpu.xdata = x
                x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
                x[ocm_patch.PROBE_REQUEST] = request
                x.log.clear()
                cpu.call(self.labels["restart"], 80_000_000)
                self.assertEqual(self.dsi_writes(cpu), self.e11_wake())
                self.assertEqual(x.reads, [])

    def test_no_request_does_nothing_while_asleep(self):
        cpu, _ = self.asleep(request=0)
        self.probe_pass(cpu)
        self.assertEqual(self.dsi_writes(cpu), [])
        self.assertEqual(cpu.xdata.reads, [])

    def test_default_list_read_on_page_0_before_the_wake(self):
        cpu, st = self.asleep()
        self.probe_pass(cpu)
        x = cpu.xdata
        self.assertEqual(x.reads, [c for c, _ in ocm_patch.DEFAULT_READS])
        writes = self.dsi_writes(cpu)
        self.assertEqual(writes[0], (0x34, 1))                              # command mode
        unlock = writes.index(ocm_patch.UNLOCK)
        h = [v for r, v in writes if r == 0x6C]
        self.assertEqual(writes[unlock + 1], (0x6C, 0x0339))
        self.assertEqual(h[1], ocm_patch.PAGE_0[1])                         # FD 5A 5A, 9F 00, then the reads
        self.assertEqual(h[2:-1], [v for c, n in ocm_patch.DEFAULT_READS for v in (n << 8 | 0x37, c << 8 | 0x06)])
        self.assertEqual(h[-1], ocm_patch.PAGE_1[1])                        # 9F 01 as the last wake left it
        self.assertNotIn((0x04, 0), writes)
        expected = b"".join(bytes(self.REPLIES[c])[:n] for c, n in ocm_patch.DEFAULT_READS)
        self.assertEqual(bytes(x[ocm_patch.READS_DATA:ocm_patch.READS_DATA + len(expected)]), expected)
        self.assertEqual(bytes(x[ocm_patch.READS_DATA + len(expected):ocm_patch.READS_DATA_END]),
                         bytes(32 - len(expected)))
        self.assertEqual(list(x[ocm_patch.READS_COUNTS:ocm_patch.READS_COUNTS + 8]), [1] * 8)
        self.assertEqual(x[ocm_patch.READS_DONE], 8)
        self.assertEqual((x[ocm_patch.PROBE_STATUS], x[ocm_patch.PROBE_REQUEST]), (ocm_patch.REQ_READ, 0))
        self.assertEqual(x[ocm_patch.STATE], 0xA1)                          # the wake still comes
        self.assertLessEqual(st["max_sp"], 0xEF + 6)
        before = len(x.log)
        self.probe_pass(cpu)                                                # done: nothing more
        self.assertEqual(len(x.log), before)

    def test_host_list_long_reply_and_the_32_byte_limit(self):
        cpu, _ = self.asleep(reads=((0xA0, 27), (0xDB, 4), (0xDA, 1), (0x0A, 1)))
        self.probe_pass(cpu)
        x = cpu.xdata
        self.assertEqual(x.reads, [0xA0, 0xDB, 0xDA])
        self.assertEqual(x[ocm_patch.READS_DONE], 3)
        self.assertEqual(bytes(x[ocm_patch.READS_DATA:ocm_patch.READS_DATA_END]),
                         self.REPLIES[0xA0] + self.REPLIES[0xDB] + self.REPLIES[0xDA])

    def test_list_ends_at_length_0_and_an_empty_list_reads_nothing(self):
        cpu, _ = self.asleep(reads=((0x0A, 1), (0x0F, 0), (0xDA, 1)))
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata.reads, [0x0A])
        cpu, _ = self.asleep(reads=())
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata.reads, [])
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_STATUS], ocm_patch.REQ_READ)

    def test_silent_panel_counts_and_resets_the_link(self):
        cpu, st = self.asleep(reads=((0x0A, 1), (0x0F, 1)), replies={})
        self.probe_pass(cpu, 60_000_000)
        x = cpu.xdata
        self.assertEqual(x[ocm_patch.PROBE_STATUS], 0x20 | ocm_patch.REQ_READ)
        writes = self.dsi_writes(cpu)
        self.assertEqual(writes[-2:], [(0x04, 0), (0x04, 1)])
        self.assertEqual(x[ocm_patch.STATE], 0xA1)

    def test_start_up_clears_and_writes_the_default_list(self):
        data = bytes(ocm_patch.build(self.stock, panel_restart=True, fast_restart=True, native_brightness=True,
                                     advertise_oled=True, follow_panel_enable=True, valve_only=True,
                                     advertise_hbr2=True, panel_reads=True).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        flat = bytes(b for pair in ocm_patch.DEFAULT_READS for b in pair)
        self.assertEqual(bytes(cpu.xdata[0x133E:0x1360]), bytes(0x22))
        self.assertEqual(bytes(cpu.xdata[0x1360:0x1370]), flat)
        self.assertEqual(bytes(cpu.xdata[0x1370:0x137F]), bytes(0x0F))
        self.assertEqual(cpu.xdata[ocm_patch.RAM_MARK], ocm_patch.RAM_MARK_VALUE)

    def test_default_reads_fit_and_layout(self):
        self.assertLessEqual(len(ocm_patch.DEFAULT_READS), ocm_patch.READS_MAX)
        self.assertLessEqual(sum(n for _, n in ocm_patch.DEFAULT_READS), 32)
        self.assertEqual((ocm_patch.READS_DATA, ocm_patch.READS_DATA_END, ocm_patch.READS_LIST,
                          ocm_patch.READS_COUNTS, ocm_patch.READS_BASELINE, ocm_patch.READS_DONE),
                         (0x1340, 0x1360, 0x1360, 0x1370, 0x1378, 0x137C))

    def test_builds_and_leaves_v3_unchanged(self):
        common = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                      follow_panel_enable=True, valve_only=True, advertise_hbr2=True)
        data = bytes(ocm_patch.build(self.stock, version_build=0xEB, **common).data)
        self.assertEqual(hashlib.sha256(data).hexdigest()[:8], "198f1318")
        data = bytes(ocm_patch.build(self.stock, version_build=0xF8, panel_reads=True, **common).data)
        self.assertEqual(hashlib.sha256(data).hexdigest()[:8], "26ed338b")
        for extra in (dict(panel_dsc=True), dict(panel_scaler=True)):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, panel_reads=True, **common, **extra)


class FixV32Start(BridgeStart, AdvertiseHbr2):
    """E25 = Fix v3.2 (0xF9): Fix v3.1 (E24) + --bridge-start (E10). Every E9, E11
    and E10 test on the combined image: the hold at the first start after
    power-up (a wake from sleep, boot, a Game/Desktop switch) works with HBR2 and
    the panel reader built in."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True)
        cls.data = image.finish()


class FixV32Reads(PanelReads):
    """E25: every E24 reader test on the combined image (nothing is held: the
    reader only runs asleep after our own sleep, the hold only at power-up)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True)
        cls.data = image.finish()

    OPTIONS = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                   follow_panel_enable=True, bridge_start=True, advertise_hbr2=True, panel_reads=True)

    def test_start_up_clears_and_writes_the_default_list(self):
        """Power-up: the hold armed (0x33A = 1), E10's counters cleared, the reader's
        list written and its RAM mark set."""
        data = bytes(ocm_patch.build(self.stock, **self.OPTIONS).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        x = cpu.xdata
        self.assertEqual((x[ocm_patch.HOLD], x[ocm_patch.BRIDGE_STARTS], x[ocm_patch.RELEASE_STATUS]), (1, 0, 0))
        flat = bytes(b for pair in ocm_patch.DEFAULT_READS for b in pair)
        self.assertEqual(bytes(x[0x1360:0x1370]), flat)
        self.assertEqual(x[ocm_patch.RAM_MARK], ocm_patch.RAM_MARK_VALUE)

    def test_builds_and_leaves_v3_unchanged(self):
        data = bytes(ocm_patch.build(self.stock, version_build=0xF9, **self.OPTIONS).data)
        self.assertEqual(data[0x102], 0xF9)
        common = dict(self.OPTIONS, bridge_start=False, valve_only=True)
        data = bytes(ocm_patch.build(self.stock, version_build=0xF8, **common).data)
        self.assertEqual(hashlib.sha256(data).hexdigest()[:8], "26ed338b")     # v3.1 unchanged


class NoDimmingStart(FixV32Start):
    """E26 (0xFA) = Fix v3.2 + --no-panel-dimming: every E9, E11 and E10 test on
    an image whose start-ups send 53 61 instead of 53 69 (the panel's dimming
    off; seen on the Deck 2026-12-07: 61 makes brightness jumps instant)."""

    WRCTRL = ocm_patch.WRCTRL_NO_DIMMING[1]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True, dimming=False)
        cls.data = image.finish()


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class NoDimming(unittest.TestCase):
    OPTIONS = dict(panel_restart=True, fast_restart=True, native_brightness=True, advertise_oled=True,
                   follow_panel_enable=True, bridge_start=True, advertise_hbr2=True, panel_reads=True)

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    def test_records_swap_only_the_53_parameter(self):
        on = ocm_patch.wake_records(True, True, True, True)
        off = ocm_patch.wake_records(True, True, True, True, dimming=False)
        self.assertEqual([i for i, (x, y) in enumerate(zip(on, off)) if x != y], [on.index(ocm_patch.WRCTRL_R04)])
        self.assertEqual(off[on.index(ocm_patch.WRCTRL_R04)], ocm_patch.WRCTRL_NO_DIMMING)
        self.assertEqual(len(on), len(off))

    def test_image_differs_only_in_the_53_bytes(self):
        v32 = bytes(ocm_patch.build(self.stock, version_build=0xF9, **self.OPTIONS).data)
        self.assertEqual(hashlib.sha256(v32).hexdigest()[:8], "c3dc0888")     # v3.2 unchanged
        e26 = bytes(ocm_patch.build(self.stock, version_build=0xFA, panel_dimming=False, **self.OPTIONS).data)
        record = lambda p: bytes([ocm_patch.GEN_HDR, 0x15, 0x53, p, 0])
        self.assertEqual((v32.count(record(0x69)), v32.count(record(0x61))), (3, 0))
        self.assertEqual((e26.count(record(0x69)), e26.count(record(0x61))), (0, 3))
        differ = [i for i in range(len(v32)) if v32[i] != e26[i]]
        self.assertEqual(len(differ), 8)               # build byte, 4 CRC bytes, three 53 parameters

    def test_needs_the_bridge_start(self):
        common = dict(self.OPTIONS, bridge_start=False, valve_only=True)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_dimming=False, **common)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class FirmwareName(unittest.TestCase):
    """--name (E28 on): the firmware's name at DPCD 0x380-0x39F (zone 6), copied at
    power-up from a db block that the tools can also find in an image file."""

    OPTIONS = dict(NoDimming.OPTIONS, panel_dimming=False)
    NAME = "DeckSight Fix v3.3"

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()
        cls.data = bytes(ocm_patch.build(cls.stock, version_build=0xFC, name=cls.NAME, **cls.OPTIONS).data)

    def start_up(self, data):
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        return cpu.xdata

    def test_start_up_serves_the_name_in_zone_6(self):
        x = self.start_up(self.data)
        self.assertEqual((x[0x31B0], x[0x31B4]), (0x380 >> 5, 0))
        self.assertEqual(bytes(x[0x1380:0x13A0]), self.NAME.encode().ljust(32, b"\0"))
        self.assertEqual(x[0x13A0], 0xA5)                       # nothing past the 32 bytes

    def test_rest_of_the_start_up_unchanged(self):
        """Everything E26's start-up writes is written the same with the name."""
        named, plain = self.start_up(self.data), self.start_up(
            bytes(ocm_patch.build(self.stock, version_build=0xFA, **self.OPTIONS).data))
        differ = [a for a in range(0x10000) if named[a] != plain[a]]
        self.assertEqual(differ, list(range(0x1380, 0x13A0)) + [0x31B0, 0x31B4])

    def test_name_found_in_the_image(self):
        self.assertEqual(ocm_patch.image_name(self.data), self.NAME)
        self.assertEqual(self.data[0x102], 0xFC)
        e26 = bytes(ocm_patch.build(self.stock, version_build=0xFA, **self.OPTIONS).data)
        self.assertEqual(hashlib.sha256(e26).hexdigest()[:8], "3426fa71")     # E26 unchanged
        self.assertIsNone(ocm_patch.image_name(e26))
        self.assertIsNone(ocm_patch.image_name(self.stock))

    def test_bad_names_refused(self):
        for name in ("Fix v3.3", "DeckSight " + "x" * 22, "DeckSight \u00e9", "DeckSight \n"):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.build(self.stock, name=name, **self.OPTIONS)
        ocm_patch.build(self.stock, name="DeckSight " + "x" * 21, **self.OPTIONS)        # 31: fits
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, name=self.NAME, panel_restart=True)          # no brightness start-up


class PanelWrites(FixV32Reads):
    """E29 (--panel-writes): every Fix v3.2 reader test on an image with the
    writes built in, plus the writes: nothing selected = the same wake; a
    selection adds 9F group + DCS long write per entry, then 9F 01, right after
    the wake's own B4 write (unlocked, page 1, before video mode)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    # AYN's dtsi, verbatim (timing@3 = 90 Hz, timing@4 = 60 Hz)
    AYN = {90: ("9F 01", "B3 00 E0 40 10 A8 00", "9F 07", "B2 04 10 08 0C 04 00 C4",
                "D3 55 80 80 55 80 B0 00 9C 00 00 00 00 00 00 00", "CB 01 01 01 01 04 06 1C"),
           60: ("9F 01", "B3 00 E0 A0 10 C8 00", "9F 07", "B2 04 18 08 0C 02 00 C4",
                "D3 88 4A 4A 88 4A 4A 00 EB 00 00 00 00 00 00 00", "CB 01 01 01 01 04 09 2C")}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True, writes=True)
        cls.data = image.finish()

    def wake_with(self, select, listing=b"", sent=7):
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.WRITES_SELECT] = select
        x[ocm_patch.WRITES_LIST:ocm_patch.WRITES_LIST + 29] = bytes(listing).ljust(29, b"\xee")
        x[ocm_patch.WRITES_SENT] = sent
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        return cpu, st

    @staticmethod
    def packets(writes):
        out = []
        for group, command, parameters in writes:
            out += [(0x6C, group << 16 | 0x9F15)] + PanelDsc.long_write(command, parameters)
        return out + [(0x6C, ocm_patch.PAGE_1[1])] if writes else []

    def expected(self, writes):
        e11 = self.e11_wake()
        b4 = next(i for i in range(e11.index((0x6C, 0x019F15)) + 1, len(e11)) if e11[i][0] == 0x6C) + 1
        self.assertEqual(e11[b4], (0x34, 0))                    # right before video mode
        self.assertIn((0x70, 0x5A5AFD), e11[:b4])               # unlocked (FD 5A 5A) before it
        return e11[:b4] + self.packets(writes) + e11[b4:]

    def test_nothing_selected_wakes_exactly_as_before(self):
        for select in (0, len(ocm_patch.WRITE_PRESETS) + 1, 0x80, 0xFE):
            with self.subTest(select=select):
                cpu, _ = self.wake_with(select)
                self.assertEqual(self.dsi_writes(cpu), self.e11_wake())
                self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 7)

    def test_each_preset_after_the_wakes_b4_write(self):
        for number, (name, writes) in enumerate(ocm_patch.WRITE_PRESETS, 1):
            with self.subTest(preset=name):
                cpu, st = self.wake_with(number)
                self.assertEqual(self.dsi_writes(cpu), self.expected(writes))
                x = cpu.xdata
                self.assertEqual(x[ocm_patch.WRITES_SENT], 8)
                self.assertEqual(x[0xC034], 0)                  # video mode at the end
                self.assertEqual(x.reads, [])
                self.assertLessEqual(st["max_sp"], 0xEF + 8)

    def test_presets_are_ayns_values(self):
        def dtsi(writes):
            out, group = [], None
            for g, command, parameters in writes:
                if g != group:
                    out.append(f"9F {g:02X}")
                    group = g
                out.append(" ".join(f"{b:02X}" for b in (command, *parameters)))
            return tuple(out)
        presets = dict(ocm_patch.WRITE_PRESETS)
        self.assertEqual(dtsi(presets["odin-90"]), self.AYN[90])
        self.assertEqual(dtsi(presets["odin-60"]), self.AYN[60])
        self.assertEqual(dtsi(presets["odin-90-pwm"]), self.AYN[90][2:])
        self.assertEqual(dtsi(presets["odin-90-timing"]), self.AYN[90][:2])

    def test_host_list(self):
        writes = ((7, 0xB2, (1, 2, 3)), (1, 0xB3, (9,)), (7, 0xCB, (1, 2, 3, 4, 5, 6, 7, 8)))
        cpu, _ = self.wake_with(0xFF, ocm_patch.encode_writes(writes, 29))
        self.assertEqual(self.dsi_writes(cpu), self.expected(writes))
        self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8)

    def test_host_list_bounds(self):
        whole = ((7, 0xD3, tuple(range(26))),)                  # 1 + 28 bytes: exactly the list
        cases = (
            (bytes([28, 7, 0xD3, *range(26)]), whole),
            (bytes([1, 7, 0xB2]), ()),                          # n < 2: nothing, not even 9F 01
            (bytes([3, 7, 0xB2, 5, 25, 7, 0xD3]), ((7, 0xB2, (5,)),)),   # second entry: 4 + 1 + 25 > 29
            (bytes([3, 7, 0xB2, 5, 0, 3, 7, 0xCB, 1]), ((7, 0xB2, (5,)),)),  # 0 ends the list
            (bytes([0xFF, 7, 0xB2]), ()),
        )
        for listing, writes in cases:
            with self.subTest(listing=listing.hex(" ")):
                cpu, _ = self.wake_with(0xFF, listing)
                self.assertEqual(self.dsi_writes(cpu), self.expected(writes))
                self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8 if writes else 7)

    def test_reads_on_the_selected_group(self):
        for page in (0, 7):
            with self.subTest(page=page):
                cpu, _ = self.asleep(reads=((0xB2, 7),))
                cpu.xdata[ocm_patch.READS_PAGE] = page
                self.probe_pass(cpu)
                h = [v for r, v in self.dsi_writes(cpu) if r == 0x6C]
                self.assertEqual(h[1], page << 16 | 0x9F15)
                self.assertEqual(h[-1], ocm_patch.PAGE_1[1])
                self.assertEqual(cpu.xdata.reads, [0xB2])

    def test_start_up_maps_zone_7_and_clears_it(self):
        options = dict(self.OPTIONS, panel_dimming=False, name="DeckSight E29 panel writes")
        data = bytes(ocm_patch.build(self.stock, panel_writes=True, **options).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        x = cpu.xdata
        self.assertEqual((x[0x31B8], x[0x31BC]), (0x3A0 >> 5, 0))
        self.assertEqual(bytes(x[0x13A0:0x13C0]), bytes(32))
        self.assertEqual(x[ocm_patch.READS_PAGE], 0)
        self.assertEqual(bytes(x[0x1380:0x139A]), b"DeckSight E29 panel writes")
        plain = bytes(ocm_patch.build(self.stock, **options).data)       # without: Fix v3.3's start-up
        self.assertNotIn(b"\x90\x31\xb8", plain)

    def test_option_needs_fix_v33(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_writes=True, panel_restart=True)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.encode_writes(((7, 0xD3, tuple(range(27))),), 29)     # 31 bytes


class PanelDiag(PanelWrites):
    """E34 (--panel-diag): every E29 test (slot 0 and no skip, as at power-up),
    plus the write slots in DPCD 0x3BF (1: FD 5A 5A + the writes just before sleep
    out; 2: the same just after display on; anything else: nothing) and the
    reader skip in DPCD 0x37E (asks for skip + length, keeps the last length)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True, writes=True, diag=True)
        cls.data = image.finish()

    UNLOCK_PACKETS = [ocm_patch.UNLOCK, (0x6C, 0x0339)]

    def wake_when(self, when, select, listing=b""):
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.WRITES_SELECT] = select
        x[ocm_patch.WRITES_LIST:ocm_patch.WRITES_LIST + 29] = bytes(listing).ljust(29, b"\xee")
        x[ocm_patch.WRITES_SENT] = 7
        x[ocm_patch.WRITES_WHEN] = when
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        return cpu, st

    WRITES = ((0, 0x48, (0x13,)), (0x0F, 0xCE, (0x06,)))

    def test_slot_0_is_e29s_place(self):
        cpu, _ = self.wake_when(0, 0xFF, ocm_patch.encode_writes(self.WRITES, 29))
        self.assertEqual(self.dsi_writes(cpu), self.expected(self.WRITES))
        self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8)

    def test_slot_1_unlocks_and_writes_just_before_sleep_out(self):
        cpu, st = self.wake_when(1, 0xFF, ocm_patch.encode_writes(self.WRITES, 29))
        e11 = self.e11_wake()
        at = e11.index((0x6C, 0x1105))
        self.assertEqual(self.dsi_writes(cpu), e11[:at] + self.UNLOCK_PACKETS + self.packets(self.WRITES) + e11[at:])
        self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8)
        self.assertEqual(cpu.xdata[0xC034], 0)
        self.assertLessEqual(st["max_sp"], 0xEF + 8)

    def test_slot_2_unlocks_and_writes_just_after_display_on(self):
        for number, (name, writes) in ((0xFF, ("list", self.WRITES)), (1, ocm_patch.WRITE_PRESETS[0])):
            with self.subTest(select=name):
                listing = ocm_patch.encode_writes(writes, 29) if number == 0xFF else b""
                cpu, _ = self.wake_when(2, number, listing)
                e11 = self.e11_wake()
                at = e11.index((0x6C, 0x2905)) + 1
                self.assertEqual(self.dsi_writes(cpu), e11[:at] + self.UNLOCK_PACKETS + self.packets(writes) + e11[at:])
                self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8)

    def test_a_slot_with_nothing_selected_or_an_unknown_slot_sends_nothing(self):
        for when, select in ((1, 0), (2, 0), (3, 0xFF), (0xFF, 1)):
            with self.subTest(when=when, select=select):
                cpu, _ = self.wake_when(when, select, ocm_patch.encode_writes(self.WRITES, 29))
                self.assertEqual(self.dsi_writes(cpu), self.e11_wake())
                self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 7)

    def test_reader_skip(self):
        replies = dict(self.REPLIES)
        replies[0xA2] = bytes(range(0x10, 0x90))                # a 128-byte PPS
        for skip, length in ((0, 8), (31, 31), (96, 31), (120, 8)):
            with self.subTest(skip=skip):
                cpu, _ = self.asleep(reads=((0x0A, 1), (0xA2, length)), replies=replies)
                cpu.xdata[ocm_patch.READS_SKIP] = skip
                self.probe_pass(cpu)
                x = cpu.xdata
                h = [v for r, v in self.dsi_writes(cpu) if r == 0x6C]
                self.assertIn(1 << 8 | 0x37, h)                 # the first read: no skip
                self.assertIn((skip + length) << 8 | 0x37, h)   # then skip + length
                self.assertEqual(x[ocm_patch.READS_DATA], replies[0x0A][0])
                self.assertEqual(bytes(x[ocm_patch.READS_DATA + 1:ocm_patch.READS_DATA + 1 + length]),
                                 replies[0xA2][skip:skip + length])
                self.assertEqual(bytes(x[ocm_patch.READS_DATA + 1 + length:ocm_patch.READS_DATA_END]),
                                 bytes(31 - length))
                self.assertEqual(x[ocm_patch.READS_DONE], 2)
                self.assertEqual(x.fifo, [])                    # every word popped
                self.assertEqual(x[ocm_patch.STATE], 0xA1)

    def test_start_up_clears_the_skip(self):
        options = dict(self.OPTIONS, panel_dimming=False, name="DeckSight E34 diagnostics")
        data = bytes(ocm_patch.build(self.stock, panel_writes=True, panel_diag=True, **options).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 10_000)
        self.assertEqual(cpu.xdata[ocm_patch.READS_SKIP], 0)
        self.assertEqual(cpu.xdata[ocm_patch.WRITES_WHEN], 0)
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_diag=True, **options)


class Hardening(PanelDiag):
    """--hardening (E41): the 2026-12-22 review's fixes. Only its own tests and the
    writes' plain-wake and list tests run (the rest are switched off below)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True, writes=True, diag=True,
                                                   raw=True, harden=True)
        cls.data = image.finish()

    @staticmethod
    def _rewrite_on(x, address, nth, value):
        """From the nth read of `address` on, the host has rewritten it to `value`."""
        base = type(x)

        class Rewritten(base):
            seen = 0

            def __getitem__(self, a):
                if a == address:
                    Rewritten.seen += 1
                    if Rewritten.seen == nth:
                        bytearray.__setitem__(self, a, value)
                return base.__getitem__(self, a)
        x.__class__ = Rewritten

    def test_a_list_rewritten_mid_entry_sends_no_long_write(self):
        listing = ocm_patch.encode_writes(((7, 0xB2, (1, 2, 3)),), 29)
        for new in (0, 1, 0x20, 0xFF):
            with self.subTest(length=new):
                cpu, st = self.machine(instructions_per_tick=400)
                x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
                x[:] = cpu.xdata
                cpu.xdata = x
                x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
                x[ocm_patch.WRITES_SELECT] = 0xFF
                x[ocm_patch.WRITES_LIST:ocm_patch.WRITES_LIST + 29] = bytes(listing).ljust(29, b"\xee")
                x[ocm_patch.WRITES_SENT] = 7
                self._rewrite_on(x, ocm_patch.WRITES_LIST, 2, new)   # after the check, before the packet
                x.log.clear()
                cpu.call(self.labels["restart"], 80_000_000)
                e11 = self.e11_wake()
                b4 = next(i for i in range(e11.index((0x6C, 0x019F15)) + 1, len(e11)) if e11[i][0] == 0x6C) + 1
                group_then_back = [(0x6C, 7 << 16 | 0x9F15), (0x6C, ocm_patch.PAGE_1[1])]
                self.assertEqual(self.dsi_writes(cpu), e11[:b4] + group_then_back + e11[b4:])
                self.assertEqual(st["max_sp"] <= 0xEF + 8, True)

    def test_a_list_rewritten_to_a_valid_length_still_sends_it(self):
        listing = ocm_patch.encode_writes(((7, 0xB2, (1, 2, 0)),), 29)   # its last byte doubles as the end
        cpu, st = self.machine(instructions_per_tick=400)
        x = _PanelXdata(0x10000, lambda: st["ticks"], self.REPLIES)
        x[:] = cpu.xdata
        cpu.xdata = x
        x[ocm_patch.ASLEEP], x[0xC034] = 1, 1
        x[ocm_patch.WRITES_SELECT] = 0xFF
        x[ocm_patch.WRITES_LIST:ocm_patch.WRITES_LIST + 29] = bytes(listing).ljust(29, b"\xee")
        self._rewrite_on(x, ocm_patch.WRITES_LIST, 2, 4)          # 5 -> 4: B2 1 2, checked again, then the end
        x.log.clear()
        cpu.call(self.labels["restart"], 80_000_000)
        e11 = self.e11_wake()
        b4 = next(i for i in range(e11.index((0x6C, 0x019F15)) + 1, len(e11)) if e11[i][0] == 0x6C) + 1
        self.assertEqual(self.dsi_writes(cpu), e11[:b4] + self.packets(((7, 0xB2, (1, 2)),)) + e11[b4:])

    def test_a_read_length_grown_mid_read_stays_in_the_reply_area(self):
        replies = dict(self.REPLIES)
        replies[0xA2] = bytes(range(0x10, 0x10 + 0xF0))
        cpu, _ = self.asleep(reads=((0xA2, 8),), replies=replies)
        x = cpu.xdata
        before = bytes(x[0x1300:0x1330]) + bytes(x[ocm_patch.READS_LIST:ocm_patch.READS_LIST + 2])
        self._rewrite_on(x, ocm_patch.READS_LIST + 1, 2, 0xF0)    # rt_next checked 8; pr_read reads 0xF0
        self.probe_pass(cpu)
        self.assertEqual(bytes(x[ocm_patch.READS_DATA:ocm_patch.READS_DATA_END]), replies[0xA2][:32])
        after = bytes(x[0x1300:0x1330]) + bytes(x[ocm_patch.READS_LIST:ocm_patch.READS_LIST + 1])
        self.assertEqual(after, before[:-1])   # the wrap would hit 0x1300-0x132F (brightness, zones) and the list
        self.assertEqual(x[ocm_patch.STATE], 0xA1)

    # the brightness poll, as NativeBrightness runs it
    ready, request, run_pass, levels = (NativeBrightness.ready, staticmethod(NativeBrightness.request),
                                        NativeBrightness.run_pass, NativeBrightness.levels)

    def test_a_driver_level_of_zero_sends_the_bottom(self):
        cpu, _ = self.ready()
        self.request(cpu, 0)
        self.assertEqual(self.run_pass(cpu), [ocm_patch.brightness_table()[0]])
        self.assertEqual(self.run_pass(cpu), [])

    def test_raw_zero_sends_the_bottom_and_raw_still_works(self):
        for raw, expected in ((0, ocm_patch.brightness_table()[0]), (0x0001, 0x0001), (0x0A00, 0x0A00),
                              (0x1FFF, 0x1FFF), (0xE000, ocm_patch.brightness_table()[0])):
            with self.subTest(raw=hex(raw)):
                cpu, _ = self.ready()
                self.request(cpu, ocm_patch.RAW_MARK << 24 | raw)
                self.assertEqual(self.run_pass(cpu), [expected])

    def test_driver_levels_unchanged(self):
        table = ocm_patch.brightness_table()
        for millinits in (1, 1000, 150_000, 496_000, 0xFFFFFFFF):
            with self.subTest(millinits=millinits):
                cpu, _ = self.ready()
                self.request(cpu, millinits)
                self.assertEqual(self.run_pass(cpu), [table[min(millinits >> 9, len(table) - 1)]])

    def test_needs_fix_v37s_options(self):
        with self.assertRaisesRegex(ocm_patch.PatchError, "--hardening"):
            ocm_patch.build(self.stock, hardening=True, **self.OPTIONS)

    def test_e41_is_e40_plus_hardening(self):
        e41 = ocm_patch.build(self.stock, **bridge.E41_OPTIONS).finish()
        e40 = ocm_patch.build(self.stock, **bridge.E40_OPTIONS).finish()
        self.assertEqual(bridge.check_image(e41), [])
        caps = bytes([0x90, 0x10, 0x01, 0x74, 0x14, 0xF0, 0xA3, 0x74, 0xC2, 0xF0])   # 14 c2 before HPD
        self.assertEqual((e41.count(caps), e40.count(caps)), (1, 0))
        self.assertEqual(e41.count(bytes([0x70, 0x51, 0x09, 0, 0, 0x70, 0, 0x8B, 0, 0])), 3)
        self.assertEqual(e41[0x102], 0xCC)

    def test_caps_written_before_the_edid_copy(self):
        e41 = ocm_patch.build(self.stock, **bridge.E41_OPTIONS)
        data = e41.finish()
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(0x10000)
        cpu.xdata[ocm_patch.LINK_CAPS:ocm_patch.LINK_CAPS + 2] = b"\x0a\x82"   # the EC's
        cpu.hooks[ocm_patch.TABLE_LOAD] = lambda c: None
        hook = data[ocm_patch.EDID_CALL + 1] << 8 | data[ocm_patch.EDID_CALL + 2]
        cpu.call(hook, 100_000)
        self.assertEqual(bytes(cpu.xdata[ocm_patch.LINK_CAPS:ocm_patch.LINK_CAPS + 2]), bytes(ocm_patch.HBR2_CAPS))
        self.assertNotEqual(bytes(cpu.xdata[ocm_patch.EDID_BUFFER:ocm_patch.EDID_BUFFER + 8]), bytes(8))


for _name in dir(PanelDiag):
    if _name.startswith("test") and _name not in Hardening.__dict__ and _name not in (
            "test_nothing_selected_wakes_exactly_as_before", "test_host_list", "test_slot_0_is_e29s_place"):
        setattr(Hardening, _name, None)


class PanelOsc(PanelWrites):
    """E31 (--panel-osc 06): E29 plus 9F 0F, CE 06, 9F 01 in every wake, at E29's
    place and before the selected writes (so a test list can still override it)."""

    OWN_ONLY = True    # its own tests only: the inherited ones run in the classes that ship

    OSC = [(0x6C, 0x0F9F15), (0x6C, 0x06CE15), (0x6C, 0x019F15)]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.Image(cls.stock)
        cls.labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                                   True, True, True, reads=True, writes=True,
                                                   osc=ocm_patch.OSC_FIX)
        cls.data = image.finish()

    def split(self):
        plain = super().e11_wake()
        at = next(i for i in range(plain.index((0x6C, 0x019F15)) + 1, len(plain)) if plain[i][0] == 0x6C) + 1
        self.assertEqual(plain[at], (0x34, 0))                  # after the B4 write, before video mode
        return plain[:at], plain[at:]

    def e11_wake(self):           # the reference wake for every inherited test: plus 9F 0F, CE 22, 9F 01
        before, after = self.split()
        return before + self.OSC + after

    def expected(self, writes):
        before, after = self.split()
        return before + self.OSC + self.packets(writes) + after

    def test_option_needs_panel_writes(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_osc=6, **dict(self.OPTIONS, panel_dimming=False))
        options = dict(self.OPTIONS, panel_dimming=False, name="DeckSight E29 panel writes")
        with_osc = bytes(ocm_patch.build(self.stock, panel_writes=True, panel_osc=6, **options).data)
        without = bytes(ocm_patch.build(self.stock, panel_writes=True, **options).data)
        self.assertNotEqual(with_osc, without)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class DphyExperiments(unittest.TestCase):
    """--stop-wait / --clock-noncontinuous: run the real DSI set-up (0x0103)
    and DSI reset (0x2AF3) on the emulator and check what they write."""

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    def writes(self, data, entry):
        import decksight_panel as panel
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xC0
        t = panel.ocm_table(panel.BASELINE_R04.ocm)[:-2]
        for r, v in zip(t[::2], t[1::2]):
            cpu.xdata[0x100 + r] = v
        cpu.hooks[0x3DAB] = lambda c: None          # busy delay
        cpu.hooks[0x1BB5] = lambda c: None          # debug print
        log = {}

        class L(bytearray):
            def __setitem__(s, a, v):
                if isinstance(a, int) and 0xC000 <= a <= 0xC0FF:
                    log.setdefault(a & ~3, [0, 0, 0, 0])[a & 3] = v
                super().__setitem__(a, v)
        x = L(0x10000)
        x[:] = cpu.xdata
        cpu.xdata = x
        cpu.call(entry, 3_000_000)
        return {reg & 0xFF: b[0] | b[1] << 8 | b[2] << 16 | b[3] << 24 for reg, b in log.items()}

    def build(self, **options):
        return bytes(ocm_patch.build(self.stock, **options).data)

    def test_stock_values(self):
        regs = self.writes(self.stock, 0x0103)
        self.assertEqual(regs[0x94], 0x1)
        self.assertEqual(regs[0xA4] >> 8 & 0xFF, 0)
        self.assertEqual(self.writes(self.stock, 0x2AF3)[0x94], 0x1)

    def test_stop_wait(self):
        data = self.build(stop_wait=0x20)
        stock_if = self.writes(self.stock, 0x0103)[0xA4]
        regs = self.writes(data, 0x0103)
        self.assertEqual(regs[0xA4], stock_if | 0x20 << 8)          # lanes kept, stop-wait added
        self.assertEqual(regs[0x94], 0x1)                           # clock untouched
        diffs = [i for i in range(len(data)) if data[i] != self.stock[i]]
        self.assertTrue(all(i in (0x03E9, 0x03EA) or i >= ocm_patch.FREE_START for i in diffs))

    def test_clock_noncontinuous(self):
        data = self.build(clock_noncontinuous=True)
        self.assertEqual(self.writes(data, 0x0103)[0x94], 0x3)
        self.assertEqual(self.writes(data, 0x2AF3)[0x94], 0x3)
        self.assertEqual(self.writes(data, 0x0103)[0xA4], self.writes(self.stock, 0x0103)[0xA4])
        diffs = [i for i in range(len(data)) if data[i] != self.stock[i]]
        self.assertEqual([i for i in diffs if i < ocm_patch.CRC_OFFSET], list(ocm_patch.LPCLK_IMMEDIATES))

    def test_combines_with_the_fix(self):
        data = self.build(panel_restart=True, stop_wait=0x20, version_build=0xDA)
        self.assertEqual(ocm_patch.bridge_flash.check_image(data), [])
        self.assertEqual(self.writes(data, 0x0103)[0xA4] >> 8 & 0xFF, 0x20)



@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class BurstAndCleanReset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    def cpu(self, data, ticks_every=40, phy_status=None):
        import decksight_panel as panel
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xC0
        t = panel.ocm_table(panel.BASELINE_R04.ocm)[:-2]
        for r, v in zip(t[::2], t[1::2]):
            cpu.xdata[0x100 + r] = v
        cpu.hooks[0x3DAB] = lambda c: None
        cpu.hooks[0x1BB5] = lambda c: None
        state = {"n": 0, "ticks": 0, "max_sp": cpu.sfr[0x81]}

        def on(c):
            state["n"] += 1
            state["max_sp"] = max(state["max_sp"], c.sfr[0x81])
            if ticks_every and state["n"] % ticks_every == 0:
                state["ticks"] += 1
                c.iram[ocm_patch.TICK_RAW] = state["ticks"] & 0xFF
        cpu.on_instruction = on
        log = []

        class L(bytearray):
            def __setitem__(s, a, v):
                if isinstance(a, int) and 0xC000 <= a <= 0xC0FF and (a & 3) == 3:
                    base = a & ~3
                    log.append((state["ticks"], base & 0xFF,
                                bytes(s[base:base + 3]) + bytes([v])))
                super().__setitem__(a, v)
        x = L(0x10000)
        x[:] = cpu.xdata
        cpu.xdata = x
        if phy_status is not None:
            cpu.xdata[0xC0B0], cpu.xdata[0xC0B1] = phy_status & 0xFF, phy_status >> 8
        return cpu, state, log

    @staticmethod
    def regs(log):
        return [(t, reg, int.from_bytes(raw, "little")) for t, reg, raw in log]

    def test_burst(self):
        data = bytes(ocm_patch.build(self.stock, burst=True).data)
        for image, mode, b1 in ((self.stock, 1, 0x44), (data, 2, 0x48)):
            cpu, _, log = self.cpu(image, ticks_every=0)
            cpu.call(0x0666, 3_000_000)
            cpu.call(0x0103, 3_000_000)
            vid = [v for _, r, v in self.regs(log) if r == 0x38][-1]
            self.assertEqual(vid & 3, mode)                    # hardware: 0x3f01 -> 0x3f02
            self.assertEqual(cpu.xdata[0x01B1], b1)
        diffs = [i for i in range(len(data)) if data[i] != self.stock[i] and i < ocm_patch.FREE_START]
        self.assertEqual(diffs, [0x06A3, 0x06A4, 0x06A5])

    def combo(self):
        return bytes(ocm_patch.build(self.stock, panel_restart=True, clock_noncontinuous=True,
                                     stop_wait=0x20, burst=True, clean_reset=True).data)

    def test_clean_reset_order_and_hold(self):
        cpu, state, log = self.cpu(self.combo(), phy_status=0x1FBC)   # live value with lanes stopped
        cpu.call(0x2AF3, 3_000_000)
        seq = self.regs(log)
        self.assertEqual([(r, v) for _, r, v in seq],
                         [(0x04, 0), (0x04, 1), (0xA0, 0x0010C00F), (0x94, 3)])
        self.assertGreaterEqual(seq[1][0] - seq[0][0], ocm_patch.CLEAN_HOLD_TICKS)

    def test_clean_reset_waits_for_stop_state_but_is_bounded(self):
        cpu, state, log = self.cpu(self.combo(), phy_status=0x0000)   # lanes never report stopped
        cpu.call(0x2AF3, 20_000_000)
        seq = self.regs(log)
        self.assertEqual(seq[-1][1:], (0x94, 3))                      # the clock is still requested
        self.assertGreaterEqual(seq[-1][0] - seq[-2][0], ocm_patch.CLEAN_WAIT_TICKS - 1)

    def test_clean_reset_adds_no_stack(self):
        c1, s1, _ = self.cpu(self.stock)
        c1.call(0x2AF3, 3_000_000)
        c2, s2, _ = self.cpu(self.combo(), phy_status=0x1FBC)
        c2.call(0x2AF3, 3_000_000)
        self.assertLessEqual(s2["max_sp"], s1["max_sp"])

    def test_clean_reset_needs_the_restart(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, clean_reset=True)


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class StockDscTable(unittest.TestCase):
    """The stock firmware's own set-up (as video_init runs it) with a 3:1 DSC
    panel table: the compressed timing (360 wide), REG_PANEL_DSC_MODE and
    DSC_EN (0x01:40 bit 0), as Analogix's host driver sets them. Shows what the
    stock code already does for the bridge's DSC encoder."""

    ROUTINES = (0x0666, 0x3712, 0x213F, 0x0103, 0x2DC5, 0x3DBF)

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    def run_table(self, cfg, dsc_en):
        import decksight_panel as dp
        cpu = Cpu(self.stock + b"\xff" * (0x10000 - len(self.stock)))
        cpu.sfr[0x81] = 0xEF
        cpu.hooks[0x1BB5] = lambda c: None          # debug_printf (uses DA A, not emulated)
        table = dp.ocm_table(cfg)
        for reg, val in zip(table[0::2], table[1::2]):
            cpu.xdata[0x0100 | reg] = val
        if dsc_en:
            cpu.xdata[0x0140] |= 1
        cpu.xdata[0xC074] = 0x05
        for routine in self.ROUTINES:
            cpu.call(routine, 5_000_000)
        return cpu

    @staticmethod
    def dsi(cpu, offset):
        return int.from_bytes(bytes(cpu.xdata[0xC000 + offset:0xC004 + offset]), "little")

    def test_stock_code_sets_up_the_encoder_path(self):
        import decksight_panel as dp
        plain = self.run_table(dp.OcmConfig(), False)
        dsc = self.run_table(dp.OcmConfig(h_active=360, h_front=45, h_sync=1, h_back=8, dsc=True), True)
        self.assertEqual((self.dsi(plain, 0x3C), self.dsi(dsc, 0x3C)), (1080, 360))     # VID_PKT_SIZE
        self.assertEqual((self.dsi(plain, 0x50), self.dsi(dsc, 0x50)), (931, 311))      # VID_HLINE_TIME
        self.assertEqual((self.dsi(plain, 0xF0), self.dsi(dsc, 0xF0)), (0, 1))          # compressed packets
        self.assertEqual((plain.xdata[0x0148], dsc.xdata[0x0148]), (0x00, 0x15))
        self.assertEqual((plain.xdata[0x7010], dsc.xdata[0x7010]), (0xC0, 0x80))
        self.assertEqual((plain.iram[0x61], dsc.iram[0x61]), (0, 1))     # DSI PLL: x2 instead of x6
        self.assertEqual(self.dsi(dsc, 0x34), 0)                          # still video mode
        self.assertLess(dsc.xdata[0x0809], plain.xdata[0x0809])          # D-PHY timers follow the slower lanes
        for cpu in (plain, dsc):                                          # the stock code never writes the PPS
            self.assertEqual(bytes(cpu.xdata[0x0280:0x02F0]), bytes(0x70))

    def test_e18_table_line_time(self):
        import decksight_panel as dp
        active, front, sync, back = ocm_patch.DSC_TABLE
        dsc = self.run_table(dp.OcmConfig(h_active=active, h_front=front, h_sync=sync, h_back=back, dsc=True), True)
        self.assertEqual(self.dsi(dsc, 0x3C), 360)
        self.assertEqual(self.dsi(dsc, 0x50), 3 * sum(ocm_patch.DSC_TABLE) // 4)   # 312: 1248 bytes over 4 lanes


def _tests_image(stock):
    """The --panel-tests image these classes share: E34's reads, writes and slots, plus the
    dormant DSC and scaler tests (as Fix v3.6 builds them)."""
    image = ocm_patch.Image(stock)
    labels = ocm_patch.patch_panel_restart(image, True, True, True, None, True, True, True, True, True,
                                           True, True, True, reads=True, writes=True, diag=True, tests=True)
    return labels, image.finish()


class PanelTestsIdle(PanelDiag):
    """--panel-tests with mode 0 (as at power-up): every E34 test (reads, writes, slots,
    skip) on the merged image. The DSC and scaler records in the wake send nothing."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.labels, cls.data = _tests_image(cls.stock)

    def test_mode_byte_is_past_the_list(self):
        self.assertEqual(ocm_patch.TEST_MODE, 0x13BD)
        self.assertEqual(ocm_patch.WRITES_LIST + ocm_patch.TESTS_LIST_MAX, ocm_patch.TEST_MODE)
        self.assertLess(ocm_patch.TEST_MODE, ocm_patch.WRITES_SENT)

    def test_host_list_bounds(self):          # E29's, with the list one byte shorter (0x3BD is the mode)
        cases = (
            (bytes([27, 7, 0xD3, *range(25)]), ((7, 0xD3, tuple(range(25))),)),   # 1 + 27: exactly the list
            (bytes([28, 7, 0xD3, *range(26)]), ()),                              # 1 + 28: one too many
            (bytes([1, 7, 0xB2]), ()),
            (bytes([3, 7, 0xB2, 5, 0, 3, 7, 0xCB, 1]), ((7, 0xB2, (5,)),)),
        )
        for listing, writes in cases:
            with self.subTest(listing=listing.hex(" ")):
                cpu, _ = self.wake_with(0xFF, listing)
                self.assertEqual(self.dsi_writes(cpu), self.expected(writes))
                self.assertEqual(cpu.xdata[ocm_patch.WRITES_SENT], 8 if writes else 7)

    def test_power_up_clears_the_mode(self):
        options = dict(FixV32Reads.OPTIONS, panel_dimming=False, name="DeckSight Fix v3.6")
        data = bytes(ocm_patch.build(self.stock, panel_writes=True, panel_diag=True, panel_tests=True,
                                     **options).data)
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.call(data[ocm_patch.INIT_CALL + 1] << 8 | data[ocm_patch.INIT_CALL + 2], 20_000)
        self.assertEqual(cpu.xdata[ocm_patch.TEST_MODE], ocm_patch.MODE_READS)

    def test_unknown_mode_runs_nothing_in_the_hook(self):
        cpu, st = PanelProbe.probe_machine(self, self.REPLIES, request=ocm_patch.REQ_READ)
        cpu.xdata[ocm_patch.TEST_MODE] = 7
        cpu.xdata.log.clear()
        self.probe_pass(cpu)
        self.assertEqual(cpu.xdata.reads, [])
        self.assertEqual(cpu.xdata[ocm_patch.PROBE_REQUEST], ocm_patch.REQ_READ)    # left for later

    def test_option_checks(self):
        options = dict(FixV32Reads.OPTIONS, panel_dimming=False, name="DeckSight Fix v3.6")
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_tests=True, **options)                     # needs the writes
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, panel_tests=True, panel_writes=True, panel_dsc=True, **options)
        without = bytes(ocm_patch.build(self.stock, panel_writes=True, **options).data)
        with_tests = bytes(ocm_patch.build(self.stock, panel_writes=True, panel_tests=True, **options).data)
        self.assertNotEqual(with_tests, without)


class _InMode:
    """Mixin: every machine starts with TEST_MODE = MODE (the host picked the test)."""
    MODE = None

    def machine(self, *args, **kwargs):
        cpu, state = super().machine(*args, **kwargs)
        cpu.xdata[ocm_patch.TEST_MODE] = self.MODE
        cpu.xdata.log.clear()
        return cpu, state


class PanelTestsDsc(_InMode, PanelDsc):
    """--panel-tests with mode 1: every E22 DSC test on the merged image."""
    MODE = ocm_patch.MODE_DSC

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.labels, cls.data = _tests_image(cls.stock)


class PanelTestsScaler(_InMode, PanelScaler):
    """--panel-tests with mode 2: every E15 scaler test on the merged image."""
    MODE = ocm_patch.MODE_SCALER

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.labels, cls.data = _tests_image(cls.stock)



@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class OwnEdid(unittest.TestCase):
    """--own-edid (E36): the bridge copies its own EDID over the EC's at video_init's
    table load, as Galileo does, then runs the stock table load."""

    OPTIONS = dict(bridge.V36_OPTIONS, version_build=0xC6, name="DeckSight E36 own EDID")

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()
        cls.image = ocm_patch.build(cls.stock, own_edid=True, edid_name="DeckSight E36", **cls.OPTIONS)
        cls.data = bytes(cls.image.data)

    def run_hook(self, buffer):
        cpu = Cpu(self.data + b"\xff" * (0x10000 - len(self.data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(b"\xa5" * 0x10000)
        cpu.xdata[0x300:0x400] = buffer
        seen = {}
        cpu.hooks[ocm_patch.TABLE_LOAD] = lambda c: seen.setdefault("sp", c.sfr[0x81])
        cpu.call(self.data[ocm_patch.EDID_CALL + 1] << 8 | self.data[ocm_patch.EDID_CALL + 2], 100_000)
        return cpu, seen

    def test_r04_edid_is_the_bios_copy(self):
        self.assertEqual(ocm_patch.check_edid(ocm_patch.R04_EDID), [])
        self.assertEqual(ocm_patch.make_edid(), ocm_patch.R04_EDID)
        self.assertIn(b"DeckSight\n", ocm_patch.R04_EDID)

    def test_name_changes_only_the_descriptor_and_checksum(self):
        edid = ocm_patch.make_edid("DeckSight E36")
        diffs = [i for i in range(256) if edid[i] != ocm_patch.R04_EDID[i]]
        self.assertTrue(all(77 <= i < 90 or i == 127 for i in diffs), diffs)
        self.assertEqual(edid[77:90], b"DeckSight E36")
        self.assertEqual(ocm_patch.make_edid("Deck")[77:90], b"Deck\n        ")
        for bad in ("", "x" * 14, "caf\xe9"):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.make_edid(bad)

    def test_hook_serves_our_edid_and_runs_the_table_load(self):
        cpu, seen = self.run_hook(ocm_patch.R04_EDID)                # what the EC pushed
        self.assertEqual(bytes(cpu.xdata[0x300:0x400]), ocm_patch.make_edid("DeckSight E36"))
        self.assertEqual(seen["sp"], 0xEF + 2)                       # the stock call's depth, nothing more
        self.assertEqual((cpu.xdata[0x2FF], cpu.xdata[0x400]), (0xA5, 0xA5))
        cpu, _ = self.run_hook(b"\x00" * 256)                        # whatever the buffer held
        self.assertEqual(bytes(cpu.xdata[0x300:0x400]), ocm_patch.make_edid("DeckSight E36"))

    def test_only_the_hook_and_its_data_change(self):
        base = bytes(ocm_patch.build(self.stock, **self.OPTIONS).data)
        diffs = {i for i in range(len(base)) if base[i] != self.data[i]}
        added = {a for a, _, new, why in self.image.changes if "own EDID" in why for a in range(a, a + len(new))}
        allowed = added | {ocm_patch.EDID_CALL + 1, ocm_patch.EDID_CALL + 2} | set(range(0x7FFC, 0x8000))
        self.assertLessEqual(diffs, allowed)

    def test_options_are_checked(self):
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(self.stock, edid_name="DeckSight E36")    # needs --own-edid
        bad = bytearray(ocm_patch.R04_EDID)
        bad[10] ^= 1
        self.assertTrue(ocm_patch.check_edid(ocm_patch.edid_checksum_fix(bad)))   # not DSO 5001


class MeasuredBrightness(unittest.TestCase):
    """--brightness-measured / --edid-peak (E38): the table sends the level whose measured light
    is the asked-for millinits; the EDID's peak sets the driver's maximum."""

    TABLE = ocm_patch.brightness_table(ocm_patch.MEASURED, top=0x09E8, bottom=0x0005)

    def test_the_table_hits_the_measured_points(self):
        for level, nits in ocm_patch.MEASURED_LIGHT[5:]:                       # 0.5-nit entries: from 4 nits up
            if level > 0x09E8:
                continue                                                   # above this table's top
            entry = int(nits * 1000) >> 9
            self.assertLess(abs(self.TABLE[entry] - level) / level, 0.05, (hex(level), nits))

    def test_the_table_rises_and_stays_in_range(self):
        self.assertEqual(self.TABLE, sorted(self.TABLE))
        self.assertEqual((self.TABLE[0], self.TABLE[-1]), (0x0005, 0x09E8))     # floor; top above the peak
        self.assertEqual(self.TABLE[1], 0x0005)                                 # under 0.86 nits: the floor

    def test_measured_level_between_points(self):
        light = ((0x0010, 1.0), (0x0040, 16.0))                                 # light ~ level ** 2
        self.assertEqual(ocm_patch.measured_level(4.0, light), 0x0020)
        self.assertEqual(ocm_patch.measured_level(0.5, light), 0x0010)
        self.assertEqual(ocm_patch.measured_level(99, light), 0x0040)

    def test_edid_peak_and_the_drivers_maximum(self):
        self.assertEqual(ocm_patch.driver_max_nits(0x6A), 496)                 # r04: 106 -> 496000
        self.assertEqual((ocm_patch.edid_peak_code(419), ocm_patch.driver_max_nits(98)), (98, 416))
        code = ocm_patch.edid_peak_code(ocm_patch.EDID_PEAK_E38)
        self.assertEqual((code, ocm_patch.driver_max_nits(code)), (108, 520))   # E38: the table's limit
        edid = ocm_patch.make_edid("DeckSight E38", ocm_patch.EDID_MODES_E37,
                                   ocm_patch.EDID_COLOUR_MEASURED, 419)
        same = ocm_patch.make_edid("DeckSight E38", ocm_patch.EDID_MODES_E37, ocm_patch.EDID_COLOUR_MEASURED)
        self.assertEqual(edid[132:139].hex(), "e6060501626200")                 # max CLL, max FALL 98; min 0
        self.assertEqual([i for i in range(256) if edid[i] != same[i]], [136, 137, 255])
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.edid_peak_code(20)

    def test_stretched_to_a_brighter_top(self):
        table = ocm_patch.brightness_table((ocm_patch.MEASURED, 520), top=0x0B80, bottom=0x0005)
        self.assertEqual(table, sorted(table))
        self.assertEqual(table[520_000 >> 9], 0x0B80)                          # the driver's top = the panel's
        light = [ocm_patch.measured_light(table[e]) for e in (195, 390, 780)]   # 100, 200, 400 asked
        self.assertAlmostEqual(light[1] / light[0], 2, delta=0.15)             # a straight line
        self.assertAlmostEqual(light[2] / light[1], 2, delta=0.1)
        self.assertEqual(ocm_patch.measured_level(ocm_patch.measured_light(0x0700)), 0x0700)

    def test_hbm1_checks(self):
        with self.assertRaisesRegex(ocm_patch.PatchError, "needs --hbm1"):
            ocm_patch.build(b"", native_brightness=True, brightness_max=0x0B80)
        with self.assertRaisesRegex(ocm_patch.PatchError, "no-panel-dimming"):
            ocm_patch.build(b"", native_brightness=True, hbm1=True)
        with self.assertRaisesRegex(ocm_patch.PatchError, "0x0b80"):
            ocm_patch.brightness_table(top=0x0B81)
        records = ocm_patch.restart_records(dimming=ocm_patch.HBM1)
        self.assertIn(ocm_patch.WRCTRL_HBM1, records)
        self.assertNotIn(ocm_patch.WRCTRL_NO_DIMMING, records)
        self.assertNotIn(ocm_patch.WRCTRL_R04, records)

    def test_option_checks(self):
        with self.assertRaisesRegex(ocm_patch.PatchError, "needs --native-brightness"):
            ocm_patch.build(b"", brightness_measured=True)
        with self.assertRaisesRegex(ocm_patch.PatchError, "use one"):
            ocm_patch.build(b"", native_brightness=True, brightness_measured=True, brightness_gamma=2.0)
        with self.assertRaisesRegex(ocm_patch.PatchError, "need --own-edid"):
            ocm_patch.build(b"", edid_peak=419)


class EdidModes(unittest.TestCase):
    """--edid-modes / --edid-colour (E37): the own EDID lists Gamescope-timed modes (clocks
    rounded up to 10 kHz, as DeckSight-85hz.lua does) and the lua's measured colours."""

    OPTIONS = dict(bridge.V36_OPTIONS, version_build=0xC7, name="DeckSight E37 EDID modes")
    EDID = dict(edid_name="DeckSight E37", edid_modes=list(ocm_patch.EDID_MODES_E37), edid_colour="measured")

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    @staticmethod
    def dtds(edid):
        """(refresh in mHz, h fp/sync/bp, v fp/sync/bp) for each DTD, in order."""
        out = []
        for off in [54, 72, 90, 108] + list(range(128 + edid[130], 255 - 17, 18)):
            d = edid[off:off + 18]
            if not d[0] | d[1]:
                continue
            clock = (d[0] | d[1] << 8) * 10_000
            ha, hb = d[2] | (d[4] >> 4) << 8, d[3] | (d[4] & 15) << 8
            va, vb = d[5] | (d[7] >> 4) << 8, d[6] | (d[7] & 15) << 8
            hfp, hs = d[8] | (d[11] >> 6) << 8, d[9] | (d[11] >> 4 & 3) << 8
            vfp, vs = d[10] >> 4 | (d[11] >> 2 & 3) << 4, d[10] & 15 | (d[11] & 3) << 4
            out.append(((ha, va), clock * 1000 // ((ha + hb) * (va + vb)), (hfp, hs, hb - hfp - hs), (vfp, vs, vb - vfp - vs)))
        return out

    def test_modes_match_gamescope(self):
        edid = ocm_patch.make_edid("DeckSight E37", ocm_patch.EDID_MODES_E37)
        self.assertEqual(ocm_patch.check_edid(edid), [])
        modes = self.dtds(edid)
        self.assertEqual([m[1] // 1000 for m in modes], list(ocm_patch.EDID_MODES_E37))   # first = preferred (60)
        for (size, mhz, h, v), hz in zip(modes, ocm_patch.EDID_MODES_E37):
            self.assertEqual(size, (1080, 1920))
            self.assertEqual(h, (48, 32, {81: 73, 82: 58, 83: 43, 84: 29, 85: 15}.get(hz, 80)))   # the lua's
            self.assertEqual(v, (3, 14, 19))                                  # 1956 lines
            self.assertLess(mhz - hz * 1000, 5)                               # rounded up, by under 0.005 Hz
        self.assertEqual(edid[108 + 3], 0xFC)                                 # the name after the DTDs
        self.assertEqual(edid[24] & 1, 0)                                     # not "continuous"
        self.assertEqual(edid[128:139], ocm_patch.R04_EDID[128:139])          # HDR block untouched

    def test_lua_rounds_the_same_way(self):
        import math
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "Gamescope", "DeckSight-85hz.lua")) as f:
            self.assertIn("mode.htotal * mode.vtotal * refresh ) + 9999 ) / 10000 ) * 10", f.read())
        for hz in range(40, 86):
            hfp, hs, hbp, vfp, vs, vbp = ocm_patch.gamescope_timing(hz)
            total = (1080 + hfp + hs + hbp) * (1920 + vfp + vs + vbp)
            clock = math.floor((total * hz + 9999) / 10000) * 10                # the lua, in kHz
            self.assertEqual(clock, ocm_patch.edid_clock_khz(hz))
            self.assertEqual(math.floor(1000 * clock / total), hz)              # calc_vrefresh's floor
            ocm_patch.edid_dtd(hz)                                              # under the clock and line limits

    def test_colour(self):
        edid = ocm_patch.make_edid(colour=ocm_patch.EDID_COLOUR_MEASURED)
        self.assertEqual(edid[24] & 4, 0)                                     # not "sRGB"
        lo, hi = edid[25:27], edid[27:35]
        values = [(hi[i] << 2 | (lo[i // 4] >> (6 - 2 * (i % 4))) & 3) / 1024 for i in range(8)]
        for got, want in zip(values, [v for xy in ocm_patch.EDID_COLOUR_MEASURED for v in xy]):
            self.assertAlmostEqual(got, want, delta=0.0005)
        diffs = [i for i in range(256) if edid[i] != ocm_patch.R04_EDID[i]]
        self.assertTrue(all(i in (24, 127) or 25 <= i < 35 for i in diffs), diffs)

    def test_few_and_too_many_modes(self):
        for n in range(1, 10):
            edid = ocm_patch.make_edid("X", list(range(60, 60 + n)))
            self.assertEqual(len(self.dtds(edid)), n)
            self.assertEqual(edid[54 + 18 * min(n, 3) + 3], 0xFC)
        for bad in ([], [60, 60], list(range(40, 50)), [39], [86], [90]):
            with self.assertRaises(ocm_patch.PatchError):
                ocm_patch.make_edid("X", bad)

    def test_build_serves_the_e37_edid(self):
        stock = self.stock
        image = bytes(ocm_patch.build(stock, own_edid=True, **self.EDID, **self.OPTIONS).data)
        want = ocm_patch.make_edid("DeckSight E37", ocm_patch.EDID_MODES_E37, ocm_patch.EDID_COLOUR_MEASURED)
        self.assertIn(want, image)

    def test_options_are_checked(self):
        stock = self.stock
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(stock, edid_modes=[60])                   # needs --own-edid
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(stock, own_edid=True, edid_modes=[60, 85])     # 85 needs --advertise-hbr2
        with self.assertRaises(ocm_patch.PatchError):
            ocm_patch.build(stock, own_edid=True, edid_colour="spec")


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class FixV38(WakeFixes, NoDimmingStart):
    """The release itself: the sleep/wake (E42) and bridge start-up suites, every inherited
    test, on the exact Fix v3.8 image (bridge.FIX_V3_OPTIONS). Brightness tests check the
    release's own table, read out of the image. The few tests below whose premise the
    release changes on purpose are left to the classes that test that change."""

    CHANGED = {
        "test_level_zero_never_changes_the_panel": "--hardening sends the bottom for 0 (Hardening tests it)",
        "test_table_is_bounded_and_rises": "about the default 0x280-0x900 table (MeasuredBrightness covers the release's)",
        "test_levels_reach_the_panel_and_are_limited": "checks the default table's 0x280-0x900 bounds; "
                                                       "test_release_levels_reach_the_panel does it here",
        "test_release_is_command_mode_then_host_then_the_proven_start":
            "compares with the plain v2 start; the release adds HBM1, the ELVSS byte and the writes slots",
        "test_start_up_clears_the_counters_and_v2_is_unchanged":
            "rebuilds Fix v2 byte for byte, which the release's table swapped in here would change",
        "test_start_up_clears_everything_and_older_builds_are_unchanged":
            "rebuilds E5 byte for byte, which the release's table swapped in here would change",
    }

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        image = ocm_patch.build(cls.stock, **bridge.FIX_V3_OPTIONS)
        cls.labels = image.labels
        cls.data = image.finish()
        at = cls.labels["bl_table"]
        cls.table = [cls.data[at + 2 * i] << 8 | cls.data[at + 2 * i + 1] for i in range(ocm_patch.BL_TABLE_ENTRIES)]

    def setUp(self):
        original = ocm_patch.brightness_table
        ocm_patch.brightness_table = lambda *a, **k: list(self.table)      # the release's own curve
        self.addCleanup(setattr, ocm_patch, "brightness_table", original)

    def test_is_the_release_image(self):
        self.assertEqual(hashlib.sha256(self.data).hexdigest(), bridge.FIX_V3_SHA256)

    def test_release_table(self):
        self.assertEqual((self.table[0], self.table[-1]), (0x0005, 0x0B6B))
        self.assertEqual(self.table, sorted(self.table))

    def test_release_levels_reach_the_panel(self):
        for millinits in (1, 1000, 150_000, 300_000, 520_000, 524_287, 0xFFFFFF, 0xFFFFFFFF):
            with self.subTest(millinits=millinits):
                cpu, _ = self.ready()
                self.request(cpu, millinits)
                self.assertEqual(self.run_pass(cpu), [self.table[min(millinits >> 9, len(self.table) - 1)]])
                self.assertEqual(self.run_pass(cpu), [])


for _name, _why in FixV38.CHANGED.items():
    setattr(FixV38, _name, None)

class IrcAblPrototype(unittest.TestCase):
    """--irc-abl: write full 54-byte flat Group 12 IRC-GC tables on every cold boot and wake."""

    BASE_OPTS = dict(bridge.FIX_V3_OPTIONS)

    @classmethod
    def setUpClass(cls):
        with open(STOCK, "rb") as f:
            cls.stock = f.read()

    @staticmethod
    def _expected_packets(spec):
        dbv_sets, apl_sets, gains = ocm_patch.parse_irc_abl(spec)
        pkts = [(0x15, 0x0C9F15, b"")]
        if spec in ocm_patch.IRC_ABL_REMAP_OFF:
            pkts.append((0x39, 0x0839, ocm_patch.IRC_REMAP_OFF_B7))
        c2 = bytes([0xC2]) + bytes(b for d in dbv_sets for b in (((d >> 2) >> 8) & 0x07, (d >> 2) & 0xFF))
        pkts.append((0x39, 0x0739, c2.ljust(8, b"\0")))
        c3 = bytes([0xC3]) + bytes(apl_sets)
        pkts.append((0x39, 0x0439, c3))
        for i, g in enumerate(gains):
            b0 = ((g & 0x700) >> 4) | ((g & 0x700) >> 8)
            lo = g & 0xFF
            body = bytes([0xC6 + i]) + bytes([b0, lo, lo]) * 18
            pkts.append((0x39, (55 << 8) | 0x39, body.ljust(56, b"\0")))
        pkts.append((0x15, 0x01C015, b""))
        pkts.append((0x15, 0x019F15, b""))
        return pkts

    @staticmethod
    def _run_table(image, asleep, writes_list=b"", fifo_busy_polls=0, bl_level=0,
                   cmd_pkt_status_val=0x05):
        data = image.finish()
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xF1  # real SP inside loop_hook (main SP=0xEF + lcall loop_hook)
        cpu.xdata = bytearray(0x10000)
        cpu.xdata[ocm_patch.ASLEEP] = asleep
        cpu.xdata[ocm_patch.HOLD] = 2 if asleep == 0 else 0
        cpu.xdata[0xC004] = 1
        cpu.xdata[0xC034] = 0
        cpu.xdata[0xC074] = cmd_pkt_status_val  # 0x05 = TX/RX FIFOs empty
        if bl_level:
            cpu.xdata[ocm_patch.BL_LEVEL:ocm_patch.BL_LEVEL + 4] = bl_level.to_bytes(4, "little")
        if writes_list:
            cpu.xdata[ocm_patch.WRITES_SELECT] = 0xFF
            cpu.xdata[ocm_patch.WRITES_LIST:ocm_patch.WRITES_LIST + len(writes_list)] = writes_list
        ticks = [0]

        def fake_wait_tick(c):
            ticks[0] += 1

        cpu.hooks[image.labels["wait_tick"]] = fake_wait_tick

        pld = bytearray(4)
        hdr = bytearray(4)
        captured = []
        pkt_ticks = []
        busy_left = {"n": 0}

        class WatchXdata(bytearray):
            def __setitem__(self, k, v):
                if isinstance(k, int):
                    if 0xC070 <= k <= 0xC073:
                        pld[k - 0xC070] = v
                        if k == 0xC073:
                            word_log.append(bytes(pld))
                            if fifo_busy_polls:
                                busy_left["n"] = fifo_busy_polls
                    elif 0xC06C <= k <= 0xC06F:
                        hdr[k - 0xC06C] = v
                        if k == 0xC06F:
                            dt = hdr[0]
                            val = int.from_bytes(hdr, "little")
                            if dt == 0x39:
                                n_words = ((hdr[1] | (hdr[2] << 8)) + 3) // 4
                                payload = b"".join(word_log[-n_words:])
                                word_log.clear()
                                captured.append((dt, val, payload))
                            else:
                                captured.append((dt, val, b""))
                            pkt_ticks.append(ticks[0])
                super().__setitem__(k, v)

            def __getitem__(self, k):
                if k == 0xC074 and busy_left["n"] > 0:
                    busy_left["n"] -= 1
                    return 0x0D  # bit 3 PLD_W_FULL set
                return super().__getitem__(k)

        word_log = []
        cpu.xdata = WatchXdata(cpu.xdata)
        max_sp = [0xF1]
        orig_step = cpu.step

        def traced_step():
            orig_step()
            if cpu.sfr[0x81] > max_sp[0]:
                max_sp[0] = cpu.sfr[0x81]

        cpu.step = traced_step
        cpu.call(image.labels["restart"], 500_000)
        return captured, max_sp[0], cpu.xdata[0xC034], pkt_ticks

    def test_parse_irc_abl_presets_and_custom(self):
        for name in ("test-dim", "hdr-band1", "hdr"):
            d, a, g = ocm_patch.parse_irc_abl(name)
            self.assertEqual((len(d), len(a), len(g)), (3, 3, 9))
        self.assertEqual(
            ocm_patch.parse_irc_abl("0xA00,0xC00,0xE00:32,80,160:0x400,0x400,0x400,0x400,0x380,0x320,0x400,0x360,0x2E0"),
            ((0xA00, 0xC00, 0xE00), (32, 80, 160), (0x400, 0x400, 0x400, 0x400, 0x380, 0x320, 0x400, 0x360, 0x2E0)),
        )
        for bad in ("unknown", "0:0:0", "0,0:0,0,0:1,1,1,1,1,1,1,1,1",
                    "0,0,0x2000:0,0,0:1,1,1,1,1,1,1,1,1",
                    "0xC00,0xA00,0x800:0x20,0x40,0x80:0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400",
                    "0,0,0:0,0,256:1,1,1,1,1,1,1,1,1",
                    "0,0,0:0x80,0x40,0x20:0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400",
                    "0,0,0:0,0,0:0,1,1,1,1,1,1,1,1",
                    "0,0,0:0,0,0:0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x401",
                    "0,0,0:0,0,0:0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x400,0x7FF",
                    "notint,0,0:0,0,0:1,1,1,1,1,1,1,1,1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ocm_patch.PatchError):
                    ocm_patch.parse_irc_abl(bad)

    def test_validation_and_fix_v38_unchanged(self):
        ref = ocm_patch.build(self.stock, **bridge.FIX_V3_OPTIONS).finish()
        self.assertEqual(hashlib.sha256(ref).hexdigest(), bridge.FIX_V3_SHA256)
        with self.assertRaisesRegex(ocm_patch.PatchError, "--bridge-start"):
            ocm_patch.build(self.stock, panel_restart=True, irc_abl="hdr")
        # hdr-band1 requires --hbm1 and --elvss-offset
        no_hbm1 = dict(self.BASE_OPTS, hbm1=False, elvss_offset=None, panel_dimming=True, irc_abl="hdr-band1")
        with self.assertRaisesRegex(ocm_patch.PatchError, "hdr-band1"):
            ocm_patch.build(self.stock, **no_hbm1)
        no_elvss = dict(self.BASE_OPTS, elvss_offset=None, irc_abl="hdr-band1")
        with self.assertRaisesRegex(ocm_patch.PatchError, "hdr-band1"):
            ocm_patch.build(self.stock, **no_elvss)
        # 0x0DAA requires --elvss-offset and an attenuating --irc-abl (not test-dim or flat 0x400)
        with self.assertRaisesRegex(ocm_patch.PatchError, "--elvss-offset"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, elvss_offset=None, irc_abl="hdr", brightness_max=0x0DAA))
        with self.assertRaisesRegex(ocm_patch.PatchError, "attenuating"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="test-dim", brightness_max=0x0DAA))
        flat_400 = "0x9A0,0xAF0,0xC38:0x30,0x68,0xB0:" + ",".join(["0x400"] * 9)
        with self.assertRaisesRegex(ocm_patch.PatchError, "attenuating"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl=flat_400, brightness_max=0x0DAA))
        # edid_peak boundaries: 524 -> 512-mN, 525 -> 1024-mN, 1048 succeeds, 1049 fails
        img_524 = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr", edid_peak=524, brightness_test_levels=True))
        self.assertEqual(bridge.check_image(img_524.finish()), [])
        with self.assertRaisesRegex(ocm_patch.PatchError, "512-millinit"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr", edid_peak=525, brightness_test_levels=True))
        img_1048 = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr", edid_peak=1048))
        self.assertEqual(bridge.check_image(img_1048.finish()), [])
        with self.assertRaisesRegex(ocm_patch.PatchError, "1048"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr", edid_peak=1049))
        # Builds cleanly with panel_writes=False and hardening=False
        stripped = dict(self.BASE_OPTS, panel_writes=False, panel_diag=False, panel_tests=False,
                        hardening=False, irc_abl="hdr")
        self.assertEqual(bridge.check_image(ocm_patch.build(self.stock, **stripped).finish()), [])
        img = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr"))
        data = img.finish()
        self.assertEqual(bridge.check_image(data), [])
        self.assertGreater(img.free, 8000)

    def test_emulated_restart_and_wake_emit_exact_flat_tables(self):
        for spec in ("hdr", "test-dim"):
            img = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl=spec))
            expected = self._expected_packets(spec)
            for asleep in (0, 1):
                with self.subTest(spec=spec, asleep=asleep):
                    pkts, max_sp, mode_cfg, _ = self._run_table(img, asleep)
                    self.assertEqual(mode_cfg, 0)
                    self.assertLessEqual(max_sp, 0xF7)
                    start = pkts.index((0x15, 0x0C9F15, b""))
                    self.assertEqual(pkts[start:start + len(expected)], expected)
                    if spec == "hdr":
                        self.assertEqual(pkts[start + 1], (0x39, 0x0739, bytes.fromhex("c20280032003e000")))
                    self.assertEqual(pkts[-1], (0x05, 0x2905, b""))

    def test_panel_writes_override_after_irc_abl(self):
        img = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr"))
        # Custom host list: 9F 0C, C0 00 (turns IRC-GC back off after rs_irc)
        wlist = ocm_patch.encode_writes([(12, 0xC0, (0x00,))], ocm_patch.TESTS_LIST_MAX)
        pkts, max_sp, _, _ = self._run_table(img, asleep=1, writes_list=wlist)
        expected = self._expected_packets("hdr")
        start = pkts.index((0x15, 0x0C9F15, b""))
        self.assertEqual(pkts[start:start + len(expected)], expected)
        after = pkts[start + len(expected):start + len(expected) + 3]
        self.assertEqual(after, [
            (0x15, 0x0C9F15, b""),
            (0x39, 0x0239, bytes([0xC0, 0x00, 0x00, 0x00])),
            (0x15, 0x019F15, b""),
        ])
        self.assertLessEqual(max_sp, 0xF7)

    def test_fifo_backpressure_preserves_every_byte(self):
        img = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr"))
        expected = self._expected_packets("hdr")
        pkts, max_sp, mode_cfg, _ = self._run_table(img, asleep=0, fifo_busy_polls=3)
        self.assertEqual(mode_cfg, 0)
        self.assertLessEqual(max_sp, 0xF7)
        start = pkts.index((0x15, 0x0C9F15, b""))
        self.assertEqual(pkts[start:start + len(expected)], expected)

    def test_fifo_timeout_aborts_without_enabling_irc_gc(self):
        img = ocm_patch.build(self.stock, **dict(self.BASE_OPTS, irc_abl="hdr"))
        # Case A: ip_full timeout (>4096 polls) skips C0 01 and restores 9F 01
        pkts_a, max_sp_a, mode_cfg_a, _ = self._run_table(img, asleep=1, fifo_busy_polls=5000)
        self.assertEqual(mode_cfg_a, 0)
        self.assertLessEqual(max_sp_a, 0xF7)
        self.assertNotIn((0x15, 0x01C015, b""), pkts_a)
        start_a = pkts_a.index((0x15, 0x0C9F15, b""))
        self.assertIn((0x15, 0x019F15, b""), pkts_a[start_a + 1:])
        # Case B: irc_wait timeout (CMD_PKT_STATUS stuck at 0x00) skips C0 01 and attempts 9F 01
        pkts_b, max_sp_b, mode_cfg_b, _ = self._run_table(img, asleep=1, cmd_pkt_status_val=0x00)
        self.assertEqual(mode_cfg_b, 0)
        self.assertLessEqual(max_sp_b, 0xF7)
        self.assertNotIn((0x15, 0x01C015, b""), pkts_b)
        start_b = pkts_b.index((0x15, 0x0C9F15, b""))
        self.assertIn((0x15, 0x019F15, b""), pkts_b[start_b + 1:])

    def test_extended_800nit_band1_hdr_build_and_bl_lookup(self):
        # Without --irc-abl, 0x0DAA and 800-nit EDID peak are still rejected
        with self.assertRaisesRegex(ocm_patch.PatchError, "--brightness-max"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, brightness_max=0x0DAA))
        with self.assertRaisesRegex(ocm_patch.PatchError, "--edid-peak"):
            ocm_patch.build(self.stock, **dict(self.BASE_OPTS, edid_peak=800))

        opts = dict(self.BASE_OPTS, irc_abl="hdr-band1", brightness_max=0x0DAA,
                    edid_peak=800, name="DeckSight v3.8hdr")
        img = ocm_patch.build(self.stock, **opts)
        data = img.finish()
        self.assertEqual(bridge.check_image(data), [])
        self.assertGreater(img.free, 8000)

        # EDID max CLL / max FALL both encode 800 nits (code 128 -> driver_max_nits == 800)
        code = ocm_patch.edid_peak_code(800)
        self.assertEqual(code, 128)
        self.assertEqual(ocm_patch.driver_max_nits(code), 800)
        edid_addr = next(a for a, _, _, why in img.changes if why.startswith("own EDID: the 256 bytes"))
        edid = data[edid_addr:edid_addr + 256]
        self.assertEqual(edid[ocm_patch.EDID_HDR_BLOCK + 4], code)
        self.assertEqual(edid[ocm_patch.EDID_HDR_BLOCK + 5], code)

        # Verify FIX_V3_SHA256 stays unchanged
        ref = ocm_patch.build(self.stock, **bridge.FIX_V3_OPTIONS).finish()
        self.assertEqual(hashlib.sha256(ref).hexdigest(), bridge.FIX_V3_SHA256)

        # Expected 1024-mN brightness table
        table = ocm_patch.brightness_table(
            gamma=(ocm_patch.MEASURED, 800), top=0x0DAA, bottom=0x0005,
            step=1024, max_top=ocm_patch.DBV_BAND1_MAX,
        )
        self.assertEqual(table[0], 0x0005)
        self.assertEqual(table[800_000 >> 10], 0x0DAA)
        self.assertEqual(table[-1], 0x0DAA)
        self.assertEqual(table, sorted(table))

        # Emulate bl_send across the 1024-mN table range and raw mode
        def run_bl(level_u32):
            cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
            cpu.sfr[0x81] = 0xEF
            cpu.xdata = bytearray(0x10000)
            cpu.xdata[ocm_patch.ENABLE] = 0
            cpu.xdata[ocm_patch.BL_CONTROL] = 1
            cpu.xdata[ocm_patch.BL_LEVEL:ocm_patch.BL_LEVEL + 4] = level_u32.to_bytes(4, "little")
            cpu.call(img.labels["bl_send"], 50_000)
            self.assertEqual(cpu.xdata[0xC070], 0x51)
            self.assertEqual(cpu.xdata[0xC073], 0x00)
            return (cpu.xdata[0xC071] << 8) | cpu.xdata[0xC072]

        for millinits in (1, 1023, 1024, 150_000, 400_000, 520_000, 800_000, 1_048_575, 0xFFFFFFFF):
            with self.subTest(millinits=millinits):
                self.assertEqual(run_bl(millinits), table[min(millinits >> 10, len(table) - 1)])
        self.assertEqual(run_bl((ocm_patch.RAW_MARK << 24) | 0x0DAA), 0x0DAA)

    def test_hdr_band1_b7_remap_off_and_two_step_soft_wake(self):
        opts = dict(self.BASE_OPTS, irc_abl="hdr-band1", brightness_max=0x0C38,
                    edid_peak=704, name="DeckSight v3.8hdr")
        img = ocm_patch.build(self.stock, **opts)
        data = img.finish()
        self.assertEqual(bridge.check_image(data), [])
        self.assertGreater(img.free, 8000)
        self.assertEqual(ocm_patch.edid_peak_code(704), 122)
        self.assertEqual(ocm_patch.driver_max_nits(122), 704)

        expected = self._expected_packets("hdr-band1")
        self.assertEqual(len(expected), 15)
        self.assertEqual(expected[1], (0x39, 0x0839, bytes.fromhex("b7f2c0c01b1b0000")))
        self.assertEqual(expected[2], (0x39, 0x0739, bytes.fromhex("c2026802bc030e00")))
        self.assertEqual(expected[3], (0x39, 0x0439, bytes.fromhex("c33068b0")))
        # Independent hardcoded hex vectors for hdr-band1 GC tables
        self.assertEqual(expected[4], (0x39, (55 << 8) | 0x39, bytes([0xC6]) + bytes.fromhex("440000") * 18 + b"\0"))
        self.assertEqual(expected[8], (0x39, (55 << 8) | 0x39, bytes([0xCA]) + bytes.fromhex("33acac") * 18 + b"\0"))
        self.assertEqual(expected[9], (0x39, (55 << 8) | 0x39, bytes([0xCB]) + bytes.fromhex("336a6a") * 18 + b"\0"))
        self.assertEqual(expected[11], (0x39, (55 << 8) | 0x39, bytes([0xCD]) + bytes.fromhex("337474") * 18 + b"\0"))
        self.assertEqual(expected[12], (0x39, (55 << 8) | 0x39, bytes([0xCE]) + bytes.fromhex("332c2c") * 18 + b"\0"))

        # Cold boot (asleep=0) and wake (asleep=1) at 100% brightness (704_000 mN -> 0x0C38):
        # pre-29h capped at 0x0900, waits SOFT_WAKE_MS ticks, then steps to full 0x0C38
        for asleep in (0, 1):
            with self.subTest(asleep=asleep):
                pkts, max_sp, _, pkt_ticks = self._run_table(img, asleep=asleep, bl_level=704_000)
                self.assertLessEqual(max_sp, 0xF7)
                start = pkts.index((0x15, 0x0C9F15, b""))
                self.assertEqual(pkts[start:start + len(expected)], expected)
                self.assertEqual(pkts[-3:], [
                    (0x39, 0x0339, bytes([0x51, 0x09, 0x00, 0x00])),
                    (0x05, 0x2905, b""),
                    (0x39, 0x0339, bytes([0x51, 0x0C, 0x38, 0x00])),
                ])
                self.assertGreaterEqual(pkt_ticks[-1] - pkt_ticks[-2], ocm_patch._ticks(ocm_patch.SOFT_WAKE_MS))

        # Wake at dim night brightness (50_000 mN, DBV < 0x0900): no bright flash, same DBV pre- and post-29h
        dim_table = ocm_patch.brightness_table(
            gamma=(ocm_patch.MEASURED, 704), top=0x0C38, bottom=0x0005,
            step=1024, max_top=ocm_patch.DBV_BAND1_MAX,
        )
        dim_dbv = dim_table[50_000 >> 10]
        self.assertLess(dim_dbv, 0x0900)
        dim_pkt = (0x39, 0x0339, bytes([0x51, dim_dbv >> 8, dim_dbv & 0xFF, 0x00]))
        pkts_dim, max_sp_dim, _, _ = self._run_table(img, asleep=1, bl_level=50_000)
        self.assertLessEqual(max_sp_dim, 0xF7)
        self.assertEqual(pkts_dim[-3:], [dim_pkt, (0x05, 0x2905, b""), dim_pkt])

        # hardening=True + soft_wake=True: BL_LEVEL=0 at wake sends no 51h (keeps panel level);
        # raw 0x5A000000 maps to the bottom (0x0005) pre- and post-29h.
        pkts_0, max_sp_0, mode_cfg_0, _ = self._run_table(img, asleep=1, bl_level=0)
        self.assertEqual(mode_cfg_0, 0)
        self.assertLessEqual(max_sp_0, 0xF7)
        self.assertEqual(pkts_0[-1], (0x05, 0x2905, b""))
        self.assertFalse(any(p[0] == 0x39 and p[2][:1] == b"\x51" and len(p[2]) == 4 for p in pkts_0[-3:]))

        floor_pkt = (0x39, 0x0339, bytes([0x51, 0x00, 0x05, 0x00]))
        pkts_r0, max_sp_r0, mode_cfg_r0, _ = self._run_table(img, asleep=1, bl_level=ocm_patch.RAW_MARK << 24)
        self.assertEqual(mode_cfg_r0, 0)
        self.assertLessEqual(max_sp_r0, 0xF7)
        self.assertEqual(pkts_r0[-3:], [floor_pkt, (0x05, 0x2905, b""), floor_pkt])

        # Direct bl_send (live slider update) is uncapped
        cpu = Cpu(data + b"\xff" * (0x10000 - len(data)))
        cpu.sfr[0x81] = 0xEF
        cpu.xdata = bytearray(0x10000)
        cpu.xdata[ocm_patch.ENABLE] = 0
        cpu.xdata[ocm_patch.BL_CONTROL] = 1
        cpu.xdata[ocm_patch.BL_LEVEL:ocm_patch.BL_LEVEL + 4] = (704_000).to_bytes(4, "little")
        cpu.call(img.labels["bl_send"], 50_000)
        self.assertEqual(bytes(cpu.xdata[0xC070:0xC074]), bytes([0x51, 0x0C, 0x38, 0x00]))


def wanted(case):
    """False for a test a class only inherits when it is marked OWN_ONLY (a build that
    doesn't ship: its own tests still run; the inherited ones run in the classes that do)."""
    cls = type(case)
    return not (cls.__dict__.get("OWN_ONLY") and case._testMethodName not in cls.__dict__)


def load_tests(loader, standard_tests, pattern):
    def cases(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                yield from cases(item)
            else:
                yield item
    return unittest.TestSuite(c for c in cases(standard_tests) if wanted(c))


if __name__ == "__main__":
    unittest.main(verbosity=2)
