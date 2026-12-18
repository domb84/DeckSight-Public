"""Feature tests for a release: dimming, the light sensor, HDR, and Steam's
adaptive brightness.

  sudo python3 firmware/tools/decksight.py test features               # all four
  sudo python3 firmware/tools/decksight.py test features dimming hdr   # some
  sudo python3 firmware/tools/decksight.py test adaptive               # Steam's adaptive brightness
  sudo python3 firmware/tools/decksight.py test adaptive-report

`test features`, from a desktop terminal. It switches to a spare console and
takes the display (60 Hz, no rate changes), then gives it back:

  1 dimming  The bridge reads the panel's 54 (brightness control) at the first
             mode change: 61 = dimming off (Fix v3.3), 69 = on (r04, Fix v3.2).
             Then the brightness jumps between low and full every 2 s: with
             dimming off each jump should be instant, not a fade. You answer.
  2 sensor   The test drives the brightness from the light sensor (like an
             automatic brightness) and checks the bridge gets every level
             (DPCD 0x320). Cover the sensor: the screen should dim.
  3 hdr      SDR and HDR one after the other, the way KDE's EDR does it: SDR =
             normal brightness; HDR = the panel at full brightness, normal
             content drawn darker so it looks the same, highlights brighter
             than white. You answer whether the highlights look brighter.
  4 edr      Back on the desktop: the real thing. A PQ clip plays and the test
             records whether KDE raised the brightness (EDR). Needs the clips
             from `python3 firmware/tools/decksight.py test media` (once, no sudo).
  kde        Test 3 again (SDR vs HDR patches), but in an ordinary KWin window
             instead of taking the console: same scene, same backlight trick.
             Not run by default; ask for it: `test features kde`. Answer in
             that window: Enter/Y brighter, N no difference, Esc stop.

Keys (controller, keyboard, or the terminal):
  A / Enter / Y   yes        X / N   no        B / Esc / Q / power   stop

`test adaptive` starts a logger in the background (it keeps running when you
switch to Game Mode); then turn Steam's Adaptive brightness off and on, move the
slider once, and cover the sensor a few times. `test adaptive-report` reads the
log back.

The brightness is put back at the end, and so is KDE's automatic brightness.
"""
import ctypes
import datetime
import glob
import json
import math
import os
import re
import select
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
DECKSIGHT = os.path.join(TOOLS, "decksight.py")
from . import version as decksight_version  # noqa: E402

TESTS = ("dimming", "sensor", "hdr", "edr", "kde")
DEFAULT_TESTS = TESTS[:-1]              # kde isn't run unless you ask for it: `test features kde`
BACKLIGHT = "/sys/class/backlight/amdgpu_bl0/"
LEVEL_DPCD = 0x320                      # the level the driver sends the bridge, millinits (4 bytes LE)
NO_DIMMING_BUILDS = (0xFA, 0xFC, 0xFD, 0xFE, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5) # E26, Fix v3.3, E29: start-ups send 53 61
READS_BUILDS = (0xF8, 0xF9, 0xFA, 0xFC, 0xFD, 0xFE, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5) # firmware with the panel reader
SW, SH = 1920, 1080                     # the screen, landscape (Canvas.screen_rect's coordinates)

# Answers. Controller: A 304, B 305, X 307. Keyboard: Enter 28, keypad Enter 96, Y 21, N 49, Esc 1, Q 16.
ANSWER_KEYS = {304: "yes", 28: "yes", 96: "yes", 21: "yes", 307: "no", 49: "no",
               305: "quit", 1: "quit", 16: "quit", 116: "quit"}
STDIN_ANSWERS = {"y": "yes", "": "yes", "n": "no", "q": "quit"}
EV_KEY = 1
ANSWER_TIMEOUT = 180

# 1 dimming
DIM_LOW, DIM_HIGH = 0.15, 1.00          # fractions of max_brightness
DIM_PERIOD = 2.0
LEVEL_WAIT = 0.25                       # after a sysfs write, when the bridge should have the level

# 2 sensor
SENSOR_LOW, SENSOR_START, SENSOR_HIGH = 0.10, 0.80, 1.00   # the room's light = 80%; covered = 10%
SENSOR_MIN_LUX = 0.5                    # below this the room is too dark to cover the sensor
SENSOR_STEP = 0.02                      # write only changes over 2% of max
SENSOR_SMOOTH = 0.4                     # per 0.1 s
COVERED = 0.3                           # lux under 30% of the room's = covered
ADAPTIVE_SETTLE = 8.0                   # seconds after entering Game Mode that aren't judged

# 3 hdr
HDR_BASE = 0.40                         # SDR brightness (edr_check's default slider)
HDR_PERIOD = 3.0
PANEL_GAMMA = 2.36                      # the colorimeter's picture gamma (ICC/DeckSight.icc)
HDR_BACKGROUND = 24                     # SDR code of the background


# ---- pure parts (tested in test_features.py) -------------------------------------------------

def expected_wrctrl(build):
    return "61" if build in NO_DIMMING_BUILDS else "69"


def sensor_target(lux, room_lux, maximum):
    """Brightness for this much light: the room's light gives 80%, darkness 10%,
    more light up to 100% (square root, so covering the sensor is a clear change)."""
    fraction = SENSOR_LOW + (SENSOR_START - SENSOR_LOW) * math.sqrt(max(lux, 0.0) / max(room_lux, SENSOR_MIN_LUX))
    return round(maximum * min(max(fraction, SENSOR_LOW), SENSOR_HIGH))


