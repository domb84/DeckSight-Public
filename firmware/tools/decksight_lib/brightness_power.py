"""`test brightness-power`: how much power the panel draws at higher brightness.

Needs Fix v3.6 or E35 (raw panel levels), or E32 (build 0xC1, "DeckSight E32 brightness test"): Fix v3.3 with test
levels in the brightness table above 496 nits. The driver never asks for those,
so everyday brightness is exactly Fix v3.3's (0x0280-0x0900). This test writes
DPCD 0x320 itself to reach them.

The developer lowered the top brightness in r04 (0x0900) because "current draw
at the old setting was a bit higher than I like, especially with HDR"
(DeckSight-Public discussion 51). Earlier BIOSes ran the panel higher: r01/r02
sent `51 0F FF` (the panel's maximum), r03 `51 99 19 99 19 C4`. This test:

  1. measures the whole Deck's battery power with the screen black
  2. on full white: 0x0900 (r04), r03's bytes, 0x0919, then every step from
     0x0A00 up to 0x1FFF, with a black rest at 0x0900 between levels
  3. puts the driver's own brightness back

Unplug the charger first (the battery only reports its current while
discharging). Close other apps: the numbers are the whole Deck's power, and the
panel's share is the difference from the black screen.

  sudo python3 firmware/tools/decksight.py test brightness-power
  sudo python3 firmware/tools/decksight.py test brightness-power --seconds 15

Keys: B / Esc / Q / power: stop (the driver's brightness is put back).
"""
import argparse
import ctypes
import datetime
import json
import os
import select
import statistics
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bios"))
import ocm_patch  # noqa: E402

from . import brightness, features, refresh as rs, version as decksight_version  # noqa: E402

TEST_NAME = "DeckSight E32 brightness test"
WRCTRL_TEST_NAME = "DeckSight E33 brightness 53"     # E33: E32 + panel writes (53h settings at each wake)
DIAG_TEST_NAME = "DeckSight E34 diagnostics"       # E34: E33 + write slots and reader skip
WRCTRL_NAMES = (WRCTRL_TEST_NAME, DIAG_TEST_NAME)
RAW_NAMES = ("DeckSight Fix v3.6", "DeckSight E35 raw brightness", "DeckSight E36 own EDID", "DeckSight E37 EDID modes", "DeckSight E38 brightness", "DeckSight E39 brightness",
             "DeckSight Fix v3.7", "DeckSight E40", "DeckSight E41", "DeckSight E42", "DeckSight Fix v3.8")   # any panel level, sent as-is (--brightness-raw)
WRCTRL_NAMES = WRCTRL_NAMES + RAW_NAMES                 # these have panel writes and write slots too
TEST_NAMES = (TEST_NAME, WRCTRL_TEST_NAME, DIAG_TEST_NAME) + RAW_NAMES
raw = False                                             # set by check_firmware
BATTERY = "/sys/class/power_supply/BAT1/"
LEVEL, CONTROL = 0x320, 0x32E
SETTLE = 3.0                    # seconds after a change before sampling
SAMPLE_EVERY = 0.5
WHITE, BLACK = (255, 255, 255), (0, 0, 0)


def battery_watts(path=BATTERY):
    """Whole-Deck power from the battery (W), or None when not discharging."""
    def read(name):
        with open(path + name) as f:
            return f.read().strip()
    if read("status") != "Discharging":
        return None
    return abs(int(read("current_now"))) * int(read("voltage_now")) / 1e12


def levels_by_label():
    return {label: (entry, level) for entry, level, label in ocm_patch.TEST_LEVELS}


def plan():
    """(label, entry, level) in test order: r04 and r03 first, then climbing."""
    table = levels_by_label()
    first = ["r04 / Fix v3.3 maximum", "r03 bytes 99 19 (= 0x1919)", "0x0919"]
    climb = [label for _, level, label in sorted(ocm_patch.TEST_LEVELS, key=lambda t: t[1])
             if label not in first and level > 0x0900 and level != ocm_patch.R03_LEVEL]
    return [(label, *table[label]) for label in first + climb]


