#!/usr/bin/env python3
"""Tests for decksight-panel-service.py. No root or hardware needed.

  python3 tools/test_panel_service.py

The trace probe itself, systemd and the bridge are simulated or not covered.
"""

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_dsi_restart as dsi_tests  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "panel_service", os.path.join(HERE, "decksight-panel-service.py"))
service = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(service)

LINE = "  kworker/u32:1-123  [003] .....  19725.000252: display_on: (link_set_dpms_on+0x4/0x8)"


class Events(unittest.TestCase):
    def test_parsing_and_display_filter(self):
        self.assertEqual(service.parse_event(LINE + " signal=128"), (True, 128))
        self.assertEqual(service.parse_event(LINE + " signal=0x20"), (True, 32))
        self.assertEqual(service.parse_event(LINE), (True, None))
        for other in ("", "CPU:3 [LOST 5 EVENTS]", "x: other_event: signal=128"):
            self.assertEqual(service.parse_event(other), (False, None))
        self.assertTrue(service.is_edp(128))
        self.assertTrue(service.is_edp(None))
        self.assertFalse(service.is_edp(32))


class SchedulerTests(unittest.TestCase):
    def make(self, ready=lambda: True, restart=None):
        self.restarts, self.log = [], []
        return service.Scheduler(1.5, ready, restart or (lambda: self.restarts.append(1)),
                                 self.log.append)

    def test_nothing_happens_without_an_event(self):
        s = self.make()
        self.assertIsNone(s.timeout(5))
        self.assertTrue(s.tick(1e9))
        self.assertEqual(self.restarts, [])

    def test_a_burst_gives_one_restart_after_the_last_start(self):
        s = self.make()
        for now in (10.0, 10.4, 11.2):
            s.event(now)
            s.tick(now)
        s.tick(12.6)
        self.assertEqual(self.restarts, [])
        self.assertAlmostEqual(s.timeout(12.6), 0.1)
        s.tick(12.7)
        s.tick(20)
        self.assertEqual(len(self.restarts), 1)

    def test_waits_until_ready_then_restarts_once(self):
        ready = [False]
        s = self.make(lambda: ready[0])
        s.event(0)
        for now in (1.5, 2.0, 4.0):
            s.tick(now)
        self.assertEqual(self.restarts, [])
        ready[0] = True
        s.tick(5.0)
        s.tick(6.0)
        self.assertEqual(len(self.restarts), 1)

    def test_gives_up_if_never_ready_but_handles_the_next_event(self):
        ready = [False]
        s = self.make(lambda: ready[0])
        s.event(0)
        now = 1.5
        while s.due is not None:
            s.tick(now)
            now += service.RETRY
        self.assertEqual(self.restarts, [])
        self.assertLess(now, 1.5 + service.READY_TIMEOUT + 2)
        ready[0] = True
        s.event(now)
        s.tick(now + 1.5)
        self.assertEqual(len(self.restarts), 1)

    def test_stops_after_three_failures_in_a_row_only(self):
        outcomes = iter([False, False, True, False, False, False])

        def restart():
            if not next(outcomes):
                raise TimeoutError("busy")
        s, results = self.make(restart=restart), []
        for now in range(0, 60, 10):
            s.event(now)
            results.append(s.tick(now + 1.5))
        self.assertEqual(results, [True] * 5 + [False])