def hdr_code(light, headroom, gamma=PANEL_GAMMA):
    """The 8-bit code for `light` (1.0 = SDR white) with the panel at full
    brightness, `headroom` times brighter than SDR (full / SDR brightness)."""
    return round(255 * min(1.0, max(light, 0.0) / headroom) ** (1 / gamma))


def sdr_light(code, gamma=PANEL_GAMMA):
    return (code / 255) ** gamma


HDR_PATCHES = (("GREY", None, 128), ("SDR WHITE", 1.0, 255), ("1.5X", 1.5, 255), ("2X", 2.0, 255),
               ("MAX", "max", 255))


def hdr_scene(hdr, headroom, title):
    """The comparison picture. SDR: every patch from 'SDR WHITE' up is plain
    white (SDR can't go brighter). HDR: SDR content drawn darker by the
    headroom, highlights as bright as their multiple allows."""
    def code(light_or_code, sdr_code):
        if not hdr:
            return sdr_code
        light = headroom if light_or_code == "max" else (sdr_light(sdr_code) if light_or_code is None
                                                        else light_or_code)
        return hdr_code(light, headroom)
    grey = lambda c: (c, c, c)
    bg = code(None, HDR_BACKGROUND)
    text = code(None, 200)
    scene = {"background": grey(bg), "items": []}
    add = scene["items"].append
    add(("text", title, 10, grey(text), 80, 60))
    add(("text", "HDR: PANEL AT FULL, PICTURE DARKER, HIGHLIGHTS BRIGHTER" if hdr else
         "SDR: NORMAL BRIGHTNESS, EVERYTHING FROM WHITE UP IS THE SAME WHITE", 4, grey(text), 80, 170))
    size, gap = 300, 40
    x = (SW - len(HDR_PATCHES) * size - (len(HDR_PATCHES) - 1) * gap) // 2
    for label, light, sdr in HDR_PATCHES:
        c = code(light, sdr)
        add(("rect", x, 330, size, size, grey(c)))
        add(("text", label, 5, grey(text), x, 330 + size + 30))
        x += size + gap
    add(("text", "WATCH SDR WHITE: ABOUT THE SAME IN BOTH. WATCH 2X AND MAX: BRIGHTER IN HDR.", 4,
         grey(text), 80, 800))
    add(("text", "A = YES, HIGHLIGHTS BRIGHTER    X = NO DIFFERENCE    B = STOP", 4, grey(text), 80, 860))
    return scene


def dimming_verdict(build, read, answer, levels):
    """read: the panel read ({'values': {'54': '61'}} or {'error'} or None);
    answer: 'yes' = instant, 'no' = faded; levels: (wanted, got) per jump."""
    want = expected_wrctrl(build)
    got = (read or {}).get("values", {}).get("54")
    notes = []
    if got is None:
        notes.append("panel 54 not read" + (f" ({read['error']})" if read and "error" in read else ""))
    else:
        notes.append(f"panel 54 = {got} ({'dimming off' if got == '61' else 'dimming on' if got == '69' else '?'}"
                     f", this build should send {want})")
    followed = sum(1 for wanted, now in levels if wanted is not None and now == wanted)
    notes.append(f"bridge got {followed}/{len(levels)} levels")
    notes.append({"yes": "you saw instant changes", "no": "you saw fades"}.get(answer, "no answer"))
    instant_expected = want == "61"
    ok = ((got is None or got == want) and followed == len(levels) and len(levels) > 0
          and answer == ("yes" if instant_expected else "no"))
    return ok, "; ".join(notes)


def sensor_verdict(room_lux, samples, writes, answer):
    """samples: lux readings; writes: (wanted level change direction, bridge
    level change direction) per write, each -1/0/1."""
    notes, ok = [], True
    if not samples:
        return False, "no sensor readings"
    low, high = min(samples), max(samples)
    notes.append(f"room {room_lux:.1f} lux, readings {low:.1f}-{high:.1f}")
    covered = low < COVERED * room_lux
    if not covered:
        notes.append("the sensor never saw it covered")
        ok = False
    followed = sum(1 for wanted, got in writes if wanted == got)
    notes.append(f"bridge followed {followed}/{len(writes)} changes")
    ok &= len(writes) > 0 and followed == len(writes)
    notes.append({"yes": "you saw it dim", "no": "you saw no change"}.get(answer, "no answer"))
    return ok and answer == "yes", "; ".join(notes)


def edr_verdict(output, returncode):
    if "EDR STARTED" in output:                 # edr_check prints ffplay's messages after its verdict
        return True, next(line for line in output.splitlines() if "EDR STARTED" in line)
    if "EDR DID NOT START" in output:
        return False, "EDR did not start: KDE didn't raise the brightness"
    last = (output.strip().splitlines() or [f"exit {returncode}"])[-1]
    return None, f"not run: {last}"


