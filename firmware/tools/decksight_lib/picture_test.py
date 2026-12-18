"""`test picture`: rate panel settings by eye, with the controller.

For greys turning blue and banding at low brightness (Fix v3.5, 2026-12-14).
The test takes the console (like `test features`), sets a fixed brightness and
shows grey and colour ramps. For each setting it selects the panel writes
(panel-write's host list), turns the screen off and on so the panel's wake
sends them, and asks you to rate the picture. The order is shuffled and the
names are hidden until the end; the plain setting (no extra writes, the wake's
own 53 61) is shown twice, so you can see how consistent the answers are.

  sudo python3 firmware/tools/decksight.py test picture
  sudo python3 firmware/tools/decksight.py test picture --brightness 20
  sudo python3 firmware/tools/decksight.py test picture --settings baseline wr-dc --repeats 2
  sudo python3 firmware/tools/decksight.py test picture --settings baseline ce-00 ce-24 --brightness 10
  sudo python3 firmware/tools/decksight.py test picture --white --brightness 5 --settings baseline wr-dc hf3

Keys:
  A / Enter / G     good          X / N     bad          Y / U     not sure
  D-pad or arrows up/down: brightness +/- 5 (applies to the rest of the test)
  B / Esc / Q / power: stop (the desktop and the plain setting are restored)

Nothing is stored in the panel. At the end the bridge is set back to no extra
writes and the screen goes off and on once more, so the panel is plain again.
"""
import argparse
import ctypes
import datetime
import json
import os
import random
import select
import subprocess
import sys
import time

from . import features, panel_write, refresh as rs, version as decksight_version

BASELINE = "baseline"
DEFAULT_SETTINGS = (BASELINE, *panel_write.WRCTRL_EXPERIMENTS)
SW, SH = features.SW, features.SH
STEP = 5                                  # brightness step, percent
OFF_SECONDS = 1.0
WAKE_SETTLE = 2.5                         # after the screen comes back, before the question
SETTLE = 1.0                              # presses this soon after a new picture are dropped

# evdev key codes. Controller: A 304, B 305, X 307, Y 308, d-pad 544/545.
KEYS = {304: "good", 28: "good", 96: "good", 34: "good",
        307: "bad", 49: "bad", 45: "bad",
        308: "unsure", 22: "unsure",
        305: "quit", 1: "quit", 16: "quit", 116: "quit",
        544: "up", 103: "up", 545: "down", 108: "down"}
STDIN_KEYS = {"g": "good", "": "good", "b": "bad", "n": "bad", "u": "unsure", "q": "quit", "+": "up", "-": "down"}
HAT = {(rs.ABS_HAT0Y, -1): "up", (rs.ABS_HAT0Y, 1): "down"}

# the ramps, top to bottom: (label, y, height, from rgb, to rgb)
RAMPS = [("GREY 0-255", 70, 150, (0, 0, 0), (255, 255, 255)),
         ("GREY 0-63", 230, 150, (0, 0, 0), (63, 63, 63)),
         ("GREY 0-31", 390, 150, (0, 0, 0), (31, 31, 31)),
         ("RED 0-63", 550, 80, (0, 0, 0), (63, 0, 0)),
         ("GREEN 0-63", 640, 80, (0, 0, 0), (0, 63, 0)),
         ("BLUE 0-63", 730, 80, (0, 0, 0), (0, 0, 63))]
PATCHES_Y, PATCHES_H = 830, 140
PATCHES = (4, 8, 16, 24, 32, 48, 64, 96, 128, 192)


def osc_value(name):
    """ce-XX: the oscillator trim CE = XX (hex), or None if name isn't one."""
    if name.startswith("ce-"):
        try:
            return panel_write.parse_osc(name[3:])
        except panel_write.WriteError:
            return None
    return None


