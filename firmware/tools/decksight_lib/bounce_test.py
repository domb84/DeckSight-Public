"""`test bounce`: a white box bounces round a black screen at the panel's maximum level, to see
how long it holds without bars. Needs E38.

PRESS A (or any button but B) WHEN BARS OR FLICKER APPEAR: the light drops and the time is
reported. B stops.

Moving against still tells where the heat is: if the box lasts longer moving, it is the lit
part of the panel; if it makes no difference, it is the power supply, which only sees the total.

  sudo python3 firmware/tools/decksight.py test bounce                          # 26%, 10 minutes
  sudo python3 firmware/tools/decksight.py test bounce --window 27 --minutes 2
  sudo python3 firmware/tools/decksight.py test bounce --window 27 --minutes 2 --still
"""

import argparse
import datetime
import glob
import json
import os
import select
import sys
import time

from . import auto_limit as al, auto_limit_check as ck, auto_limit_speed as sp, brightness, brightness_power as bp
from . import features, refresh as rs, version

SW, SH = features.SW, features.SH
SPEED = (300, 190)              # pixels per second across and down
SAMPLE_EVERY = 10.0
BLACK, WHITE = (0, 0, 0), (255, 255, 255)


def box_size(percent):
    side = (percent / 100) ** 0.5
    return round(SW * side), round(SH * side)


def place(t, w, h):
    """The box's top left corner at time t: starts in the middle, bounces off the edges."""
    out = []
    for room, speed in ((SW - w, SPEED[0]), (SH - h, SPEED[1])):
        if room <= 0:
            out.append(0)
            continue
        at = (room / 2 + speed * t) % (2 * room)
        out.append(round(at if at <= room else 2 * room - at))
    return tuple(out)


