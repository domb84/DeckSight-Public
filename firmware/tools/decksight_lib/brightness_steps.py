"""`test brightness-steps`: step through the brightness by eye on a test pattern.

Needs Fix v3.6, E35 (raw panel levels) or E32-E34. Shows colour bars, a grey wedge and colour ramps, and
steps the panel brightness from the slider's bottom to the panel's maximum,
with no black screens in between:

  slider 5% ... slider 100% (= 0x0900, today's top; sent by the driver as usual)
  0x0A00 ... 0x0DBB ... 0x0FFF ... 0x1FFF (E33's test levels; the panel's brightness is 13-bit)
  r03's bytes 99 19 = 0x1919 (last: compare it with 0x0900 and the top)

The screen shows each step's panel level out of 8191, an estimated brightness
(the panel vendor's tuning, not measured on DeckSight) and, on battery, the
whole Deck's power.

  sudo python3 firmware/tools/decksight.py test brightness-steps
  sudo python3 firmware/tools/decksight.py test brightness-steps --auto 4   # step up every 4 s
  sudo python3 firmware/tools/decksight.py test brightness-steps --white     # full white, for a light meter
  sudo python3 firmware/tools/decksight.py test brightness-steps --window    # white box on 25% of the screen
  sudo python3 firmware/tools/decksight.py test brightness-steps --window 5  # a smaller box: 5% of the screen

--white fills the screen with white (255, 255, 255) and keeps the text small at
the top and bottom edges: hold the meter against the middle of the screen, in
the same place for every step, and note its reading at each step.

The colour is the panel's own white: this test draws straight to the screen, so
KDE's Night Light and colour temperature don't apply (turn Night Light off
anyway, so nothing is left over from the desktop).

Keys:
  D-pad up / right (or arrow keys, +): brighter      D-pad down / left (-): dimmer
  X: compare - switch between this step and today's top (0x0900); X again to go back
  Y (E33 only): next panel setting (53h brightness control, 55h current limit) - the
     screen blinks off and on so the panel wakes with it; the brightness step stays.
     Fix v3.3 / E32 always send 53 61.
  B / Esc / Q / power: stop (the driver's brightness is put back)
"""
import argparse
import datetime
import json
import math
import os
import select
import sys
import time

from . import brightness, brightness_power as bp, features, picture_test, refresh as rs  # noqa: F401

