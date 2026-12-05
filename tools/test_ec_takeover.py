#!/usr/bin/env python3
"""Run ec_takeover.py against the real r04 EC code in an emulator.

  python3 tools/test_ec_takeover.py                         # quick
  TAKEOVER_SEEDS=2000 python3 tools/test_ec_takeover.py     # more interleavings

The EC's state machine (0xF207, every tick) and mailbox code (0xF9DA, every
fifth tick) run instruction by instruction. Each host access to EC RAM lets the
EC run for a random number of instructions first, so host writes land in the
middle of EC routines. Bridge transfers are simulated. These tests check the
firmware logic and write ordering; they do not show real timing, whether the
bridge accepts the settings, or what the panel does.

Needs bios/F7A0133_DeckSight_signed_r04.fd (untracked); skipped without it.
"""

import importlib.util
import os
import random
import sys
import unittest
from dataclasses import replace

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "bios")]
import decksight_bios as bios  # noqa: E402
import decksight_panel as panel  # noqa: E402
import ec_takeover as ec  # noqa: E402
from ec8051 import Cpu, RETURN_SENTINEL  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "panel_override", os.path.join(HERE, "decksight-panel-override.py"))
override = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(override)

R04_FD = os.path.join(bios.REPO, "bios", "F7A0133_DeckSight_signed_r04.fd")
SEEDS = int(os.environ.get("TAKEOVER_SEEDS", "150"))
TICK = 3000                 # emulated instruction slots per 1 ms tick
TRANSFER = 700              # slots taken by one simulated bridge transfer
FLAGS, POWER, GPIO_F = 0x0FE0, 0x0100, 0x1606


def table(config):
    data = panel.ocm_table(config)[:-2]
    return list(zip(data[::2], data[1::2]))


R04 = table(panel.BASELINE_R04.ocm)
BURST = table(replace(panel.BASELINE_R04.ocm, trans_mode=panel.BURST))
RATE60 = table(replace(panel.BASELINE_R04.ocm, frame_rate=60))


def load_ec_view():
    with open(R04_FD, "rb") as f:
        data = f.read()
    _, start, _ = bios.find_chunks(data)["BIOSIMG"]
    return data[start:start + 0x10000]     # common + bank 0 of EC copy 1