def minus(a, b, w, h):
    """The parts of a w x h box at `a` that a box at `b` doesn't cover, as (x, y, w, h)."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    if abs(dx) >= w or abs(dy) >= h:
        return [(ax, ay, w, h)]
    out = []
    if dx:
        out.append((ax if dx > 0 else bx + w, ay, abs(dx), h))
    if dy:
        x0, x1 = max(ax, bx), min(ax, bx) + w
        out.append((x0, ay if dy > 0 else by + h, x1 - x0, abs(dy)))
    return out


def move(canvas, old, new, w, h, colour=WHITE):
    for part in minus(old, new, w, h):
        canvas.screen_rect(*part, BLACK)
    for part in minus(new, old, w, h):
        canvas.screen_rect(*part, colour)


def sensors():
    """Deck power (only on battery) and the temperatures the Deck has; none is in the panel."""
    out = {"watts": ck.watts()}
    for path in glob.glob("/sys/class/hwmon/hwmon*/temp1_input"):
        try:
            with open(os.path.dirname(path) + "/name") as name, open(path) as value:
                out[name.read().strip()] = int(value.read()) / 1000
        except (OSError, ValueError):
            pass
    return out


def run(a, mc, display, inputs, aux, result):
    from .brightness_steps import read_keys
    w, h = box_size(a.window)
    start_scene = {"background": BLACK, "items": [
        ("text", f"BOUNCE: {a.window}% WHITE AT {a.level:#06x}, {a.minutes:g} MINUTES", 4, (110, 110, 110), 80, 80),
        ("text", "PRESS A WHEN BARS OR FLICKER APPEAR.  B = STOP", 4, (110, 110, 110), 80, 150)]}
    d = features.Display(rs, mc, display.fd, display.crtc, display.conn_id, a.flip_text, start_scene, a.hz, None, True)
    flipper, levels = sp.Flipper(d), bp.Levels(aux)      # its thread isn't started: flip() waits for the frame

    def keys():
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        ready, _, _ = select.select(inputs.watch(), [], [], 0)
        got = read_keys(mc, inputs, ready) if ready else []
        if "quit" in got:
            raise rs.Quit()
        return bool(got)

    start = None
    try:
        end = time.monotonic() + 5
        while time.monotonic() < end:                    # time to read it; the bridge settles too
            keys()
            time.sleep(0.02)
        if not sp.level_taken(aux, levels):
            raise OSError(0, "the bridge isn't taking levels. Flashed since the last full shutdown? Shut down fully first")
        at = place(0, w, h)
        drawn = [at, at]
        for i in (1, 0):
            features.paint(d.screen.bufs[i]["canvas"], {"background": BLACK, "items": [("rect", *at, w, h, WHITE)]})
        inputs.flush()
        ck.send(levels, a.level)
        start = time.monotonic()
        next_sample = next_level = start
        while time.monotonic() - start < a.minutes * 60:
            now = time.monotonic()
            result["held"] = now - start
            back = 1 - d.screen.front
            at = place(0 if a.still else now - start, w, h)
            move(d.screen.bufs[back]["canvas"], drawn[back], at, w, h)
            drawn[back] = at
            flipper.flip(back)
            if keys():
                ck.send(levels, ck.REST_LEVEL)
                result["bars"] = time.monotonic() - start
                break
            if now >= next_level:                        # in case anything else set a level
                ck.send(levels, a.level)
                next_level = now + 1
            if now >= next_sample:
                result["samples"].append({"t": round(now - start), **sensors()})
                next_sample = now + SAMPLE_EVERY
        else:
            result["held"] = a.minutes * 60
    finally:
        f = flipper.flips
        result["frames"], result["late"] = len(f), sum(y[1] - x[1] - 1 for x, y in zip(f, f[1:]))
        d.destroy()


def clock_text(seconds):
    return f"{int(seconds) // 60} min {int(seconds) % 60:02d} s"


def summarise(a, result):
    what = f"{a.window}% white, {'still' if a.still else 'moving'}, level {a.level:#06x}, {a.hz} Hz"
    if "bars" in result:
        lines = [f"RESULT: bars after {clock_text(result['bars'])} ({what})"]
    elif result.get("held", 0) >= a.minutes * 60:
        lines = [f"RESULT: held {clock_text(result['held'])} with no bars reported ({what})"]
    else:
        lines = [f"RESULT: stopped after {clock_text(result.get('held', 0))}, no bars reported ({what})"]
    samples = result["samples"]
    if samples:
        first, last = samples[0], samples[-1]
        for key in sorted(set(first) - {"t"}):
            if first[key] is not None and last.get(key) is not None:
                lines.append(f"  {key:<16}{first[key]:6.1f} at the start, {last[key]:6.1f} at the end"
                             + (" (W)" if key == "watts" else " (C)"))
    lines.append(f"  frames: {result.get('frames', 0)}, late: {result.get('late', 0)}")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py test bounce", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", type=float, default=26, metavar="PERCENT", help="size of the box (default 26)")
    ap.add_argument("--minutes", type=float, default=10, help="how long (default 10)")
    ap.add_argument("--level", type=lambda t: int(t, 0), default=0x1FFF, help="panel level (default 0x1FFF, the maximum)")
    ap.add_argument("--hz", type=int, default=60, choices=(60, 85), help="refresh rate (default 60)")
    ap.add_argument("--still", action="store_true", help="keep the box in the middle, to compare")
    ap.add_argument("--flip-text", action="store_true", help="turn the text 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if not 1 <= a.window <= 100:
        ap.error("--window must be 1-100")
    if not 0 < a.minutes <= 60:
        ap.error("--minutes must be up to 60")
    if not 0x0100 <= a.level <= 0x1FFF:
        ap.error("--level must be 0x0100-0x1FFF")
    a.window = int(a.window) if a.window == int(a.window) else a.window
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-bounce",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    name = version.parse_name(aux.read(version.NAME_DPCD, version.NAME_SIZE))
    if name not in al.HBM1_NAMES:
        sys.exit(f"this needs E38 or E39 (the bridge runs {name or 'unnamed firmware'})")
    print("PRESS A (or any button but B) WHEN BARS OR FLICKER APPEAR. B stops. It is very bright.")
    mc.load_lua(mc.default_lua())
    result = {"samples": []}
    try:
        _, stopped = bp.console_phase(a, mc, aux, features.Backlight(), repro.Session(False),
                                      lambda display, inputs, levels: run(a, mc, display, inputs, aux, result),
                                      title="DeckSight bounce test: press A when bars appear")
    finally:
        aux.close()
    folder, log_path, summary_path = rs.output_paths("-bounce")
    lines = [f"firmware: {name}"] + summarise(a, result) + ([f"stopped: {stopped}"] if stopped else [])
    with open(log_path, "w") as f:
        f.write(json.dumps({"when": datetime.datetime.now().isoformat(timespec="seconds"), "args": vars(a), **result}) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines) + f"\n\nsaved to {summary_path}")
    return 0
