"""DeckSight Tests: a controller menu for the tests that need no root.

Runs as a non-Steam game in Game Mode (or as a window in Desktop Mode):

  python3 firmware/tools/decksight.py menu                  start the menu
  python3 firmware/tools/decksight.py menu --add-to-steam   add "DeckSight Tests" to Steam (run once, no sudo)
  python3 firmware/tools/decksight.py menu --remove         undo --add-to-steam (then remove the shortcut in Steam)
  python3 firmware/tools/decksight.py menu --snapshot DIR   draw every screen to PNGs (no window)

Nothing here needs root: the screen brightness (writable by the deck user), the
battery, the light sensor, the controller and the touchscreen. The bridge is
never read or written; the tests that need it run from Konsole in Desktop Mode
(see firmware/TESTS.md). Results go to ~/decksight-suite/<time>-menu-<test>.txt.

Controller: D-pad moves, A runs / answers yes, B goes back, X and Y as each
test says. In Desktop Mode the keyboard works too (arrows, Enter, Esc, X, Y).
"""

import argparse
import glob
import math
import os
import re
import struct
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(os.path.dirname(HERE), "decksight.py")
RESULTS = os.path.expanduser("~/decksight-suite")
BACKLIGHT = "/sys/class/backlight/amdgpu_bl0/"
BATTERY = "/sys/class/power_supply/BAT1/"
GAMESCOPE_SCRIPT = os.path.expanduser("~/.config/gamescope/scripts/DeckSight.lua")
DESIGN_W, DESIGN_H = 1280, 720

# colours (same as the canvas mock-up)
BG, PANEL, LINE = "#0E1116", "#151A21", "#232934"
TEXT, MUTED, SUB = "#E8ECF2", "#9AA4B2", "#B4BDC9"
ACCENT, SELECT, GOOD, WARN, DIM = "#4FA3FF", "#1D3550", "#8FE0AE", "#F0B46E", "#7C8592"
BUTTON_COLOURS = {"A": "#3E8E5A", "B": "#B8483F", "X": "#2F6FD0", "Y": "#C79A2B"}


def rgb(colour):
    colour = colour.lstrip("#")
    return tuple(int(colour[i:i + 2], 16) / 255 for i in (0, 2, 4))


# --- hardware (all readable or writable as the deck user) -----------------------

class Backlight:
    """The kernel's brightness setting. Game Mode writes it too (the slider,
    adaptive brightness), so every test reads it back and puts it back at the end."""

    def __init__(self, path=BACKLIGHT):
        self.path = path
        self.maximum = int(open(path + "max_brightness").read())
        self.original = self.get()

    def get(self):
        return int(open(self.path + "brightness").read())

    def set_fraction(self, fraction):
        return self.set_value(round(self.maximum * fraction))

    def set_value(self, value):
        value = max(1, min(self.maximum, value))
        with open(self.path + "brightness", "w") as f:
            f.write(str(value))
        return value

    def restore(self):
        try:
            with open(self.path + "brightness", "w") as f:
                f.write(str(self.original))
        except OSError:
            pass


class Battery:
    def __init__(self, path=BATTERY):
        self.path = path

    def _read(self, name):
        with open(self.path + name) as f:
            return f.read().strip()

    def discharging(self):
        return self._read("status") == "Discharging"

    def watts(self):
        """Whole-Deck power (W), or None while charging or full."""
        if not self.discharging():
            return None
        return abs(int(self._read("current_now"))) * int(self._read("voltage_now")) / 1e12


class LightSensor:
    def __init__(self):
        found = sorted(glob.glob("/sys/bus/iio/devices/iio:device*/in_illuminance_input"))
        self.path = found[0] if found else None

    def lux(self):
        if not self.path:
            return None
        try:
            return float(open(self.path).read())
        except (OSError, ValueError):
            return None


EVENT = struct.Struct("llHHi")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_HAT0X, ABS_HAT0Y = 16, 17
KEYS = {304: "A", 305: "B", 307: "X", 308: "Y",          # gamepad (Steam's virtual pad and the Deck's own)
        544: "up", 545: "down", 546: "left", 547: "right",
        28: "A", 96: "A", 1: "B", 14: "B", 45: "X", 21: "Y",  # keyboard: Enter, Esc, Backspace, X, Y
        103: "up", 108: "down", 105: "left", 106: "right"}
SKIP_DEVICES = ("mouse", "cecd", "dp-", "hdmi", "video bus", "touchscreen", "pen", "fts3528", "headset")
REPEAT_S = 0.12                 # the same button from two devices (or a bounce) within this counts once


def _has_key(dev, code):
    try:
        words = open(f"/sys/class/input/{dev}/device/capabilities/key").read().split()
    except OSError:
        return False
    idx = len(words) - 1 - code // 64
    return idx >= 0 and int(words[idx], 16) >> (code % 64) & 1


class Buttons:
    """Controller and keyboard buttons, read from evdev (the deck user is in the
    input group). Steam's virtual pad reports the D-pad as a hat."""

    def __init__(self):
        self.fds = {}
        for path in sorted(glob.glob("/dev/input/event*")):
            dev = os.path.basename(path)
            try:
                name = open(f"/sys/class/input/{dev}/device/name").read().strip()
            except OSError:
                continue
            if any(k in name.lower() for k in SKIP_DEVICES):
                continue
            if _has_key(dev, 304) or _has_key(dev, 28):
                try:
                    self.fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = name
                except OSError:
                    pass
        self.last = {}

    def _emit(self, out, name, now):
        if now - self.last.get(name, -1) >= REPEAT_S:
            out.append(name)
        self.last[name] = now

    def poll(self, now=None):
        now = time.monotonic() if now is None else now
        out = []
        for fd in list(self.fds):
            try:
                data = os.read(fd, EVENT.size * 64)
            except BlockingIOError:
                continue
            except OSError:
                self.fds.pop(fd, None)
                continue
            for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                _, _, typ, code, value = EVENT.unpack_from(data, off)
                if typ == EV_KEY and value == 1 and code in KEYS:
                    self._emit(out, KEYS[code], now)
                elif typ == EV_ABS and code in (ABS_HAT0X, ABS_HAT0Y) and value:
                    self._emit(out, {(16, -1): "left", (16, 1): "right",
                                     (17, -1): "up", (17, 1): "down"}[(code, max(-1, min(1, value)))], now)
        return out

    def close(self):
        for fd in self.fds:
            os.close(fd)
        self.fds = {}


class Touch:
    """The raw touchscreen (read-only, never grabbed). If Game Mode holds it, no
    reports arrive; the log then says so."""

    def __init__(self, w, h):
        from . import touch_test as tt
        self.tt = tt
        self.w, self.h = w, h
        self.fd = os.open(tt.find_touch_device(), os.O_RDONLY | os.O_NONBLOCK)
        self.xmax = tt.get_absinfo(self.fd, tt.ABS_MT_POSITION_X) or 1
        self.ymax = tt.get_absinfo(self.fd, tt.ABS_MT_POSITION_Y) or 1
        self.swap = self.xmax < self.ymax           # device portrait, window landscape
        self.slot, self.raw, self.frames = 0, {}, []

    def map_point(self, x, y):
        xmax, ymax = self.xmax, self.ymax
        if self.swap:                               # portrait chip, landscape picture: rotate
            x, y, xmax, ymax = y, xmax - x, ymax, xmax
        return x / xmax * self.w, y / ymax * self.h

    def poll(self):
        tt = self.tt
        try:
            data = os.read(self.fd, EVENT.size * 64)
        except (BlockingIOError, OSError):
            data = b""
        for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
            sec, usec, typ, code, val = EVENT.unpack_from(data, off)
            if typ == EV_SYN and code == 0 and self.raw:
                self.frames.append((sec + usec / 1e6,
                                    {s: self.map_point(x, y) for s, (x, y) in self.raw.items()}))
            if typ != EV_ABS:
                continue
            if code == tt.ABS_MT_SLOT:
                self.slot = val
            elif code == tt.ABS_MT_TRACKING_ID:
                if val == -1:
                    self.raw.pop(self.slot, None)
                else:
                    self.raw.setdefault(self.slot, [0, 0])
            elif code == tt.ABS_MT_POSITION_X:
                self.raw.setdefault(self.slot, [0, 0])[0] = val
            elif code == tt.ABS_MT_POSITION_Y:
                self.raw.setdefault(self.slot, [0, 0])[1] = val
        return {s: self.map_point(x, y) for s, (x, y) in self.raw.items()}

    def close(self):
        os.close(self.fd)


