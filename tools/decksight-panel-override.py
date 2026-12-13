#!/usr/bin/env python3
"""Re-initialise the DeckSight panel with replacement bridge settings.

This needs no BIOS change. It starts the EC's normal DPCY display cycle, pauses
the EC before it applies its panel table, sends a replacement table through the
EC mailbox, and lets the EC finish (see ec_takeover.py). The settings live in
the bridge only: a sleep/wake, reboot or decksight-display-cycle.py puts r04's
settings back.

Profiles (nothing else can be sent):

  plan      print both tables; needs no root and touches no hardware
  control   r04's own table, unchanged. Run this first: it tests the method
  burst     r04's table with DSI burst mode (0xB1 = 0x48 instead of 0x44).
            Applied on hardware 2026-11-28; cross-feed still happened.
  rate60    r04's table with the bridge's frame rate set to 60 Hz instead of
            80 (0x9D = 0x3C, the stock LCD value). EXPERIMENTAL. Use host
            modes of 60 Hz or less with EDID timings, and stay in Desktop mode:
            a faster mode may not fit and could break the picture.

For burst and rate60, r04's settings come back unless you type "keep" in time.

If the pause is missed, the EC uses its stock table. If a step fails after the
pause, the tool starts a stock cycle. If the OLED stays dark or wrong, sleep the
Deck for about 10 seconds and wake it; if that fails, reboot.

Desktop mode (KDE) only, because the eDP restart uses kscreen-doctor. Have an
external screen connected, and watch the OLED throughout.

  python3 tools/decksight-panel-override.py plan
  sudo python3 tools/decksight-panel-override.py control
"""

import argparse
import gc
import importlib.util
import mmap
import os
import select
import subprocess
import sys
import time
from dataclasses import replace

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "bios")]
import decksight_panel as panel  # noqa: E402
import ec_takeover as ec  # noqa: E402

KEEP_SECONDS = 20
DSI_REGISTERS = (("VID_MODE_CFG", 0x38), ("VID_PKT_SIZE", 0x3C), ("HSA", 0x48),
                 ("HBP", 0x4C), ("HLINE", 0x50))


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                  os.path.join(HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ocm_pairs(config):
    data = panel.ocm_table(config)[:-2]      # without the ff ff end marker
    return list(zip(data[::2], data[1::2]))


PROFILES = {
    "control": ocm_pairs(panel.BASELINE_R04.ocm),
    "burst": ocm_pairs(replace(panel.BASELINE_R04.ocm, trans_mode=panel.BURST)),
    "rate60": ocm_pairs(replace(panel.BASELINE_R04.ocm, frame_rate=60)),
}


class Display:
    """The steps around a takeover. Hardware access is passed in, for testing."""

    def __init__(self, page, wait, now, send_dpcy, retrain, log=print):
        self.page, self.wait, self.now = page, wait, now
        self.send_dpcy, self.retrain, self.log = send_dpcy, retrain, log
        self.takeover = ec.Takeover(page, wait, now, log)

    def follow(self, timeout=15.0):
        """Let the EC finish, restarting eDP when it waits for video."""
        start, waiting_since, retrained, last = self.now(), None, False, None
        while self.now() - start < timeout:
            state = self.page[ec.STATE]
            if state != last:
                self.log(f"  {self.now() - start:6.3f}s EC state 0x{state:02x}")
                last = state
            if state == ec.IDLE or (state == ec.MAILBOX_IDLE and retrained):
                return True
            if state == ec.FAILED_STATE:
                self.log("the EC reports that the bridge did not become ready")
                return False
            if state == ec.VIDEO_WAIT_STATE:
                waiting_since = self.now() if waiting_since is None else waiting_since
                if not retrained and self.now() - waiting_since > 0.5:
                    retrained = True
                    self.retrain()
            self.wait(0.002)
        self.log("timed out waiting for the EC to finish")
        return False

    def stock_cycle(self):
        """Run an unmodified DPCY cycle, which puts r04's table back."""
        self.send_dpcy()
        # The old state is still there until the EC handles the command.
        deadline = self.now() + 1.0
        while self.page[ec.STATE] in (ec.IDLE, ec.MAILBOX_IDLE, ec.VIDEO_WAIT_STATE,
                                      ec.FAILED_STATE):
            if self.now() > deadline:
                self.log("the EC did not start the stock cycle")
                return False
            self.wait(0.0005)
        return self.follow()

    def recover(self):
        """After an interrupted takeover, put r04's settings back."""
        self.log("putting r04's settings back with a stock cycle")
        if self.takeover.prepare_recovery():
            return self.stock_cycle()
        # The EC is past the table and still working. Let it finish, or reach a
        # state that a new cycle can start from.
        return (self.follow() or self.takeover.prepare_recovery()) and self.stock_cycle()

    def apply(self, pairs, critical=lambda function: function()):
        """Returns replaced, missed, recovered or stuck."""
        def start_and_replace():
            self.send_dpcy()
            self.takeover.run(pairs)

        try:
            critical(start_and_replace)
        except ec.TakeoverMissed as reason:
            self.log(f"NOT replaced: {reason}. The EC is using its stock table.")
            return "missed" if self.follow() else "stuck"
        except BaseException as reason:      # includes Ctrl+C and SIGTERM
            self.log(f"stopped part-way: {reason or type(reason).__name__}")
            return self._recover_outcome()
        try:
            finished = self.follow()
        except BaseException as reason:
            self.log(f"stopped part-way: {reason or type(reason).__name__}")
            finished = False
        return "replaced" if finished else self._recover_outcome()

    def _recover_outcome(self):
        try:
            return "recovered" if self.recover() else "stuck"
        except Exception as error:
            self.log(f"recovery failed: {error}")
            return "stuck"


def realtime(function):
    """Run with real-time priority, so other programs are less likely to delay us."""
    previous = os.sched_getscheduler(0), os.sched_getparam(0)
    gc.disable()
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(50))
        return function()
    finally:
        os.sched_setscheduler(0, *previous)
        gc.enable()


