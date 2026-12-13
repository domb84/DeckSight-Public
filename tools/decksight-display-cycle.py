#!/usr/bin/env python3
"""Ask the EC to power-cycle and fully re-initialise the ANX bridge and OLED.

Plain mode does exactly what the firmware's ACPI method DPCY does: it writes
command 0xCB to the EC's PMC2 command port (I/O 0x6C). In the r04 EC image
(bank 1 0xAD24) that command sets XDATA 0x0FE0 bit 4 and display state
0x0FD2 = 0x1C. The state machine then runs:

    0x1C panel-off DCS -> 0x1D drop rail GPI6 -> 0x01 ... 0x15 full init -> 0x16

--full-rails first sets 0x0FE0 bit 5 (writes EC RAM), so 0x1C takes the suspend
branch instead: 0x1E drops rails GPI6 and GPA5 -> 0x02 ... -> 0x16. --off-ms
stretches the time both rails stay off.

State 0x0A waits for GPF4, which only moves once the host retrains eDP, so
by default the script restarts the eDP output (KDE/kscreen-doctor) when the EC
reaches 0x0A.

--repeat N cycles up to N times, asking after each cycle what the panel shows
(Enter = ok, c = cross-feed, s = static, q = stop). It stops at the first
good result and logs every attempt to ~/decksight-greencast/cycles.jsonl.
--alternate switches between plain and full-rails on each attempt, to compare
their success rates.

Differences from the ACPI method: this does not take the AML mutex Z009. The
only other users of port 0x6C are _PTS, _WAK and FANS (fan-mode changes), so the
script waits for the EC input buffer to be empty and writes a single byte.

The ANX mailbox is not serviced while a cycle runs, so decksight-brightnessctrl
is stopped for the duration and restarted afterwards.

If a cycle fails part-way the EC parks in 0x16 with the panel possibly dark;
a suspend/resume (power button) or reboot runs the normal init again.
"""

import argparse
import json
import mmap
import os
import pwd
import subprocess
import sys
import time

EC_PAGE = 0xFE700000
PAGE_SIZE = 0x1000
DISPLAY_STATE = 0x0FD2
FLAGS = 0x0FE0
POWER_STATE = 0x0100
DELAY_HI, DELAY_LO = 0x0FD5, 0x0FD6
PMC2_PORT = 0x6C          # read: status, write: command
PMC2_STATUS_IBF = 0x02
CMD_DISPLAY_POWER_CYCLE = 0xCB
IDLE_STATES = (0x16, 0x19)
WAIT_FOR_VIDEO_STATE = 0x0A
SUSPEND_BRANCH_STATE = 0x1E
FLAG_CYCLE_REQUEST = 0x10
FLAG_SUSPENDING = 0x20
EDP_OUTPUT = "eDP-1"
BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"
LABELS = {"": "ok", "c": "cross-feed", "s": "static", "q": None}


class CycleError(Exception):
    pass


def service_active(name: str) -> bool:
    return subprocess.run(["systemctl", "is-active", "--quiet", name],
                          check=False).returncode == 0


def user_identity():
    user = os.environ.get("SUDO_USER", "deck")
    entry = pwd.getpwnam(user)
    return user, entry.pw_uid, entry.pw_dir