def sleep_offset():
    """Seconds the Deck has spent asleep since boot: grows by the sleep time after each wake."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


def gamescope_script():
    try:
        with open(GAMESCOPE_SCRIPT) as f:
            text = f.read()
    except OSError:
        return "no DeckSight Gamescope script installed"
    for line in text.splitlines():
        if "85" in line and "refresh" in line.lower():
            return "DeckSight Gamescope script (85 Hz)"
    return "DeckSight Gamescope script"


class Hardware:
    """Everything the tests touch, opened lazily so a missing part only stops the test that needs it."""

    def __init__(self):
        self._backlight = None
        self.battery = Battery()
        self.sensor = LightSensor()

    @property
    def backlight(self):
        if self._backlight is None:
            self._backlight = Backlight()
        return self._backlight

    def restore(self):
        if self._backlight is not None:
            self._backlight.restore()
            self._backlight = None

    def touch(self, w, h):
        return Touch(w, h)


# --- drawing ---------------------------------------------------------------------

class Painter:
    """Cairo + Pango in design units (1280x720, scaled to fit and centred)."""

    def __init__(self, cr, w, h):
        import gi
        gi.require_version("Pango", "1.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import Pango, PangoCairo
        self.Pango, self.PangoCairo = Pango, PangoCairo
        self.cr, self.w, self.h = cr, w, h
        self.scale = min(w / DESIGN_W, h / DESIGN_H)
        self.ox = (w - DESIGN_W * self.scale) / 2
        self.oy = (h - DESIGN_H * self.scale) / 2

    def fill_screen(self, colour):
        cr = self.cr
        cr.save()
        cr.identity_matrix()
        cr.set_source_rgb(*(rgb(colour) if isinstance(colour, str) else colour))
        cr.paint()
        cr.restore()

    def design(self):
        cr = self.cr
        cr.identity_matrix()
        cr.translate(self.ox, self.oy)
        cr.scale(self.scale, self.scale)

    def screen(self):
        self.cr.identity_matrix()

    def rect(self, x, y, w, h, colour, radius=0):
        cr = self.cr
        cr.set_source_rgb(*(rgb(colour) if isinstance(colour, str) else colour))
        if radius:
            r = min(radius, w / 2, h / 2)
            cr.new_sub_path()
            cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
            cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
            cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
            cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
            cr.close_path()
        else:
            cr.rectangle(x, y, w, h)
        cr.fill()

    def circle(self, x, y, r, colour):
        self.cr.set_source_rgb(*rgb(colour))
        self.cr.arc(x, y, r, 0, 2 * math.pi)
        self.cr.fill()

    def text(self, x, y, s, size=16, colour=TEXT, bold=False, mono=False, width=None, align="left"):
        """Draws s with its top-left at (x, y); returns the height used."""
        Pango = self.Pango
        layout = self.PangoCairo.create_layout(self.cr)
        family = "monospace" if mono else "Noto Sans, sans-serif"
        desc = Pango.FontDescription.from_string(f"{family} {'Bold' if bold else ''} {size}px")
        layout.set_font_description(desc)
        if width:
            layout.set_width(int(width * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            layout.set_alignment({"left": Pango.Alignment.LEFT, "center": Pango.Alignment.CENTER,
                                  "right": Pango.Alignment.RIGHT}[align])
        layout.set_text(s, -1)
        tw, th = layout.get_pixel_size()
        if not width and align != "left":
            x -= tw if align == "right" else tw / 2
        self.cr.move_to(x, y)
        self.cr.set_source_rgb(*rgb(colour))
        self.PangoCairo.show_layout(self.cr, layout)
        return th

    def text_width(self, s, size=16, bold=False):
        layout = self.PangoCairo.create_layout(self.cr)
        layout.set_font_description(self.Pango.FontDescription.from_string(
            f"Noto Sans, sans-serif {'Bold' if bold else ''} {size}px"))
        layout.set_text(s, -1)
        return layout.get_pixel_size()[0]

    def button(self, x, y, letter):
        self.circle(x + 13, y + 13, 13, BUTTON_COLOURS[letter])
        self.text(x + 13, y + 4, letter, 13, "#14110A" if letter == "Y" else "#FFFFFF", bold=True, align="center")

    def hints(self, x, y, items, colour=SUB):
        """items: [(letter or 'dpad', label)]; returns the x after the last one."""
        for letter, label in items:
            if letter == "dpad":
                self.text(x, y + 3, "D-pad", 14, colour, bold=True)
                x += self.text_width("D-pad", 14, True) + 8
            else:
                self.button(x, y, letter)
                x += 34
            self.text(x, y + 4, label, 14, colour)
            x += self.text_width(label, 14) + 26
        return x

    def hints_width(self, items):
        width = 0
        for letter, label in items:
            width += (self.text_width("D-pad", 14, True) + 8 if letter == "dpad" else 34)
            width += self.text_width(label, 14) + 26
        return width - 26

    def footer(self, items, y=DESIGN_H - 48):
        self.rect(0, y - 14, DESIGN_W, 1, LINE)
        self.hints(40, y, items)

    def crumbs(self, parts):
        self.rect(0, 75, DESIGN_W, 1, LINE)
        x = 40
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            self.text(x, 28, part, 14, TEXT if last else MUTED, bold=last)
            x += self.text_width(part, 14, last) + 10
            if not last:
                self.text(x, 28, "›", 14, MUTED)
                x += 18

    def overlay(self, lines, items, dark=False):
        """A small strip at the bottom of a test picture: one or two lines + button hints."""
        fg, bg = (TEXT, "#1A1F27") if dark else ("#2B3038", "#F1F2F4")
        lines = [(s, 15, fg) if isinstance(s, str) else (s[0], s[1], "#6B7280") for s in lines]
        width = max([self.hints_width(items)] + [self.text_width(s, size) for s, size, _ in lines]) + 48
        h = 16 + sum(size + 9 for _, size, _ in lines) + 26 + 16
        x, y = (DESIGN_W - width) / 2, DESIGN_H - 24 - h
        self.rect(x, y, width, h, bg, radius=14)
        ty = y + 14
        for s, size, colour in lines:
            self.text(DESIGN_W / 2, ty, s, size, colour, align="center")
            ty += size + 9
        self.hints((DESIGN_W - self.hints_width(items)) / 2, ty + 2, items, fg)


# --- screens ---------------------------------------------------------------------

class Screen:
    animated = False            # redraw every frame (else only after input or a tick that asks)

    def __init__(self, app):
        self.app = app

    def on_button(self, b):
        pass

    def tick(self, now):
        """Called every frame; return True to redraw."""
        return False

    def frame(self, t):
        """Called with each frame's presentation time (refresh test)."""

    def draw(self, p):
        pass

    def leave(self):
        pass


class Item:
    def __init__(self, key, name, time_, desc, make=None):
        self.key, self.name, self.time, self.desc = key, name, time_, desc
        self.make = make


def menu_columns():
    game = [
        ("RELEASE TESTS", [
            Item("wake", "Sleep and wake ×20", "6 min",
                 "Sleep with the power button and wake it again, 20 times. You mark each wake good, colour cast or static.",
                 make=lambda app: WakeTest(app)),
            Item("refresh", "Refresh rates 40–85 Hz", "3 min",
                 "Change the refresh rate in Steam's Performance menu. The test reads the panel's real rate each time; you rate the picture.",
                 make=lambda app: RefreshTest(app)),
            Item("adaptive", "Adaptive brightness", "2 min",
                 "Follows the light sensor and the brightness while you cover the sensor, to check Steam's adaptive brightness reacts.",
                 make=lambda app: AdaptiveTest(app)),
        ]),
        ("PICTURE", [
            Item("bars", "Low-brightness bars", "2 min",
                 "White and grey at low brightness. Look for faint horizontal bars (a frame of the wrong length).",
                 make=lambda app: BarsTest(app)),
            Item("hdr", "HDR vs SDR", "1 min",
                 "A moving HDR10 test video (the format films and most games use) and its SDR twin. A switches; "
                 "above 203 nits SDR is flat white, HDR keeps getting brighter.",
                 make=lambda app: HdrVideoTest(app)),
        ]),
        ("BRIGHTNESS", [
            Item("steps", "Brightness by hand", "1-2 min",
                 "White screen; you press up and down on the D-pad to change the brightness and check each step is brighter.",
                 make=lambda app: StepsTest(app)),
            Item("power", "Battery power per level", "2 min",
                 "Measures the Deck's battery draw on white at five brightness levels. Unplug the charger first.",
                 make=lambda app: PowerTest(app)),
            Item("light", "Measure brightness", "5 min",
                 "Real nits at 10 brightness levels: 14 RAW phone photos of the Deck next to a Pixel Tablet "
                 "(about 500 nits). The light-meter command reads the photos afterwards.",
                 make=lambda app: LightMeterTest(app)),
        ]),
        ("TOUCH", [
            Item("touch", "Touch log", "until B",
                 "Draws your touches and counts jumps and flickers. Slide one finger slowly over the screen.",
                 make=lambda app: TouchTest(app)),
        ]),
    ]
    more = [
        ("MORE", [
            Item("last", "Last results", "", "The results this menu saved, newest first.",
                 make=lambda app: ResultsList(app)),
            Item("exit", "Exit", "", "Close DeckSight Tests.", make=lambda app: app.quit() or None),
        ]),
    ]
    return [game, more]


class MenuScreen(Screen):
    def __init__(self, app):
        super().__init__(app)
        self.columns = menu_columns()
        self.flat = [(c, it) for c, col in enumerate(self.columns) for _, items in col for it in items]
        self.index = 0

    def on_button(self, b):
        col, item = self.flat[self.index]
        if b in ("up", "down"):
            same = [i for i, (c, _) in enumerate(self.flat) if c == col]
            pos = same.index(self.index) + (1 if b == "down" else -1)
            self.index = same[pos % len(same)]
        elif b in ("left", "right"):
            target = 1 - col
            mine = [i for i, (c, _) in enumerate(self.flat) if c == col].index(self.index)
            other = [i for i, (c, _) in enumerate(self.flat) if c == target]
            self.index = other[min(mine, len(other) - 1)]
        elif b == "A":
            if item.make:
                screen = item.make(self.app)
                if screen is not None:
                    self.app.push(screen)
        elif b == "B":
            self.app.quit()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.text(40, 22, "DECKSIGHT TESTS", 24, TEXT, bold=True)
        x = DESIGN_W - 40
        for label, colour in reversed([(gamescope_script(), "#CFE3FA"), ("No root needed", GOOD)]):
            w = p.text_width(label, 14) + 24
            x -= w
            p.rect(x, 22, w, 30, "#17212E" if colour != GOOD else "#12261B", radius=15)
            p.text(x + 12, 27, label, 14, colour)
            x -= 10
        p.rect(0, 75, DESIGN_W, 1, LINE)
        col_w = (DESIGN_W - 80 - 40) / 2
        for c, col in enumerate(self.columns):
            x, y = 40 + c * (col_w + 40), 96
            for title, items in col:
                p.text(x + 14, y, title, 12, MUTED, bold=True)
                y += 20
                for it in items:
                    on = self.flat[self.index][1] is it
                    if on:
                        p.rect(x, y, col_w, 38, SELECT, radius=8)
                        p.cr.set_source_rgb(*rgb(ACCENT))
                        p.cr.set_line_width(2)
                        p.cr.rectangle(x + 1, y + 1, col_w - 2, 36)
                        p.cr.stroke()
                    p.circle(x + 17, y + 19, 3, ACCENT if on else "#3A4454")
                    p.text(x + 30, y + 8, it.name, 16, TEXT)
                    if it.time:
                        p.text(x + col_w - 14, y + 10, it.time, 13, "#CFE3FA" if on else DIM, mono=True,
                               align="right")
                    y += 37
                y += 8
        item = self.flat[self.index][1]
        p.rect(40, 540, DESIGN_W - 80, 98, PANEL, radius=10)
        p.text(58, 552, item.name, 15, TEXT, bold=True)
        p.text(58, 576, item.desc, 14, SUB, width=DESIGN_W - 116)
        p.footer([("A", "Run"), ("B", "Exit"), ("dpad", "Move")])


class ResultsList(Screen):
    def __init__(self, app):
        super().__init__(app)
        self.files = sorted(glob.glob(os.path.join(RESULTS, "*-menu-*.txt")), reverse=True)[:10]
        self.index = 0

    def on_button(self, b):
        if b == "B":
            self.app.pop()
        elif self.files and b in ("up", "down"):
            self.index = (self.index + (1 if b == "down" else -1)) % len(self.files)
        elif self.files and b == "A":
            self.app.push(TextScreen(self.app, os.path.basename(self.files[self.index]),
                                     open(self.files[self.index]).read()))

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs(["MORE", "Last results"])
        if not self.files:
            p.text(40, 110, "No results yet. Each test saves one in ~/decksight-suite.", 18, SUB)
        for i, path in enumerate(self.files):
            y = 100 + i * 42
            if i == self.index:
                p.rect(40, y, DESIGN_W - 80, 38, SELECT, radius=8)
            p.text(56, y + 9, os.path.basename(path), 16, TEXT, mono=True)
        p.footer([("A", "Open"), ("B", "Back"), ("dpad", "Move")])


class TextScreen(Screen):
    def __init__(self, app, title, body):
        super().__init__(app)
        self.title, self.lines, self.top = title, body.splitlines(), 0

    def on_button(self, b):
        if b in ("B", "A"):
            self.app.pop()
        elif b == "down":
            self.top = min(max(0, len(self.lines) - 20), self.top + 10)
        elif b == "up":
            self.top = max(0, self.top - 10)

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs(["Last results", self.title])
        for i, line in enumerate(self.lines[self.top:self.top + 25]):
            p.text(40, 92 + i * 21, line[:150], 14, TEXT, mono=True)
        p.footer([("B", "Back"), ("dpad", "Scroll")])