def setting_writes(name):
    """The host list for a setting: [] (off) for the baseline."""
    if name == BASELINE:
        return []
    value = osc_value(name)
    if value is not None:
        return [(0x0F, 0xCE, (value,))]
    presets = dict(panel_write.ocm_patch.WRITE_PRESETS)
    if name in presets:           # AYN's per-rate sets; they last until a full shutdown (odin-60 = this panel's own)
        return list(presets[name])
    return list(panel_write.EXPERIMENTS[name][0])


def preset_number(name):
    """1-n if name is one of the firmware's built-in presets (AYN's sets: too long for the host list)."""
    names = [n for n, _ in panel_write.ocm_patch.WRITE_PRESETS]
    return names.index(name) + 1 if name in names else None


def apply_setting(bridge, name):
    """Select the setting's writes for the next wake: a built-in preset by number, else the host list."""
    number = preset_number(name)
    if number is None:
        return panel_write.send_list(bridge, setting_writes(name))
    bridge.write(panel_write.SELECT, bytes([panel_write.OFF]))
    return bridge.write(panel_write.SELECT, bytes([number]))


def setting_name(text):
    """argparse type: baseline, a panel-write experiment, or ce-XX."""
    if (text == BASELINE or text in panel_write.EXPERIMENTS or osc_value(text) is not None
            or text in dict(panel_write.ocm_patch.WRITE_PRESETS)):
        return text
    raise argparse.ArgumentTypeError(f"{text!r}: give baseline, ce-XX (oscillator trim, hex) or one of "
                                     + ", ".join(panel_write.EXPERIMENTS))


def setting_label(name):
    if name == BASELINE:
        return "baseline: no extra writes (the wake's own 53 61 and, on Fix v3.5, CE 06)"
    return f"{name}: {panel_write.describe(setting_writes(name))}"


def make_plan(settings, repeats=1, shuffle=True, rng=random):
    """Each setting `repeats` times; shuffled, the baseline one extra time (a consistency check)."""
    plan = [s for s in settings for _ in range(repeats)]
    if shuffle:
        if BASELINE in settings:
            plan.append(BASELINE)
        rng.shuffle(plan)
    return plan              # unshuffled: as given, so a setting that lasts until shutdown can go last


def ramp_runs(width, start, end):
    """(x, run width, rgb) for a horizontal ramp, equal neighbouring colours merged."""
    runs = []
    for x in range(width):
        f = x / (width - 1) if width > 1 else 0.0
        rgb = tuple(round(a + (b - a) * f) for a, b in zip(start, end))
        if runs and runs[-1][2] == rgb:
            runs[-1][1] += 1
        else:
            runs.append([x, 1, rgb])
    return [tuple(r) for r in runs]


def picture_items():
    items = []
    for label, y, h, start, end in RAMPS:
        items += [("rect", x, y, w, h, rgb) for x, w, rgb in ramp_runs(SW, start, end)]
        items.append(("text", label, 3, (255, 210, 80), 20, y + 6))   # on the black end
    w = SW // len(PATCHES)
    for i, v in enumerate(PATCHES):
        items.append(("rect", i * w, PATCHES_Y, w - 8, PATCHES_H, (v, v, v)))
        items.append(("text", str(v), 3, (0, 0, 0) if v >= 96 else (255, 210, 80), i * w + 10,
                      PATCHES_Y + PATCHES_H - 30))
    return items


def scene(index, total, percent, picture, note=None, white=False):
    header = f"PICTURE TEST   SETTING {index} OF {total}   BRIGHTNESS {percent}"
    footer = note or "A GOOD   X BAD   Y NOT SURE   UP/DOWN BRIGHTNESS   B STOP"
    if white:                     # a plain white field (the low-brightness bands show best here), small text
        grey = (110, 110, 110)
        return {"background": (255, 255, 255),
                "items": [("text", header, 2, grey, 30, 12), ("text", footer, 2, grey, 30, SH - 30)]}
    return {"background": (0, 0, 0),
            "items": [("text", header, 4, (255, 255, 255), 30, 20), *picture,
                      ("text", footer, 4, (255, 210, 80), 30, SH - 90)]}


def read_answers(mc, inputs, ready):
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
    return [a for a in out if a]


