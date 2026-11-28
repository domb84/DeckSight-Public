#!/usr/bin/env python3
"""Restart the DeckSight panel after each eDP video start (PROTOTYPE).

The colour fault can appear when video to the panel starts: after a mode change,
a display restart or a wake. It can't be detected, so this runs the
"panel --host-reset" restart from decksight-dsi-restart.py after every eDP
start. The OLED goes dark for a moment each time. Nothing is flashed.

  watch   Report display starts only. It adds a kernel trace probe, but never
          touches the EC, the bridge or the brightness daemon.
  run     Also restart the panel, --delay seconds after the last start.

Display starts come from a trace probe on amdgpu's link_set_dpms_on(), in
its own trace instance. Where the kernel allows it, the probe also records the
signal type, so starts on external monitors can be ignored. The probe is
removed on exit.

Before each restart the EC must be awake and idle, with its mailbox free, and
eDP must be on. decksight-brightnessctrl uses the same mailbox, so it is stopped
for the restart and then started again, which also restores the brightness.
After three failed restarts in a row, the service stops.

This is not installed and does not start by itself. Stop it with Ctrl+C.

  sudo python3 tools/decksight-panel-service.py watch
  sudo python3 tools/decksight-panel-service.py run
"""

import argparse
import importlib.util
import mmap
import os
import re
import select
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))

TRACEFS = "/sys/kernel/tracing"
GROUP, EVENT = "decksight", "display_on"
FUNCTION = "link_set_dpms_on"
SIGNAL_EDP = 128                # SIGNAL_TYPE_EDP in amdgpu's signal_types.h
PROBES = (                      # preferred first
    f"f:{GROUP}/{EVENT} {FUNCTION} signal=pipe_ctx->stream->signal:u32",
    f"p:{GROUP}/{EVENT} {FUNCTION}",
)
CONNECTOR = "/sys/class/drm/card0-eDP-1"
DISPLAY_STATE, POWER_STATE, ANXC = 0x0FD2, 0x0100, 0x0BA4
IDLE_STATES = (0x16, 0x19)
READY_TIMEOUT = 15.0            # give up waiting for an idle EC after this long
RETRY = 0.5
MAX_FAILURES = 3


def parse_event(line):
    """(is_event, signal or None) for one trace_pipe line."""
    if f" {EVENT}: " not in line:
        return False, None
    match = re.search(r"\bsignal=(0x[0-9a-fA-F]+|\d+)", line)
    return True, int(match.group(1), 0) if match else None


def is_edp(signal_type):
    """Unknown signal types count as eDP: a spare restart beats a missed one."""
    return signal_type is None or signal_type == SIGNAL_EDP


class Scheduler:
    """Decides when to restart: once things settle, and only when it is safe.

    ready() says whether a restart is safe now; restart() does it and raises on
    failure. Time is passed in, so this can be tested without hardware.
    """

    def __init__(self, delay, ready, restart, log=print):
        self.delay, self.ready, self.restart, self.log = delay, ready, restart, log
        self.due = self.deadline = None
        self.failures = 0

    def event(self, now):
        # A burst of starts (a modeset can cause several) becomes one restart.
        self.due = now + self.delay
        self.deadline = self.due + READY_TIMEOUT

    def timeout(self, now):
        return None if self.due is None else max(0.0, self.due - now)

    def tick(self, now):
        """Do any restart that is due. Returns False when the service should stop."""
        if self.due is None or now < self.due:
            return True
        if not self.ready():
            if now >= self.deadline:
                self.log("not safe to restart the panel in time; waiting for the next start")
                self.due = None
            else:
                self.due = now + RETRY
            return True
        self.due = None
        try:
            self.restart()
            self.failures = 0
        except Exception as error:
            self.failures += 1
            self.log(f"panel restart failed ({self.failures}/{MAX_FAILURES}): {error}")
            if self.failures >= MAX_FAILURES:
                self.log("stopping after repeated failures")
                return False
        return True