class IntroScreen(Screen):
    def __init__(self, app, test):
        super().__init__(app)
        self.test = test

    def on_button(self, b):
        if b == "B":
            self.app.pop()
        elif b == "A":
            problem = self.test.check()
            if problem:
                self.app.replace(MessageScreen(self.app, self.test.title, problem))
            else:
                self.app.replace(self.test)
                self.test.start()

    def draw(self, p):
        t = self.test
        p.fill_screen(BG)
        p.design()
        p.crumbs([t.section, t.title])
        p.text(40, 106, t.title, 34, TEXT, bold=True)
        y = 160 + p.text(40, 160, t.intro, 17, "#C3CBD6", width=560)
        y += 18
        for i, step in enumerate(t.steps, 1):
            y += p.text(40, y, f"{i}.  {step}", 16, TEXT, width=560) + 8
        p.text(660, 106, "BUTTONS DURING THE TEST", 12, MUTED, bold=True)
        y = 134
        for letter, label in t.keys:
            p.rect(660, y, 580, 50, PANEL, radius=10)
            if letter == "dpad":
                p.text(678, y + 14, "D-pad", 15, TEXT, bold=True)
            else:
                p.button(678, y + 12, letter)
            p.text(740, y + 14, label, 16, TEXT)
            y += 58
        p.text(660, y + 8, f"About {t.duration}. {t.where}", 14, SUB, width=580)
        p.footer([("A", "Start"), ("B", "Back")])


class MessageScreen(Screen):
    def __init__(self, app, title, message):
        super().__init__(app)
        self.title, self.message = title, message

    def on_button(self, b):
        if b in ("A", "B"):
            self.app.pop()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs([self.title])
        p.text(40, 110, "Can't start this test", 30, WARN, bold=True)
        p.text(40, 160, self.message, 18, TEXT, width=1100)
        p.footer([("B", "Back")])


class ResultScreen(Screen):
    def __init__(self, app, test, headline, lines, path):
        super().__init__(app)
        self.test, self.headline, self.lines, self.path = test, headline, lines, path

    def on_button(self, b):
        if b == "B":
            self.app.pop()
        elif b == "A":
            again = type(self.test)(self.app)
            self.app.replace(IntroScreen(self.app, again))

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs([self.test.section, self.test.title, "Result"])
        p.text(40, 104, self.headline, 28, TEXT, bold=True, width=1200)
        p.rect(40, 160, DESIGN_W - 80, 400, PANEL, radius=12)
        for i, line in enumerate(self.lines[:16]):
            p.text(60, 176 + i * 23, line, 15, TEXT, mono=True)
        p.text(40, 580, "Saved to " + (self.path.replace(os.path.expanduser("~"), "~") if self.path
                                       else "(not saved: " + RESULTS + " isn't writable)"), 14, MUTED)
        p.footer([("A", "Run again"), ("B", "Back to menu")])


# --- the tests -------------------------------------------------------------------

class Test(Screen):
    key = ""
    section = ""
    title = ""
    intro = ""
    steps = ()
    keys = ()
    duration = ""
    where = "Deck screen only; Game Mode or Desktop Mode."
    uses_backlight = False

    def __init__(self, app):
        super().__init__(app)
        self.hw = app.hw
        self.log = []
        self.started = None

    def check(self):
        """None if the test can run, else why not."""
        if self.uses_backlight:
            try:
                bl = self.hw.backlight
                bl.set_fraction(bl.get() / bl.maximum)
            except OSError as e:
                return f"The brightness setting isn't writable ({e}). Is this the deck user?"
        return None

    def start(self):
        self.started = self.app.clock()

    def note(self, line):
        self.log.append(f"{self.app.clock() - (self.started or self.app.clock()):7.1f} s  {line}")

    def set_level(self, fraction):
        """Sets the brightness; tick() notes it if Game Mode changes it afterwards."""
        self.wanted = self.hw.backlight.set_fraction(fraction)
        self.next_check = self.app.clock() + 1.0
        return self.wanted

    def tick(self, now):
        wanted = getattr(self, "wanted", None)
        if wanted is not None and now >= self.next_check:
            self.next_check = now + 1.0
            try:
                actual = self.hw.backlight.get()
            except OSError:
                return False
            if actual != wanted:
                self.note(f"brightness changed by something else: set {wanted}, now {actual}")
                self.overridden = getattr(self, "overridden", 0) + 1
                self.wanted = actual
        return False

    def override_banner(self, p):
        """A warning strip while something else (Steam's adaptive brightness) changes the brightness."""
        if not getattr(self, "overridden", 0):
            return
        p.rect(0, 0, DESIGN_W, 56, "#5A2A12")
        p.text(DESIGN_W / 2, 16, "Something else changed the brightness. Turn off Adaptive Brightness "
                                 "(Steam › Settings › Display), then run this again.", 16, "#FFE2C4",
               bold=True, align="center")

    def finish(self, headline, summary):
        self.hw.restore()
        if getattr(self, "overridden", 0):
            summary = summary + [f"warning: the brightness was changed by something else "
                                 f"{self.overridden} time(s) during the test (see the log)"]
        lines = [f"DeckSight menu: {self.title}", time.strftime("%Y-%m-%d %H:%M:%S"),
                 gamescope_script(), f"session: {self.app.session}", "", headline, ""] + summary
        if self.log:
            lines += ["", "log:"] + self.log
        path = save_result(self.key, lines)
        self.app.replace(ResultScreen(self.app, self, headline, summary, path))

    def leave(self):
        self.hw.restore()


def kde_display_settings():
    """`kscreen-doctor -o` (KDE's display settings), or None outside KDE / if it fails."""
    import subprocess
    try:
        out = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return re.sub(r"\x1b\[[0-9;]*m", "", out)


def kde_display_problems(text):
    """What in KDE's settings for the built-in screen (eDP) would change the brightness or white."""
    if not text:
        return []
    block = re.search(r"Output: \d+ eDP\S*(.*?)(?=\nOutput: |\Z)", text, re.S)
    if not block:
        return []
    block, problems = block.group(1), []
    if re.search(r"Automatic brightness: supported, enabled", block):
        problems.append("turn off Automatic brightness.")
    m = re.search(r"Allow EDR: (\w+)", block)
    if m and m.group(1) not in ("never", "unsupported"):
        problems.append(f"set Allow EDR to Never (it's {m.group(1)}).")
    m = re.search(r"Color profile source: (\w+)", block)
    if m and m.group(1) != "sRGB":
        problems.append(f"set Color profile to None (it's {'Built-in' if m.group(1) == 'EDID' else m.group(1)}; "
                        "or: kscreen-doctor output.eDP-1.colorProfileSource.sRGB).")
    m = re.search(r"HDR: enabled", block)
    if m:
        problems.append("turn off HDR.")
    m = re.search(r"dimming to (\d+)%", block)
    if m and m.group(1) != "100":
        problems.append(f"KDE is dimming the screen to {m.group(1)}% (move the mouse or touch to stop it).")
    return problems


def save_result(key, lines):
    try:
        os.makedirs(RESULTS, exist_ok=True)
        path = os.path.join(RESULTS, time.strftime("%Y%m%d-%H%M%S") + f"-menu-{key}.txt")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path
    except OSError:
        return None


def pct(fraction):
    return f"{fraction * 100:g}%"


def steam_pct(fraction):
    """The same brightness as Steam's Brightness slider shows it (Steam squares its slider)."""
    return f"{slider_percent(fraction)}% in Steam"


STEAM_CONFIG = os.path.expanduser("~/.local/share/Steam/config/config.vdf")


def steam_adaptive_setting(path=STEAM_CONFIG):
    """Steam's Adaptive Brightness switch as Steam last saved it: True, False, or None (unknown)."""
    try:
        with open(path, errors="replace") as f:
            m = re.search(r'"AdaptiveBrightnessEnabled"\s+"(\d)"', f.read())
    except OSError:
        return None
    return None if m is None else m.group(1) != "0"


class BarsTest(Test):
    key, section, title = "bars", "PICTURE", "Low-brightness bars"
    intro = ("The screen turns white at lower and lower brightness. With the wrong frame length, "
             "faint horizontal bars show below about 40%.")
    steps = ("Turn off Adaptive Brightness first (Steam › Settings › Display).",
             "Look at the whole screen at each level.", "Y changes the picture: white, grey, ramp.",
             "Rate each level.")
    keys = (("A", "No bars"), ("X", "Bars"), ("Y", "Change picture"), ("B", "Stop"))
    duration = "2 min"
    uses_backlight = True
    LEVELS = (0.40, 0.30, 0.20, 0.15, 0.10, 0.07, 0.05, 0.03, 0.02, 0.01)
    VIEWS = ("white", "grey", "ramp")

    def __init__(self, app):
        super().__init__(app)
        self.index, self.view, self.answers = 0, 0, []

    def start(self):
        super().start()
        self.apply()

    def apply(self):
        value = self.set_level(self.LEVELS[self.index])
        self.note(f"level {pct(self.LEVELS[self.index])} · {steam_pct(self.LEVELS[self.index])} · sysfs {value}")

    def on_button(self, b):
        if b == "Y":
            self.view = (self.view + 1) % len(self.VIEWS)
        elif b in ("A", "X"):
            self.answers.append((self.LEVELS[self.index], self.VIEWS[self.view], b == "X"))
            self.note(f"{pct(self.LEVELS[self.index])} {self.VIEWS[self.view]}: {'BARS' if b == 'X' else 'clean'}")
            self.index += 1
            if self.index >= len(self.LEVELS):
                self.done()
            else:
                self.apply()
        elif b == "B":
            self.done()

    def done(self):
        bad = [a for a in self.answers if a[2]]
        headline = ("No bars at any level" if self.answers and not bad else
                    f"Bars at {len(bad)} of {len(self.answers)} levels" if bad else "Stopped before any answer")
        summary = [f"{pct(level):>5} · {steam_pct(level):<13}  {view:<6} {'BARS' if bars else 'clean'}"
                   for level, view, bars in self.answers]
        self.finish(headline, summary)

    def draw(self, p):
        view = self.VIEWS[self.view]
        if view == "white":
            p.fill_screen((1, 1, 1))
        elif view == "grey":
            p.fill_screen((0.5, 0.5, 0.5))
        else:
            p.screen()
            steps = 32
            for i in range(steps):
                v = i / (steps - 1)
                p.cr.set_source_rgb(v, v, v)
                p.cr.rectangle(p.w * i / steps, 0, p.w / steps + 1, p.h)
                p.cr.fill()
        p.design()
        p.text(24, 20, f"{pct(self.LEVELS[self.index])} · level {self.index + 1} of {len(self.LEVELS)} · {view}",
               13, "#59606B", mono=True)
        p.text(24, 40, steam_pct(self.LEVELS[self.index]), 11, "#7A808A", mono=True)
        self.override_banner(p)
        p.overlay([], (("A", "No bars"), ("X", "Bars"), ("Y", "Picture"), ("B", "Stop")))