ocm_patch = bp.ocm_patch
SW, SH = features.SW, features.SH
SLIDER_PERCENTS = (5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
LADDER = (0x0A00, 0x0B00, 0x0C00, 0x0D00, ocm_patch.DBV_VENDOR_MAX, 0x0E00, 0x0F00, 0x0FFF,
          0x1200, 0x1400, 0x1600, 0x1800, 0x1C00, ocm_patch.DBV_PANEL_MAX)
DBV_FULL = ocm_patch.DBV_PANEL_MAX        # 13-bit brightness (ICNA3512 datasheet, 51h)
TODAY_MAX = 0x0900
# The panel vendor's tuning targets for this driver chip (PANEL-REFERENCE.md section 6): level -> nits
VENDOR_POINTS = ((0x0001, 2.3), (0x01DF, 11.5), (0x0516, 104), (0x0A05, 461), (0x0DBB, 923), (0x0FFF, 1153))
POWER_EVERY = 1.0               # seconds between power readings / screen refreshes
OFF_SECONDS, WAKE_SETTLE = 1.0, 2.5
# 53h WRCTRL (ICNA3512 datasheet): bits 7-6 HBMMODE (0 normal, 1 HBM3, 2 HBM2, 3 HBM1 area),
# 5 BCTL, 3 dimming, 2 DC mode, 0 HBMEN. 55h = ACL (automatic current limit; 00 = off, the
# MIPI DCS "off" value). Each entry: (writes sent after the wake's own 53 61, label). The first
# sends nothing extra: what every wake sends anyway.
WRCTRL_SETTINGS = (((), "53 61 now: HBM3 area, HBM on"),
                   (((0, 0x53, (0x60,)),), "53 60 HBM3 area, HBM off"),
                   (((0, 0x53, (0x21,)),), "53 21 normal area, HBM on"),
                   (((0, 0x53, (0x20,)),), "53 20 normal area, HBM off"),
                   (((0, 0x53, (0xA1,)),), "53 A1 HBM2 area, HBM on"),
                   (((0, 0x53, (0xE1,)),), "53 E1 HBM1 area, HBM on"),
                   (((0, 0x53, (0xE0,)),), "53 E0 HBM1 area, HBM off: AYN / Linux"),
                   (((0, 0x53, (0x2C,)),), "53 2C r01 BIOS: dimming + DC, HBM off"),
                   (((0, 0x55, (0x00,)),), "55 00 ACL off (53 61)"),
                   (((0, 0x53, (0xE0,)), (0, 0x55, (0x00,))), "53 E0 + 55 00 ACL off"))

KEYS = {103: "up", 544: "up", 106: "up", 547: "up", 13: "up", 78: "up",          # up/right, = and keypad +
        108: "down", 545: "down", 105: "down", 546: "down", 12: "down", 74: "down",
        307: "compare", 45: "compare", 308: "wrctrl", 21: "wrctrl",
        305: "quit", 1: "quit", 16: "quit", 116: "quit"}
HAT = {(rs.ABS_HAT0Y, -1): "up", (rs.ABS_HAT0X, 1): "up", (rs.ABS_HAT0Y, 1): "down", (rs.ABS_HAT0X, -1): "down"}
STDIN_KEYS = {"+": "up", "": "up", "-": "down", "x": "compare", "y": "wrctrl", "q": "quit"}


def estimated_nits(level):
    """Log interpolation between the vendor's tuning points; None outside 1-4095."""
    for (a, na), (b, nb) in zip(VENDOR_POINTS, VENDOR_POINTS[1:]):
        if a <= level <= b:
            return math.exp(math.log(na) + (math.log(nb) - math.log(na)) * (level - a) / (b - a))
    return None


def test_entry(level):
    """The first table entry of a test level (to reach it through DPCD 0x320)."""
    for entry, value, _ in ocm_patch.TEST_LEVELS:
        if value == level:
            return entry
    raise KeyError(f"{level:#06x} isn't one of E32's test levels")


def make_steps(maximum):
    """[{label, kind, value, level}] bottom to top. kind 'slider': value = sysfs
    brightness (the driver sends it); kind 'test': value = DPCD 0x320 millinits."""
    table = ocm_patch.brightness_table()
    steps = []
    for percent in SLIDER_PERCENTS:
        value = max(1, round(percent / 100 * maximum))
        level = table[min(value, ocm_patch.MAX_NITS * 1000) >> 9]   # sysfs value = millinits (driver, measured)
        label = f"slider {percent}%" + ("  (today's top)" if percent == 100 else "")
        steps.append({"label": label, "kind": "slider", "value": value, "level": level})
    for level in LADDER:
        name = {ocm_patch.DBV_VENDOR_MAX: "  (vendor normal maximum)", 0x0FFF: "  (r01/r02)",
                ocm_patch.DBV_PANEL_MAX: "  (panel maximum)"}.get(level, "")
        steps.append({"label": f"{level:#06x}{name}", "kind": "test",
                      "value": bp.level_value(test_entry(level), level), "level": level})
    steps.append({"label": "r03 bytes 99 19 (= 0x1919)", "kind": "test",
                  "value": bp.level_value(test_entry(ocm_patch.R03_LEVEL), ocm_patch.R03_LEVEL),
                  "level": ocm_patch.R03_LEVEL})
    return steps


def describe_level(level):
    if level > DBV_FULL:
        level &= DBV_FULL                      # the top three bits of the high byte are ignored
    nits = estimated_nits(level)
    return (f"PANEL LEVEL {level:#06x} = {level} OF {DBV_FULL} ({level / DBV_FULL * 100:.0f}%)"
            + (f"   ~{nits:.0f} NITS (ESTIMATE)" if nits else ""))


def pattern_items():
    items = []
    bars = ((255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
            (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0))
    w = SW // len(bars)
    for i, rgb in enumerate(bars):
        items.append(("rect", i * w, 150, w, 260, rgb))
    steps = 16
    w = SW // steps
    for i in range(steps):
        v = round(i * 255 / (steps - 1))
        items.append(("rect", i * w, 420, w, 120, (v, v, v)))
    for y, end in ((550, (255, 255, 255)), (650, (255, 0, 0)), (730, (0, 255, 0)), (810, (0, 0, 255))):
        h = 90 if y == 550 else 70
        items += [("rect", x, y, rw, h, rgb) for x, rw, rgb in picture_test.ramp_runs(SW, (0, 0, 0), end)]
    patches = (255, 192, 128, 64, 32, 16, 8, 4)
    w = SW // len(patches)
    for i, v in enumerate(patches):
        items.append(("rect", i * w, 890, w - 6, 110, (v, v, v)))
    return items


def scene(step, index, total, comparing, watts, pattern, white=False, wrctrl=None, window=False):
    if comparing:
        top = f"COMPARING WITH TODAY'S TOP 0x0900   X = BACK TO STEP {index}"
        level = TODAY_MAX
    else:
        top = f"STEP {index} OF {total}: {step['label'].upper()}"
        level = step["level"]
    power = f"DECK {watts:.1f} W" if watts is not None else "NO POWER READING (CHARGER IN)"
    if window:                    # a centred white box over `window` % of the screen (same shape as the screen)
        grey = (110, 110, 110)
        side = math.sqrt(window / 100)
        w, h = round(SW * side), round(SH * side)
        return {"background": (0, 0, 0),
                "items": [("rect", (SW - w) // 2, (SH - h) // 2, w, h, (255, 255, 255)),
                          ("text", top, 3, grey, 30, 12),
                          ("text", f"{describe_level(level)}   {power}", 2, grey, 30, 50),
                          *([("text", wrctrl, 2, grey, 30, 75)] if wrctrl else []),
                          ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   Y 53H   B STOP",
                           2, grey, 30, SH - 30)]}
    if white:
        grey = (110, 110, 110)
        return {"background": (255, 255, 255),
                "items": [("text", top, 3, grey, 30, 12),
                          ("text", f"{describe_level(level)}   {power}", 2, grey, 30, 50),
                          *([("text", wrctrl, 2, grey, 30, 75)] if wrctrl else []),
                          ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   Y 53H (E33)   B STOP",
                           2, grey, 30, SH - 30)]}
    return {"background": (0, 0, 0),
            "items": [("text", top, 4, (255, 255, 255), 30, 18),
                      ("text", f"{describe_level(level)}   {power}", 3, (255, 210, 80), 30, 70),
                      *([("text", wrctrl, 3, (120, 220, 255), 30, 112)] if wrctrl else []),
                      *pattern,
                      ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   B STOP",
                       3, (255, 210, 80), 30, SH - 55)]}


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