def adaptive_verdict(samples):
    """samples: dicts with t, lux, brightness, level (bridge, or None), game.
    Did the brightness follow the sensor, and did the bridge follow the brightness?"""
    if len(samples) < 8:
        return False, ["too few samples: the logger didn't run long enough"]
    lux = [s["lux"] for s in samples if s.get("lux") is not None]
    bright = [s["brightness"] for s in samples]
    game = sum(1 for s in samples if s.get("game"))
    lines = [f"{len(samples)} samples over {samples[-1]['t'] - samples[0]['t']:.0f} s, "
             f"{100 * game // len(samples)}% of them in Game Mode",
             f"sensor {min(lux):.1f}-{max(lux):.1f} lux" if lux else "sensor: no readings",
             f"brightness {min(bright)}-{max(bright)}"]
    # Only Game Mode, and not its first seconds: entering and leaving it, each side sets its own
    # level (2026-12-11: Steam's slider on entry, KDE's on the way back), which says nothing
    # about adaptive brightness.
    entered = [b["t"] for a, b in zip(samples, samples[1:]) if b.get("game") and not a.get("game")]
    entered += [samples[0]["t"]] if samples[0].get("game") else []

    def settled(s):
        return s.get("game") and not any(t <= s["t"] < t + ADAPTIVE_SETTLE for t in entered)
    def value(s):                 # what the panel gets: the bridge's level (Steam may write it over AUX
        return s["level"] if s.get("level") is not None else s["brightness"]   # itself), else sysfs
    changes = [(a, b) for a, b in zip(samples, samples[1:])
               if (b["brightness"] != a["brightness"] or value(b) != value(a)) and settled(a) and settled(b)]
    # The brightness should go the way the light went over the few seconds before.
    agree = disagree = 0
    for a, b in changes:
        before = [s["lux"] for s in samples if a["t"] - 5 <= s["t"] <= a["t"] and s.get("lux") is not None]
        if len(before) < 2 or before[0] == before[-1]:
            continue
        light_up = before[-1] > before[0]
        if (value(b) > value(a)) == light_up:
            agree += 1
        else:
            disagree += 1
    lines.append(f"{len(changes)} brightness changes in Game Mode; {agree} went the way the light went, {disagree} the other way")
    # Bridge: after each sysfs change settles, does 0x320 move the same way?
    followed = checked = 0
    for a, b in changes:
        if b["brightness"] == a["brightness"]:
            continue                  # written to the bridge directly: nothing to follow
        after = [s for s in samples if b["t"] <= s["t"] <= b["t"] + 1.0 and s.get("level") is not None]
        if a.get("level") is None or not after:
            continue
        checked += 1
        if (after[-1]["level"] > a["level"]) == (b["brightness"] > a["brightness"]) and after[-1]["level"] != a["level"]:
            followed += 1
    lines.append(f"bridge level followed {followed}/{checked} changes")
    covered = bool(lux) and min(lux) < COVERED * max(lux)
    # 90%: as a Steam Deck OLED, Steam also writes DPCD 0x320 over AUX itself (2026-12-11), so the
    # bridge's level can briefly disagree with the kernel's value in a burst of writes.
    ok = game > 0 and covered and agree > 0 and agree >= 3 * disagree and followed >= 0.9 * checked
    if not game:
        lines.append("never saw Game Mode running: was the switch made while the logger ran?")
    if not covered:
        lines.append("the sensor never saw a big change: cover it completely for a few seconds")
    if not changes:
        lines.append("the brightness never changed in Game Mode: Steam didn't adjust it. Turn Adaptive "
                     "brightness off and back on in Settings > Display and move the slider once (it can be "
                     "on but idle)")
    return ok, lines


STRACE_CALL = re.compile(r'(?:^\d+ +)?(\d\d:\d\d:\d\d\.\d+) (\w+)\((\d+)<([^>]+)>(?:, "([^"]*)")?.*\) += (-?\d+)')
# with -xx every byte is \xNN, so a string never holds a quote


def unescape(text):
    """strace's -xx string ("\\x31\\x35") as bytes."""
    return bytes(int(h, 16) for h in re.findall(r"\\x([0-9a-f]{2})", text or ""))


def trace_summary(lines):
    """What the traced Steam read and wrote, per file: counts, values, times."""
    per, offsets = {}, {}
    for line in lines:
        seek = re.search(r"(?:_?llseek|lseek)\((\d+)<[^>]*>, (\d+)", line)
        if seek:
            offsets[seek.group(1)] = int(seek.group(2))
            continue
        m = STRACE_CALL.search(line)
        if not m:
            continue
        when, call, fd, path, data, result = m.groups()
        if "\\x" in path:                     # -xx escapes the -y file names too
            path = unescape(path).decode("ascii", "replace")
        kind = "read" if call in ("read", "pread64") else "write" if call in ("write", "pwrite64") else None
        if kind is None or int(result) < 0:
            continue
        entry = per.setdefault((os.path.basename(path), kind), {"n": 0, "first": when, "last": when, "values": []})
        entry["n"] += 1
        entry["last"] = when
        value = unescape(data).decode("ascii", "replace").strip() if data is not None else ""
        if path.startswith("/dev/"):
            at = re.search(r", \d+, (\d+)\) += ", line)       # pread64/pwrite64: the DPCD address
            address = int(at.group(1)) if at else offsets.get(fd)
            value = (f"{address:#05x}: " if address is not None else "") + unescape(data).hex(" ")
            if address is not None and not at:
                offsets[fd] = address + int(result)
        if value and (not entry["values"] or entry["values"][-1] != value):
            entry["values"].append(value)
    if not per:
        return ["nothing: Steam never touched the sensor, the backlight or the AUX device while traced"]
    out = []
    for (name, kind), e in sorted(per.items()):
        shown = ", ".join(e["values"][:8]) + (" ..." if len(e["values"]) > 8 else "")
        out.append(f"{kind:5} {name}: {e['n']} times, {e['first']} to {e['last']}" + (f"; values {shown}" if shown else ""))
    return out