class Probe:
    """The trace probe, in a private trace instance. Use as a context manager."""

    def __init__(self, root=TRACEFS):
        self.root = root
        self.instance = os.path.join(root, "instances", GROUP)
        self.fd = None
        self.filtered = False

    def _write(self, path, text):
        # Not open(path, "a"): Python then seeks to the end of the file, which
        # tracefs refuses (EINVAL). And never O_TRUNC: truncating
        # dynamic_events deletes every probe on the system, not just ours.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
        try:
            os.write(fd, text.encode())
        finally:
            os.close(fd)

    def _kernel_errors(self):
        """The kernel's own explanation of a rejected probe, if there is one."""
        try:
            with open(os.path.join(self.root, "error_log")) as f:
                return "".join(f.readlines()[-12:])
        except OSError:
            return ""

    def _enable(self, value):
        self._write(os.path.join(self.instance, "events", GROUP, EVENT, "enable"), value)

    def __enter__(self):
        self.cleanup()              # in case an earlier run was killed
        dynamic = os.path.join(self.root, "dynamic_events")
        errors = []
        for definition in PROBES:
            try:
                self._write(dynamic, definition + "\n")
                self.filtered = "signal=" in definition
                break
            except OSError as error:
                errors.append(f"{definition.split()[0]}: {error}")
        else:
            raise RuntimeError("could not add a trace probe: " + "; ".join(errors)
                               + "\nKernel trace error log (may include older errors):\n"
                               + (self._kernel_errors() or "(empty)"))
        try:
            os.makedirs(self.instance, exist_ok=True)
            self._enable("1")
            self.fd = os.open(os.path.join(self.instance, "trace_pipe"),
                              os.O_RDONLY | os.O_NONBLOCK)
        except BaseException:
            self.cleanup()
            raise
        return self

    def __exit__(self, *_):
        self.cleanup()

    def cleanup(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        for action in (lambda: self._enable("0"), lambda: os.rmdir(self.instance),
                       lambda: self._write(os.path.join(self.root, "dynamic_events"),
                                           f"-:{GROUP}/{EVENT}\n")):
            try:
                action()
            except OSError:
                pass                # it was not there


class Panel:
    """Does the real restart."""

    def __init__(self, page, anx, dsi, cycle):
        self.page, self.anx, self.dsi, self.cycle = page, anx, dsi, cycle

    def ready(self):
        try:
            with open(f"{CONNECTOR}/enabled") as f, open(f"{CONNECTOR}/dpms") as g:
                if f.read().strip() != "enabled" or g.read().strip() != "On":
                    return False
        except OSError:
            return False
        return (self.page[POWER_STATE] == 0x10 and self.page[DISPLAY_STATE] in IDLE_STATES
                and not self.page[ANXC] & 0x80)

    def restart(self):
        service = self.cycle.BRIGHTNESS_SERVICE
        paused = self.cycle.service_active(service)
        start = time.monotonic()
        try:
            if paused:
                subprocess.run(["systemctl", "stop", service], check=True)
                time.sleep(0.1)
            if not self.ready():
                raise RuntimeError("the display or EC stopped being ready; nothing sent")
            self.dsi.restart("panel", self.anx.write_anx_register32,
                             lambda slave, register: self.anx.read_anx_register(
                                 slave, register, width=4),
                             time.sleep, host_reset=True)
        finally:
            if paused:
                # Frequent starts would otherwise reach systemd's start limit.
                subprocess.run(["systemctl", "reset-failed", service], check=False,
                               stderr=subprocess.DEVNULL)
                subprocess.run(["systemctl", "start", service], check=False)
        print(f"{time.strftime('%H:%M:%S')} panel restarted "
              f"({time.monotonic() - start:.2f} s)", flush=True)


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                  os.path.join(HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def serve(probe, scheduler):
    """Read events and run the scheduler until it says to stop."""
    pending = ""
    while True:
        wait = scheduler.timeout(time.monotonic()) if scheduler else None
        readable, _, _ = select.select([probe.fd], [], [], wait)
        if readable:
            try:
                pending += os.read(probe.fd, 65536).decode(errors="replace")
            except BlockingIOError:
                pass
            *lines, pending = pending.split("\n")
            for line in lines:
                found, signal_type = parse_event(line)
                if not found:
                    continue
                edp = is_edp(signal_type)
                print(f"{time.strftime('%H:%M:%S')} display start: "
                      + ("signal unknown" if signal_type is None else f"signal {signal_type}")
                      + (" (eDP)" if signal_type == SIGNAL_EDP else "")
                      + ("" if edp else ", ignored"), flush=True)
                if edp and scheduler:
                    scheduler.event(time.monotonic())
        if scheduler and not scheduler.tick(time.monotonic()):
            return 1


def terminate(*_):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("watch", "run"))
    parser.add_argument("--delay", type=float, default=1.5,
                        help="seconds to wait after the last display start (default 1.5)")
    arguments = parser.parse_args()
    if arguments.delay < 0.5:
        parser.error("--delay must be at least 0.5")
    if os.geteuid() != 0:
        print("Run as root.", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, terminate)
    try:
        with Probe() as probe:
            print(f"{arguments.mode}: waiting for display starts; "
                  + ("eDP only" if probe.filtered
                     else "this kernel can't tell displays apart, so any of them counts")
                  + ". Ctrl+C to stop.", flush=True)
            if arguments.mode == "watch":
                return serve(probe, None)
            cycle = load("decksight-display-cycle")
            with open("/dev/mem", "rb", buffering=0) as memory:
                page = mmap.mmap(memory.fileno(), cycle.PAGE_SIZE, flags=mmap.MAP_SHARED,
                                 prot=mmap.PROT_READ, offset=cycle.EC_PAGE)
                try:
                    panel = Panel(page, load("decksight-anx-status"),
                                  load("decksight-dsi-restart"), cycle)
                    return serve(probe, Scheduler(arguments.delay, panel.ready, panel.restart,
                                                  lambda text: print(text, flush=True)))
                finally:
                    page.close()
    except KeyboardInterrupt:
        print("\nstopped")
        return 0
    except (OSError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
