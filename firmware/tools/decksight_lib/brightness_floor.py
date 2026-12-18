"""`test brightness-floor`: what the panel can do at the bottom, level by level.

Needs Fix v3.6 or E35: they send a raw panel level (DPCD 0x320 = 0x5A00hhll) to
the panel as-is, with no brightness table, so this test reaches every level,
including the ones the slider never sends. It steps DOWN one panel level at a
time, every level from --from (default 0x0040) to --to (default 0x0000, which
turns the panel off), and you say how each one compares with the level above it:

  A           fine: dimmer than the level above, no problems
  D-pad right no dimmer than the level above
  D-pad up    bars or bands across the screen
  D-pad down  flicker
  D-pad left  colour cast (greys turn green, blue, pink...)
  Select      screen off / black
  Y           next picture: test pattern / plain white / mid grey (check all three)
  X           compare: switch to the level above and back
  B           stop (the driver's brightness is put back)

Any answer moves on to the next level down. The result lists the levels that
really got dimmer (the panel's visible steps), the dimmest one that still
worked, and any levels with bars, flicker, a colour cast or a dark screen. Look in
a dim room too, since that's where the bottom gets used.

  sudo python3 firmware/tools/decksight.py test brightness-floor
  sudo python3 firmware/tools/decksight.py test brightness-floor --from 0x0100 --to 0x0040
  sudo python3 firmware/tools/decksight.py test brightness-floor --from 0x0A00   (every level: 2561 answers)

A keyboard works too: Enter or a = fine, s = no dimmer, b = bars, f = flicker,
c = colour cast, o = screen off, y = next picture, x = compare, q = stop
(+ Enter in the terminal).
"""
import argparse
import datetime
import json
import os
import select
import sys
import time

from . import bridge, brightness, brightness_power as bp, brightness_steps as steps, features, refresh as rs  # noqa: F401

ocm_patch = bp.ocm_patch
SW, SH = features.SW, features.SH
TOP_LEVEL = bridge.FIX_V3_OPTIONS["brightness_max"]       # 0x09E8: Fix v3.6's top, for reference
BOTTOM_LEVEL = bridge.FIX_V3_OPTIONS["brightness_min"]    # 0x0005: Fix v3.6's bottom, for reference
HIGHEST = 0x1FFF                                          # 13-bit panel levels
FROM, TO = 0x0040, 0x0000
VIEWS = ("pattern", "white", "grey")
ANSWERS = {"fine": "fine", "same": "no dimmer than the level above", "bars": "bars or bands",
           "flicker": "flicker", "cast": "colour cast", "off": "screen off"}
KEYS = {304: "fine", 28: "fine", 30: "fine", 544: "bars", 103: "bars", 48: "bars",
        545: "flicker", 108: "flicker", 33: "flicker", 546: "cast", 105: "cast", 46: "cast",
        547: "same", 106: "same", 31: "same", 314: "off", 24: "off", 308: "view", 21: "view",
        307: "compare", 45: "compare", 305: "quit", 1: "quit", 16: "quit", 116: "quit"}
HAT = {(rs.ABS_HAT0Y, -1): "bars", (rs.ABS_HAT0Y, 1): "flicker", (rs.ABS_HAT0X, -1): "cast",
       (rs.ABS_HAT0X, 1): "same"}
STDIN_KEYS = {"": "fine", "a": "fine", "s": "same", "b": "bars", "f": "flicker", "c": "cast",
              "o": "off", "y": "view", "x": "compare", "q": "quit"}


def ladder(top, bottom):
    """Every panel level from top down to bottom."""
    return list(range(top, bottom - 1, -1))


def describe(level):
    note = {TOP_LEVEL: "  (FIX V3.6 TOP)", BOTTOM_LEVEL: "  (FIX V3.6 BOTTOM)", 0: "  (PANEL OFF?)"}.get(level, "")
    return f"PANEL LEVEL {level:#06x} ({level} OF 8191){note}"


def result(history):
    """(levels that got dimmer, dimmest level that worked, [(level, problem)])."""
    dimmer, lowest, problems = [], None, []
    for level, answer in history:
        if answer == "fine":
            dimmer.append(level)
        if answer in ("fine", "same"):
            lowest = level
        else:
            problems.append((level, answer))
    return dimmer, lowest, problems