# ---- hardware ------------------------------------------------------------------------------

class Backlight:
    def __init__(self, path=BACKLIGHT):
        self.path = path
        self.maximum = int(open(path + "max_brightness").read())
        self.original = self.get()
        self.levels = {}                # sysfs value -> the bridge level the driver sends for it

    def get(self):
        return int(open(self.path + "brightness").read())

    def set(self, value):
        value = max(1, min(self.maximum, int(value)))
        with open(self.path + "brightness", "w") as f:
            f.write(str(value))
        return value

    def restore(self):
        try:
            self.set(self.original)
        except OSError:
            pass


class BridgeLevel:
    """DPCD 0x320 over AUX: the level the driver last sent."""

    def __init__(self, dev):
        self.dev, self.fd = dev, None

    def read(self):
        try:
            if self.fd is None:
                self.fd = os.open(self.dev, os.O_RDWR)
            data = os.pread(self.fd, 4, LEVEL_DPCD)
            return int.from_bytes(data, "little") if len(data) == 4 else None
        except OSError:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            return None


def find_sensor():
    for path in sorted(glob.glob("/sys/bus/iio/devices/iio:device*/in_illuminance_input")):
        return path
    return None


def read_lux(path):
    try:
        return float(open(path).read())
    except (OSError, ValueError):
        return None


def sign(x):
    return (x > 0) - (x < 0)


def kde_auto_brightness(session, mode):
    """KDE's automatic brightness (it uses the same sensor): mode 'off' turns it
    off and returns whether it was on; 'on' turns it back on. None if KDE
    couldn't be asked."""
    code = (f"import sys; sys.dont_write_bytecode = True; sys.path.insert(0, {TOOLS!r}); "
            f"from decksight_lib import kde as h; "
            f"k = h.Kde(); was = h.saved(k)['automaticBrightness']; "
            f"k.change('autoBrightness.disable') if {mode == 'off'} and was else None; "
            f"k.change('autoBrightness.enable') if {mode == 'on'} else None; print(was)")
    try:
        result = subprocess.run(session._wrap(["python3", "-c", code], True), capture_output=True, text=True,
                                timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    out = result.stdout.strip().splitlines()
    return {"True": True, "False": False}.get(out[-1]) if out and not result.returncode else None


# ---- the console screen ----------------------------------------------------------------------

def paint(canvas, scene):
    canvas.screen_rect(0, 0, SW, SH, scene["background"])
    for item in scene["items"]:
        if item[0] == "rect":
            canvas.screen_rect(*item[1:])
        else:
            canvas.text(item[1], item[2], item[3], item[4], item[5])


def scene_text(title, lines, footer, colour=(230, 230, 230), background=(0, 0, 0), big=None):
    items = [("text", title, 8, (255, 255, 255), 80, 50)]
    y = 170
    if big:
        items.append(("text", big, 14, (255, 255, 255), 80, y))
        y += 150
    for line in lines:
        items.append(("text", line, 4, colour, 80, y))
        y += 50
    items.append(("text", footer, 4, (255, 210, 80), 80, SH - 90))
    return {"background": background, "items": items}


class Display:
    def __init__(self, rs, mc, fd, crtc, conn_id, flip, scene, hz=60, v_timing=None, gamescope=False):
        self.rs, self.mc, self.fd, self.crtc = rs, mc, fd, crtc
        self.screen = rs.Screen(mc, fd, mc.H_ACTIVE, mc.V_ACTIVE, flip)
        paint(self.screen.bufs[0]["canvas"], scene)
        self.screen.front = 0
        mode = mc.make_mode(hz, v_timing, gamescope)
        if mc.drm.drmModeSetCrtc(fd, crtc, self.screen.bufs[0]["fb"], 0, 0, ctypes.byref(ctypes.c_uint32(conn_id)),
                                 1, ctypes.byref(mode)):
            raise OSError(ctypes.get_errno(), f"the kernel refused {hz} Hz")

    def show(self, scene):
        """Draw into the back buffer and flip to it; returns once it is on screen."""
        back = 1 - self.screen.front
        paint(self.screen.bufs[back]["canvas"], scene)
        while select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 4096)
        if self.mc.drm.drmModePageFlip(self.fd, self.crtc, self.screen.bufs[back]["fb"],
                                       self.rs.DRM_MODE_PAGE_FLIP_EVENT, None):
            raise OSError(ctypes.get_errno(), "page flip failed")
        deadline = time.time() + self.rs.FLIP_TIMEOUT
        while time.time() < deadline:
            if select.select([self.fd], [], [], max(0.0, deadline - time.time()))[0]:
                if self.rs.parse_flip_events(os.read(self.fd, 4096)):
                    break
        self.screen.front = back

    def destroy(self):
        self.screen.destroy()


