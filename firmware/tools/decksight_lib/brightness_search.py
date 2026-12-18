"""`test brightness-search`: find the panel level where the brightness stops rising.

Needs Fix v3.6 or E35 (built with --brightness-raw), so this test can send any
panel level (0-8191) as-is.

E32-E34 found the panel flat from 0x0A00 up and dimmer at 0x0900, so the top is
somewhere in between. You don't need a meter: the screen PULSES by itself,
switching about once a second between the level being tried and full brightness
(0x0C00, well above the top). Your eye can't judge a brightness on its own, but it
sees a change easily:

  - the screen pulses (gets dimmer and brighter): press X, this level is too low
  - the screen stays steady: press A, this level is already at the top

The range halves after each answer and the test stops when it is RESOLUTION
levels wide (default 8). The first try (0x0900) should pulse clearly: it is about
15% dimmer. If you can't see it pulse, the eye test won't work; stop and say so.
The second (0x0A00) should be steady. A light meter (phone app) held on the
middle of the screen works too: its reading jumps when the screen pulses.

--floor does the same at the bottom: it pulses against the darkest level
(0x0001) and finds the highest level that still looks like it, i.e. where the
panel stops getting dimmer. There, steady (A) means "as dark as the minimum".

  sudo python3 firmware/tools/decksight.py test brightness-search
  sudo python3 firmware/tools/decksight.py test brightness-search --floor
  sudo python3 firmware/tools/decksight.py test brightness-search --window 10   # a white box on 10% of the screen
  sudo python3 firmware/tools/decksight.py test brightness-search --low 0x0900 --high 0x0A00 --resolution 4

Keys: A steady, X pulsing, Y pause / resume the pulsing (holds the try level),
B / Esc / Q / power stop (the driver's brightness is put back). A keyboard works
too: a, x, y, q (+ Enter in the terminal).
"""
import argparse
import datetime
import json
import math
import os
import select
import sys
import time

from . import brightness, brightness_power as bp, features, refresh as rs  # noqa: F401

ocm_patch = bp.ocm_patch
SW, SH = features.SW, features.SH
REFERENCE = 0x0C00              # measured flat (E34): full brightness
FLOOR_REFERENCE = 0x0001        # --floor: the darkest level the panel takes (0 = off)
DBV_FULL = ocm_patch.DBV_PANEL_MAX
BLINK = 1.0                     # seconds at each level while pulsing
KEYS = {304: "same", 30: "same", 307: "dimmer", 45: "dimmer", 308: "compare", 21: "compare",
        305: "quit", 1: "quit", 16: "quit", 116: "quit"}
STDIN_KEYS = {"a": "same", "x": "dimmer", "y": "compare", "q": "quit"}


def raw_value(level):
    """The DPCD 0x320 value that makes E35 send `level` as-is."""
    if not 0 < level <= DBV_FULL:
        raise ValueError(f"panel level {level:#06x} is outside 1-{DBV_FULL:#06x}")
    return ocm_patch.RAW_MARK << 24 | level


class Search:
    """Binary search for the first level that looks as bright as the reference.
    Checks the two ends first. answer(True) = steady (same as the reference)."""

    def __init__(self, low, high, resolution, floor=False):
        if not low < high:
            raise ValueError("--low must be below --high")
        self.low, self.high, self.resolution, self.floor = low, high, resolution, floor
        # floor: the reference is the bottom, so only the top end can be checked (it must pulse)
        self.checks = ["high"] if floor else ["low", "high"]
        self.history = []               # (level, "same" / "dimmer")
        self.problem = None

    def done(self):
        return self.problem is not None or (not self.checks and self.high - self.low <= self.resolution)

    def level(self):
        if self.checks:
            return self.low if self.checks[0] == "low" else self.high
        return (self.low + self.high) // 2

    def answer(self, same):
        level = self.level()
        self.history.append((level, "same" if same else "dimmer"))
        if self.checks:
            check = self.checks.pop(0)
            if self.floor:
                if same:
                    self.problem = (f"{level:#06x} didn't pulse against {FLOOR_REFERENCE:#06x}: the panel doesn't "
                                    "get darker below it, or the difference is too small to see")
                return
            if check == "low" and same:
                self.problem = (f"{level:#06x} didn't pulse against full brightness: the top is at or below it, or the "
                                "difference is too small to see (try a light meter)")
            elif check == "high" and not same:
                self.problem = f"{level:#06x} pulsed against full brightness: the top is above it"
            return
        if same == self.floor:      # top: steady moves the top down; floor: steady moves the plateau up
            self.low = level
        else:
            self.high = level

    def result(self):
        if self.problem:
            return self.problem
        if self.floor:
            return (f"the panel stops getting dimmer at or above {self.low:#06x} and below {self.high:#06x} "
                    f"({self.low}-{self.high}); use {self.low:#06x} as the bottom")
        return (f"the panel stops getting brighter above {self.low:#06x} and at or below {self.high:#06x} "
                f"({self.low}-{self.high}); use {self.high:#06x} as the top")