class StepsTest(Test):
    key, section, title = "steps", "BRIGHTNESS", "Brightness by hand"
    intro = ("Full white. You change the brightness yourself with the D-pad, from 1% to 100% in 12 "
             "steps. Each step up should look brighter than the last, with no jump or flicker.")
    steps = ("Turn off Adaptive Brightness first (Steam › Settings › Display).",
             "Press UP on the D-pad for the next level, DOWN to go back. It never changes by itself.",
             "Go all the way up to 100% (and back down if you like).",
             "Press A and say whether every step looked brighter.")
    keys = (("dpad", "Up / down: brightness"), ("A", "Finish"), ("B", "Stop"))
    duration = "1-2 min"
    uses_backlight = True
    LEVELS = (0.01, 0.05, 0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00)

    def __init__(self, app):
        super().__init__(app)
        self.index, self.seen = 0, set()

    def start(self):
        super().start()
        self.apply()

    def apply(self):
        self.seen.add(self.index)
        value = self.set_level(self.LEVELS[self.index])
        self.note(f"level {pct(self.LEVELS[self.index])} · {steam_pct(self.LEVELS[self.index])} · sysfs {value}")

    def on_button(self, b):
        step = {"up": 1, "right": 1, "down": -1, "left": -1}.get(b)
        if step:
            index = max(0, min(len(self.LEVELS) - 1, self.index + step))
            if index != self.index:
                self.index = index
                self.apply()
        elif b == "A":
            self.app.push(Question(self.app, self.title, "Did every step look brighter than the one before?",
                                   self.answer))
        elif b == "B":
            self.answer(None)

    def answer(self, yes):
        headline = {True: "Every step got brighter", False: "Some steps did not get brighter",
                    None: "Stopped"}[yes]
        summary = [f"levels seen: {len(self.seen)} of {len(self.LEVELS)}",
                   "answer: " + {True: "yes", False: "no", None: "none"}[yes]]
        self.finish(headline, summary)

    def draw(self, p):
        p.fill_screen((1, 1, 1))
        p.design()
        p.text(24, 20, f"{pct(self.LEVELS[self.index])} · level {self.index + 1} of {len(self.LEVELS)}",
               13, "#59606B", mono=True)
        p.text(24, 40, steam_pct(self.LEVELS[self.index]), 11, "#7A808A", mono=True)
        self.override_banner(p)
        top = self.index == len(self.LEVELS) - 1
        p.overlay([f"Brightness {pct(self.LEVELS[self.index])}. " +
                   ("That's the top: press A to finish." if top else "Press UP for the next level."),
                   (steam_pct(self.LEVELS[self.index]), 12)],
                  (("dpad", "Up / down"), ("A", "Finish"), ("B", "Stop")))


class Question(Screen):
    def __init__(self, app, title, question, callback):
        super().__init__(app)
        self.title, self.question, self.callback = title, question, callback

    def on_button(self, b):
        if b in ("A", "X"):
            self.app.pop()
            self.callback(b == "A")
        elif b == "B":
            self.app.pop()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs([self.title, "Question"])
        p.text(40, 200, self.question, 30, TEXT, bold=True, width=1200)
        p.footer([("A", "Yes"), ("X", "No"), ("B", "Back to the test")])


class PowerTest(Test):
    key, section, title = "power", "BRIGHTNESS", "Battery power per level"
    intro = ("Holds full white at five brightness levels and averages the whole Deck's battery "
             "power at each. Keep the Deck still and don't touch anything until it ends.")
    steps = ("Turn off Adaptive Brightness (Steam › Settings › Display).", "Unplug the charger.",
             "Start, then put the Deck down.")
    keys = (("B", "Stop"),)
    duration = "2 min"
    uses_backlight = True
    LEVELS = (0.01, 0.25, 0.50, 0.75, 1.00)
    SECONDS, SETTLE, EVERY = 18.0, 4.0, 0.5

    def __init__(self, app):
        super().__init__(app)
        self.index, self.level_start, self.samples, self.next_sample = 0, None, [], 0.0
        self.results, self.stopped = [], None

    def check(self):
        problem = super().check()
        if problem:
            return problem
        try:
            if not self.hw.battery.discharging():
                return "The Deck is charging or full. Unplug the charger, wait a few seconds, then start again."
        except OSError as e:
            return f"Can't read the battery ({e})."
        return None

    def start(self):
        super().start()
        self.begin_level()

    def begin_level(self):
        self.set_level(self.LEVELS[self.index])
        self.level_start, self.samples = self.app.clock(), []
        self.next_sample = self.level_start + self.SETTLE

    def tick(self, now):
        super().tick(now)
        if self.level_start is None:
            return False
        if now >= self.next_sample:
            self.next_sample = now + self.EVERY
            try:
                w = self.hw.battery.watts()
            except OSError:
                w = None
            if w is None:
                self.stopped = "the charger was plugged in"
                self.done()
                return True
            self.samples.append(w)
        if now - self.level_start >= self.SECONDS:
            mean = sum(self.samples) / len(self.samples) if self.samples else float("nan")
            self.results.append((self.LEVELS[self.index], mean, len(self.samples)))
            self.note(f"{pct(self.LEVELS[self.index])} · {steam_pct(self.LEVELS[self.index])}: {mean:.2f} W "
                      f"({len(self.samples)} samples)")
            self.index += 1
            if self.index >= len(self.LEVELS):
                self.done()
            else:
                self.begin_level()
        return True

    def on_button(self, b):
        if b == "B":
            self.stopped = "stopped with B"
            self.done()

    def done(self):
        self.level_start = None
        summary = [f"{pct(level):>5} · {steam_pct(level):<13}  {w:6.2f} W  ({n} samples)"
                   for level, w, n in self.results]
        if len(self.results) >= 2:
            summary.append(f"top minus bottom: {self.results[-1][1] - self.results[0][1]:+.2f} W")
        if self.stopped:
            summary.append("stopped early: " + self.stopped)
        headline = (f"Full brightness costs {self.results[-1][1] - self.results[0][1]:.1f} W over 1%"
                    if len(self.results) == len(self.LEVELS) else "Stopped early")
        self.finish(headline, summary)

    def draw(self, p):
        p.fill_screen((1, 1, 1))
        p.design()
        now = self.app.clock()
        left = max(0, self.SECONDS - (now - self.level_start)) if self.level_start else 0
        last = f"{self.samples[-1]:.2f} W" if self.samples else "settling"
        p.text(24, 20, f"{pct(self.LEVELS[min(self.index, len(self.LEVELS) - 1)])} · level "
                       f"{min(self.index + 1, len(self.LEVELS))} of {len(self.LEVELS)} · {left:.0f} s left · {last}",
               13, "#59606B", mono=True)
        p.text(24, 40, steam_pct(self.LEVELS[min(self.index, len(self.LEVELS) - 1)]), 11, "#7A808A", mono=True)
        self.override_banner(p)
        p.overlay(["Measuring. Leave the Deck alone."], (("B", "Stop"),))


class AdaptiveTest(Test):
    key, section, title = "adaptive", "RELEASE TESTS", "Adaptive brightness"
    intro = ("Logs the light sensor and the brightness while you cover the sensor. With "
             "adaptive brightness on, the screen should dim when it's covered and come back after.")
    steps = ("Turn on Adaptive Brightness: Quick Access (…) › Display (the test checks, and waits for it).",
             "Set Brightness to 100% in Steam, same menu. Adaptive brightness leaves low settings alone.",
             "Start, then cover the light sensor with a finger for 5 s.", "Uncover it and wait 5 s.",
             "Press A and answer the question.")
    keys = (("A", "Finish"), ("B", "Stop"))
    duration = "1 min"
    EVERY = 0.25

    def __init__(self, app):
        super().__init__(app)
        self.samples, self.next_sample = [], 0.0       # (t, lux, brightness)

    def start(self):
        super().start()
        self.adaptive_at_start = self.app.adaptive_setting()
        if self.adaptive_at_start is False:
            self.app.push(AdaptiveGate(self.app, self))

    def begin(self, anyway=False):
        """After the Adaptive Brightness gate: start the clock again."""
        self.started, self.samples, self.next_sample = self.app.clock(), [], 0.0
        self.adaptive_at_start = self.app.adaptive_setting()
        if anyway:
            self.note("started with Adaptive Brightness off (X)")

    def check(self):
        if self.hw.sensor.lux() is None:
            return "The light sensor wasn't found under /sys/bus/iio."
        try:
            self.hw.backlight.get()
        except OSError as e:
            return f"Can't read the brightness ({e})."
        return None

    def tick(self, now):
        if now >= self.next_sample:
            self.next_sample = now + self.EVERY
            try:
                level = self.hw.backlight.get() / self.hw.backlight.maximum
            except OSError:
                level = None
            self.samples.append((now - self.started, self.hw.sensor.lux(), level))
            return True
        return False

    def on_button(self, b):
        if b == "A":
            self.app.push(Question(self.app, self.title, "Did the screen dim while covered and come back after?",
                                   self.answer))
        elif b == "B":
            self.answer(None)

    def answer(self, yes):
        verdict = adaptive_verdict(self.samples)
        headline = {True: "Adaptive brightness follows the sensor", False: "Adaptive brightness didn't follow",
                    None: "Stopped"}[yes]
        summary = [verdict, "your answer: " + {True: "yes", False: "no", None: "none"}[yes],
                   "Adaptive Brightness (Steam's saved setting) at the start: "
                   + {True: "on", False: "OFF", None: "unknown"}[getattr(self, "adaptive_at_start", None)]]
        self.log = [f"{t:6.2f} s  lux {lux if lux is not None else '-':>8}  brightness "
                    f"{f'{steam_pct(level)} · backlight {pct(round(level, 3))}' if level is not None else '-'}"
                    for t, lux, level in self.samples]
        self.finish(headline, summary)

    def draw(self, p):
        p.fill_screen((0.5, 0.5, 0.5))
        p.design()
        t, lux, level = self.samples[-1] if self.samples else (0, None, None)
        p.text(DESIGN_W / 2, 220, f"{lux:.0f} lux" if lux is not None else "- lux", 64, "#FFFFFF", bold=True,
               align="center")
        p.text(DESIGN_W / 2, 310, f"Brightness {steam_pct(level)}" if level is not None else "Brightness -",
               28, "#FFFFFF", align="center")
        if level is not None:
            p.text(DESIGN_W / 2, 350, f"{pct(round(level, 3))} backlight", 18, "#E4E6EA", align="center")
        p.overlay(["Cover the sensor for 5 s, then uncover it."], (("A", "Finish"), ("B", "Stop")))


def adaptive_verdict(samples):
    """What the log shows: did brightness drop when the light did? samples: [(t, lux, level)]."""
    good = [(t, lux, lv) for t, lux, lv in samples if lux is not None and lv is not None]
    if len(good) < 8:
        return "log: too short to judge"
    lux_hi = max(s[1] for s in good)
    lux_lo = min(s[1] for s in good)
    if lux_hi <= 0 or lux_lo > lux_hi * 0.5:
        return f"log: the light never halved ({lux_lo:.0f}-{lux_hi:.0f} lux); was the sensor covered?"
    dark = [lv for _, lux, lv in good if lux <= lux_lo + (lux_hi - lux_lo) * 0.25]
    bright = [lv for _, lux, lv in good if lux >= lux_hi - (lux_hi - lux_lo) * 0.25]
    lo, hi = min(dark), max(bright)
    moved = hi - lo
    return (f"log: light {lux_lo:.0f}-{lux_hi:.0f} lux; brightness {steam_pct(lo)} · {pct(round(lo, 3))} backlight "
            f"covered vs {steam_pct(hi)} · {pct(round(hi, 3))} backlight uncovered: " + ("it followed" if moved >= 0.03 else "it barely moved"
               + ("; brightness was low, set 100% in Steam and try again" if hi < 0.5 else "")))