def answers(mc, inputs, ready):
    out = []
    for fd in ready:
        if fd == sys.stdin.fileno():
            out.append(STDIN_ANSWERS.get(sys.stdin.readline().strip().lower()))
            continue
        if fd not in inputs.fds:
            continue
        data = mc.read_events(inputs.fds, fd)
        for off in range(0, len(data) - mc.EVENT.size + 1, mc.EVENT.size):
            _, _, typ, code, val = mc.EVENT.unpack_from(data, off)
            if typ == EV_KEY and val == 1:
                out.append(ANSWER_KEYS.get(code))
    return [a for a in out if a]


class Run:
    def __init__(self, rs, mc, display, inputs, vt):
        self.rs, self.mc, self.display, self.inputs, self.vt = rs, mc, display, inputs, vt

    def ask(self, scene, tick=None, period=0.1, timeout=ANSWER_TIMEOUT, settle=1.0):
        """Show scene (a function: scene(state) -> scene) and call tick() every
        period; return 'yes'/'no', or None on a timeout. Presses in the first
        `settle` seconds are dropped (a press meant for the last question)."""
        self.inputs.flush()
        self.display.show(scene())
        start = last = time.time()
        while time.time() - start < timeout:
            if self.mc.active_vt() != self.vt:
                raise self.rs.Quit()
            ready, _, _ = select.select(self.inputs.watch(), [], [], period)
            for answer in answers(self.mc, self.inputs, ready):
                if answer == "quit":
                    raise self.rs.Quit()
                if time.time() - start >= settle:
                    return answer
            if tick and time.time() - last >= period:
                last = time.time()
                if tick():
                    self.display.show(scene())
        return None


# ---- the tests -------------------------------------------------------------------------------

def test_dimming(run, backlight, level, build, read):
    state = {"high": True, "at": 0.0}
    levels = []
    low, high = round(DIM_LOW * backlight.maximum), backlight.maximum

    def tick():
        now = time.time()
        if now - state["at"] < DIM_PERIOD:
            return False
        state["high"] = not state["high"]
        state["at"] = now
        wanted = backlight.set(high if state["high"] else low)
        time.sleep(LEVEL_WAIT)
        levels.append((backlight.levels.get(wanted), level.read()))
        return True

    def scene():
        return scene_text("1  DIMMING", [
            "THE BRIGHTNESS JUMPS BETWEEN LOW AND FULL EVERY 2 SECONDS.",
            "WITH DIMMING OFF EACH JUMP IS INSTANT. WITH DIMMING ON IT FADES.",
            "",
            "PANEL 54 READ BY THE BRIDGE: " + (read.get("values", {}).get("54") or "NOT READ").upper()
            + "   THIS BUILD SHOULD SEND " + expected_wrctrl(build),
        ], "A = INSTANT    X = IT FADES    B = STOP", background=(200, 200, 200), colour=(0, 0, 0),
            big="NOW FULL" if state["high"] else "NOW LOW")
    backlight.set(high)
    state["at"] = time.time()
    answer = run.ask(scene, tick)
    return dimming_verdict(build, read, answer, levels)


def calibrate(backlight, level, values):
    """The bridge level for each sysfs value, measured once (the driver's scale
    isn't 1:1 with millinits on every kernel)."""
    for value in values:
        backlight.set(value)
        time.sleep(LEVEL_WAIT)
        backlight.levels[value] = level.read()