def summarise(rows, black):
    """Lines for people: each level's whole-Deck power and the panel's share."""
    base = next((r for r in rows if r["level"] == 0x0900), None)
    lines = [f"black screen (driver 100%): {black:.2f} W whole Deck" if black else "black screen: not measured",
             "", f"{'level':>8}  {'what':<42}{'Deck W':>8}{'panel W':>9}{'vs 0x0900':>11}"]
    base_panel = base["watts"] - black if base and black else None
    for r in rows:
        line = f"{r['level']:#08x}  {r['label']:<42}{r['watts']:8.2f}"
        if black:
            panel = r["watts"] - black
            versus = f"{panel / base_panel * 100:.0f}%" if base_panel and base_panel > 0 else ""
            line += f"{panel:9.2f}{versus:>11}"
        lines.append(line)
    return lines


class Levels:
    """Writes DPCD 0x320 + 0x32E bit 0, as the driver does."""

    def __init__(self, aux):
        self.aux = aux

    def send(self, millinits):
        self.aux.write(LEVEL, millinits.to_bytes(4, "little"))
        self.aux.write(CONTROL, b"\x01")


def check_firmware(aux):
    name = decksight_version.parse_name(aux.read(decksight_version.NAME_DPCD, decksight_version.NAME_SIZE))
    global raw
    if name not in TEST_NAMES:
        raise SystemExit(f"this test needs Fix v3.6, E35 or E32-E34; the bridge runs {name or 'unnamed firmware'}."
                         " Other firmware can't reach levels above its top.")
    raw = name in RAW_NAMES
    return name


def level_value(entry, level):
    """The DPCD 0x320 value that reaches panel `level`: a raw level on Fix v3.6 / E35,
    otherwise the test-level table entry (E32-E34)."""
    if raw:
        return ocm_patch.RAW_MARK << 24 | level
    return ocm_patch.test_level_millinits(entry)


def measure(seconds, stopped):
    samples, deadline = [], time.time() + seconds
    while time.time() < deadline:
        if stopped():
            raise rs.Quit()
        w = battery_watts()
        if w is None:
            raise OSError(0, "the battery stopped discharging (charger plugged in?)")
        samples.append(w)
        time.sleep(SAMPLE_EVERY)
    return statistics.median(samples), samples


def scene(colour, label):
    text = (60, 60, 60) if colour == WHITE else (120, 120, 120)
    return {"background": colour,
            "items": [("text", f"BRIGHTNESS POWER TEST   {label.upper()}", 3, text, 30, 20),
                      ("text", "B = STOP", 3, text, 30, features.SH - 60)]}


def run(a, mc, display, inputs, levels, backlight, rows):
    def stopped():
        if mc.active_vt() != a.vt:
            return True
        ready, _, _ = select.select(inputs.watch(), [], [], 0)
        return "quit" in inputs.handle(ready)

    backlight.set(backlight.maximum)                     # the driver sends its 100%: 0x0900
    display.show(scene(BLACK, "black screen"))
    time.sleep(SETTLE)
    black, samples = measure(a.seconds, stopped)
    print(f"  black screen: {black:.2f} W", flush=True)
    for label, entry, level in plan():
        row = {"label": label, "level": level, "millinits": level_value(entry, level)}
        levels.send(row["millinits"])
        display.show(scene(WHITE, label))
        time.sleep(SETTLE)
        row["watts"], row["samples"] = measure(a.seconds, stopped)
        rows.append(row)
        print(f"  {label}: {row['watts']:.2f} W", flush=True)
        levels.send(level_value(ocm_patch.TEST_LEVELS[0][0], ocm_patch.TEST_LEVELS[0][1]))   # 0x0900 between steps
        display.show(scene(BLACK, "cooling down"))
        time.sleep(a.rest)
    return black


def restore_driver(backlight):
    """Make the driver send its own level again: it only writes on a change."""
    try:
        backlight.set(backlight.original - 1 if backlight.original > 1 else backlight.original + 1)
        time.sleep(0.3)
    except OSError:
        pass
    backlight.restore()