class PanelRate:
    """The internal panel's refresh rate, from the display mode the kernel is driving now.
    /dev/dri/card0 is open to the signed-in user; reading the mode needs no root and
    no display control, so Gamescope keeps the screen."""

    def __init__(self):
        from . import drm as d
        self.d, self.lib = d, d.drm
        self.lib.drmModeGetConnectorCurrent.restype = d.P(d.Connector)
        self.fd = os.open("/dev/dri/card0", os.O_RDWR | os.O_CLOEXEC)

    def read(self):
        """(Hz, vtotal) of the eDP panel, or None."""
        d, lib = self.d, self.lib
        res = lib.drmModeGetResources(self.fd)
        if not res:
            return None
        try:
            for i in range(res.contents.count_connectors):
                conn = lib.drmModeGetConnectorCurrent(self.fd, res.contents.connectors[i])
                if not conn:
                    continue
                try:
                    c = conn.contents
                    if c.connector_type != d.DRM_MODE_CONNECTOR_eDP or not c.encoder_id:
                        continue
                    enc = lib.drmModeGetEncoder(self.fd, c.encoder_id)
                    if not enc or not enc.contents.crtc_id:
                        continue
                    crtc = lib.drmModeGetCrtc(self.fd, enc.contents.crtc_id)
                    if not crtc or not crtc.contents.mode_valid:
                        return None
                    m = crtc.contents.mode
                    return m.clock * 1000 / (m.htotal * m.vtotal), m.vtotal
                finally:
                    lib.drmModeFreeConnector(conn)
        finally:
            lib.drmModeFreeResources(res)
        return None

    def close(self):
        os.close(self.fd)


class RefreshTest(Test):
    key, section, title = "refresh", "RELEASE TESTS", "Refresh rates 40–85 Hz"
    intro = ("A still test pattern while the test reads the panel's real refresh rate from the "
             "display. Change the rate in Steam's Performance menu and rate the picture at each rate.")
    steps = ("Press ⋯ › Performance and turn on the Refresh Rate setting if it's hidden.",
             "Move the Refresh Rate slider, then close the menu.",
             "The big number shows the panel's rate. Check the picture, then rate it.",
             "Repeat for each rate you want; B finishes.")
    keys = (("A", "Good"), ("Y", "Colour cast"), ("X", "Static / snow"), ("B", "Finish"))
    duration = "3 min"
    STEADY_S = 1.0
    EVERY = 0.25

    def __init__(self, app, rate_reader=None):
        super().__init__(app)
        self.reader = rate_reader
        self.hz = None              # the panel's rate now
        self.vtotal = None
        self.rate = None            # the steady rate (rounded Hz)
        self.candidate, self.candidate_since = None, None
        self.rates = []             # steady rates seen, in order
        self.ratings = []           # (hz, rating)
        self.next_read = 0.0
        self.flash = None
        self.error = None

    def check(self):
        if self.reader is None:
            try:
                self.reader = PanelRate()
            except OSError as e:
                return f"Can't open the display device to read the refresh rate ({e})."
        if self.reader.read() is None:
            return "Can't read the internal panel's display mode."
        return None

    def tick(self, now):
        if now < self.next_read:
            return False
        self.next_read = now + self.EVERY
        got = self.reader.read()
        if got is None:
            return False
        self.hz, self.vtotal = got
        self.update_rate(round(self.hz), now)
        return True

    def update_rate(self, hz, now):
        if hz == self.rate:
            self.candidate = None
            return
        if hz != self.candidate:
            self.candidate, self.candidate_since = hz, now
        elif now - self.candidate_since >= self.STEADY_S:
            self.rate, self.candidate = hz, None
            self.rates.append(hz)
            self.note(f"panel now {self.hz:.2f} Hz ({self.vtotal} lines)")

    def on_button(self, b):
        labels = {"A": "good", "Y": "colour cast", "X": "static"}
        if b in labels and self.rate:
            self.ratings.append((self.rate, labels[b]))
            self.note(f"{self.rate} Hz rated {labels[b]}")
            self.flash = (labels[b], self.app.clock())
        elif b == "B":
            self.done()

    def done(self):
        by_rate = {}
        for hz, label in self.ratings:
            by_rate.setdefault(hz, []).append(label)
        seen = []
        for hz in self.rates + list(by_rate):
            if hz not in seen:
                seen.append(hz)
        summary = [f"{hz:>3} Hz  {', '.join(by_rate.get(hz, [])) or 'not rated'}" for hz in sorted(seen)]
        summary.append(f"rate changes seen: {max(0, len(self.rates) - 1)}")
        bad = [l for _, l in self.ratings if l != "good"]
        headline = (f"{len(by_rate)} rates rated, all good" if self.ratings and not bad else
                    f"{len(bad)} problem ratings" if bad else "No ratings")
        self.leave()
        self.finish(headline, summary)

    def leave(self):
        if self.reader is not None and hasattr(self.reader, "close"):
            self.reader.close()
            self.reader = None

    def draw(self, p):
        p.fill_screen((0, 0, 0))
        p.screen()
        cr, w, h = p.cr, p.w, p.h
        bars = ((0.75, 0.75, 0.75), (0.75, 0.75, 0), (0, 0.75, 0.75), (0, 0.75, 0),
                (0.75, 0, 0.75), (0.75, 0, 0), (0, 0, 0.75))
        top = h * 0.58
        for i, c in enumerate(bars):                       # colour bars: a cast shows in every bar
            cr.set_source_rgb(*c)
            cr.rectangle(round(w * i / 7), 0, round(w * (i + 1) / 7) - round(w * i / 7), top)
            cr.fill()
        band = h * 0.12
        for i in range(16):                                # grey steps: banding, crushed blacks
            v = i / 15
            cr.set_source_rgb(v, v, v)
            cr.rectangle(round(w * i / 16), top, round(w * (i + 1) / 16) - round(w * i / 16), band)
            cr.fill()
        y = top + band
        cr.set_source_rgb(1, 1, 1)                         # 1-pixel lines: static and sparkle show here
        for x in range(0, int(w / 3), 2):
            cr.rectangle(x, y, 1, h - y)
        for yy in range(int(y), int(h), 2):
            cr.rectangle(w / 3, yy, w / 3, 1)
        cr.fill()
        cr.set_source_rgb(0.5, 0.5, 0.5)
        cr.rectangle(2 * w / 3, y, w / 3, h - y)
        cr.fill()
        p.design()
        p.rect(DESIGN_W / 2 - 190, 140, 380, 150, "#000000", radius=18)
        p.text(DESIGN_W / 2, 150, f"{self.hz:.1f} Hz" if self.hz else "-- Hz", 72, "#FFFFFF", bold=True,
               align="center")
        p.text(DESIGN_W / 2, 250, ("panel rate" + (f" · {self.vtotal} lines" if self.vtotal else "")) +
               (" · settling" if self.candidate is not None else ""), 16, "#B4BDC9", align="center")
        flash = self.flash
        lines = ([f"Rated {flash[0]} at {self.rate} Hz."] if flash and self.app.clock() - flash[1] < 2 else
                 ["Change the rate in ⋯ › Performance, then rate it."])
        p.overlay(lines, (("A", "Good"), ("Y", "Colour cast"), ("X", "Static"), ("B", "Finish")), dark=True)


class WakeTest(Test):
    key, section, title = "wake", "RELEASE TESTS", "Sleep and wake ×20"
    intro = ("Colour bars stay on screen. Put the Deck to sleep with a short press of the power "
             "button, wait a few seconds, wake it the same way, and rate the picture. 20 times.")
    steps = ("Short-press power to sleep. Wait 3-5 s.", "Short-press power to wake.",
             "Rate the colour bars when asked.")
    keys = (("A", "Good"), ("Y", "Colour cast (green)"), ("X", "Static / snow"), ("B", "Finish"))
    duration = "6 min"
    ROUNDS = 20
    SLEEP_JUMP = 1.5                # seconds asleep that count as a sleep

    def __init__(self, app):
        super().__init__(app)
        self.offset = None
        self.waiting = False        # woke, waiting for a rating
        self.wakes = []             # (n, asleep_s, rating)
        self.asleep = 0.0

    def start(self):
        super().start()
        self.offset = self.app.sleep_offset()

    def tick(self, now):
        offset = self.app.sleep_offset()
        if self.offset is not None and offset - self.offset > self.SLEEP_JUMP:
            self.asleep = offset - self.offset
            self.waiting = True
            self.note(f"woke after {self.asleep:.0f} s asleep")
            self.offset = offset
            return True
        self.offset = offset
        return False

    def on_button(self, b):
        labels = {"A": "good", "Y": "colour cast", "X": "static"}
        if self.waiting and b in labels:
            self.wakes.append((len(self.wakes) + 1, self.asleep, labels[b]))
            self.note(f"wake {len(self.wakes)}: {labels[b]}")
            self.waiting = False
            if len(self.wakes) >= self.ROUNDS:
                self.done()
        elif b == "B":
            self.done()

    def done(self):
        bad = [w for w in self.wakes if w[2] != "good"]
        headline = (f"{len(self.wakes)} wakes, all good" if self.wakes and not bad else
                    f"{len(bad)} bad wakes of {len(self.wakes)}" if bad else "No wakes rated")
        summary = [f"{len(self.wakes)} wakes rated: "
                   f"{sum(w[2] == 'good' for w in self.wakes)} good, "
                   f"{sum(w[2] == 'colour cast' for w in self.wakes)} colour cast, "
                   f"{sum(w[2] == 'static' for w in self.wakes)} static"]
        summary += [f"wake {n:2}  asleep {s:5.0f} s  {r}" for n, s, r in bad]
        self.finish(headline, summary)

    def draw(self, p):
        p.screen()
        bars = ((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1), (0.5, 0.5, 0.5))
        for i, c in enumerate(bars):
            p.cr.set_source_rgb(*c)
            p.cr.rectangle(p.w * i / len(bars), 0, p.w / len(bars) + 1, p.h)
            p.cr.fill()
        p.design()
        p.rect(20, 16, 250, 34, "#000000", radius=8)
        p.text(34, 22, f"wake {len(self.wakes)} of {self.ROUNDS} rated", 15, "#FFFFFF", mono=True)
        if self.waiting:
            p.overlay([f"Woke after {self.asleep:.0f} s. How do the bars look?"],
                      (("A", "Good"), ("Y", "Colour cast"), ("X", "Static"), ("B", "Finish")), dark=True)
        else:
            p.overlay(["Short-press power to sleep, wait, press again to wake."], (("B", "Finish"),), dark=True)