class Machine:
    """The EC, stepped in slices so that host accesses can interleave."""

    def __init__(self, code, seed=0):
        self.random = random.Random(seed)
        self.cpu = Cpu(code)
        self.x = self.cpu.xdata
        self.slots = 0
        self.busy_until = 0
        self.tick = 0
        self.queue = []
        self.running = False
        self.writes = []            # (tick, slave, register, value)
        self.blocks = []            # (register, four data bytes): panel commands
        self.registers = {}
        self.fail_write = None      # register whose writes always fail
        self.corrupt = None         # register that reads back wrongly
        self.not_ready = False      # bridge never reports ready (until power is cut)
        self.states = []
        self.cpu.hooks = {0xF0CF: self._write1, 0xF129: self._block, 0xF082: self._read}
        self.x[POWER] = 0x10
        self.x[ec.STATE] = ec.MAILBOX_IDLE
        self.x[GPIO_F] = 0x10       # no host video yet

    def _done(self, ok=1):
        self.cpu.set_reg(7, ok)
        self.busy_until = self.slots + TRANSFER

    def _write1(self, cpu):
        slave, register = cpu.reg(5), cpu.reg(3)
        if slave == ec.OCM_SLAVE and register == self.fail_write:
            return self._done(0)
        value = self.x[self.x[0x06B1] << 8 | self.x[0x06B2]]
        self.registers[slave, register] = value
        self.writes.append((self.tick, slave, register, value))
        self._done()

    def _block(self, cpu):
        self.blocks.append((self.x[0x0FD8], bytes(self.x[0x0FDA:0x0FDE])))
        self._done()

    def _read(self, cpu):
        slave, register = cpu.reg(5), cpu.reg(3)
        value = self.registers.get((slave, register), 0x02 if register == 0x90 else 0xF0)
        if register == 0x90 and self.not_ready:
            value = 0
        self.x[0x9440] = value ^ 0xFF if register == self.corrupt else value
        self._done()

    def advance(self, slots):
        for _ in range(slots):
            self.slots += 1
            if self.slots < self.busy_until:
                continue
            if not self.running:
                if not self.queue and self.slots >= (self.tick + 1) * TICK:
                    self.tick += 1
                    self.queue = [0xF207] + ([0xF9DA] if self.tick % 5 == 0 else [])
                if not self.queue:
                    continue
                self.cpu.sfr[0x81] = 0x60
                self.cpu.pc = RETURN_SENTINEL
                self.cpu._call(self.queue.pop(0))
                self.running = True
            if self.cpu.pc == RETURN_SENTINEL:
                self.running = False
                state = self.x[ec.STATE]
                if not self.states or self.states[-1] != state:
                    if self.states and self.states[-1] in (0x1C, 0x1D, 0x1E) and state in (1, 2):
                        # The EC has cut bridge power, so its registers are lost.
                        self.registers.clear()
                        self.not_ready = False
                    self.states.append(state)
            elif self.cpu.pc in self.cpu.hooks:
                self.cpu.hooks[self.cpu.pc](self.cpu)
                self.cpu.ret()
            else:
                self.cpu.step()

    # host-side view
    def now(self):
        return self.slots / TICK / 1000

    def wait(self, seconds):
        self.advance(int(seconds * 1000 * TICK * self.random.uniform(1.0, 1.4)) + 1)

    def dpcy(self):
        """What the 0xCB command handler does (bank 1 0xAD24)."""
        self.x[FLAGS] = (self.x[FLAGS] | 0x10) & 0xBF
        self.x[ec.STATE] = 0x1C

    def run_until(self, condition, seconds):
        end = self.now() + seconds
        while self.now() < end:
            if condition():
                return True
            self.advance(200)
        return False

    def ocm_writes(self):
        return [(r, v) for _, s, r, v in self.writes if s == ec.OCM_SLAVE and 0x9D <= r <= 0xB1]

    def finish(self):
        """Supply host video and let the EC complete its sequence."""
        if not self.run_until(lambda: self.x[ec.STATE] == 0x0A, 5):
            return False
        self.x[GPIO_F] = 0
        return self.run_until(lambda: self.x[ec.STATE] == ec.IDLE, 2)


class Page:
    """EC RAM as the host sees it. Any access may land mid-routine."""

    def __init__(self, machine, spread=60, stall=0.0):
        self.machine, self.spread, self.stall = machine, spread, stall

    def _slip(self):
        if self.machine.random.random() < self.stall:      # Linux preempts us
            self.machine.advance(self.machine.random.randrange(1, 100 * TICK))
        self.machine.advance(self.machine.random.randrange(1, self.spread))

    def __getitem__(self, address):
        self._slip()
        return self.machine.x[address]

    def __setitem__(self, address, value):
        self._slip()
        self.machine.x[address] = value


