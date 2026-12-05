#!/usr/bin/env python3
"""Checks for asm8051.py and ocm_patch.py.

  python3 tools/bios/test_ocm_patch.py

Image tests need the stock OCM at ~/Dev/rea-work/bios/ocm_stock.bin (or set
DECKSIGHT_OCM_STOCK) and are skipped without it. The assembler's encodings were
also cross-checked against Rizin's 8051 disassembler (84 instruction forms).
"""

import hashlib
import os
import random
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
        tool = ocm_patch._load_restart_tool()
        proven = [(s[1], s[2]) if s[0] == "write" else (0xAA, round(s[1] * 1000))
                  for s in tool.steps("panel", host_reset=True)]
        self.assertEqual(ocm_patch.proven_records(), proven)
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
class FollowPanelEnable(NativeBrightness):
    """Every earlier test again with --follow-panel-enable, plus replays of
    the Deck's own timing (watch-20261129-220211.log)."""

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


@unittest.skipUnless(os.path.exists(STOCK), "stock OCM image not present")
class SleepOnPanelOff(FollowPanelEnable):
    """Every --follow-panel-enable test again with early sleep, plus its own."""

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


class AdvertiseHbr2(ValveOnly):
    """--valve-only --advertise-hbr2 (E11): every E9 test, plus the eDP link
    capability put back to 2 x 5.4 Gbps after the EC writes 2 x 2.7."""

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

    HOLD = 0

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
        self.assertEqual(writes[2:], [(r & 0xFF, v) for _, r, v in v2.registers(other.xdata.log)])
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