def test_sensor(run, backlight, level, sensor):
    readings = []
    for _ in range(10):                 # the room's light: the median of 1 s
        lux = read_lux(sensor)
        if lux is not None:
            readings.append(lux)
        time.sleep(0.1)
    room = max(sorted(readings)[len(readings) // 2] if readings else 0.0, SENSOR_MIN_LUX)
    state = {"lux": room, "set": backlight.set(sensor_target(room, room, backlight.maximum)),
             "level": None, "pending": None}
    time.sleep(LEVEL_WAIT)
    state["level"] = level.read()
    samples, writes = [], []

    def tick():
        lux = read_lux(sensor)
        if lux is None:
            return False
        samples.append(lux)
        state["lux"] += SENSOR_SMOOTH * (lux - state["lux"])
        if state["pending"] is not None and time.time() >= state["pending"][1]:
            got = level.read()
            writes.append((state["pending"][0], sign((got or 0) - (state["level"] or 0))))
            state["level"], state["pending"] = got, None
        target = sensor_target(state["lux"], room, backlight.maximum)
        if state["pending"] is None and abs(target - state["set"]) > SENSOR_STEP * backlight.maximum:
            direction = sign(target - state["set"])
            state["set"] = backlight.set(target)
            state["pending"] = (direction, time.time() + LEVEL_WAIT)
        return True

    def scene():
        return scene_text("2  LIGHT SENSOR", [
            f"LUX {state['lux']:.1f}  ROOM {room:.1f}   BRIGHTNESS {100 * state['set'] // backlight.maximum} PERCENT",
            f"BRIDGE LEVEL {state['level'] if state['level'] is not None else '?'}   CHANGES {len(writes)}",
            "",
            "COVER THE FRONT OF THE DECK WITH YOUR HAND UNTIL LUX DROPS:",
            "THE SCREEN SHOULD DIM. UNCOVER IT: BRIGHT AGAIN. A DARK ROOM?",
            "SHINE A LIGHT ON THE FRONT INSTEAD: IT SHOULD GET BRIGHTER.",
        ], "A = IT CHANGED WITH THE LIGHT    X = NOTHING CHANGED    B = STOP")
    answer = run.ask(scene, tick, settle=3.0)
    return sensor_verdict(room, samples, writes, answer)


def test_hdr(run, backlight):
    base = round(HDR_BASE * backlight.maximum)
    headroom = backlight.maximum / base
    state = {"hdr": False, "at": 0.0}

    def scene():
        return hdr_scene(state["hdr"], headroom, "3  HDR" if state["hdr"] else "3  SDR")

    def tick():
        if time.time() - state["at"] < HDR_PERIOD:
            return False
        state["hdr"] = not state["hdr"]
        state["at"] = time.time()
        # Picture first, then the panel, both in the same frame time: going to
        # HDR the picture gets darker as the panel gets brighter.
        run.display.show(scene())
        backlight.set(backlight.maximum if state["hdr"] else base)
        return False

    backlight.set(base)
    state["at"] = time.time()
    answer = run.ask(scene, tick)
    note = {"yes": "you saw the highlights brighter than SDR white",
            "no": "you saw no difference"}.get(answer, "no answer")
    return answer == "yes", f"SDR at {round(100 * HDR_BASE)}% vs HDR at full ({headroom:.1f}x headroom); {note}"


def test_edr(session, out=print):
    clip = os.path.join(os.path.expanduser(f"~{session.user}"), "Downloads", "decksight-hdr-test", "exact.mp4")
    if not os.path.exists(clip):
        return None, "not run: no test clips (python3 firmware/tools/decksight.py test media, without sudo)"
    out("4 edr: playing the PQ clip on the desktop for about 25 s (KDE should raise the brightness)...")
    cmd = session._wrap([sys.executable, DECKSIGHT, "edr-check", "--brightness", "40"], True)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return False, "edr_check.py didn't finish in 120 s"
    output = result.stdout + result.stderr
    ok, note = edr_verdict(output, result.returncode)
    numbers = [line for line in output.splitlines() if line.startswith("before ")]
    return ok, note if not numbers else f"{note} ({numbers[-1]})"


def test_kde_hdr(session, out=print):
    """Test 3 again (kde_hdr.py): the same scene and backlight trick as `hdr`,
    but in an ordinary KWin window instead of taking the console."""
    out("kde: SDR and HDR patches in a window, not the console; press Enter/Y (brighter), "
        "N (no difference) or Esc (stop) in that window...")
    cmd = session._wrap([sys.executable, DECKSIGHT, "kde-hdr-check"], True)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return False, "kde-hdr-check didn't finish in 240 s"
    output = result.stdout + result.stderr
    last = (output.strip().splitlines() or [f"exit {result.returncode}"])[-1]
    return result.returncode == 0, last


# ---- the run -------------------------------------------------------------------------------

def read_firmware(mc):
    flash = mc.load_tool("decksight-bridge-flash")
    mailbox = flash.Mailbox()
    try:
        return decksight_version.read_live(mailbox)
    finally:
        mailbox.close()


def summary(meta, results):
    mark = {True: "PASS", False: "FAIL", None: "SKIPPED"}
    lines = [f"DeckSight feature test, {meta['started']}",
             f"firmware: {meta['firmware']}"]
    for n, name in enumerate(TESTS, 1):
        if name in results:
            ok, note = results[name]
            lines.append(f"{n} {name:8} {mark[ok]:8} {note}")
    if meta.get("stopped"):
        lines.append(f"stopped: {meta['stopped']}")
    return lines


def feature_test(rs, a):
    from . import drm as mc
    from . import snapshot as repro
    tests = [t for t in TESTS if t in (a.feature_test or DEFAULT_TESTS)]
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        # Suspending while we hold DRM master hung the Deck once: block sleep (the power key = stop).
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-feature-test",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    started = time.time()
    build, name = read_firmware(mc)
    firmware = decksight_version.describe(build, name)
    print(f"firmware: {firmware}")
    session = repro.Session(False)
    backlight = Backlight()
    level = BridgeLevel(repro.aux_device())
    sensor = find_sensor()
    results = {}
    console_tests = [t for t in tests if t not in ("edr", "kde")]
    if "sensor" in console_tests and not sensor:
        results["sensor"] = (None, "not run: no light sensor found")
        console_tests.remove("sensor")
    stopped = None
    if console_tests:
        stopped = console_phase(rs, mc, a, console_tests, build, backlight, level, sensor, session, results)
    if not stopped:
        if "edr" in tests:
            results["edr"] = test_edr(session)
        if "kde" in tests:
            results["kde"] = test_kde_hdr(session)
    folder, log_path, summary_path = rs.output_paths("-features")
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "build": build, "name": name, "stopped": stopped}
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "results": results}) + "\n")
    lines = summary(meta, results)
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if any(ok is False for ok, _ in results.values()) or stopped else 0