def retrain_edp() -> None:
    """Restart the eDP output in the user's KDE session so amdgpu retrains the link."""
    user, uid, _ = user_identity()
    environment = {
        "XDG_RUNTIME_DIR": f"/run/user/{uid}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
        "WAYLAND_DISPLAY": "wayland-0",
        "PATH": "/usr/bin:/bin",
    }
    print(f"retraining eDP via kscreen-doctor as {user}", flush=True)
    for action in ("disable", "enable"):
        subprocess.run(["runuser", "-u", user, "--", "env",
                        *(f"{k}={v}" for k, v in environment.items()),
                        "kscreen-doctor", f"output.{EDP_OUTPUT}.{action}"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if action == "disable":
            time.sleep(2)


def wait_input_buffer_empty(port_fd: int, timeout: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        os.lseek(port_fd, PMC2_PORT, os.SEEK_SET)
        if not os.read(port_fd, 1)[0] & PMC2_STATUS_IBF:
            return True
        time.sleep(0.001)
    return False


def send_dpcy() -> None:
    port_fd = os.open("/dev/port", os.O_RDWR)
    try:
        if not wait_input_buffer_empty(port_fd):
            raise CycleError("EC input buffer stayed full; nothing sent")
        os.lseek(port_fd, PMC2_PORT, os.SEEK_SET)
        os.write(port_fd, bytes([CMD_DISPLAY_POWER_CYCLE]))
    finally:
        os.close(port_fd)


def check_idle(page) -> None:
    state, power, flags = page[DISPLAY_STATE], page[POWER_STATE], page[FLAGS]
    print(f"before: power=0x{power:02x} state=0x{state:02x} flags=0x{flags:02x}")
    if power != 0x10 or state not in IDLE_STATES or flags & (FLAG_CYCLE_REQUEST | FLAG_SUSPENDING):
        raise CycleError("EC is not in the expected idle S0 state; refusing")


def run_cycle(page, full_rails: bool, off_ms: int, retrain: bool, timeout: float) -> dict:
    """One DPCY cycle. Returns timing facts; raises CycleError on failure."""
    check_idle(page)
    if full_rails:
        # State 0x1C picks the suspend branch 0x1E when this bit is set and the
        # power state is 0x10.
        page[FLAGS] = page[FLAGS] | FLAG_SUSPENDING
        if not page[FLAGS] & FLAG_SUSPENDING:
            raise CycleError("EC RAM window did not accept the write; nothing sent")
    send_dpcy()

    start = time.monotonic()
    last = None
    seen_init = seen_suspend_branch = stretched = retrained = False
    entered_wait = None
    try:
        while time.monotonic() - start < timeout:
            current = (page[DISPLAY_STATE], page[FLAGS])
            if current != last:
                print(f"{time.monotonic() - start:7.3f}s state=0x{current[0]:02x} "
                      f"flags=0x{current[1]:02x}", flush=True)
                # 0x1E can last under one 2 ms poll, so also recognise it by its
                # effects: it clears flag bit 5 and jumps straight to 0x02.
                if (current[0] == SUSPEND_BRANCH_STATE
                        or (last and last[1] & FLAG_SUSPENDING and not current[1] & FLAG_SUSPENDING)
                        or (last and last[0] == 0x1C and current[0] == 0x02)):
                    seen_suspend_branch = True
                last = current
                entered_wait = time.monotonic() if current[0] == WAIT_FOR_VIDEO_STATE else None
                # 0x1E leaves both rails off and sets 0x02 with a ~5 ms delay.
                if current[0] == 0x02 and seen_suspend_branch and off_ms and not stretched:
                    stretched = True
                    page[DELAY_HI] = min(off_ms, 0xFFFF) >> 8
                    page[DELAY_LO] = min(off_ms, 0xFFFF) & 0xFF
                    print(f"          rails off: delay set to {off_ms} ticks", flush=True)
            # 0x0A has no timeout; GPF4 only drops after the host retrains eDP.
            if (entered_wait is not None and not retrained and retrain
                    and time.monotonic() - entered_wait > 0.5):
                retrained = True
                retrain_edp()
            if current[0] not in IDLE_STATES:
                seen_init = True
            elif seen_init:
                break
            time.sleep(0.002)
        else:
            raise CycleError("timed out waiting for the EC to return to idle")
        if not seen_init:
            raise CycleError("EC never left idle; the command was not acted on")
    finally:
        if full_rails:
            # 0xCB set bit 4 (power-cycle request); only state 0x1D clears it.
            page[FLAGS] = page[FLAGS] & ~FLAG_CYCLE_REQUEST & 0xFF
    elapsed = time.monotonic() - start
    if full_rails and not seen_suspend_branch:
        print("note: the EC did not take the suspend branch (0x1E)", file=sys.stderr)
    print(f"done in {elapsed:.2f}s  flags=0x{page[FLAGS]:02x}")
    return {"seconds": round(elapsed, 2), "suspend_branch": seen_suspend_branch,
            "off_ms": off_ms if stretched else None}


def ask_label():
    while True:
        answer = input("panel now? [Enter]=ok  c=cross-feed  s=static  q=stop: ").strip().lower()
        if answer in LABELS:
            return LABELS[answer]


def ask_initial_label():
    while True:
        answer = input("panel before cycling? c=cross-feed  s=static  [Enter]=ok: ").strip().lower()
        if answer in ("", "c", "s"):
            return LABELS[answer]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--timeout", type=float, default=15.0,
                        help="seconds to wait for the EC to return to idle (default 15)")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--full-rails", action="store_true",
                        help="EXPERIMENTAL, writes EC RAM: take the suspend branch (0x1E), "
                             "which also drops rail GPA5")
    parser.add_argument("--off-ms", type=int, default=0,
                        help="with --full-rails: hold both rails off this many EC ticks "
                             "(~1 ms each) instead of ~5")
    parser.add_argument("--repeat", type=int, default=1, metavar="N",
                        help="cycle up to N times, labelling each result; stop when ok")
    parser.add_argument("--alternate", action="store_true",
                        help="with --repeat: alternate plain and full-rails attempts")
    parser.add_argument("--no-retrain", dest="retrain", action="store_false",
                        help="do not restart eDP when the EC waits in state 0x0A "
                             "(Desktop mode / KDE only)")
    arguments = parser.parse_args()

    if os.geteuid() != 0:
        print("Run as root.", file=sys.stderr)
        return 1

    writable = arguments.full_rails or arguments.alternate
    memory = open("/dev/mem", "r+b" if writable else "rb", buffering=0)
    page = mmap.mmap(memory.fileno(), PAGE_SIZE, flags=mmap.MAP_SHARED,
                     prot=mmap.PROT_READ | (mmap.PROT_WRITE if writable else 0),
                     offset=EC_PAGE)
    interactive = arguments.repeat > 1 or arguments.alternate
    log = None
    restart_brightness = False
    try:
        check_idle(page)
        before = ask_initial_label() if interactive else None
        if not arguments.yes and not interactive:
            what = ("Set EC flag 0x0FE0 bit 5 and send DPCY (0xCB) for a full-rail cycle"
                    if arguments.full_rails else "Send DPCY (0xCB) to the EC")
            if input(f"{what} now? [y/N] ").strip().lower() != "y":
                return 0

        restart_brightness = service_active(BRIGHTNESS_SERVICE)
        if restart_brightness:
            subprocess.run(["systemctl", "stop", BRIGHTNESS_SERVICE], check=True)
            time.sleep(0.2)

        if interactive:
            _, uid, home = user_identity()
            directory = os.path.join(home, "decksight-greencast")
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "cycles.jsonl")
            log = open(path, "a")
            os.chown(path, uid, -1)
            session = time.strftime("%Y%m%d-%H%M%S")

        for attempt in range(1, arguments.repeat + 1):
            full = (attempt % 2 == 0) if arguments.alternate else arguments.full_rails
            mode = "full-rails" if full else "plain"
            if interactive:
                print(f"\n=== attempt {attempt}/{arguments.repeat}: {mode} "
                      f"(panel was {before}) ===")
            if restart_brightness and attempt > 1:
                subprocess.run(["systemctl", "stop", BRIGHTNESS_SERVICE], check=True)
                time.sleep(0.2)
            facts = run_cycle(page, full, arguments.off_ms if full else 0,
                              arguments.retrain, arguments.timeout)
            # The panel's DCS init sets a default brightness; let the daemon
            # restore the user's level before the result is judged.
            if restart_brightness:
                subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE], check=False)
                time.sleep(1.0)
            if not interactive:
                return 0
            after = ask_label()
            log.write(json.dumps({"time": time.time(), "session": session, "attempt": attempt,
                                  "mode": mode, "before": before, "after": after or "stopped",
                                  **facts}) + "\n")
            log.flush()
            if after is None or after == "ok":
                break
            before = after
        if log:
            print(f"logged to {log.name}")
        return 0
    except CycleError as error:
        print(error, file=sys.stderr)
        return 2
    finally:
        if restart_brightness:
            subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE], check=False)
        if log:
            log.close()
        page.close()
        memory.close()


if __name__ == "__main__":
    sys.exit(main())
