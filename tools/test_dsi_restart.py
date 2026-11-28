#!/usr/bin/env python3
"""Check decksight-dsi-restart.py against what the r04 EC code really sends.

  python3 tools/test_dsi_restart.py

Needs bios/F7A0133_DeckSight_signed_r04.fd (untracked) for the EC comparison.
Bridge and panel behaviour is not simulated.
"""

import importlib.util
import os
import sys
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_ec_takeover as emulator  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "dsi_restart", os.path.join(HERE, "decksight-dsi-restart.py"))
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def writes(action):
    return [(register, value) for kind, register, *rest in tool.steps(action)
            if kind == "write" for value in rest]


class Bridge:
    def __init__(self, fail_at=None, error=TimeoutError("mailbox busy")):
        self.mode, self.log, self.fail_at, self.error = 0, [], fail_at, error
        self.registers = {register: r04 for register, r04, _ in tool.VARIANTS.values()}
        self.registers[tool.PWR_UP] = tool.HOST_RUNNING
        self.changed_during_video = False

    def write32(self, slave, register, value):
        self.log.append((slave, register, value))
        if len(self.log) - 1 == self.fail_at:
            raise self.error
        if register == tool.MODE_CFG:
            self.mode = value
        elif register in self.registers:
            if register not in (tool.PWR_UP, tool.LPCLK_CTRL) or value != tool.CLOCK_RUN:
                self.changed_during_video |= self.mode == tool.VIDEO_MODE
            self.registers[register] = value

    def read32(self, slave, register):
        if register == tool.PHY_STATUS:
            return 0 if self.registers[tool.LPCLK_CTRL] else tool.CLOCK_LANE_STOPPED
        return self.registers.get(register, self.mode)


