#!/usr/bin/env python3
"""Restart only the bridge-to-panel side, to find where the colour fault starts.

The eDP link, bridge power and EC state machine are left alone. Both actions
use register writes the r04 EC makes itself during its display sequence:

  video   Switch the bridge's DSI host to command mode (0xC0:0x34 = 1), wait
          briefly, then back to video mode (= 0). The panel stays on. These are
          the EC's state 0x11 and 0x15 writes.
  panel   Send the EC's panel-off commands, wait, switch to command mode, send
          r04's whole panel init sequence, then switch back to video mode. This
          is the EC's own order, without cutting power.

After each restart the tool asks what the OLED shows. It stops when the OLED
changes from good to bad or from bad to good, or after --repeat tries. With
--no-stop it does every try, to measure how often a start goes bad. Results are
added to ~/decksight-greencast/dsi-restarts.jsonl.

--variant changes one DSI host setting while video is stopped, to test whether
it makes video start reliably. The original value is put back when the tool
exits. EXPERIMENTAL, with fixed values only:

  noncontinuous  0x94: 0x1 -> 0x3. Lets the clock lane stop when idle. Linux
                 uses a non-continuous clock for ICNA35xx panels (it appears to
                 run them in command mode); r04's is continuous. If this panel
                 needs a constant clock, the picture could fail.
  stopwait       0xA4: 0x3 -> 0x2003. Makes the lanes wait longer in the stop
                 state before high-speed data (the 0x20 used by Linux's driver
                 for this type of DSI host; r04 uses 0).

Add "r" to an answer if the picture is shifted or wrapped round an edge, for
example "cr", or just "r" if the colours are right. A shifted picture counts as
bad.

--host-reset holds the DSI host core in reset (0xC0:0x04 = 0) while it goes back
to video mode, then releases it (= 1). Linux's dw-mipi-dsi driver resets the
core when it changes mode; the r04 EC does not. It is meant to clear any data
left in the host from the interrupted line. EXPERIMENTAL: the register's meaning
on this bridge is inferred, so nothing is sent unless it reads 1 first.

--clock-restart also stops and restarts the DSI clock lane (0xC0:0x94 = 0, then
1) while video is stopped, then does the --host-reset sequence unchanged, so the
clock is the only thing added. It reads PHY status (0xC0:0xB0) at each stage and
reports whether the clock lane really stopped. EXPERIMENTAL: the panel may not
cope with losing its clock. Nothing is sent unless 0x94 reads 1 first.

The DSI host must be back in video mode after every restart; the tool reads the
register back to check. If that fails, or the OLED looks wrong in a new way,
sleep the Deck for about 10 seconds and wake it, which re-runs the full init.
After "panel", the OLED stays at its startup brightness until the tool exits.

  python3 tools/decksight-dsi-restart.py video --plan        # no root, no hardware
  sudo python3 tools/decksight-dsi-restart.py video --repeat 10
"""

import argparse
import importlib.util
import json
import mmap
import os
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "bios")]
import decksight_panel as panel  # noqa: E402

DSI = 0xC0
PWR_UP, MODE_CFG = 0x04, 0x34
HOST_RESET, HOST_RUNNING = 0, 1
LPCLK_CTRL, PHY_STATUS = 0x94, 0xB0
CLOCK_STOP, CLOCK_RUN = 0, 1
CLOCK_WAIT = 0.010
CLOCK_LANE_STOPPED = 0x04       # PHY_STATUS bit, from the Linux DesignWare layout
VIDEO_MODE, COMMAND_MODE = 0, 1
DISPLAY_STATE, POWER_STATE, ANXC = 0x0FD2, 0x0100, 0x0BA4
IDLE_STATES = (0x16, 0x19)
VIDEO_GAP = 0.030               # seconds without video in a "video" restart

# EC table 0x71B9, sent in state 0x1C while video is still running.
PANEL_OFF = (
    (panel.GEN_PLD_DATA, 0x28), (panel.GEN_HDR, 0x0139),    # display off
    (panel.DELAY, 64),
    (panel.GEN_PLD_DATA, 0x10), (panel.GEN_HDR, 0x0139),    # enter sleep
)
SLEEP_IN_WAIT = 0.150           # MIPI DCS asks for 120 ms before sleep-out
LABELS = {"": "ok", "c": "cross-feed", "b": "blue-cast",
          "p": "purple-cast", "s": "static", "q": None}
# name: (register, value r04 uses, value to try)
VARIANTS = {
    "noncontinuous": (0x94, 0x00000001, 0x00000003),
    "stopwait": (0xA4, 0x00000003, 0x00002003),
}


class RestartError(Exception):
    pass