def tally(trials):
    """setting -> {good, bad, unsure, unsent} in plan order of first appearance."""
    out = {}
    for t in trials:
        row = out.setdefault(t["setting"], {"good": 0, "bad": 0, "unsure": 0, "unsent": 0})
        if t.get("answer") in row:
            row[t["answer"]] += 1
        if t.get("sent") is False:
            row["unsent"] += 1
    return out


def summary(meta, trials):
    lines = [f"DeckSight picture test, {meta['started']}", f"firmware: {meta['firmware']}",
             f"brightness: started at {meta['brightness']}" + (f", {meta['hz']} Hz" if meta.get("hz") else "")
             + (f", vertical timing {meta['vtiming']}" if meta.get("vtiming") else "")]
    for name, row in tally(trials).items():
        extra = f"   NOT SENT {row['unsent']}x" if row["unsent"] else ""
        lines.append(f"  {name:15} good {row['good']}  bad {row['bad']}  not sure {row['unsure']}{extra}"
                     f"   ({setting_label(name).split(': ', 1)[1]})")
    lines.append("in the order shown:")
    for t in trials:
        lines.append(f"  {t['index']:2} {t['setting']:15} {t.get('answer') or '-':7} at brightness {t['brightness']}"
                     + ("" if t.get("sent") is not False else "   (wake didn't send the writes)"))
    if meta.get("stopped"):
        lines.append(f"stopped: {meta['stopped']}")
    return lines


class Panel:
    """The console screen: page flips for pictures, off and on for wakes."""

    def __init__(self, mc, fd, crtc, conn_id, flip, first, hz=60, v_timing=None):
        self.mc, self.fd, self.crtc, self.conn_id, self.hz, self.v_timing = mc, fd, crtc, conn_id, hz, v_timing
        self.display = features.Display(rs, mc, fd, crtc, conn_id, flip, first, hz, v_timing, True)

    def show(self, s):
        self.display.show(s)

    def off_on(self, off_seconds):
        mc = self.mc
        mc.drm.drmModeSetCrtc(self.fd, self.crtc, 0, 0, 0, None, 0, None)
        time.sleep(off_seconds)
        screen = self.display.screen
        mode = mc.make_mode(self.hz, self.v_timing, True)
        if mc.drm.drmModeSetCrtc(self.fd, self.crtc, screen.bufs[screen.front]["fb"], 0, 0,
                                 ctypes.byref(ctypes.c_uint32(self.conn_id)), 1, ctypes.byref(mode)):
            raise OSError(ctypes.get_errno(), f"the kernel refused {self.hz} Hz")

    def destroy(self):
        self.display.destroy()


def run_plan(a, mc, panel, inputs, bridge, backlight, plan, trials):
    picture = [] if a.white else picture_items()
    percent = a.brightness
    for index, name in enumerate(plan, 1):
        backlight.set(round(percent / 100 * backlight.maximum))
        panel.show(scene(index, len(plan), percent, picture, "CHANGING SETTING...", a.white))
        before = panel_write.sent_count(bridge)
        apply_setting(bridge, name)
        panel.off_on(a.off_seconds)
        time.sleep(WAKE_SETTLE)
        sent = None if name == BASELINE else (panel_write.sent_count(bridge) - before) % 256 > 0
        trial = {"index": index, "setting": name, "writes": panel_write.describe(setting_writes(name)),
                 "sent": sent, "brightness": percent, "time": time.time()}
        trials.append(trial)
        panel.show(scene(index, len(plan), percent, picture, None, a.white))
        inputs.flush()
        shown = time.time()
        while "answer" not in trial:
            if mc.active_vt() != a.vt:
                raise rs.Quit()
            ready, _, _ = select.select(inputs.watch(), [], [], 0.2)
            for key in read_answers(mc, inputs, ready):
                if key == "quit":
                    raise rs.Quit()
                if key in ("up", "down"):
                    percent = max(1, min(100, percent + (STEP if key == "up" else -STEP)))
                    backlight.set(round(percent / 100 * backlight.maximum))
                    trial["brightness"] = percent
                    panel.show(scene(index, len(plan), percent, picture, None, a.white))
                elif time.time() - shown >= SETTLE:
                    trial["answer"] = key
                    break
        print(f"  {index}/{len(plan)}: {trial['answer']}", flush=True)