class SafetyTests(unittest.TestCase):
    def test_only_expected_registers_are_written(self):
        self.assertEqual(writes("video"), [(0x34, 1), (0x34, 0)])
        self.assertEqual({register for register, _ in writes("panel")}, {0x34, 0x6C, 0x70})

    def test_video_mode_is_restored_after_a_failure_at_any_step(self):
        for action in ("video", "panel"):
            for step in range(len(writes(action))):
                for error in (TimeoutError("busy"), KeyboardInterrupt(), SystemExit("term")):
                    with self.subTest(action=action, step=step, error=type(error).__name__):
                        bridge = Bridge(step, error)
                        with self.assertRaises(type(error)):
                            tool.restart(action, bridge.write32, bridge.read32, lambda s: None)
                        self.assertEqual(bridge.mode, tool.VIDEO_MODE)

    def test_variants_change_one_setting_with_video_stopped_and_restore_it(self):
        self.assertEqual(tool.VARIANTS, {"noncontinuous": (0x94, 1, 3),
                                         "stopwait": (0xA4, 3, 0x2003)})
        for name, (register, original, value) in tool.VARIANTS.items():
            for action in ("video", "panel"):
                for fail_at in (None, *range(len(writes(action)) + 1)):
                    with self.subTest(variant=name, action=action, fail_at=fail_at):
                        bridge = Bridge(fail_at)
                        before = dict(bridge.registers)
                        try:
                            tool.restart(action, bridge.write32, bridge.read32,
                                         lambda s: None, (register, value))
                            self.assertIsNone(fail_at)
                            self.assertEqual(bridge.registers, {**before, register: value})
                        except TimeoutError:
                            self.assertIsNotNone(fail_at)
                        bridge.fail_at = None
                        tool.restore_setting(name, bridge.write32, bridge.read32, lambda s: None)
                        self.assertEqual(bridge.registers, before)
                        self.assertEqual(bridge.mode, tool.VIDEO_MODE)
                        self.assertFalse(bridge.changed_during_video)

    def test_host_reset_surrounds_the_return_to_video_and_is_always_released(self):
        sequence = [(r, v) for kind, r, *rest in tool.steps("video", None, True)
                    if kind == "write" for v in rest]
        self.assertEqual(sequence, [(0x34, 1), (0x04, 0), (0x34, 0), (0x04, 1)])
        for step in range(len(sequence)):
            for error in (TimeoutError("busy"), KeyboardInterrupt()):
                with self.subTest(step=step, error=type(error).__name__):
                    bridge = Bridge(step, error)
                    with self.assertRaises(type(error)):
                        tool.restart("video", bridge.write32, bridge.read32,
                                     lambda s: None, None, True)
                    self.assertEqual((bridge.mode, bridge.registers[tool.PWR_UP]),
                                     (tool.VIDEO_MODE, tool.HOST_RUNNING))

    def test_panel_restart_with_host_reset_keeps_the_init_and_always_recovers(self):
        plain = writes("panel")
        reset = [tuple(step[1:]) for step in tool.steps("panel", host_reset=True)
                 if step[0] == "write"]
        self.assertEqual(reset, plain[:-1] + [(0x04, 0), (0x34, 0), (0x04, 1)])
        for step in range(len(reset)):
            for error in (TimeoutError("busy"), KeyboardInterrupt()):
                with self.subTest(step=step, error=type(error).__name__):
                    bridge = Bridge(step, error)
                    with self.assertRaises(type(error)):
                        tool.restart("panel", bridge.write32, bridge.read32,
                                     lambda s: None, None, True)
                    self.assertEqual((bridge.mode, bridge.registers[tool.PWR_UP]),
                                     (tool.VIDEO_MODE, tool.HOST_RUNNING))

    def test_host_reset_needs_the_expected_starting_value(self):
        bridge = Bridge()
        bridge.registers[tool.PWR_UP] = 0x5
        with self.assertRaises(tool.RestartError):
            tool.restart("video", bridge.write32, bridge.read32, lambda s: None, None, True)
        self.assertEqual(bridge.log, [])

    def test_clock_restart_adds_only_the_clock_to_the_host_reset_sequence(self):
        def sent(**options):
            return [tuple(step[1:]) for step in tool.steps("video", **options)
                    if step[0] == "write"]
        plain, clock = sent(host_reset=True), sent(clock_restart=True)
        self.assertEqual(clock, [(0x34, 1), (0x94, 0), (0x94, 1),
                                 (0x04, 0), (0x34, 0), (0x04, 1)])
        self.assertEqual([w for w in clock if w[0] != 0x94], plain)

        bridge, seen = Bridge(), {}
        tool.restart("video", bridge.write32, bridge.read32, lambda s: None,
                     clock_restart=True, observe=seen.__setitem__)
        self.assertEqual({name: bool(value & tool.CLOCK_LANE_STOPPED)
                          for name, value in seen.items()},
                         {"video stopped": False, "clock off": True,
                          "clock back on": False, "in host reset": False})

    def test_clock_is_always_restored_and_before_video(self):
        for action in ("video", "panel"):
            total = sum(step[0] == "write" for step in tool.steps(action, clock_restart=True))
            for at in range(total):
                for error in (TimeoutError("busy"), KeyboardInterrupt(), SystemExit("term")):
                    with self.subTest(action=action, write=at, error=type(error).__name__):
                        bridge = Bridge(at, error)
                        with self.assertRaises(type(error)):
                            tool.restart(action, bridge.write32, bridge.read32,
                                         lambda s: None, clock_restart=True)
                        self.assertEqual(
                            (bridge.mode, bridge.registers[tool.LPCLK_CTRL],
                             bridge.registers[tool.PWR_UP]),
                            (tool.VIDEO_MODE, tool.CLOCK_RUN, tool.HOST_RUNNING))
                        self.assertEqual([r for _, r, _ in bridge.log[-3:]],
                                         [tool.LPCLK_CTRL, tool.MODE_CFG, tool.PWR_UP])

    def test_a_failed_status_read_still_restores_everything(self):
        for fail_on in range(1, 5):
            bridge, reads = Bridge(), []

            def read32(slave, register):
                if register == tool.PHY_STATUS:
                    reads.append(register)
                    if len(reads) == fail_on:
                        raise TimeoutError("busy")
                return bridge.read32(slave, register)
            with self.assertRaises(TimeoutError):
                tool.restart("video", bridge.write32, read32, lambda s: None, clock_restart=True)
            self.assertEqual((bridge.mode, bridge.registers[0x94], bridge.registers[0x04]), (0, 1, 1))

    def test_clock_restart_refuses_unexpected_starts_and_variants(self):
        bridge = Bridge()
        bridge.registers[tool.LPCLK_CTRL] = 3
        with self.assertRaises(tool.RestartError):
            tool.restart("video", bridge.write32, bridge.read32, lambda s: None,
                         clock_restart=True)
        with self.assertRaises(ValueError):
            tool.restart("video", bridge.write32, bridge.read32, lambda s: None,
                         (0xA4, 0x2003), clock_restart=True)
        self.assertEqual(bridge.log, [])

    def test_labels(self):
        for typed, label in (("", "ok"), ("c", "cross-feed"), ("b", "blue-cast"), ("s", "static"),
                             ("r", "ok+shifted"), ("cr", "cross-feed+shifted"),
                             ("BR", "blue-cast+shifted"), ("rb", "blue-cast+shifted"),
                             ("p", "purple-cast"), ("rp", "purple-cast+shifted"), ("q", None)):
            self.assertEqual(tool.parse_label(typed), (True, label))
        for typed in ("qr", "rq", "x", "rr", "crr", "cb"):
            self.assertFalse(tool.parse_label(typed)[0])

    def test_reports_a_setting_that_does_not_stick(self):
        bridge = Bridge()
        with self.assertRaises(tool.RestartError):
            tool.restart("video", bridge.write32,
                         lambda s, r: 0, lambda s: None, (0x94, 3))

    def test_nothing_is_sent_unless_video_is_running(self):
        bridge = Bridge()
        bridge.mode = 1
        with self.assertRaises(tool.RestartError):
            tool.restart("panel", bridge.write32, bridge.read32, lambda s: None)
        self.assertEqual(bridge.log, [])

    def test_reports_when_video_mode_cannot_be_restored(self):
        bridge = Bridge()
        reads = iter([0])
        with self.assertRaises(tool.RestartError):
            tool.restart("video", bridge.write32, lambda s, r: next(reads, 1), lambda s: None)


@unittest.skipUnless(os.path.exists(emulator.R04_FD), "r04 BIOS image not present")
class MatchesTheEc(unittest.TestCase):
    def test_writes_match_the_ec_sequence(self):
        machine = emulator.Machine(emulator.load_ec_view())
        sent = []

        def block(cpu):
            x = machine.x
            # State 0x15 passes its register in 0x0FD9, like the other states'
            # first byte; the four data bytes follow it.
            sent.append((x[emulator.ec.STATE], x[0x0FD7], x[0x0FD9],
                         int.from_bytes(x[0x0FDA:0x0FDE], "little")))
            machine._done()

        machine.cpu.hooks[0xF129] = block
        machine.dpcy()
        self.assertTrue(machine.finish())
        self.assertEqual({slave for _, slave, _, _ in sent}, {tool.DSI})
        self.assertEqual(writes("panel"), [(r, v) for _, _, r, v in sent])
        # The EC stops video before the init commands and restarts it after them.
        self.assertEqual([(s, r, v) for s, _, r, v in sent if r == tool.MODE_CFG],
                         [(0x11, 0x34, 1), (0x15, 0x34, 0)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