class ProbeTests(unittest.TestCase):
    def test_falls_back_when_the_filtered_probe_is_rejected_and_cleans_up(self):
        for reject in (0, 1):
            with self.subTest(rejected=reject), tempfile.TemporaryDirectory() as root:
                events = os.path.join(root, "instances", "decksight", "events",
                                      "decksight", "display_on")
                os.makedirs(events)
                open(os.path.join(root, "instances", "decksight", "trace_pipe"), "w").close()
                writes = []

                def write(self, path, text):
                    if path.endswith("dynamic_events") and text.startswith("f:") and reject:
                        raise OSError("Invalid argument")
                    writes.append((os.path.basename(path), text))
                with mock.patch.object(service.Probe, "_write", write):
                    with service.Probe(root) as probe:
                        self.assertEqual(probe.filtered, not reject)
                        self.assertIsNotNone(probe.fd)
                        self.assertEqual(writes[-1], ("enable", "1"))
                    self.assertIsNone(probe.fd)
                self.assertEqual(writes[-2:], [("enable", "0"),
                                               ("dynamic_events", "-:decksight/display_on\n")])

    def test_writes_work_on_a_real_kernel_seq_file(self):
        # tracefs needs root, but /proc/self/comm refuses seek-to-end too.
        path = "/proc/self/comm"
        with open(path) as f:
            original = f.read().strip()
        try:
            with self.assertRaises(OSError):
                open(path, "a")
            service.Probe("/nonexistent")._write(path, "probe-test")
            with open(path) as f:
                self.assertEqual(f.read().strip(), "probe-test")
        finally:
            service.Probe("/nonexistent")._write(path, original)

    def test_writes_never_truncate(self):
        with tempfile.NamedTemporaryFile("w+") as f:
            f.write("someone else's probe\n")
            f.flush()
            service.Probe("/nonexistent")._write(f.name, "ours\n")
            with open(f.name) as check:
                self.assertEqual(check.read(), "someone else's probe\nours\n")

    def test_a_rejected_probe_shows_the_kernel_error_log(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "error_log"), "w") as f:
                f.write("trace_fprobe: error: example reason\n")
            with self.assertRaisesRegex(RuntimeError, "example reason"):
                service.Probe(root).__enter__()     # no dynamic_events here

    def test_reports_when_no_probe_can_be_added(self):
        def write(self, path, text):
            raise OSError("no")
        with mock.patch.object(service.Probe, "_write", write):
            with self.assertRaises(RuntimeError):
                service.Probe("/nonexistent").__enter__()


class PanelTests(unittest.TestCase):
    def run_restart(self, bridge, active=True, ready=True, stop_error=None):
        commands = []

        def run(command, **kwargs):
            commands.append(command[1])
            if command[1] == "stop" and stop_error:
                raise stop_error
        cycle = mock.Mock(BRIGHTNESS_SERVICE="b.service")
        cycle.service_active.return_value = active
        anx = mock.Mock()
        anx.write_anx_register32 = bridge.write32
        anx.read_anx_register = lambda slave, register, width: bridge.read32(slave, register)
        panel = service.Panel({}, anx, dsi_tests.tool, cycle)
        panel.ready = lambda: ready
        error = None
        with mock.patch.object(service.subprocess, "run", run), \
                mock.patch.object(service.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                panel.restart()
            except Exception as caught:
                error = caught
        return commands, error

    def test_restart_sends_the_tested_sequence_with_the_daemon_paused(self):
        bridge = dsi_tests.Bridge()
        commands, error = self.run_restart(bridge)
        self.assertIsNone(error)
        self.assertEqual(commands, ["stop", "reset-failed", "start"])
        expected = [tuple(step[1:]) for step in dsi_tests.tool.steps("panel", host_reset=True)
                    if step[0] == "write"]
        self.assertEqual([(r, v) for _, r, v in bridge.log][:len(expected)], expected)

    def test_daemon_comes_back_and_video_is_restored_after_any_failure(self):
        total = sum(s[0] == "write" for s in dsi_tests.tool.steps("panel", host_reset=True))
        for at in range(total):
            bridge = dsi_tests.Bridge(at)
            commands, error = self.run_restart(bridge)
            self.assertIsInstance(error, TimeoutError)
            self.assertEqual(commands[-1], "start")
            self.assertEqual((bridge.mode, bridge.registers[0x04]), (0, 1))

    def test_sends_nothing_if_not_ready_or_the_daemon_will_not_stop(self):
        for options in ({"ready": False}, {"stop_error": RuntimeError("stop failed")}):
            bridge = dsi_tests.Bridge()
            commands, error = self.run_restart(bridge, **options)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual(bridge.log, [])
            self.assertEqual(commands[-1], "start")

    def test_a_stopped_daemon_stays_stopped(self):
        self.assertEqual(self.run_restart(dsi_tests.Bridge(), active=False)[0], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