class TouchTest(Test):
    key, section, title = "touch", "TOUCH", "Touch log"
    intro = ("Draws every touch report and counts jumps (spikes) and very short touches "
             "(flickers). Slide one finger slowly; tap a few times too.")
    steps = ("Slide one finger slowly across the whole screen.", "Hold still in a few places.",
             "Press B to finish.")
    keys = (("Y", "Clear the drawing"), ("B", "Finish"))
    duration = "1-2 min"
    animated = True

    def __init__(self, app):
        super().__init__(app)
        self.touch, self.points, self.error = None, [], None

    def check(self):
        try:
            self.touch = self.hw.touch(DESIGN_W, DESIGN_H)
        except (OSError, RuntimeError) as e:
            return f"Can't open the touchscreen ({e})."
        return None

    def tick(self, now):
        if self.touch:
            down = self.touch.poll()
            for xy in down.values():
                self.points.append(xy)
            self.points = self.points[-4000:]
        return True

    def on_button(self, b):
        if b == "Y":
            self.points = []
        elif b == "B":
            self.done()

    def done(self):
        frames = self.touch.frames if self.touch else []
        if self.touch:
            self.touch.close()
            self.touch = None
        if not frames:
            self.finish("No touch reports", ["No reports arrived from the touchscreen.",
                                             "Game Mode may hold it: try this test in Desktop Mode."])
            return
        from . import touch_test
        noise = touch_test.touch_noise([(t, {s: (x * 1.5, y * 1.5) for s, (x, y) in pts.items()})
                                        for t, pts in frames])
        self.finish("Touch log", [f"{len(frames)} reports", *wrap(noise, 70),
                                  "(pixels are 1920x1080 screen pixels)"])

    def leave(self):
        if self.touch:
            self.touch.close()
            self.touch = None

    def draw(self, p):
        p.fill_screen((0.04, 0.05, 0.07))
        p.design()
        for x, y in self.points:
            p.cr.set_source_rgb(1, 0.24, 0.86)
            p.cr.rectangle(x - 2, y - 2, 4, 4)
            p.cr.fill()
        n = len(self.touch.frames) if self.touch else 0
        p.text(24, 20, f"{n} reports", 13, MUTED, mono=True)
        p.overlay(["Slide one finger slowly. Dots should sit under your finger."],
                  (("Y", "Clear"), ("B", "Finish")), dark=True)


def wrap(text, width):
    out, line = [], ""
    for word in text.split():
        if len(line) + len(word) + 1 > width and line:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return out + ([line] if line else [])


def slider_percent(level):
    """Steam's brightness slider position for a backlight level (0-1 of the maximum).
    Steam squares the slider: 50% on the slider writes 25% of the maximum (123295 of 496000)."""
    return round(100 * max(0.0, level) ** 0.5)


class AdaptiveGate(Screen):
    """Waits until Steam's Adaptive Brightness switch is on, reading Steam's saved setting."""
    animated = True

    def __init__(self, app, test):
        super().__init__(app)
        self.test, self.next_read, self.setting = test, 0.0, app.adaptive_setting()

    def tick(self, now):
        if now >= self.next_read:
            self.setting, self.next_read = self.app.adaptive_setting(), now + 0.5
            if self.setting is not False:
                self.go()
        return True

    def go(self, anyway=False):
        if self.app.top is not self:
            return
        self.app.pop()
        self.test.begin(anyway)

    def on_button(self, b):
        if b == "X":
            self.go(anyway=True)
        elif b == "B":
            self.app.pop()
            self.app.pop()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs([self.test.title, "Setup"])
        p.text(40, 140, "Adaptive Brightness is off", 60, WARN, bold=True)
        p.text(40, 260, "Turn it on: Quick Access (…) › Display › Adaptive Brightness.", 26, SUB, width=1200)
        p.text(40, 320, "Set Brightness to 100% too: adaptive brightness leaves low settings alone.", 26, SUB,
               width=1200)
        p.text(40, 400, "The test starts once Adaptive Brightness is on.", 26, TEXT)
        p.footer([("X", "Start anyway"), ("B", "Back")])


class BrightnessGate(Screen):
    """Waits until Steam's brightness is low enough for the HDR boost, reading it live.

    Steam sets the backlight from its own slider (x3 while HDR shows), so the test can't set
    it: it asks, and starts by itself once the level has held for a second."""
    animated = True

    def __init__(self, app, test):
        super().__init__(app)
        self.test, self.level, self.ok_since, self.next_read = test, 1.0, None, 0.0
        self.adaptive = None

    def tick(self, now):
        if now >= self.next_read:
            bl = self.test.hw.backlight
            self.level, self.next_read = bl.get() / bl.maximum, now + 0.2
            self.adaptive = self.app.adaptive_setting()
            ok = self.level <= self.test.BRIGHTNESS_MAX + 0.005 and self.adaptive is not True
            self.ok_since = (self.ok_since or now) if ok else None
            if ok and now - self.ok_since >= 1.0:
                self.go()
        return True

    def go(self, anyway=False):
        if self.app.top is not self:                # already gone (a late tick or a second press)
            return
        self.app.pop()
        self.test.report.update({"brightness_at_start": round(self.level, 3), "started_anyway": anyway,
                                 "adaptive_at_start": self.adaptive})
        self.test.play()

    def on_button(self, b):
        if b == "X":
            self.go(anyway=True)
        elif b == "B":
            self.app.pop()
            self.app.pop()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.crumbs([self.test.title, "Brightness"])
        ok = self.level <= self.test.BRIGHTNESS_MAX + 0.005
        p.text(40, 140, f"Brightness {steam_pct(self.level)}", 60, GOOD if ok else WARN, bold=True)
        p.text(40, 222, f"{pct(round(self.level, 3))} backlight", 26, MUTED)
        p.text(40, 285, f"Lower it to {steam_pct(self.test.BRIGHTNESS_MAX)} or less: Quick Access (…) › Display › "
               "Brightness. HDR turns the backlight up about 3×; from higher up it hits the top and the "
               "highlights lose their room.", 24, SUB, width=1200)
        adaptive_ok = self.adaptive is not True
        p.text(40, 410, {True: "Adaptive Brightness is on: turn it off (same menu), or it moves the level.",
                         False: "Adaptive Brightness is off.",
                         None: "Adaptive Brightness: unknown. Turn it off if it's on."}[self.adaptive],
               24, GOOD if self.adaptive is False else (WARN if not adaptive_ok else SUB), width=1200)
        ready = ok and adaptive_ok
        p.text(40, 480, "Starting…" if ready else "Starts by itself once both are right.", 26, TEXT)
        p.footer([("X", "Start anyway"), ("B", "Back")])


class HdrVideoTest(Test):
    key, section, title = "hdr", "PICTURE", "HDR vs SDR"
    intro = ("Plays a short HDR10 test video (grey patches from 50 to 1000 nits and a ramp) the way video "
             "players and most games send HDR, and the same chart as SDR. A switches between them.")
    steps = ("Turn on HDR first: Steam › Settings › Display › Enable HDR. Turn off Adaptive Brightness.",
             "Brightness 57% in Steam or less, Adaptive Brightness off (the test checks, and waits).",
             "Start. The first run takes a few seconds to make the two clips.",
             "In SDR everything from 203 nits up is the same white. In HDR the 300 to 1000 nit patches "
             "should keep getting brighter.", "A switches HDR / SDR. B ends; then answer.")
    keys = (("A", "Switch HDR / SDR"), ("B", "Finish"))
    duration = "1 min"
    where = "Game Mode with HDR on."

    BRIGHTNESS_MAX = 0.33     # Steam boosts the backlight ~3x for HDR: above a third the boost hits the top

    def start(self):
        super().start()
        level = self.hw.backlight.get() / self.hw.backlight.maximum
        self.report = {"brightness_at_start": round(level, 3)}
        if level > self.BRIGHTNESS_MAX + 0.005 or self.app.adaptive_setting() is True:
            self.app.push(BrightnessGate(self.app, self))
        else:
            self.play()

    def play(self):
        """Starts the video player and waits on a screen that keeps the menu alive:
        if the menu window ends up in front (the video lost focus), it brings the video
        back, and B always ends it."""
        import subprocess
        import tempfile
        self.before = dict(self.report)
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            self.json_path = f.name
        log = os.path.join(RESULTS, "hdr-video.log")
        try:
            os.makedirs(RESULTS, exist_ok=True)
            out = open(log, "w")
            args = ["--json", self.json_path]
            if self.report.get("brightness_at_start") is not None:
                args += ["--start-level", str(self.report["brightness_at_start"])]
            proc = subprocess.Popen([sys.executable, "-m", "decksight_lib.hdr_video"] + args,
                                    cwd=os.path.dirname(HERE), stdout=out, stderr=out)
            out.close()
        except OSError as e:
            self.report = {"error": f"{type(e).__name__}: {e}"}
            self.video_done()
            return
        self.app.push(VideoWait(self.app, self, proc))

    def video_done(self):
        import json
        path, self.json_path = getattr(self, "json_path", None), None
        if path:
            try:
                with open(path) as f:
                    text = f.read()
                self.report = json.loads(text) if text.strip() else {"error": "no report (see hdr-video.log)"}
            except (OSError, ValueError) as e:
                self.report = {"error": f"{type(e).__name__}: {e}"}
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        before = getattr(self, "before", {})
        self.report.update(before)
        self.app.drain_input()
        if "error" in self.report and not self.report.get("shown"):
            self.finish("The HDR video didn't play", self.summary())
            return
        self.app.push(Question(self.app, self.title,
                               "In the HDR video, did the 300 to 1000 nit patches get brighter than in SDR?",
                               self.answer))

    def summary(self):
        lines = []
        if self.report.get("menu_reopened_video"):
            lines.append(f"the video lost focus and was reopened {self.report['menu_reopened_video']} times")
        if self.report.get("error"):
            lines.append("error: " + self.report["error"])
        lines.append("shown: " + (" → ".join(self.report.get("shown", [])) or "nothing"))
        lines.append(f"switches: {self.report.get('switches', 0)}")
        if "brightness_at_start" in self.report:
            lines.append(f"brightness when the video started: {steam_pct(self.report['brightness_at_start'])}"
                         f" · {pct(round(self.report['brightness_at_start'], 3))} backlight")
        for mode in ("sdr", "hdr"):
            if self.report.get("steam_" + mode):
                lines.append(f"Steam's brightness setting during {mode.upper()}: "
                             + ", ".join(steam_pct(v) for v in self.report["steam_" + mode][:6]))
        if self.report.get("adaptive_at_start") is not None:
            lines.append("Adaptive Brightness: " + ("on" if self.report["adaptive_at_start"] else "off"))
        top = self.report.get("backlight_max")
        for mode in ("sdr", "hdr"):
            seen = self.report.get("backlight_" + mode)
            if top and seen:
                lines.append(f"backlight in {mode.upper()}: " + "; ".join(
                    f"{100 * v / top:.0f}% backlight · {steam_pct(v / top)}" for v in seen[:6])
                             + (" (boost hit the top)" if mode == "hdr" and max(seen) >= top else ""))
        lines += ["player: " + l for l in self.report.get("player_log", [])[:10]]
        return lines

    def answer(self, yes):
        self.finish("HDR video: highlights brighter than SDR white" if yes else
                    "HDR video: no brighter than SDR", ["your answer: " + ("brighter in HDR" if yes else "no")]
                    + self.summary())

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.text(40, 300, "The HDR video is playing…", 28, SUB)