def console_phase(a, mc, bridge, backlight, session, plan, trials):
    """Take the console, run the plan, put the plain setting and the desktop back.
    Returns why it stopped early, or None."""
    paused = subprocess.run(["systemctl", "is-active", "--quiet", rs.BRIGHTNESS_SERVICE]).returncode == 0
    if paused:
        subprocess.run(["systemctl", "stop", rs.BRIGHTNESS_SERVICE], check=True)
    kde_auto = features.kde_auto_brightness(session, "off")
    inputs = rs.Inputs(mc)
    orig_vt = mc.active_vt()
    gettys = [f"getty@tty{a.vt}.service", f"autovt@tty{a.vt}.service"]
    restore = f"; sleep {rs.DESKTOP_SETTLE_SECONDS}; systemctl start {rs.BRIGHTNESS_SERVICE}" if paused else ""
    subprocess.Popen(["sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; "
                                  f"systemctl unmask --runtime {' '.join(gettys)} >/dev/null 2>&1; "
                                  f"chvt {orig_vt}{restore}"], start_new_session=True)
    subprocess.run(["systemctl", "mask", "--runtime", *gettys], capture_output=True)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)
    print(f"switching to console {a.vt}; the desktop comes back at the end. "
          "A good, X bad, Y not sure, d-pad up/down brightness, B stop.")
    subprocess.run(["chvt", str(a.vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)

    class Legend(mc.Console):
        LEGEND = ("DeckSight picture test (the Deck shows the ramps and the question)\r\n"
                  "  A = good   X = bad   Y = not sure   d-pad up/down = brightness\r\n"
                  "  STOP: B / Esc / Q / power / Ctrl+Alt+F1 (the desktop is restored)\r\n\r\n")

    fd = panel = saved = console = None
    crtc_id = conn_id = None
    stopped = None
    try:
        console = Legend(a.vt)
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        if mc.drm.drmSetMaster(fd):
            raise OSError(ctypes.get_errno(), "drmSetMaster failed (is KWin still active on this console?)")
        conn_id, crtc_id, _ = mc.find_edp(fd)
        saved_p = mc.drm.drmModeGetCrtc(fd, crtc_id)
        saved = saved_p.contents if saved_p else None
        panel = Panel(mc, fd, crtc_id, conn_id, a.flip_text,
                      features.scene_text("DECKSIGHT PICTURE TEST", ["STARTING..."], "B = STOP"), a.hz, a.vtiming)
        run_plan(a, mc, panel, inputs, bridge, backlight, plan, trials)
    except rs.Quit:
        stopped = "stopped by you"
    except KeyboardInterrupt:
        stopped = "stopped by you"
    except OSError as error:
        stopped = f"error: {error}"
    finally:
        try:
            panel_write.send_list(bridge, [])           # plain again at the next wake...
            if panel is not None:
                panel.off_on(a.off_seconds)             # ...which is now
        except OSError as error:
            print(f"couldn't put the plain setting back ({error}): "
                  "run `panel-write select off`, then turn the screen off and on")
        backlight.restore()
        if console is not None:
            console.close()
        if fd is not None:
            if saved is not None and saved.mode_valid:
                mc.drm.drmModeSetCrtc(fd, crtc_id, saved.buffer_id, saved.x, saved.y,
                                      ctypes.byref(ctypes.c_uint32(conn_id)), 1, ctypes.byref(saved.mode))
            if panel is not None:
                panel.destroy()
            mc.drm.drmDropMaster(fd)
            os.close(fd)
        subprocess.run(["systemctl", "unmask", "--runtime", *gettys], capture_output=True)
        subprocess.run(["chvt", str(orig_vt)])
        time.sleep(rs.DESKTOP_SETTLE_SECONDS)
        backlight.restore()                             # KWin sets its own value when it gets the screen back
        if kde_auto:
            features.kde_auto_brightness(session, "on")
        if paused:
            subprocess.run(["systemctl", "start", rs.BRIGHTNESS_SERVICE])
    return stopped


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test picture", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--settings", nargs="+", default=list(DEFAULT_SETTINGS),
                    type=setting_name, metavar="NAME",
                    help="what to compare: baseline, panel-write experiments, or ce-XX "
                         "(oscillator trim XX; Fix v3.3 leaves the panel's own 00, Fix v3.5 sends 06) "
                         f"(default: {' '.join(DEFAULT_SETTINGS)})")
    ap.add_argument("--brightness", type=int, default=30, help="starting brightness, percent (default 30)")
    ap.add_argument("--repeats", type=int, default=1, help="times each setting is shown (default 1)")
    ap.add_argument("--no-shuffle", action="store_true", help="show the settings in the order given")
    ap.add_argument("--seed", type=int, help="random seed, to repeat an order")
    ap.add_argument("--off-seconds", type=float, default=OFF_SECONDS,
                    help=f"how long the screen stays off for each wake (default {OFF_SECONDS:g})")
    ap.add_argument("--white", action="store_true",
                    help="a plain white screen instead of the ramps (for the bands across white at low brightness)")
    ap.add_argument("--hz", type=int, default=60, help="refresh rate for the test, 40-85 (default 60; 81-85 use Game Mode's "
                                                        "horizontal timing)")
    ap.add_argument("--vtiming", type=lambda t: tuple(int(x) for x in t.split(",")), metavar="FP,SYNC,BP",
                    help="vertical front porch, sync, back porch in lines (default 3,14,19 = 1956 lines, as "
                         "DeckSight-85hz.lua; 3,14,61 = 1998 lines brings the low-brightness bars back; the "
                         "EDID's is 8,2,26 = 1956, what KDE uses)")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    from . import drm as mc
    if a.vtiming is not None and (len(a.vtiming) != 3 or not all(1 <= v <= 200 for v in a.vtiming)):
        ap.error("--vtiming: three numbers 1-200, e.g. 8,2,26")
    if not 40 <= a.hz <= 85 or mc.make_mode(a.hz, a.vtiming, True).clock > mc.BRIDGE_LIMIT_KHZ:
        ap.error("--hz: 40-85 (81-85 with Game Mode's shorter horizontal back porch); "
                 "this combination is over the bridge's 200 MHz limit")
    if not 1 <= a.brightness <= 100:
        ap.error("--brightness must be 1-100")
    if a.repeats < 1:
        ap.error("--repeats must be at least 1")
    return a


def main(argv=None):
    a = parse_args(argv)
    for name in a.settings:                              # check before touching anything
        if preset_number(name) is None:
            panel_write.ocm_patch.encode_writes(setting_writes(name), panel_write.ocm_patch.WRITES_LIST_MAX)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        # Suspending while we hold DRM master hung the Deck once: block sleep (the power key = stop).
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-picture-test",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    try:
        bridge = panel_write.Bridge()                    # checks the build (Fix v3.5 / E29)
        panel_write.set_when(bridge, "init")             # E34: the writes where E29 sends them
    except (panel_write.WriteError, OSError) as error:
        sys.exit(f"error: {error}")
    started = time.time()
    trials = []
    try:
        firmware = decksight_version.describe(bridge.build)
        print(f"firmware: {firmware}")
        rng = random.Random(a.seed)
        plan = make_plan(a.settings, a.repeats, not a.no_shuffle, rng)
        print(f"{len(plan)} pictures; the names are shown at the end")
        stopped = console_phase(a, mc, bridge, features.Backlight(), repro.Session(False), plan, trials)
    finally:
        bridge.close()
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "brightness": a.brightness, "hz": a.hz, "vtiming": a.vtiming, "seed": a.seed, "plan": plan, "stopped": stopped}
    folder, log_path, summary_path = rs.output_paths("-picture")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "trials": trials}) + "\n")
    lines = summary(meta, trials)
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