def console_phase(rs, mc, a, tests, build, backlight, level, sensor, session, results):
    """Take the console, run the console tests, give the desktop back. Returns
    why it stopped early, or None."""
    paused = subprocess.run(["systemctl", "is-active", "--quiet", rs.BRIGHTNESS_SERVICE]).returncode == 0
    if paused:
        subprocess.run(["systemctl", "stop", rs.BRIGHTNESS_SERVICE], check=True)
    kde_auto = kde_auto_brightness(session, "off") if "sensor" in tests else None
    reader = read = None
    if "dimming" in tests:
        if build in READS_BUILDS:
            try:
                reader = rs.PanelReader(mc.load_tool("decksight-panel-read"))
            except (Exception, SystemExit) as error:
                read = {"error": f"panel reader unavailable: {error}"}
        else:
            read = {"error": f"build {build:#04x} has no panel reader"}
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
          "Answer on the controller (A yes, X no, B stop) or keyboard (Enter/Y, N, Esc).")
    subprocess.run(["chvt", str(a.vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)

    class Legend(mc.Console):
        LEGEND = ("DeckSight feature test (the Deck shows each test and its question)\r\n"
                  "  A / Enter / Y = yes    X / N = no\r\n"
                  "  STOP: B / Esc / Q / power / Ctrl+Alt+F1 (the desktop is restored)\r\n\r\n")

    fd = display = saved = console = None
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
        if reader:
            reader.request()                    # read at this mode change's wake (one request only)
        display = Display(rs, mc, fd, crtc_id, conn_id, a.flip_text,
                          scene_text("DECKSIGHT FEATURE TEST", ["STARTING..."], "B = STOP"))
        run = Run(rs, mc, display, inputs, a.vt)
        if reader:
            time.sleep(3.0)
            read = reader.collect()
        calibrate(backlight, level, (round(DIM_LOW * backlight.maximum), backlight.maximum))
        for name in tests:
            print(f"{TESTS.index(name) + 1} {name}...", flush=True)
            if name == "dimming":
                results[name] = test_dimming(run, backlight, level, build, read or {})
            elif name == "sensor":
                results[name] = test_sensor(run, backlight, level, sensor)
            elif name == "hdr":
                results[name] = test_hdr(run, backlight)
            print(f"  {'PASS' if results[name][0] else 'FAIL'}: {results[name][1]}", flush=True)
            backlight.restore()
    except rs.Quit:
        stopped = "stopped by you"
    except KeyboardInterrupt:
        stopped = "stopped by you"
    except OSError as error:
        stopped = f"error: {error}"
    finally:
        backlight.restore()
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
        if reader:
            reader.close()
        time.sleep(rs.DESKTOP_SETTLE_SECONDS)
        backlight.restore()                     # KWin sets its own value when it gets the screen back
        if kde_auto:
            kde_auto_brightness(session, "on")
        if paused:
            subprocess.run(["systemctl", "start", rs.BRIGHTNESS_SERVICE])
    return stopped


# ---- Steam's adaptive brightness (Game Mode) -------------------------------------------------

ADAPTIVE_STEP, ADAPTIVE_GAME_EVERY = 0.25, 8
TRACE_AFTER = 6.0                       # seconds of Game Mode before Steam is traced (it starts up first)


def game_mode_running():
    for comm in glob.glob("/proc/[0-9]*/comm"):
        try:
            if open(comm).read().strip().startswith("gamescope"):
                return True
        except OSError:
            pass
    return False


def steam_pids():
    """The running Steam client(s) (not the web helper)."""
    out = subprocess.run(["pgrep", "-x", "steam"], capture_output=True, text=True).stdout.split()
    return [int(p) for p in out]


def traced_paths(sensor):
    paths = [BACKLIGHT + "brightness", "/dev/drm_dp_aux0"]
    if sensor:
        folder = os.path.dirname(os.path.realpath(sensor))
        paths += [os.path.join(folder, n) for n in ("in_illuminance_raw", "in_illuminance_input",
                                                    "in_illuminance_integration_time")]
    return paths


def start_trace(path, sensor):
    """strace the Steam client: only system calls touching the sensor, the
    backlight or the AUX device (-P), with file names (-y). None if no Steam."""
    pids = steam_pids()
    if not pids:
        return None
    cmd = ["strace", "-f", "-tt", "-y", "-xx", "-s", "32", "-e", "trace=openat,read,pread64,write,pwrite64,lseek,_llseek",
           "-o", path]
    for p in traced_paths(sensor):
        cmd += ["-P", p]
    for pid in pids:
        cmd += ["-p", str(pid)]
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def adaptive_log(path, minutes, trace=True):
    """The background logger: lux, brightness, the bridge's level, Game Mode.
    With trace, once Game Mode has run TRACE_AFTER seconds, strace Steam (path + .strace)."""
    from . import snapshot as repro
    sensor = find_sensor()
    level = BridgeLevel(repro.aux_device())
    end, n, game = time.time() + 60 * minutes, 0, False
    tracer, game_since = None, None
    with open(path, "a") as f:
        while time.time() < end:
            if n % ADAPTIVE_GAME_EVERY == 0:
                game = game_mode_running()
                game_since = (game_since or time.time()) if game else None
                if trace and game and tracer is None and time.time() - game_since >= TRACE_AFTER:
                    tracer = start_trace(path.rsplit(".", 1)[0] + ".strace", sensor) or False
            try:
                bright = int(open(BACKLIGHT + "brightness").read())
            except (OSError, ValueError):
                bright = None
            if bright is not None:
                f.write(json.dumps({"t": round(time.time(), 2), "lux": read_lux(sensor) if sensor else None,
                                    "brightness": bright, "level": level.read(), "game": game}) + "\n")
                f.flush()
            n += 1
            time.sleep(ADAPTIVE_STEP)
    if tracer:
        tracer.terminate()
    return 0


def adaptive_start(rs, minutes):
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    folder, log_path, _ = rs.output_paths("-adaptive")
    open(log_path, "w").close()
    rs.chown(folder, log_path)
    unit = "decksight-adaptive-" + datetime.datetime.now().strftime("%H%M%S")
    subprocess.run(["systemd-run", f"--unit={unit}", "--collect", "--quiet", sys.executable, DECKSIGHT, "test", "--",
                    "--adaptive-log", log_path, "--minutes", str(minutes)], check=True)
    print(f"Logging for {minutes} minutes to {log_path} (systemd unit {unit}).\n"
          "Now:\n"
          "  1. Switch to Game Mode.\n"
          "  2. Steam menu > Settings > Display: turn Adaptive brightness OFF and back ON, and move the\n"
          "     brightness slider once (2026-12-11: switched on but idle until toggled). Wait 10 s.\n"
          "  3. Cover the front of the Deck completely with your hand for 10 s, then uncover it for 10 s.\n"
          "     Do that 3 times. The screen should dim when covered and come back up after.\n"
          "  4. Turn Adaptive brightness back off if you don't use it, then switch back to Desktop Mode.\n"
          "  5. Run: sudo python3 firmware/tools/decksight.py test adaptive-report\n"
          f"(To stop the logger early: sudo systemctl stop {unit})")
    return 0


def adaptive_report(rs, path=None):
    folder = os.path.join(rs.user_home(), rs.SUITE_DIR)
    if path is None:
        logs = sorted(glob.glob(os.path.join(folder, "*-adaptive.jsonl")), key=os.path.getmtime)
        if not logs:
            sys.exit(f"no adaptive logs in {folder}: run --adaptive-test first")
        path = logs[-1]
    samples = []
    with open(path) as f:
        for line in f:
            try:
                samples.append(json.loads(line))
            except ValueError:
                pass
    ok, lines = adaptive_verdict(samples)
    print(f"Steam adaptive brightness, log {path}")
    print("\n".join("  " + line for line in lines))
    trace = path.rsplit(".", 1)[0] + ".strace"
    if os.path.exists(trace):
        with open(trace, errors="replace") as f:
            print(f"What Steam did with the sensor, backlight and AUX in Game Mode ({trace}):")
            print("\n".join("  " + line for line in trace_summary(f.read().splitlines())))
    print("PASS: the brightness followed the sensor and the bridge followed the brightness" if ok else
          "FAIL (see above)")
    return 0 if ok else 1


# ---- touchscreen-in-Game-Mode diagnostic (one-off) -------------------------------------------

TOUCH_DIAG_STEP = 1.0
TOUCH_DIAG_REGS = (0x9D, 0x9E, 0x9F, 0xB0, 0xB1)      # panel timing, lane-rate/MCU state, lane
                                                       # rate %, SW_PANEL_INFO_0/1 (DSI burst bit)


def touch_diag_log(path, minutes):
    """The background logger: AUX DPCD link state and the EC's DSI-side panel
    registers, with the Game Mode flag, every second. Survives a Game Mode
    switch because it's started as its own systemd unit from Desktop Mode
    (see touch_diag_start); read the .jsonl back after switching back."""
    from . import drm as mc
    from . import snapshot as repro
    dev = repro.aux_device()
    end = time.time() + 60 * minutes
    with open(path, "a") as f:
        while time.time() < end:
            game = game_mode_running()
            dec = repro.decode(repro.read_dpcd(dev))
            regs = {}
            try:
                flash = mc.load_tool("decksight-bridge-flash")
                mailbox = flash.Mailbox()
                try:
                    for reg in TOUCH_DIAG_REGS:
                        regs[f"{reg:#04x}"] = mailbox.read8(0x01, reg)
                finally:
                    mailbox.close()
            except Exception as error:
                regs = {"error": str(error)}
            dbg = repro.read_debugfs()
            f.write(json.dumps({"t": round(time.time(), 2), "game": game,
                                "lanes": dec.get("lanes"), "link_rate_gbps": dec.get("link_rate_gbps"),
                                "link_ok": dec.get("link_ok"), "ec": regs,
                                "link_settings": dbg.get("link_settings"), "output_bpc": dbg.get("output_bpc"),
                                "psr_state": dbg.get("psr_state"), "replay_state": dbg.get("replay_state"),
                                "state": dbg.get("state")}) + "\n")
            f.flush()
            time.sleep(TOUCH_DIAG_STEP)
    return 0


def touch_diag_start(rs, minutes):
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    folder, log_path, _ = rs.output_paths("-touch-diag")
    open(log_path, "w").close()
    rs.chown(folder, log_path)
    unit = "decksight-touch-diag-" + datetime.datetime.now().strftime("%H%M%S")
    subprocess.run(["systemd-run", f"--unit={unit}", "--collect", "--quiet", sys.executable, DECKSIGHT, "test", "--",
                    "--touch-diag-log", log_path, "--minutes", str(minutes)], check=True)
    print(f"Logging for {minutes} minutes to {log_path} (systemd unit {unit}).\n"
          "This keeps running across a Game Mode switch - it doesn't need a terminal there.\n"
          "Now switch to Game Mode yourself (with whichever Lua you want to test), use it for a\n"
          "bit, then switch back to Desktop Mode and send me the log file.\n"
          f"(To stop the logger early: sudo systemctl stop {unit})")
    return 0