def steps(action, setting=None, host_reset=False, clock_restart=False):
    """('write', register, value), ('wait', seconds) and ('status', name) steps.

    `setting` is an extra (register, value) written while video is stopped.
    """
    extra = [("write", *setting)] if setting else []
    start_video = [("write", MODE_CFG, VIDEO_MODE)]
    if host_reset or clock_restart:
        start_video = [("write", PWR_UP, HOST_RESET), ("wait", 0.005),
                       *([("status", "in host reset")] if clock_restart else []),
                       *start_video, ("write", PWR_UP, HOST_RUNNING)]
    if clock_restart:
        start_video = [("status", "video stopped"),
                       ("write", LPCLK_CTRL, CLOCK_STOP), ("wait", CLOCK_WAIT),
                       ("status", "clock off"),
                       ("write", LPCLK_CTRL, CLOCK_RUN), ("wait", CLOCK_WAIT),
                       ("status", "clock back on"), *start_video]

    def convert(records):
        for register, value in records:
            if register == panel.DELAY:
                yield "wait", value / 1000
            elif register != panel.END:
                yield "write", register, value

    if action == "video":
        return [("write", MODE_CFG, COMMAND_MODE), *extra, ("wait", VIDEO_GAP), *start_video]
    return [*convert(PANEL_OFF), ("wait", SLEEP_IN_WAIT),
            ("write", MODE_CFG, COMMAND_MODE), *extra,
            *convert(panel.mipi_records(panel.default_dcs_sequence())), *start_video]


def restore_video(write32, read32, wait, host_reset=False, clock_restart=False):
    """Put the clock, video mode and host reset back to normal, and check them."""
    wanted = [(MODE_CFG, VIDEO_MODE)]
    if clock_restart:
        wanted.insert(0, (LPCLK_CTRL, CLOCK_RUN))       # the clock comes back first
    if host_reset or clock_restart:
        wanted.append((PWR_UP, HOST_RUNNING))
    last = None
    for _ in range(5):
        try:
            for register, value in wanted:
                write32(DSI, register, value)
            if all(read32(DSI, register) == value for register, value in wanted):
                return
        except (OSError, TimeoutError) as error:
            last = error
        wait(0.02)
    raise RestartError(f"the DSI host did not return to video mode ({last or 'read-back differs'})")


def restart(action, write32, read32, wait, setting=None, host_reset=False,
            clock_restart=False, observe=lambda name, value: None):
    if clock_restart and setting:
        raise ValueError("test the clock restart on its own")
    if read32(DSI, MODE_CFG) != VIDEO_MODE:
        raise RestartError("the DSI host is not in video mode; nothing sent")
    if (host_reset or clock_restart) and read32(DSI, PWR_UP) != HOST_RUNNING:
        raise RestartError("the host power register (0x04) does not read 1; nothing sent")
    if clock_restart and read32(DSI, LPCLK_CTRL) != CLOCK_RUN:
        raise RestartError("the clock register (0x94) does not read 1; nothing sent")
    try:
        for step in steps(action, setting, host_reset, clock_restart):
            if step[0] == "wait":
                wait(step[1])
            elif step[0] == "status":
                observe(step[1], read32(DSI, PHY_STATUS))
            else:
                write32(DSI, step[1], step[2])
    finally:
        # Also after Ctrl+C or a failed write, so the panel gets video again.
        restore_video(write32, read32, wait, host_reset, clock_restart)
    if setting and read32(DSI, setting[0]) != setting[1]:
        raise RestartError(f"register 0x{setting[0]:02x} did not keep 0x{setting[1]:08x}")