class Stepper:
    def __init__(self, backlight, levels):
        self.backlight, self.levels = backlight, levels

    def apply(self, step):
        if step["kind"] == "slider":
            v = step["value"]               # the driver only writes on a change: nudge it first
            self.backlight.set(v - 1 if v > 1 else v + 1)
            time.sleep(0.05)
            self.backlight.set(v)
        else:
            self.levels.send(step["value"])

    def apply_today_max(self):
        self.levels.send(bp.level_value(test_entry(TODAY_MAX), TODAY_MAX))


class Wrctrl:
    """E33: the 53h value every wake sends after its own 53 61 (panel writes, host list)."""

    def __init__(self, writer, display, mc):
        self.writer, self.display, self.mc = writer, display, mc
        self.index, self.sent = 0, None

    def short(self):
        """What the wake sends, e.g. '53 61' or '53 E0 55 00' (the wake's own 53 61 comes first)."""
        writes = WRCTRL_SETTINGS[self.index][0]
        return " ".join(f"{c:02X} {p[0]:02X}" for _, c, p in writes) if writes else "53 61"

    def label(self):
        note = "" if self.sent is not False else "  NOT SENT"
        return WRCTRL_SETTINGS[self.index][1].upper() + note

    def select(self, index):
        from . import panel_write
        self.index = index % len(WRCTRL_SETTINGS)
        before = panel_write.sent_count(self.writer)
        panel_write.send_list(self.writer, list(WRCTRL_SETTINGS[self.index][0]))
        self.blink()
        self.sent = None if self.index == 0 else (panel_write.sent_count(self.writer) - before) % 256 > 0

    def blink(self):
        """Screen off and on: the panel sleeps and wakes, sending the selection."""
        import ctypes
        d, mc = self.display, self.mc
        mc.drm.drmModeSetCrtc(d.fd, d.crtc, 0, 0, 0, None, 0, None)
        time.sleep(OFF_SECONDS)
        mode = mc.make_mode(60)
        if mc.drm.drmModeSetCrtc(d.fd, d.crtc, d.screen.bufs[d.screen.front]["fb"], 0, 0,
                                 ctypes.byref(ctypes.c_uint32(d.conn_id)), 1, ctypes.byref(mode)):
            raise OSError(ctypes.get_errno(), "the kernel refused 60 Hz")
        time.sleep(WAKE_SETTLE)


def run(a, mc, display, inputs, stepper, steps, log, writer=None):
    wr = Wrctrl(writer, display, mc) if writer else None
    try:
        _run(a, mc, display, inputs, stepper, steps, log, wr)
    finally:
        if wr and wr.index:
            try:
                wr.select(0)                  # plain 53 61 again: nothing else selected at later wakes
            except OSError as error:
                print(f"couldn't put 53 61 back ({error}): turn the screen off and on")