class VideoWait(Screen):
    """Shown behind the video player while it runs. The player reads the buttons
    itself; this screen only steps in if it is the one in front (the video lost
    focus): it asks the player to reopen its window, and B stops the player."""
    animated = True
    RECOVER_AFTER = 1.5        # seconds in front before asking the player to reopen

    def __init__(self, app, test, proc):
        super().__init__(app)
        self.test, self.proc = test, proc
        self.front_since = None
        self.seen_behind = False   # only trust "in front" once the video has been in front of us
        self.recovered = 0
        self.stop_at, self.terminated = None, False

    def tick(self, now):
        if self.proc.poll() is not None:
            if self.app.top is self:
                self.app.pop()
                if self.recovered:
                    self.test.before = dict(getattr(self.test, "before", {}), menu_reopened_video=self.recovered)
                self.test.video_done()
            return True
        if self.stop_at is not None and now >= self.stop_at:
            if not self.terminated:                            # B didn't end it by itself: stop it
                self.proc.terminate()
                self.terminated, self.stop_at = True, now + 3
            else:
                self.proc.kill()                               # it ignored the polite stop
        elif self.app.window_active():
            self.front_since = self.front_since or now
            if self.seen_behind and now - self.front_since >= self.RECOVER_AFTER:
                self.reopen(now)
        else:
            self.front_since = None
            self.seen_behind = True
        return False

    def reopen(self, now):
        import signal
        self.front_since = now
        self.recovered += 1
        try:
            self.proc.send_signal(signal.SIGUSR1)
        except OSError:
            pass

    def on_button(self, b):
        # The player gets the same presses and B ends it there (it saves its report
        # first): this is only the backstop, if it hasn't ended within 6 s.
        if b == "B" and self.stop_at is None:
            self.stop_at = self.app.clock() + 6
        elif b == "Y":                                         # the player ignores Y: reopen by hand
            self.reopen(self.app.clock())

    def leave(self):
        if self.proc.poll() is None:
            self.proc.kill()

    def draw(self, p):
        p.fill_screen(BG)
        p.design()
        p.text(40, 300, "The HDR video is playing…", 28, SUB)
        if self.recovered:
            p.text(40, 350, "The video lost focus; bringing it back.", 22, MUTED)
        p.text(40, 400, "If you can see this: Y brings the video back, B stops the test.", 22, MUTED)


class LightMeterTest(Test):
    """Shows a white square (and full white) at fixed brightness levels for RAW photos; the
    photos are read by `decksight.py light-meter` (decksight_lib/light_meter.py)."""
    key, section, title = "light", "BRIGHTNESS", "Measure brightness (camera)"
    intro = ("Measures the real nits at 10 brightness levels with a phone camera, against a Pixel Tablet "
             "(about 500 nits) in the same photo. 14 RAW photos; the light-meter command reads them afterwards.")
    steps = ("Dark room. Deck and tablet flat, side by side; nothing reflected in either screen.",
             "Tablet: a plain white picture, full screen, slider all the way up, auto-brightness off.",
             "iPhone Camera: RAW on; Live Photo, night mode and flash off; 1x lens. On a stand, both screens "
             "in the photo. Plain photos: no lock, no exposure changes.",
             "A after each photo; X goes back if a photo failed (delete it). Don't move anything.")
    keys = (("A", "Next shot (after the photo)"), ("X", "Back one shot"), ("Y", "Finish after set 1"),
            ("B", "Stop"))
    duration = "5 min"
    where = "Game Mode or Desktop Mode. Then copy the photos to the Deck and run the light-meter command."
    uses_backlight = True
    SQUARE = 300                     # design units: 450 x 450 pixels on the panel, about 10% of the screen

    def __init__(self, app):
        super().__init__(app)
        from . import light_meter
        self.lm = light_meter
        self.shots = light_meter.plan()
        self.index, self.phase, self.sets_done = 0, "setup", 0

    def check(self):
        problem = super().check()
        if problem:
            return problem
        if self.app.session == "Game Mode":
            if self.app.adaptive_setting() is True:
                return ("Adaptive Brightness is on: it would change the brightness between photos. "
                        "Turn it off (Steam › Settings › Display), then start again.")
            return None
        problems = kde_display_problems(self.app.display_settings())
        if problems:
            return ("KDE would change the brightness or the white. In System Settings › Display & Monitor, "
                    "for the built-in screen: " + " ".join(problems) + " Then start again.")
        return None

    def start(self):
        super().start()
        self.set_value(self.lm.driver_value(1.0))
        self.note("setup: top level, white square")

    @property
    def shot(self):
        return self.shots[self.index]

    def set_value(self, value):
        self.wanted = self.hw.backlight.set_value(value)
        self.next_check = self.app.clock() + 1.0
        return self.wanted

    def show(self):
        shot = self.shot
        self.phase = "shot"
        self.set_value(shot.value)
        self.note(f"photo {shot.number}: set {shot.set}, {shot.label()}, sysfs {shot.value}, "
                  f"panel level {shot.level:#06x}")

    def on_button(self, b):
        if b == "B":
            self.done("stopped with B")
        elif self.phase == "setup" and b == "A":
            self.show()
        elif self.phase == "set" and b == "A":
            self.show()
        elif self.phase == "set" and b == "Y" and self.shot.set == len(self.lm.SETS):
            self.done(None)
        elif self.phase == "shot" and b == "A":
            self.sets_done = max(self.sets_done, self.shot.set)
            if self.index + 1 >= len(self.shots):
                self.done(None)
                return
            self.index += 1
            if self.shot.set != self.shots[self.index - 1].set:
                self.phase = "set"
                self.note(f"set {self.shot.set} instructions")
            else:
                self.show()
        elif self.phase == "shot" and b == "X" and self.index > 0:
            self.index -= 1
            self.show()

    def done(self, stopped):
        shown = self.index + (1 if self.phase == "shot" and stopped is None else 0)
        sets = self.sets_done
        complete = stopped is None and len(self.lm.plan(sets)) == shown
        if complete:
            headline = f"Done: {shown} photos ({sets} set{'s' if sets > 1 else ''})"
        else:
            headline = f"Stopped after {shown} of {len(self.shots)} shots"
        summary = [f"shots shown: {shown}, sets: {sets}",
                   f"photos to read: {shown}" if complete else
                   "incomplete: run the test again for a full set of photos",
                   "", "Next: copy the DNGs to the Deck (same order), then in Konsole:",
                   "  python3 firmware/tools/decksight.py light-meter PHOTO...",
                   f"  (the tablet at full counts as {self.lm.REFERENCE_NITS} nits; --reference-nits to change)"]
        if stopped:
            summary.insert(0, stopped)
        self.finish(headline, summary)

    def draw(self, p):
        if self.phase == "set":
            p.fill_screen(BG)
            p.design()
            p.crumbs([self.section, self.title, f"Set {self.shot.set} of {len(self.lm.SETS)}"])
            slider = self.lm.SETS[self.shot.set - 1][0]
            p.text(40, 110, f"Set {self.shot.set} of {len(self.lm.SETS)}: tablet slider {slider}",
                   30, TEXT, bold=True)
            body = (f"On the tablet, move the brightness slider {slider}, close the panel so the screen is all "
                    "white again, and don't move the tablet. Its exact brightness doesn't matter: the first "
                    "shots repeat levels from set 1, and they measure it. Then press A.")
            if self.shot.set == len(self.lm.SETS):
                body += " This set is for the dim levels; Y skips it and finishes."
            p.text(40, 170, body, 18, SUB, width=1100)
            items = [("A", f"Start set {self.shot.set}")]
            if self.shot.set == len(self.lm.SETS):
                items.append(("Y", "Skip it and finish"))
            p.footer(items + [("B", "Stop")])
            return
        shot = self.shot if self.phase == "shot" else None
        full = shot is not None and shot.patch == "full"
        p.fill_screen((1, 1, 1) if full else (0, 0, 0))
        p.design()
        if not full:
            half = self.SQUARE / 2
            p.rect(DESIGN_W / 2 - half, DESIGN_H / 2 - half, self.SQUARE, self.SQUARE, (1, 1, 1))
        dim = "#8C8C8C" if full else "#404040"
        if shot is None:
            p.text(24, 18, "SETUP · top brightness", 13, dim, mono=True)
            p.overlay(["Set up: the tablet (all white, slider all the way up) next to the Deck,",
                       ("both screens in the iPhone's picture. A starts photo 1.", 13)],
                      (("A", "Start"), ("B", "Stop")), dark=True)
            return
        p.text(24, 18, f"PHOTO {shot.number} OF {len(self.shots)} · SET {shot.set} · {shot.label().upper()}",
               13, dim, mono=True)
        p.text(24, 38, f"panel level {shot.level:#06x} · brightness {shot.value}", 11, dim, mono=True)
        p.text(24, DESIGN_H - 30, "A next · X back · B stop", 11, dim, mono=True)
        self.override_banner(p)


TEST_CLASSES = (WakeTest, RefreshTest, AdaptiveTest, BarsTest, HdrVideoTest, StepsTest, PowerTest, LightMeterTest, TouchTest)


# --- the app ---------------------------------------------------------------------

class App:
    """The screen stack. Window-free, so tests can drive it with fake hardware."""

    def __init__(self, hw=None, clock=time.monotonic, offset=sleep_offset, session=None):
        self.hw = hw or Hardware()
        self.clock = clock
        self.sleep_offset = offset
        self.session = session or ("Game Mode" if os.environ.get("GAMESCOPE_WAYLAND_DISPLAY") or
                                   os.environ.get("SteamGamepadUI") or
                                   os.environ.get("XDG_CURRENT_DESKTOP") == "gamescope" else
                                   os.environ.get("XDG_CURRENT_DESKTOP") or "unknown")
        self.stack = [MenuScreen(self)]
        self.running = True
        self.drain_input = lambda: None       # the window sets this: drop presses meant for a child window
        self.window_active = lambda: False    # the window sets this: is the menu the window in front?
        self.adaptive_setting = steam_adaptive_setting   # Steam's Adaptive Brightness switch (True/False/None)
        self.display_settings = kde_display_settings     # KDE's display settings (Desktop Mode), or None

    @property
    def top(self):
        return self.stack[-1]

    def push(self, screen):
        if isinstance(screen, Test) and screen.started is None:
            screen = IntroScreen(self, screen)
        self.stack.append(screen)

    def pop(self):
        if len(self.stack) > 1:
            self.stack.pop().leave()

    def replace(self, screen):
        self.stack[-1] = screen

    def quit(self):
        for screen in reversed(self.stack):
            screen.leave()
        self.hw.restore()
        self.running = False

    def button(self, b):
        self.top.on_button(b)