def scene(level, index, total, view, comparing):
    grey = (110, 110, 110)
    if comparing:
        top = f"COMPARING: THE LEVEL ABOVE, {describe(min(level + 1, HIGHEST))}   X = BACK"
    else:
        top = f"LEVEL {index} OF {total}: {describe(level)}"
    keys = "A FINE  RIGHT NO DIMMER  UP BARS  DOWN FLICKER  LEFT COLOUR  SELECT OFF  Y PICTURE  X COMPARE  B STOP"
    text = [("text", top, 2, grey, 30, 12), ("text", f"PICTURE: {view.upper()}", 2, grey, 30, 50),
            ("text", keys, 2, grey, 30, SH - 30)]
    if view == "white":
        return {"background": (255, 255, 255), "items": text}
    if view == "grey":
        return {"background": (128, 128, 128), "items": text}
    return {"background": (0, 0, 0), "items": steps.pattern_items() + text}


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
            elif typ == rs.EV_ABS:
                out.append(HAT.get((code, val)))
    return [k for k in out if k]


def run(a, mc, display, inputs, levels, ladder, history, log):
    index, view, comparing = 0, 0, False

    def show():
        level = ladder[index]
        levels.send(bp.level_value(None, min(level + 1, HIGHEST) if comparing else level))
        display.show(scene(level, index + 1, len(ladder), VIEWS[view], comparing))

    show()
    while index < len(ladder):
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        ready, _, _ = select.select(inputs.watch(), [], [], 0.1)
        for key in read_keys(mc, inputs, ready):
            if key == "quit":
                raise rs.Quit()
            if key == "view":
                view = (view + 1) % len(VIEWS)
            elif key == "compare":
                comparing = not comparing
            else:
                level = ladder[index]
                history.append((level, key))
                log.append({"t": time.time(), "level": level, "answer": key, "view": VIEWS[view]})
                print(f"  {level:#06x} ({level}): {ANSWERS[key]}", flush=True)
                index, comparing = index + 1, False
                if index == len(ladder):
                    return
            show()


def summarise(history, stopped=None):
    lines = [f"{level:#06x} ({level:4}): {ANSWERS[answer]}" for level, answer in history]
    dimmer, lowest, problems = result(history)
    if dimmer:
        lines.append("GOT DIMMER at: " + " ".join(f"{v:#06x}" for v in dimmer)
                     + f"  ({len(dimmer)} visible steps in {len(history)} levels)")
    else:
        lines.append("GOT DIMMER at: none")
    if lowest is None:
        lines.append("RESULT: no level worked without a problem")
    else:
        lines.append(f"RESULT: dimmest working level {lowest:#06x} ({lowest}); dimmest visible step "
                     + (f"{dimmer[-1]:#06x}" if dimmer else "none")
                     + f"; Fix v3.6's bottom is {BOTTOM_LEVEL:#06x}"
                     + (" (stopped early)" if stopped else ""))
    if problems:
        lines.append("PROBLEMS: " + ", ".join(f"{v:#06x} {ANSWERS[x]}" for v, x in problems))
    else:
        lines.append("no bars, flicker, colour cast or dark screen at any level")
    return lines


def level_arg(text):
    value = int(text, 0)
    if not 0 <= value <= HIGHEST:
        raise argparse.ArgumentTypeError(f"0x0000-{HIGHEST:#06x}")
    return value


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-floor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="top", type=level_arg, default=FROM, metavar="LEVEL",
                    help=f"first (brightest) panel level (default {FROM:#06x})")
    ap.add_argument("--to", dest="bottom", type=level_arg, default=TO, metavar="LEVEL",
                    help=f"last (dimmest) panel level (default {TO:#06x}); every level between is tested")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if a.top < a.bottom:
        ap.error("--from must be the brighter level (>= --to)")
    return a


def check_firmware(aux):
    name = bp.check_firmware(aux)
    if not bp.raw:
        raise SystemExit(f"this test sends raw panel levels: it needs Fix v3.6 or E35; the bridge runs {name}")
    return name


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-brightness-floor",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    started, history, log, firmware, stopped = time.time(), [], [], None, None
    try:
        firmware = check_firmware(aux)
        print(f"firmware: {firmware}; every panel level from {a.top:#06x} down to {a.bottom:#06x} "
              f"({a.top - a.bottom + 1} levels)")
        _, stopped = bp.console_phase(
            a, mc, aux, features.Backlight(), repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, levels, ladder(a.top, a.bottom), history, log),
            title="DeckSight brightness floor (A fine, right no dimmer, D-pad problem, Select off, Y picture, X compare, B stop)")
    finally:
        aux.close()
    lines = summarise(history, stopped) if history else ["RESULT: no answers"]
    if stopped and stopped != "stopped by you":
        lines.append(f"stopped: {stopped}")
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "stopped": stopped, "from": a.top, "to": a.bottom}
    folder, log_path, summary_path = rs.output_paths("-brightness-floor")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