def scene(search, paused, white_window, step):
    """The same text whichever level is showing: only the brightness changes."""
    grey = (110, 110, 110)
    level = search.level()
    checks = ({"high": "CHECK: SHOULD PULSE"} if search.floor else
              {"low": "CHECK 1: SHOULD PULSE", "high": "CHECK 2: SHOULD BE STEADY"})
    what = checks.get(search.checks[0] if search.checks else None, f"TRY {step}")
    against = f"THE DARKEST LEVEL {FLOOR_REFERENCE:#06x}" if search.floor else "FULL BRIGHTNESS"
    top = f"{what}: LEVEL {level:#06x} AGAINST {against}" + ("   (PAUSED: Y TO PULSE AGAIN)" if paused else "")
    info = (f"RANGE {search.low:#06x}-{search.high:#06x} ({search.high - search.low} LEVELS)   "
            f"STOPS AT {search.resolution}")
    keys = ("X PULSES (BRIGHTER)   A STEADY (SAME)   Y PAUSE   B STOP" if search.floor else
            "X PULSES (DIMMER)   A STEADY (SAME)   Y PAUSE   B STOP")
    if white_window:
        side = math.sqrt(white_window / 100)
        w, h = round(SW * side), round(SH * side)
        return {"background": (0, 0, 0),
                "items": [("rect", (SW - w) // 2, (SH - h) // 2, w, h, (255, 255, 255)),
                          ("text", top, 3, grey, 30, 12), ("text", info, 2, grey, 30, 50),
                          ("text", keys, 2, grey, 30, SH - 30)]}
    return {"background": (255, 255, 255),
            "items": [("text", top, 3, grey, 30, 12), ("text", info, 2, grey, 30, 50),
                      ("text", keys, 2, grey, 30, SH - 30)]}


def read_keys(mc, inputs, ready):
    out = []
    for fd in ready:
        if fd == sys.stdin.fileno():
            out.append(STDIN_KEYS.get(sys.stdin.readline().strip().lower()))
            continue
        if fd not in inputs.fds:
            continue
        data = mc.read_events(inputs.fds, fd)
        for off in range(0, len(data) - mc.EVENT.size + 1, mc.EVENT.size):
            _, _, typ, code, val = mc.EVENT.unpack_from(data, off)
            if typ == rs.EV_KEY and val == 1:
                out.append(KEYS.get(code))
    return [k for k in out if k]


def run(a, mc, display, inputs, levels, search, log):
    """Pulse between the try level and REFERENCE every a.blink seconds until answered."""
    step, paused, on_reference = 1, False, False
    next_switch = time.monotonic() + a.blink

    def show():
        nonlocal on_reference, next_switch
        on_reference = False
        levels.send(raw_value(search.level()))
        display.show(scene(search, paused, a.window, step))
        next_switch = time.monotonic() + a.blink
        print(f"  try {search.level():#06x}", flush=True)

    show()
    while not search.done():
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        if not paused and time.monotonic() >= next_switch:
            on_reference = not on_reference
            reference = FLOOR_REFERENCE if search.floor else REFERENCE
            levels.send(raw_value(reference if on_reference else search.level()))
            next_switch += a.blink
        ready, _, _ = select.select(inputs.watch(), [], [], 0.05)
        for key in read_keys(mc, inputs, ready):
            if key == "quit":
                raise rs.Quit()
            if key == "compare":
                paused = not paused
            elif key in ("same", "dimmer"):
                level = search.level()
                search.answer(key == "same")
                log.append({"t": time.time(), "level": level, "answer": key})
                print(f"  {level:#06x}: {'steady' if key == 'same' else 'pulses'}", flush=True)
                if search.done():
                    break
                if not search.checks:
                    step += 1
            show()
    return search.result()


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-search", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    level = lambda t: int(t, 0)
    ap.add_argument("--floor", action="store_true",
                    help="find the bottom instead: where the panel stops getting dimmer (against 0x0001)")
    ap.add_argument("--low", type=level, help="known dimmer level (default 0x0900; --floor: 0x0001)")
    ap.add_argument("--high", type=level, help="known full-brightness level (default 0x0A00; --floor: 0x0280)")
    ap.add_argument("--resolution", type=int, help="stop when the range is this many levels (default 8; --floor: 1)")
    ap.add_argument("--blink", type=float, default=BLINK, metavar="S",
                    help=f"seconds at each level while pulsing (default {BLINK:g})")
    ap.add_argument("--window", type=int, default=0, metavar="PERCENT",
                    help="a white box over PERCENT%% of the screen instead of full white")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    defaults = ((FLOOR_REFERENCE, ocm_patch.DBV_MIN, 1) if a.floor else
                (ocm_patch.DBV_MAX, ocm_patch.DBV_PANEL_CAP, 8))
    a.low, a.high, a.resolution = (v if v is not None else d for v, d in zip((a.low, a.high, a.resolution), defaults))
    if a.floor and not FLOOR_REFERENCE <= a.low < a.high <= ocm_patch.DBV_MAX:
        ap.error(f"--floor: need {FLOOR_REFERENCE:#06x} <= --low < --high <= {ocm_patch.DBV_MAX:#06x}")
    if not a.floor and not ocm_patch.DBV_MIN <= a.low < a.high < REFERENCE:
        ap.error(f"need {ocm_patch.DBV_MIN:#06x} <= --low < --high < {REFERENCE:#06x}")
    if not 1 <= a.resolution <= 128:
        ap.error("--resolution: 1-128 levels")
    if a.window and not 1 <= a.window <= 100:
        ap.error("--window: 1-100 (% of the screen)")
    if not 0.3 <= a.blink <= 5:
        ap.error("--blink: 0.3-5 seconds")
    return a


def check_firmware(aux):
    from . import version as decksight_version
    name = decksight_version.parse_name(aux.read(decksight_version.NAME_DPCD, decksight_version.NAME_SIZE))
    if name not in bp.RAW_NAMES:
        raise SystemExit(f"this test needs Fix v3.6 or E35 (raw panel levels); the bridge runs "
                         f"{name or 'unnamed firmware'}. Other firmware ignores raw levels.")
    return name


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-brightness-search",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    started, log, firmware = time.time(), [], None
    search = Search(a.low, a.high, a.resolution, a.floor)
    try:
        firmware = check_firmware(aux)
        print(f"firmware: {firmware}; searching {a.low:#06x}-{a.high:#06x}, reference "
              f"{FLOOR_REFERENCE if a.floor else REFERENCE:#06x}. "
              "The screen pulses: X if you see it pulse, A if it stays steady.")
        result, stopped = bp.console_phase(
            a, mc, aux, features.Backlight(), repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, levels, search, log),
            title="DeckSight brightness search (X pulses, A steady, Y pause, B stop)")
    finally:
        aux.close()
    lines = [f"{level:#06x}: {'steady (same)' if answer == 'same' else 'pulses'}"
             for level, answer in search.history]
    lines.append("RESULT: " + (search.result() if search.done() else
                               f"not finished: the top is above {search.low:#06x} and at or below {search.high:#06x}"))
    if stopped and stopped != "stopped by you":
        lines.append(f"stopped: {stopped}")
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "stopped": stopped, "window": a.window, "low": a.low, "high": a.high,
            "resolution": a.resolution, "floor": a.floor,
            "reference": FLOOR_REFERENCE if a.floor else REFERENCE}
    folder, log_path, summary_path = rs.output_paths("-brightness-floor-search" if a.floor else "-brightness-search")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