def run_window():
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gtk, GLib

    app = App()
    buttons = Buttons()
    app.drain_input = lambda: buttons.poll() and None
    window = Gtk.Window(title="DeckSight Tests")
    window.set_default_size(1280, 800)
    area = Gtk.DrawingArea()
    window.add(area)
    app.window_active = window.is_active
    log_path = os.path.join(RESULTS, "menu-errors.log")

    def report(exc):
        try:
            os.makedirs(RESULTS, exist_ok=True)
            with open(log_path, "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "".join(traceback.format_exception(exc)) + "\n")
        except OSError:
            pass

    def on_draw(widget, cr):
        try:
            alloc = widget.get_allocation()
            app.top.draw(Painter(cr, alloc.width, alloc.height))
        except Exception as e:      # a drawing bug must not leave the brightness changed
            report(e)
        return True

    last_tick = [time.monotonic()]
    stalled = [None]

    def note(text):
        try:
            os.makedirs(RESULTS, exist_ok=True)
            with open(os.path.join(RESULTS, "menu-events.log"), "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        except OSError:
            pass

    def on_tick(widget, frame_clock):
        last_tick[0] = time.monotonic()
        if stalled[0] is not None:
            note(f"frame clock back after {last_tick[0] - stalled[0]:.1f} s")
            stalled[0] = None
        return step(widget, frame_clock.get_frame_time() / 1e6)

    def watchdog():
        # GTK's frame clock can stop while another window (the HDR video) covers ours,
        # and may not restart by itself: keep the screens and buttons going without it.
        now = time.monotonic()
        if now - last_tick[0] > 0.3:
            if stalled[0] is None:
                stalled[0] = now
                note(f"frame clock stalled on {type(app.top).__name__}")
            if step(area, None) is False:
                return False
            window.queue_draw()
            gdk_window = window.get_window()
            if gdk_window is not None:
                gdk_window.invalidate_rect(None, True)
        return True

    def step(widget, frame_time):
        try:
            if not app.running:
                Gtk.main_quit()
                return False
            screen = app.top
            if frame_time is not None:
                screen.frame(frame_time)
            redraw = screen.tick(app.clock()) or screen.animated
            if window.is_active() or app.session == "Game Mode":
                for b in buttons.poll():
                    app.button(b)
                    redraw = True
            if redraw or app.top is not screen:
                widget.queue_draw()
        except Exception as e:
            report(e)
            app.quit()
            Gtk.main_quit()
            return False
        return True

    def on_close(*_):
        app.quit()
        Gtk.main_quit()

    area.connect("draw", on_draw)
    area.add_tick_callback(on_tick)
    GLib.timeout_add(100, watchdog)
    window.connect("destroy", on_close)
    window.fullscreen()
    window.show_all()
    for sig in (2, 15):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: on_close() or False)
    try:
        Gtk.main()
    finally:
        app.hw.restore()
        buttons.close()


# --- snapshots, for checking the drawing without a window --------------------------

class FakeBacklight:
    maximum, original = 496000, 300000

    def __init__(self):
        self.value = self.original

    def get(self):
        return self.value

    def set_fraction(self, f):
        return self.set_value(round(self.maximum * f))

    def set_value(self, value):
        self.value = max(1, min(self.maximum, value))
        return self.value

    def restore(self):
        self.value = self.original


class FakeHardware:
    def __init__(self):
        self._bl = FakeBacklight()
        self.watts = 6.5
        self.charging = False
        self.lux_value = 120.0
        self.restored = 0
        hw = self

        class Bat:
            def discharging(self):
                return not hw.charging

            def watts(self):
                return None if hw.charging else hw.watts

        class Sensor:
            def lux(self):
                return hw.lux_value

        self.battery, self.sensor = Bat(), Sensor()

    @property
    def backlight(self):
        return self._bl

    def restore(self):
        self.restored += 1
        self._bl.restore()

    def touch(self, w, h):
        raise RuntimeError("no touchscreen in the fake")


def snapshot(folder, w=1920, h=1080):
    import cairo
    os.makedirs(folder, exist_ok=True)
    now = [100.0]
    app = App(FakeHardware(), clock=lambda: now[0], offset=lambda: 0.0, session="snapshot")
    shots = [("menu", app.top)]
    for cls in TEST_CLASSES:
        test = cls(app)
        shots.append((f"{test.key}-intro", IntroScreen(app, test)))
    bars = BarsTest(app)
    bars.start()
    bars.index = 4
    shots.append(("bars-running", bars))
    class FakeRate:
        def read(self):
            return 85.002, 1956

    refresh = RefreshTest(app, rate_reader=FakeRate())
    refresh.start()
    for i in range(8):
        now[0] += 0.3
        refresh.tick(now[0])
    shots.append(("refresh-running", refresh))
    steps = StepsTest(app)
    steps.start()
    steps.index = 3
    shots.append(("steps-running", steps))
    app.adaptive_setting = lambda: False
    adaptive = AdaptiveTest(app)
    adaptive.started = now[0]
    adaptive.samples = [(1.0, 212.0, 0.33)]
    shots.append(("adaptive-running", adaptive))
    shots.append(("adaptive-gate", AdaptiveGate(app, adaptive)))
    hdr = HdrVideoTest(app)
    gate = BrightnessGate(app, hdr)
    gate.level, gate.adaptive = 0.5, True
    shots.append(("hdr-brightness-gate", gate))
    power = PowerTest(app)
    power.index, power.level_start, power.samples = 2, now[0], [7.1]
    shots.append(("power-running", power))
    light = LightMeterTest(app)
    light.start()
    shots.append(("light-setup", light))
    for name, index, phase in (("light-square", 3, "shot"), ("light-full", 5, "shot"), ("light-set", 6, "set")):
        screen = LightMeterTest(app)
        screen.index, screen.phase = index, phase
        shots.append((name, screen))
    wake = WakeTest(app)
    wake.start()
    wake.waiting, wake.asleep = True, 4
    shots.append(("wake-asking", wake))
    result = ResultScreen(app, wake, "19 wakes, all good... 1 bad wake of 20",
                          [f"wake {n:2}  asleep     4 s  good" for n in range(1, 17)], RESULTS + "/x-menu-wake.txt")
    shots.append(("result", result))
    paths = []
    for name, screen in shots:
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
        cr = cairo.Context(surface)
        screen.draw(Painter(cr, w, h))
        path = os.path.join(folder, name + ".png")
        surface.write_to_png(path)
        paths.append(path)
    return paths


# --- adding it to Steam ----------------------------------------------------------

ICON_SIZE = 256


def write_icon(path):
    import cairo
    s = ICON_SIZE
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, s, s)
    cr = cairo.Context(surface)
    cr.set_source_rgb(*rgb(BG))
    cr.paint()
    cr.set_source_rgb(*rgb(ACCENT))
    cr.set_line_width(14)
    cr.rectangle(40, 56, 176, 112)
    cr.stroke()
    cr.move_to(128, 168)
    cr.line_to(128, 204)
    cr.move_to(84, 210)
    cr.line_to(172, 210)
    cr.stroke()
    for i, c in enumerate(((1, 0.3, 0.3), (0.3, 0.9, 0.4), (0.3, 0.5, 1))):
        cr.set_source_rgb(*c)
        cr.rectangle(62 + i * 46, 80, 40, 64)
        cr.fill()
    surface.write_to_png(path)


INSTALLED_TOOLS = os.path.expanduser("~/.local/share/decksight/tools")
DESKTOP_FILE = os.path.expanduser("~/.local/share/applications/decksight-tests.desktop")
ICON_FILE = os.path.expanduser("~/.local/share/icons/hicolor/256x256/apps/decksight-tests.png")


def install_tools():
    """A copy of firmware/tools for the shortcut, so it keeps working if this folder is deleted."""
    import shutil
    source = os.path.dirname(TOOL)
    if os.path.realpath(source) == os.path.realpath(INSTALLED_TOOLS):
        return os.path.join(INSTALLED_TOOLS, "decksight.py")
    shutil.rmtree(INSTALLED_TOOLS, ignore_errors=True)
    shutil.copytree(source, INSTALLED_TOOLS, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    return os.path.join(INSTALLED_TOOLS, "decksight.py")


def in_steam(name="DeckSight Tests"):
    """True if a Steam non-Steam-game shortcut with this name already exists (any Steam user)."""
    import glob
    key = name.encode()
    for path in glob.glob(os.path.expanduser("~/.local/share/Steam/userdata/*/config/shortcuts.vdf")):
        try:
            with open(path, "rb") as f:
                data = f.read().lower()
        except OSError:
            continue
        if b"\x01appname\x00" + key.lower() + b"\x00" in data:
            return True
    return False


def add_to_steam():
    import subprocess
    if os.geteuid() == 0:
        sys.exit("Run this without sudo, as the deck user (Steam must be running).")
    tool = install_tools()
    os.makedirs(os.path.dirname(DESKTOP_FILE), exist_ok=True)
    os.makedirs(os.path.dirname(ICON_FILE), exist_ok=True)
    icon, desktop = ICON_FILE, DESKTOP_FILE
    write_icon(icon)
    with open(desktop, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=DeckSight Tests\n"
                "Comment=DeckSight screen tests (no root)\n"
                f"Exec=/usr/bin/python3 {tool} menu\nIcon={icon}\nTerminal=false\nCategories=Utility;\n")
    os.chmod(desktop, 0o755)
    print(f"copied the tools to {INSTALLED_TOOLS}\nwrote {desktop}\nwrote {icon}")
    if in_steam():                                    # already there: the copy above is the update
        print("\"DeckSight Tests\" is already in Steam: updated its files only.")
        return 0
    tool = "/usr/bin/steamos-add-to-steam"
    if not os.path.exists(tool):
        print("steamos-add-to-steam isn't here: add the .desktop file to Steam by hand "
              "(Steam › Add a Game › Add a Non-Steam Game).")
        return 1
    result = subprocess.run([tool, desktop])
    if result.returncode:
        print("Adding to Steam failed; add it by hand: Steam › Add a Game › Add a Non-Steam Game.")
        return result.returncode
    print("Added \"DeckSight Tests\" to Steam (look under Non-Steam in your library).")
    return 0


def remove():
    import shutil
    for path in (DESKTOP_FILE, ICON_FILE):
        try:
            os.remove(path)
            print("removed", path)
        except FileNotFoundError:
            pass
    if os.path.isdir(INSTALLED_TOOLS):
        shutil.rmtree(INSTALLED_TOOLS)
        print("removed", INSTALLED_TOOLS)
    print("Remove the \"DeckSight Tests\" shortcut in Steam by hand (Manage › Remove non-Steam game); "
          "results in ~/decksight-suite are kept.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py menu", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--add-to-steam", action="store_true",
                        help="add DeckSight Tests to Steam as a non-Steam game, with an icon (no sudo)")
    parser.add_argument("--remove", action="store_true",
                        help="remove what --add-to-steam installed (the Steam shortcut itself is removed in Steam)")
    parser.add_argument("--snapshot", metavar="DIR", help="draw every screen to PNGs in DIR (no window)")
    a = parser.parse_args(argv)
    if a.add_to_steam:
        return add_to_steam()
    if a.remove:
        return remove()
    if a.snapshot:
        for path in snapshot(a.snapshot):
            print(path)
        return 0
    if os.geteuid() == 0:
        sys.exit("Run the menu without sudo: it needs no root, and Steam starts it as the deck user.")
    run_window()
    return 0
