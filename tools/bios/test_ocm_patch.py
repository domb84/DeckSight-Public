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