def _run(a, mc, display, inputs, stepper, steps, log, wr):
    pattern = [] if a.white or a.window else pattern_items()

    def label():
        return ("compare 0x0900" if comparing else steps[index]["label"]) + (
            f" @{wr.short()}" if wr else "")

    def show():
        display.show(scene(steps[index], index + 1, len(steps), comparing, watts, pattern, a.white and not a.window,
                           wr.label() if wr else None, a.window))
    index, comparing = 0, False
    stepper.apply(steps[index])
    shown = last_auto = time.time()
    watts = bp.battery_watts()
    show()
    log.append({"t": time.time(), "step": label(), "level": steps[index]["level"], "watts": watts})
    inputs.flush()
    while True:
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        ready, _, _ = select.select(inputs.watch(), [], [], 0.1)
        keys = read_keys(mc, inputs, ready)
        if a.auto and not comparing and index < len(steps) - 1 and time.time() - last_auto >= a.auto:
            keys.append("up")
        changed = False
        for key in keys:
            if key == "quit":
                raise rs.Quit()
            if key == "wrctrl" and wr:
                display.show(scene(steps[index], index + 1, len(steps), comparing, watts, pattern, a.white and not a.window,
                                   "CHANGING 53...", a.window))
                wr.select(wr.index + 1)
                stepper.apply_today_max() if comparing else stepper.apply(steps[index])   # re-send the level
                changed = True
            elif key == "compare":
                comparing = not comparing
                stepper.apply_today_max() if comparing else stepper.apply(steps[index])
                changed = True
            elif key in ("up", "down") and not comparing:
                new = max(0, min(len(steps) - 1, index + (1 if key == "up" else -1)))
                if new != index:
                    index = new
                    stepper.apply(steps[index])
                    last_auto = time.time()
                    changed = True
        if changed or time.time() - shown >= POWER_EVERY:
            watts = bp.battery_watts()
            show()
            shown = time.time()
            log.append({"t": shown, "step": label(),
                        "level": TODAY_MAX if comparing else steps[index]["level"], "watts": watts})
            if changed:
                print(f"  {label()}" + ("  (53 NOT SENT)" if wr and wr.sent is False else ""), flush=True)


def summarise(log):
    """Per step: seconds shown and median power over its readings after the first 3 s."""
    rows, current = {}, None
    for i, entry in enumerate(log):
        if entry["step"] != (current or {}).get("step"):
            current = {"step": entry["step"], "level": entry["level"], "start": entry["t"]}
        end = log[i + 1]["t"] if i + 1 < len(log) else entry["t"]
        row = rows.setdefault(entry["step"], {"level": entry["level"], "seconds": 0.0, "watts": []})
        row["seconds"] += end - entry["t"]
        if entry["watts"] is not None and entry["t"] - current["start"] >= 3:
            row["watts"].append(entry["watts"])
    lines = [f"{'step':<46}{'level':>8}{'shown s':>9}{'Deck W (median)':>17}"]
    for name, row in rows.items():
        w = sorted(row["watts"])
        median = f"{w[len(w) // 2]:.2f}" if w else "-"
        lines.append(f"{name:<46}{row['level']:#08x}{row['seconds']:9.0f}{median:>17}")
    return lines


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-steps", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--auto", type=float, metavar="S", help="step up by itself every S seconds (keys still work)")
    ap.add_argument("--white", action="store_true", help="full white screen instead of the pattern (light meter)")
    ap.add_argument("--window", type=int, nargs="?", const=25, default=0, metavar="PERCENT",
                    help="a white box over PERCENT%% of the screen (default 25), black around it (light meter "
                         "on the box): shows whether the panel limits full-screen white only")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if a.auto is not None and not 1 <= a.auto <= 60:
        ap.error("--auto must be 1-60 seconds")
    if a.window and not 1 <= a.window <= 100:
        ap.error("--window: 1-100 (% of the screen)")
    return a


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-brightness-steps",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    started, log, writer, firmware = time.time(), [], None, None
    try:
        firmware = bp.check_firmware(aux)
        if firmware in bp.WRCTRL_NAMES:
            from . import panel_write
            writer = panel_write.Bridge()
            panel_write.set_when(writer, "init")         # E34: 53 where E33 sends it
            panel_write.send_list(writer, [])            # start from the plain 53 61
        backlight = features.Backlight()
        steps = make_steps(backlight.maximum)
        print(f"firmware: {firmware}; {len(steps)} steps, starting at the bottom"
              + ("; Y changes the 53h setting" if writer else ""))
        _, stopped = bp.console_phase(
            a, mc, aux, backlight, repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, Stepper(backlight, levels), steps, log,
                                                writer),
            title="DeckSight brightness steps (up/down on the Deck, X compare, Y 53h, B stop)")
    finally:
        aux.close()
        if writer:
            writer.close()
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "stopped": stopped, "auto": a.auto, "white": a.white, "window": a.window}
    folder, log_path, summary_path = rs.output_paths("-brightness-steps")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    lines = summarise(log) + ([f"stopped: {stopped}"] if stopped and stopped != "stopped by you" else [])
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