def console_phase(a, mc, aux, backlight, session, body, title="DeckSight brightness power test"):
    """Take the console, run body(display, inputs, Levels(aux)), put brightness and
    the desktop back. Returns (body's result, why it stopped early or None)."""
    paused = subprocess.run(["systemctl", "is-active", "--quiet", rs.BRIGHTNESS_SERVICE]).returncode == 0
    if paused:
        subprocess.run(["systemctl", "stop", rs.BRIGHTNESS_SERVICE], check=True)
    kde_auto = features.kde_auto_brightness(session, "off")
    inputs = rs.Inputs(mc)
    orig_vt = mc.active_vt()
    gettys = [f"getty@tty{a.vt}.service", f"autovt@tty{a.vt}.service"]
    subprocess.Popen(["sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; "
                                  f"systemctl unmask --runtime {' '.join(gettys)} >/dev/null 2>&1; "
                                  f"chvt {orig_vt}"], start_new_session=True)
    subprocess.run(["systemctl", "mask", "--runtime", *gettys], capture_output=True)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)
    print(f"switching to console {a.vt}; the desktop comes back at the end. B stops.")
    subprocess.run(["chvt", str(a.vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)

    class Legend(mc.Console):
        LEGEND = (f"{title}\r\n"
                  "  STOP: B / Esc / Q / power / Ctrl+Alt+F1 (brightness is put back)\r\n\r\n")

    fd = display = saved = console = None
    crtc_id = conn_id = None
    result, stopped = None, None
    try:
        console = Legend(a.vt)
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        if mc.drm.drmSetMaster(fd):
            raise OSError(ctypes.get_errno(), "drmSetMaster failed (is KWin still active on this console?)")
        conn_id, crtc_id, _ = mc.find_edp(fd)
        saved_p = mc.drm.drmModeGetCrtc(fd, crtc_id)
        saved = saved_p.contents if saved_p else None
        display = features.Display(rs, mc, fd, crtc_id, conn_id, a.flip_text, scene(BLACK, "starting"))
        display.conn_id = conn_id                       # for tests that turn the screen off and on
        inputs.flush()
        result = body(display, inputs, Levels(aux))
    except (rs.Quit, KeyboardInterrupt):
        stopped = "stopped by you"
    except OSError as error:
        stopped = f"error: {error}"
    finally:
        restore_driver(backlight)                       # back to the driver's level before anything else
        if console is not None:
            console.close()
        if fd is not None:
            if saved is not None and saved.mode_valid:
                mc.drm.drmModeSetCrtc(fd, crtc_id, saved.buffer_id, saved.x, saved.y,
                                      ctypes.byref(ctypes.c_uint32(conn_id)), 1, ctypes.byref(saved.mode))
            if display is not None:
                display.destroy()
            mc.drm.drmDropMaster(fd)
            os.close(fd)
        subprocess.run(["systemctl", "unmask", "--runtime", *gettys], capture_output=True)
        subprocess.run(["chvt", str(orig_vt)])
        time.sleep(rs.DESKTOP_SETTLE_SECONDS)
        restore_driver(backlight)                       # KWin sets its own value when it gets the screen back
        if kde_auto:
            features.kde_auto_brightness(session, "on")
        if paused:
            subprocess.run(["systemctl", "start", rs.BRIGHTNESS_SERVICE])
    return result, stopped


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-power", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=10, help="sampling time per level (default 10)")
    ap.add_argument("--rest", type=float, default=5, help="black screen at 0x0900 between levels (default 5)")
    ap.add_argument("--flip-text", action="store_true", help="turn the text 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if not 3 <= a.seconds <= 60:
        ap.error("--seconds must be 3-60")
    if not 0 <= a.rest <= 60:
        ap.error("--rest must be 0-60")
    return a


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if battery_watts() is None:
        sys.exit("unplug the charger first: the battery only reports its current while discharging")
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-brightness-power",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    started = time.time()
    rows = []
    try:
        firmware = check_firmware(aux)
        print(f"firmware: {firmware}; {len(plan())} levels, about "
              f"{(len(plan()) * (SETTLE + a.seconds + a.rest) + SETTLE + a.seconds) / 60:.0f} min")
        backlight = features.Backlight()
        black, stopped = console_phase(a, mc, aux, backlight, repro.Session(False),
                                       lambda display, inputs, levels: run(a, mc, display, inputs, levels,
                                                                           backlight, rows))
    finally:
        aux.close()
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "black_watts": black, "stopped": stopped,
            "seconds": a.seconds}
    folder, log_path, summary_path = rs.output_paths("-brightness-power")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "rows": rows}) + "\n")
    lines = summarise(rows, black)
    if stopped:
        lines.append(f"stopped: {stopped}")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
