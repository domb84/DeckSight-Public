"""`test brightness-floor`: how low can the slider's bottom go?

Needs Fix v3.6 or E35 (raw panel levels). The slider's bottom has always been
panel level 0x0280 (640 of 8191), copied from the old decksight-brightnessctrl
service and never tested lower. This test steps DOWN from 0x0280, one level at a
time, and you say what each one looks like:

  A           fine
  D-pad up    bars or bands across the screen
  D-pad down  flicker
  D-pad left  colour cast (greys turn green, blue, pink...)
  D-pad right too dark to use
  Y           next picture: test pattern / plain white / mid grey (check all three)
  X           compare: switch to 0x0280 and back
  B           stop (the driver's brightness is put back)

Any answer moves on to the next level down. The result is the lowest level in an
unbroken run of "fine" answers from 0x0280: the candidate for a new bottom. Look
in a dim room too, since that's where the bottom level gets used.

  sudo python3 firmware/tools/decksight.py test brightness-floor
  sudo python3 firmware/tools/decksight.py test brightness-floor --levels 0x280 0x200 0x180 0x100 0x80 0x40

A keyboard works too: Enter or a = fine, b = bars, f = flicker, c = colour cast,
d = too dark, y = next picture, x = compare, q = stop (+ Enter in the terminal).
"""
import argparse
import datetime
import json
import os
import select
import sys
import time

from . import brightness, brightness_power as bp, brightness_steps as steps, features, refresh as rs  # noqa: F401

ocm_patch = bp.ocm_patch
SW, SH = features.SW, features.SH
TOP = ocm_patch.DBV_MIN                 # 0x0280: today's bottom, where the walk starts
LADDER = (0x0280, 0x0240, 0x0200, 0x01C0, 0x0180, 0x0140, 0x0100, 0x00C0, 0x0080, 0x0060, 0x0040,
          0x0020, 0x0010, 0x0008, 0x0001)
VIEWS = ("pattern", "white", "grey")
ANSWERS = {"fine": "fine", "bars": "bars or bands", "flicker": "flicker", "cast": "colour cast",
           "dark": "too dark to use"}
KEYS = {304: "fine", 28: "fine", 30: "fine", 544: "bars", 103: "bars", 48: "bars",
        545: "flicker", 108: "flicker", 33: "flicker", 546: "cast", 105: "cast", 46: "cast",
        547: "dark", 106: "dark", 32: "dark", 308: "view", 21: "view", 307: "compare", 45: "compare",
        305: "quit", 1: "quit", 16: "quit", 116: "quit"}
HAT = {(rs.ABS_HAT0Y, -1): "bars", (rs.ABS_HAT0Y, 1): "flicker", (rs.ABS_HAT0X, -1): "cast",
       (rs.ABS_HAT0X, 1): "dark"}
STDIN_KEYS = {"": "fine", "a": "fine", "b": "bars", "f": "flicker", "c": "cast", "d": "dark",
              "y": "view", "x": "compare", "q": "quit"}


def floor(history):
    """The lowest level of the unbroken run of "fine" from the first level, or None."""
    best = None
    for level, answer in history:
        if answer != "fine":
            break
        best = level
    return best


def scene(level, index, total, view, comparing):
    grey = (110, 110, 110)
    if comparing:
        top = f"COMPARING WITH TODAY'S BOTTOM {TOP:#06x}   X = BACK TO LEVEL {index}"
        level = TOP
    else:
        top = f"LEVEL {index} OF {total}: {steps.describe_level(level)}"
    keys = "A FINE  UP BARS  DOWN FLICKER  LEFT COLOUR  RIGHT TOO DARK  Y PICTURE  X COMPARE  B STOP"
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
        level = TOP if comparing else ladder[index]
        levels.send(bp.level_value(None, level))
        display.show(scene(ladder[index], index + 1, len(ladder), VIEWS[view], comparing))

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
                print(f"  {level:#06x}: {ANSWERS[key]}", flush=True)
                index, comparing = index + 1, False
                if index == len(ladder):
                    return
            show()


def summarise(history, stopped=None):
    lines = [f"{level:#06x} ({level}): {ANSWERS[answer]}" for level, answer in history]
    best = floor(history)
    if best is None:
        lines.append("RESULT: the first level wasn't fine: keep today's bottom")
    elif best == history[-1][0] and stopped:
        lines.append(f"RESULT: fine down to {best:#06x} so far (stopped before a problem)")
    else:
        lines.append(f"RESULT: fine down to {best:#06x} ({best}); candidate bottom level")
    return lines


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-floor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--levels", type=lambda t: int(t, 0), nargs="+", default=list(LADDER), metavar="LEVEL",
                    help="panel levels to step through, top first (default 0x0280 down to 0x0001)")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if not all(1 <= v <= TOP for v in a.levels):
        ap.error(f"--levels: 0x0001-{TOP:#06x} (a level of 0 turns the screen off)")
    if a.levels != sorted(a.levels, reverse=True) or len(set(a.levels)) != len(a.levels):
        ap.error("--levels: highest first, each once")
    return a


def check_firmware(aux):
    name = bp.check_firmware(aux)
    if name not in bp.RAW_NAMES:
        raise SystemExit(f"this test needs Fix v3.6 or E35 (raw panel levels); the bridge runs {name}")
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
        print(f"firmware: {firmware}; {len(a.levels)} levels from {a.levels[0]:#06x} down to {a.levels[-1]:#06x}")
        _, stopped = bp.console_phase(
            a, mc, aux, features.Backlight(), repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, levels, a.levels, history, log),
            title="DeckSight brightness floor (A fine, D-pad problem, Y picture, X compare, B stop)")
    finally:
        aux.close()
    lines = summarise(history, stopped) if history else ["RESULT: no answers"]
    if stopped and stopped != "stopped by you":
        lines.append(f"stopped: {stopped}")
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "stopped": stopped, "levels": a.levels}
    folder, log_path, summary_path = rs.output_paths("-brightness-floor")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