@unittest.skipUnless(os.path.exists(R04_FD), "r04 BIOS image not present")
class TakeoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = load_ec_view()

    def machine(self, seed=0, stall=0.0):
        m = Machine(self.code, seed)
        m.advance(m.random.randrange(1, 5 * TICK))   # random phase
        return m, ec.Takeover(Page(m, stall=stall), m.wait, m.now)

    def stock_blocks(self):
        m, _ = self.machine()
        m.dpcy()
        self.assertTrue(m.finish())
        return m.blocks

    def display(self, seed=0, interrupt_at=None):
        """The command-line tool's sequence, on the emulated EC."""
        m, _ = self.machine(seed)
        m.log = []

        def send_dpcy():
            m.x[GPIO_F] = 0x10
            m.advance(m.random.randrange(1, 3 * TICK))   # command latency
            m.dpcy()

        def retrain():
            m.advance(200 * TICK)
            m.x[GPIO_F] = 0

        def log(message):
            m.log.append(message)
            if interrupt_at and interrupt_at in message:
                raise KeyboardInterrupt

        return m, override.Display(Page(m), m.wait, m.now, send_dpcy, retrain, log)

    def test_ec_start_up_never_reads_the_dsi_host(self):
        # Bridge firmware E10 holds the DSI host in reset while the EC sends its
        # start-up. That is only safe if the EC never reads the host back: it
        # reads three bridge status registers, and its panel packets are
        # one-way register writes (GEN_HDR 0x70, GEN_PLD_DATA 0x6C, MODE_CFG 0x34).
        m, _ = self.machine()
        reads = []
        original = m._read
        m.cpu.hooks[0xF082] = lambda cpu: (reads.append((cpu.reg(5), cpu.reg(3))), original(cpu))
        m.dpcy()
        self.assertTrue(m.finish())
        self.assertNotIn(0x18, m.states)
        self.assertEqual(set(reads), {(0x01, 0x05), (0x01, 0x90), (0x01, 0x91)})
        self.assertEqual({register for register, _ in m.blocks}, {0x70, 0x6C, 0x34, 0xFF})

    def test_tool_profiles_are_exactly_the_expected_tables(self):
        self.assertEqual(override.PROFILES, {"control": R04, "burst": BURST, "rate60": RATE60})
        self.assertEqual([(a, b) for a, b in zip(R04, RATE60) if a != b],
                         [((0x9D, 80), (0x9D, 60))])
        self.assertEqual([(a, b) for a, b in zip(R04, BURST) if a != b],
                         [((0xB1, 0x44), (0xB1, 0x48))])

    def test_tool_applies_then_reverts_each_experiment(self):
        for seed in range(max(6, SEEDS // 10)):
            pairs = (BURST, RATE60)[seed % 2]
            with self.subTest(seed=seed):
                m, display = self.display(seed)
                self.assertEqual(display.apply(pairs), "replaced", m.log)
                self.assert_replaced_once(m, pairs)
                m.writes.clear()
                self.assertTrue(display.stock_cycle(), m.log)
                self.assertEqual(m.ocm_writes(), R04)

    def test_tool_recovers_when_the_bridge_never_becomes_ready(self):
        for seed in range(max(3, SEEDS // 30)):
            with self.subTest(seed=seed):
                m, display = self.display(seed)
                log = display.log

                def fail_after_handover(message):
                    log(message)
                    if "handed back" in message:
                        m.not_ready = True
                display.log = display.takeover.log = fail_after_handover
                self.assertEqual(display.apply(BURST), "recovered", m.log)
                self.assertIn(0x18, m.states)
                self.assertEqual(m.ocm_writes()[-len(R04):], R04)

    def test_tool_puts_stock_settings_back_after_a_fault_or_ctrl_c(self):
        for fault in ("corrupt", "paused the EC", "sent and read back",
                      "sent the notify", "handed back", "EC state 0x0a"):
            for seed in range(max(3, SEEDS // 30)):
                with self.subTest(fault=fault, seed=seed):
                    m, display = self.display(seed, None if fault == "corrupt" else fault)
                    if fault == "corrupt":
                        m.corrupt = 0xB1
                    else:
                        # Interrupt once only, so that recovery itself can log.
                        log, fired = display.log, []

                        def once(message, log=log, fired=fired):
                            try:
                                if not fired:
                                    log(message)
                            except KeyboardInterrupt:
                                fired.append(1)
                                raise
                        display.log = display.takeover.log = once
                    self.assertEqual(display.apply(BURST), "recovered", m.log)
                    self.assertEqual(m.ocm_writes()[-len(R04):], R04)
                    self.assertIn(m.x[ec.STATE], (ec.IDLE, ec.MAILBOX_IDLE))

    def assert_replaced_once(self, m, pairs):
        """A partial stock table without notify, then ours, then nothing."""
        sent = m.ocm_writes()
        self.assertEqual(sent[-len(pairs):], pairs)
        prefix = sent[:-len(pairs)]
        self.assertEqual(prefix, R04[:len(prefix)])
        self.assertEqual([r for r, _ in sent if r in ec.NOTIFY_REGISTERS],
                         list(ec.NOTIFY_REGISTERS))

    def test_stock_cycle_sends_r04_table_once(self):
        m, _ = self.machine()
        m.dpcy()
        self.assertTrue(m.finish())
        self.assertEqual(m.ocm_writes(), R04)

    def test_replacement_is_what_the_bridge_last_receives(self):
        for name, pairs in (("control", R04), ("burst", BURST)):
            for seed in range(SEEDS):
                with self.subTest(profile=name, seed=seed):
                    m, takeover = self.machine(seed)
                    m.dpcy()
                    takeover.run(pairs)
                    self.assertTrue(m.finish(), "EC did not return to idle")
                    self.assert_replaced_once(m, pairs)
                    self.assertEqual(m.x[ec.INDEX_HI] << 8 | m.x[ec.INDEX_LO], 0)

    def test_late_pause_leaves_the_stock_sequence_intact(self):
        outcomes = set()
        for seed in range(SEEDS):
            with self.subTest(seed=seed):
                m, takeover = self.machine(seed)
                m.dpcy()
                self.assertTrue(m.run_until(lambda: m.x[ec.STATE] == 0x07, 2))
                # Arrive anywhere from mid-table to just after it.
                m.advance(m.random.randrange(14 * TICK, 24 * TICK))
                try:
                    takeover.run(BURST)
                    outcomes.add("replaced")
                    self.assert_replaced_once(m, BURST)
                except ec.TakeoverMissed:
                    outcomes.add("missed")
                    self.assertTrue(m.finish())
                    self.assertEqual(m.ocm_writes(), R04)
                    continue
                self.assertTrue(m.finish())
        self.assertIn("missed", outcomes)

    def test_host_stalls_end_in_a_whole_table(self):
        """With stalls of up to 100 ms, the bridge gets all of one table."""
        outcomes = {"replaced": 0, "missed": 0}
        for seed in range(SEEDS):
            with self.subTest(seed=seed):
                m, takeover = self.machine(seed, stall=0.01)
                m.dpcy()
                try:
                    takeover.run(BURST)
                    outcomes["replaced"] += 1
                    self.assertTrue(m.finish())
                    self.assert_replaced_once(m, BURST)
                except ec.TakeoverMissed:
                    outcomes["missed"] += 1
                    self.assertTrue(m.finish())
                    self.assertEqual(m.ocm_writes(), R04)
        print(outcomes, end=" ", flush=True)

    def test_release_recovers_from_a_wrapped_delay(self):
        for low in (0xFF, 0x80, 0x00):
            m, takeover = self.machine(low)
            m.x[ec.DELAY_HI], m.x[ec.DELAY_LO] = 0xFF, low
            takeover.release()
            self.assertEqual((m.x[ec.DELAY_HI], m.x[ec.DELAY_LO]), (0, 0))

    def test_release_never_wraps_the_delay(self):
        for seed in range(SEEDS):
            with self.subTest(seed=seed):
                m, takeover = self.machine(seed)
                m.x[ec.DELAY_HI] = 0x0B
                m.x[ec.DELAY_LO] = m.random.choice([0, 0, 1, 2, 0xFF, m.random.randrange(256)])
                start = m.now()
                takeover.release()
                self.assertEqual((m.x[ec.DELAY_HI], m.x[ec.DELAY_LO]), (0, 0))
                self.assertLess(m.now() - start, 1.5)

    def test_failures_stop_before_notify_and_recover(self):
        for attribute in ("fail_write", "corrupt"):
            for seed in range(max(5, SEEDS // 10)):
                with self.subTest(fault=attribute, seed=seed):
                    m, takeover = self.machine(seed)
                    m.dpcy()
                    self.assertTrue(m.run_until(lambda: m.x[ec.STATE] == 0x1F, 2))
                    setattr(m, attribute, ec_register := 0xB1)
                    with self.assertRaises(ec.TakeoverFailed):
                        takeover.run(BURST)
                    self.assertFalse([r for r, _ in m.ocm_writes() if r in ec.NOTIFY_REGISTERS])
                    self.assertEqual(ec_register, 0xB1)
                    m.writes.clear()
                    m.blocks.clear()
                    self.assertTrue(takeover.prepare_recovery())
                    # The fault clears only now: a request left behind would
                    # show up here as a late write to the bridge.
                    setattr(m, attribute, None)
                    m.advance(40 * TICK)
                    self.assertEqual(m.ocm_writes(), [], "a stale request was replayed")
                    self.assertFalse(m.x[ec.ANXC] & ec.MAILBOX_BUSY)
                    m.dpcy()
                    self.assertTrue(m.finish(), "stock cycle did not recover the EC")
                    self.assertEqual(m.ocm_writes(), R04)
                    # Including every panel-off and panel-init command.
                    self.assertEqual(m.blocks, self.stock_blocks())

    def test_bad_tables_are_rejected(self):
        _, takeover = self.machine()
        for pairs in (R04[:-1], R04[:-2], R04[:3] + R04):
            with self.assertRaises(ValueError):
                takeover.run(pairs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