def asked_to_keep():
    print(f'\nLook at the OLED. Type "keep" and press Enter within {KEEP_SECONDS} seconds to keep '
          "these settings.\nOtherwise r04's settings come back.", flush=True)
    try:
        ready, _, _ = select.select([sys.stdin], [], [], KEEP_SECONDS)
        return bool(ready) and sys.stdin.readline().strip().lower() == "keep"
    except KeyboardInterrupt:
        return False


def show_plan():
    print("Bridge panel table (slave 0x01), in the order it is sent:")
    print("  reg   " + "  ".join(f"{name:7}" for name in PROFILES))
    for row in zip(*PROFILES.values()):
        register, control = row[0]
        notes = [f"<-- {name} change" for name, (_, value) in zip(PROFILES, row) if value != control]
        if register in ec.NOTIFY_REGISTERS:
            notes.append("(notify: apply the table)")
        print((f"  0x{register:02x}  " + "  ".join(f"0x{value:02x}   " for _, value in row)
               + " " + " ".join(notes)).rstrip())


def report(takeover, anx):
    """Read back what the bridge is using. Read-only."""
    try:
        print(f"bridge setting 0xB1: 0x{takeover.read8(0xB1):02x}")
        print(f"bridge setting 0x9D: {takeover.read8(0x9D)} (frame rate; r04 uses 80)")
        for name, register in DSI_REGISTERS:
            value = anx.read_anx_register(anx.MIPI_PORT0_SLAVE, register, width=4)
            print(f"DSI {name:13}: {value:#x} ({value})")
        print("DSI VID_MODE_CFG low bits: 1 = non-burst, 2 or 3 = burst "
              "(r04 normally reads 0x3f01, HLINE 931)")
    except (OSError, TimeoutError, ec.TakeoverFailed) as error:
        print(f"could not read the bridge back: {error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("profile", choices=("plan", *PROFILES))
    arguments = parser.parse_args()
    if arguments.profile == "plan":
        show_plan()
        return 0
    if os.geteuid() != 0:
        print("Run as root.", file=sys.stderr)
        return 1
    if not os.environ.get("DECKSIGHT_OVERRIDE_INHIBITED"):
        # Going to sleep part-way through would restart the EC's sequence.
        os.environ["DECKSIGHT_OVERRIDE_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", [
            "systemd-inhibit", "--mode=block", "--who=decksight-panel-override",
            "--why=display re-initialisation in progress", "--what=sleep:idle",
            sys.executable, os.path.abspath(__file__), *sys.argv[1:]])

    import signal
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("terminated")))
    cycle, anx = load("decksight-display-cycle"), load("decksight-anx-status")
    with open("/dev/mem", "r+b", buffering=0) as memory:
        page = mmap.mmap(memory.fileno(), cycle.PAGE_SIZE, flags=mmap.MAP_SHARED,
                         prot=mmap.PROT_READ | mmap.PROT_WRITE, offset=cycle.EC_PAGE)
        display = Display(page, time.sleep, time.monotonic, cycle.send_dpcy, cycle.retrain_edp)
        restart_daemon = False
        try:
            cycle.check_idle(page)
            print(f"profile: {arguments.profile}. The OLED will go dark for about 5 seconds.")
            if arguments.profile != "control":
                print("These settings are experimental. If the OLED turns white or looks wrong, "
                      "press Enter at the keep prompt without typing anything.")
            if input("Are you watching the OLED, and ready to start? [y/N] ").strip().lower() != "y":
                return 0
            restart_daemon = cycle.service_active(cycle.BRIGHTNESS_SERVICE)
            if restart_daemon:
                subprocess.run(["systemctl", "stop", cycle.BRIGHTNESS_SERVICE], check=True)
                time.sleep(0.2)
            cycle.check_idle(page)
            if page[ec.ANXC] & ec.MAILBOX_BUSY or page[ec.DELAY_HI] or page[ec.DELAY_LO]:
                print("the EC mailbox or delay counter is in use; nothing sent", file=sys.stderr)
                return 2

            outcome = display.apply(PROFILES[arguments.profile], realtime)
            print(f"\nresult: {outcome}")
            if outcome == "stuck":
                print("Sleep the Deck for about 10 seconds, then wake it. If that fails, reboot.")
                return 4
            report(display.takeover, anx)
            if outcome == "replaced" and arguments.profile != "control":
                if asked_to_keep():
                    print("kept until the next sleep, reboot or display cycle")
                else:
                    print("putting r04's settings back")
                    if not display.stock_cycle():
                        print("Sleep the Deck for about 10 seconds, then wake it. "
                              "If that fails, reboot.")
                        return 4
                    report(display.takeover, anx)
            return 0 if outcome == "replaced" else 3
        except cycle.CycleError as error:
            print(error, file=sys.stderr)
            return 2
        finally:
            if restart_daemon:
                subprocess.run(["systemctl", "start", cycle.BRIGHTNESS_SERVICE], check=False)
            page.close()


if __name__ == "__main__":
    sys.exit(main())