def restore_setting(variant, write32, read32, wait):
    """Put a variant's r04 value back, with video stopped while it changes."""
    register, original, _ = VARIANTS[variant]
    if read32(DSI, register) != original:
        restart("video", write32, read32, wait, (register, original))


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                  os.path.join(HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse_label(answer):
    """(valid, label) for a typed answer. An r anywhere means the picture is shifted."""
    answer = answer.strip().lower()
    if answer in LABELS:
        return True, LABELS[answer]
    colour = answer.replace("r", "", 1)
    if colour != answer and colour in LABELS and colour != "q":
        return True, LABELS[colour] + "+shifted"
    return False, None


def ask(prompt):
    while True:
        valid, label = parse_label(input(
            f"{prompt} [Enter]=ok  c=green/yellow  b=blue  p=purple  s=static  "
            "(add r if shifted)  q=stop: "))
        if valid:
            return label


def terminate(*_):
    raise SystemExit("terminated")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("video", "panel"))
    parser.add_argument("--repeat", type=int, default=1, metavar="N",
                        help="restart up to N times (default 1)")
    parser.add_argument("--no-stop", action="store_true",
                        help="do all the restarts, to measure how often video starts badly")
    parser.add_argument("--variant", choices=tuple(VARIANTS),
                        help="EXPERIMENTAL: try one DSI setting; put back on exit")
    parser.add_argument("--host-reset", action="store_true",
                        help="EXPERIMENTAL: reset the DSI host core while video restarts")
    parser.add_argument("--clock-restart", action="store_true",
                        help="EXPERIMENTAL: also restart the DSI clock lane (includes "
                             "--host-reset); can't be combined with --variant")
    parser.add_argument("--plan", action="store_true", help="print the steps and exit")
    arguments = parser.parse_args()
    if arguments.clock_restart and arguments.variant:
        parser.error("--clock-restart can't be combined with --variant")
    setting = None
    if arguments.variant:
        register, original, value = VARIANTS[arguments.variant]
        setting = (register, value)
    if arguments.plan:
        for step in steps(arguments.action, setting, arguments.host_reset,
                          arguments.clock_restart):
            print(f"  wait {step[1] * 1000:.0f} ms" if step[0] == "wait"
                  else f"  read 0x{DSI:02x}:0x{PHY_STATUS:02x} (PHY status, {step[1]})"
                  if step[0] == "status" else f"  write 0x{DSI:02x}:0x{step[1]:02x} = 0x{step[2]:08x}")
        return 0
    if os.geteuid() != 0:
        print("Run as root.", file=sys.stderr)
        return 1

    signal.signal(signal.SIGTERM, terminate)
    cycle, anx = load("decksight-display-cycle"), load("decksight-anx-status")

    def read32(slave, register):
        return anx.read_anx_register(slave, register, width=4)

    with open("/dev/mem", "rb", buffering=0) as memory:
        page = mmap.mmap(memory.fileno(), cycle.PAGE_SIZE, flags=mmap.MAP_SHARED,
                         prot=mmap.PROT_READ, offset=cycle.EC_PAGE)
        daemon = changed = False
        log = None
        counts = {}
        try:
            before = ask("What does the OLED show now?")
            if before is None:
                return 0
            daemon = cycle.service_active(cycle.BRIGHTNESS_SERVICE)
            if daemon:
                subprocess.run(["systemctl", "stop", cycle.BRIGHTNESS_SERVICE], check=True)
                time.sleep(0.2)
            _, uid, home = cycle.user_identity()
            directory = os.path.join(home, "decksight-greencast")
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "dsi-restarts.jsonl")
            log = open(path, "a")
            os.chown(path, uid, -1)
            session = time.strftime("%Y%m%d-%H%M%S")
            started_good = before == "ok"
            if setting and read32(DSI, register) != original:
                raise RestartError(f"register 0x{register:02x} is not at r04's value; nothing sent")
            for attempt in range(1, arguments.repeat + 1):
                if (page[POWER_STATE] != 0x10 or page[DISPLAY_STATE] not in IDLE_STATES
                        or page[ANXC] & 0x80):
                    raise RestartError("the EC is not idle, or its mailbox is busy; nothing sent")
                changed = bool(setting)
                phy = {}
                restart(arguments.action, anx.write_anx_register32, read32, time.sleep, setting,
                        arguments.host_reset, arguments.clock_restart, phy.__setitem__)
                if phy:
                    print("  clock lane: " + ", ".join(
                        f"{name}: {'stopped' if value & CLOCK_LANE_STOPPED else 'not stopped'} "
                        f"(0x{value:02x})" for name, value in phy.items()))
                after = ask(f"{attempt}/{arguments.repeat} {arguments.action} restart done. OLED now?")
                log.write(json.dumps({"time": time.time(), "session": session,
                                      "action": arguments.action, "attempt": attempt,
                                      "variant": arguments.variant,
                                      "clock_restart": arguments.clock_restart,
                                      "phy_status": phy,
                                      "host_reset": arguments.host_reset or arguments.clock_restart,
                                      "no_stop": arguments.no_stop,
                                      "before": before, "after": after or "stopped",
                                      "vid_mode_cfg": read32(DSI, 0x38),
                                      "hline": read32(DSI, 0x50)}) + "\n")
                log.flush()
                if after is None:
                    break
                before = after
                counts[after] = counts.get(after, 0) + 1
                if not arguments.no_stop and (after == "ok") != started_good:
                    print(f"changed to {after} on restart {attempt}")
                    break
            else:
                if not arguments.no_stop:
                    print(f"no change between good and bad in {arguments.repeat} restart(s)")
            total = sum(counts.values())
            method = (arguments.variant or "r04 settings") + (
                ", clock restart + host reset" if arguments.clock_restart
                else ", host reset" if arguments.host_reset else "")
            print(f"results ({method}): {total - counts.get('ok', 0)} "
                  f"bad of {total}  {counts}")
            print(f"logged to {path}")
            return 0
        except (RestartError, OSError, TimeoutError) as error:
            print(f"stopped: {error}\nIf the OLED is dark or wrong, sleep the Deck for about "
                  "10 seconds, then wake it.", file=sys.stderr)
            return 2
        finally:
            if changed:
                try:
                    restore_setting(arguments.variant, anx.write_anx_register32, read32, time.sleep)
                    print("r04's DSI setting is back (this restarts the video once more, so the "
                          "OLED may look different now)")
                except (RestartError, OSError, TimeoutError) as error:
                    print(f"could not put r04's DSI setting back: {error}\nSleep the Deck for "
                          "about 10 seconds, then wake it.", file=sys.stderr)
            if log:
                log.close()
            if daemon:
                subprocess.run(["systemctl", "start", cycle.BRIGHTNESS_SERVICE], check=False)
            page.close()


if __name__ == "__main__":
    sys.exit(main())
