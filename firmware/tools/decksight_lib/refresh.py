"""One-run refresh-rate test: bouncing ball, automatic rate switches, error checks.

  sudo python3 firmware/tools/decksight.py test refresh            # 30 switches, 8 s each (~6 min)
  sudo python3 firmware/tools/decksight.py test refresh --quick    # 10 switches, 5 s each (~1.5 min)
  sudo python3 firmware/tools/decksight.py test wake 20            # 20 sleeps and wakes

Desktop mode, from a terminal. It switches to a spare text console, takes the
display itself and does Game Mode's full modesets with the installed
DeckSight.lua timings. The desktop comes back at the end (and if the script dies).

On the panel, for each rate:
  - colour bars (red, green, blue, white, grey): a cross-feed turns them
    yellow/cyan/magenta
  - a black ball bouncing at a constant speed: it should glide, not stutter
  - a row of boxes along one edge, one lit per frame: a gap or a jump = a
    frame the panel didn't show

Press a key or button WHENEVER you see a problem (the test keeps going):
  C / Up / Y          cross-feed (colour cast)
  S / Down / X        static / noise
  J / Left            stutter (ball or boxes jump)
  O / Right           anything else (roll, flicker, black, shift)
  Esc / Q / B / power stop early (the desktop is restored, results still saved)

What it checks on its own, every switch:
  - eDP link status over AUX (lanes locked and aligned)
  - new amdgpu/DRM kernel messages
  - page-flip timing: the measured refresh rate and frames the GPU didn't flip

Before anything else the Deck sleeps for a few seconds and wakes itself
(--no-recover skips it), so each run starts from a freshly powered panel.
Nothing can spot a broken panel link by itself, so watch the screen.

At the end the desktop is restored, the last rate's panel read is collected and
a summary is printed and saved in ~/decksight-suite/ (plus a full .jsonl log).
Paste the summary.
"""

import argparse
import ctypes
import datetime
import fcntl
import glob
import json
import math
import mmap
import os
import pwd
import random
import re
import select
import struct
import subprocess
import sys
import threading
import time
import zlib

from . import features

HERE = os.path.dirname(os.path.abspath(__file__))

# Panel reads (Fix v3.1). 52h and the IDs aren't useful here; 8F is the error-flag register.
READS = ((0x05, 1), (0x0A, 1), (0x0E, 1), (0x0F, 1), (0x8F, 1), (0x54, 1))
SUITE_DIR = "decksight-suite"
BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"
DESKTOP_SETTLE_SECONDS = 4
RESUME_SETTLE_SECONDS = 10
# 2026-12-07: the first switch after the suite takes the screen from the desktop
# was always short of flips (0xF8: 369/375 of 451) and once stalled (0xF9: 47
# flips, then one flip took > 0.5 s), with the link, kernel log and bridge
# counters all normal. Every later switch was full. So one switch that isn't
# counted goes first.
WARM_UP_HZ, WARM_UP_SECONDS = 60, 2.0
IDLE_WAIT_SECONDS = 3.0
FLIP_TIMEOUT = 0.5
DRM_MODE_PAGE_FLIP_EVENT = 0x01
DRM_EVENT_FLIP_COMPLETE = 0x02
FLIP_EVENT = struct.Struct("<IIQIIII")          # type, length, user_data, sec, usec, sequence, crtc

# Picture (framebuffer coordinates; the panel is a 1080x1920 portrait panel)
STRIP = 120                                     # black strip with the frame boxes
BOXES = 30
BOX_W, BOX_H, BOX_Y = 28, 80, 20
BALL_R = 60
INFO_H = 290                                    # info band along the screen's top edge
INFO_BIG = 14                                   # the rate's font scale (7 x 14 = 98 px tall)
BALL_SPEED = 900                                # pixels per second, constant at every rate
BANDS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (128, 128, 128)]
BOX_OFF, BOX_ON, BALL = (48, 48, 48), (255, 255, 255), (0, 0, 0)

# Keys: evdev codes -> label
FAULT_KEYS = {
    46: "cross-feed", 103: "cross-feed", 544: "cross-feed", 308: "cross-feed",   # C, Up, dpad up, Y (BTN_Y = 308)
    31: "static", 108: "static", 545: "static", 307: "static",                   # S, Down, dpad down, X (BTN_X = 307)
    36: "stutter", 105: "stutter", 546: "stutter",                               # J, Left, dpad left
    24: "other", 106: "other", 547: "other",                                     # O, Right, dpad right
}
QUIT_KEYS = (1, 16, 305, 116)                                                    # Esc, Q, B, power
STDIN_KEYS = {"c": "cross-feed", "s": "static", "j": "stutter", "o": "other"}
EV_KEY, EV_ABS, ABS_HAT0X, ABS_HAT0Y = 1, 3, 16, 17
DEBOUNCE = 1.0
KERNEL_BAD = re.compile(r"error|fail|timeout|timed out|warn|underflow|hang", re.I)
KERNEL_HARMLESS = re.compile(r"DTM TA is not initialized")     # HDCP notice on every modeset


def kernel_bad(line):
    return bool(KERNEL_BAD.search(line)) and not KERNEL_HARMLESS.search(line)


def link_broken(panel):
    """The panel stopped answering or overflowed its DSI error count: stop the run
    (2026-12-07: once broken, every later wake failed and the panel ended black)."""
    if not panel or "values" not in panel:
        return None
    if panel.get("silent"):
        return f"the panel didn't answer {panel['silent']} read(s)"
    count = panel["values"].get("05")
    if count and int(count, 16) & 0x80:
        return "the panel's DSI error count overflowed"
    return None


# ---------------------------------------------------------------------------
# Pure parts (tested offline in firmware/tools/tests/test_refresh_suite.py)
# ---------------------------------------------------------------------------

def make_plan(rates, n, off_every=5, rng=random):
    """The rates to switch to: the extremes and 60 first (the biggest jumps Game Mode
    makes), then random, never the same twice in a row. Every off_every-th switch
    turns the output off first (screen off/on, like Game <-> Desktop)."""
    rates = sorted(set(rates))
    first = [r for r in (max(rates), min(rates), 60, max(rates)) if r in rates]
    seq = []
    for r in first:
        if not seq or seq[-1] != r:
            seq.append(r)
    while len(seq) < n:
        seq.append(rng.choice([r for r in rates if r != seq[-1]] or rates))
    seq = seq[:n]
    return [{"hz": hz, "off_on": bool(off_every) and (i + 1) % off_every == 0} for i, hz in enumerate(seq)]


def parse_flip_events(data):
    """[(seconds, sequence)] of the page-flip events in a read from the DRM fd."""
    out, at = [], 0
    while at + 8 <= len(data):
        kind, length = struct.unpack_from("<II", data, at)
        if length < 8:
            break
        if kind == DRM_EVENT_FLIP_COMPLETE and length >= 28 and at + 28 <= len(data):
            _, _, _, sec, usec, seq = struct.unpack_from("<IIQIII", data, at)
            out.append((sec + usec / 1e6, seq))
        at += length
    return out


class FlipStats:
    """Refresh rate from the flip timestamps; frames the GPU didn't flip (our
    loop was late: a host hiccup, not the panel)."""

    def __init__(self):
        self.first = self.last = None
        self.flips = self.missed = 0
        self.max_gap = 0.0

    def add(self, t, seq):
        if self.last is not None:
            step = seq - self.last[1]
            if step > 1:
                self.missed += step - 1
            self.max_gap = max(self.max_gap, t - self.last[0])
        else:
            self.first = (t, seq)
        self.last = (t, seq)
        self.flips += 1

    def hz(self):
        if not self.first or self.last[1] == self.first[1]:
            return None
        return (self.last[1] - self.first[1]) / (self.last[0] - self.first[0])



# 5x7 bitmap font for the info band (upper case; anything else draws as a space)
FONT_ROWS = {
    "0": (" ### ", "#   #", "#  ##", "# # #", "##  #", "#   #", " ### "),
    "1": ("  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "),
    "2": (" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"),
    "3": ("#####", "   # ", "  #  ", "   # ", "    #", "#   #", " ### "),
    "4": ("   # ", "  ## ", " # # ", "#  # ", "#####", "   # ", "   # "),
    "5": ("#####", "#    ", "#### ", "    #", "    #", "#   #", " ### "),
    "6": ("  ## ", " #   ", "#    ", "#### ", "#   #", "#   #", " ### "),
    "7": ("#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "),
    "8": (" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "),
    "9": (" ### ", "#   #", "#   #", " ####", "    #", "   # ", " ##  "),
    "A": (" ### ", "#   #", "#   #", "#####", "#   #", "#   #", "#   #"),
    "B": ("#### ", "#   #", "#   #", "#### ", "#   #", "#   #", "#### "),
    "C": (" ### ", "#   #", "#    ", "#    ", "#    ", "#   #", " ### "),
    "D": ("#### ", "#   #", "#   #", "#   #", "#   #", "#   #", "#### "),
    "E": ("#####", "#    ", "#    ", "#### ", "#    ", "#    ", "#####"),
    "F": ("#####", "#    ", "#    ", "#### ", "#    ", "#    ", "#    "),
    "G": (" ### ", "#   #", "#    ", "# ###", "#   #", "#   #", " ####"),
    "H": ("#   #", "#   #", "#   #", "#####", "#   #", "#   #", "#   #"),
    "I": (" ### ", "  #  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "),
    "J": ("  ###", "   # ", "   # ", "   # ", "   # ", "#  # ", " ##  "),
    "K": ("#   #", "#  # ", "# #  ", "##   ", "# #  ", "#  # ", "#   #"),
    "L": ("#    ", "#    ", "#    ", "#    ", "#    ", "#    ", "#####"),
    "M": ("#   #", "## ##", "# # #", "# # #", "#   #", "#   #", "#   #"),
    "N": ("#   #", "#   #", "##  #", "# # #", "#  ##", "#   #", "#   #"),
    "O": (" ### ", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "),
    "P": ("#### ", "#   #", "#   #", "#### ", "#    ", "#    ", "#    "),
    "Q": (" ### ", "#   #", "#   #", "#   #", "# # #", "#  # ", " ## #"),
    "R": ("#### ", "#   #", "#   #", "#### ", "# #  ", "#  # ", "#   #"),
    "S": (" ####", "#    ", "#    ", " ### ", "    #", "    #", "#### "),
    "T": ("#####", "  #  ", "  #  ", "  #  ", "  #  ", "  #  ", "  #  "),
    "U": ("#   #", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "),
    "V": ("#   #", "#   #", "#   #", "#   #", "#   #", " # # ", "  #  "),
    "W": ("#   #", "#   #", "#   #", "# # #", "# # #", "# # #", " # # "),
    "X": ("#   #", "#   #", " # # ", "  #  ", " # # ", "#   #", "#   #"),
    "Y": ("#   #", "#   #", " # # ", "  #  ", "  #  ", "  #  ", "  #  "),
    "Z": ("#####", "    #", "   # ", "  #  ", " #   ", "#    ", "#####"),
    "/": ("    #", "    #", "   # ", "  #  ", " #   ", "#    ", "#    "),
    "-": ("     ", "     ", "     ", "#####", "     ", "     ", "     "),
    ".": ("     ", "     ", "     ", "     ", "     ", " ##  ", " ##  "),
    ",": ("     ", "     ", "     ", "     ", " ##  ", "  #  ", " #   "),
    "?": (" ### ", "#   #", "    #", "   # ", "  #  ", "     ", "  #  "),
    ":": ("     ", " ##  ", " ##  ", "     ", " ##  ", " ##  ", "     "),
    "=": ("     ", "     ", "#####", "     ", "#####", "     ", "     "),
    ">": (" #   ", "  #  ", "   # ", "    #", "   # ", "  #  ", " #   "),
}


def glyph_runs(ch):
    """Vertical runs (column, first row, length) of a glyph: one framebuffer span each,
    since screen columns are framebuffer rows on this rotated panel."""
    rows = FONT_ROWS.get(ch.upper())
    runs = []
    for col in range(5) if rows else ():
        r = 0
        while r < 7:
            if rows[r][col] == "#":
                start = r
                while r < 7 and rows[r][col] == "#":
                    r += 1
                runs.append((col, start, r - start))
            r += 1
    return runs


def text_width(text, scale):
    return len(text) * 6 * scale


YELLOW, GREEN, GREY = (255, 210, 0), (90, 230, 90), (170, 170, 170)
# The buttons and keys, the same on both test screens: (buttons / keys, meaning, colour)
LEGEND_FAULTS = (("Y  /  UP  /  C", "CROSS-FEED: COLOURS WRONG", YELLOW),
                 ("X  /  DOWN  /  S", "STATIC", YELLOW))
LEGEND_OTHER = ("RIGHT  /  O", "SOMETHING ELSE", YELLOW)
LEGEND_STOP = ("B  /  ESC  /  Q", "STOP THE TEST", GREY)
REFRESH_LEGEND = LEGEND_FAULTS + (("LEFT  /  J", "STUTTER: BALL OR BOXES JUMP", YELLOW), LEGEND_OTHER, LEGEND_STOP)
WAKE_LEGEND = (("A  /  ENTER", "LOOKS RIGHT", GREEN),) + LEGEND_FAULTS + (LEGEND_OTHER, LEGEND_STOP)


def last_switch_text(timing):
    if not timing or "picture_ms" not in timing:
        return None
    return (f"LAST SWITCH: PICTURE BACK IN {timing['picture_ms']} MS"
            + (f", DARK {timing['dark_ms']} MS" if "dark_ms" in timing else ""))


def info_items(hz, index, total, previous, off_on, clock_khz, timings, build, reads, note=None,
               last=None, faults=0):
    """What the info band shows: (text, scale, colour, x, y) in screen coordinates
    (landscape, from the band's top-left corner). last: the previous switch's
    timing text; faults: switches you have flagged so far."""
    big = f"{hz} HZ"
    x2 = text_width(big, INFO_BIG) + 50
    if index == 0:
        detail = "WARM-UP, NOT COUNTED"
    else:
        detail = f"SWITCH {index} OF {total}" + (f"   FROM {previous} HZ" if previous else "   FROM THE DESKTOP")
    if off_on:
        detail += "   SCREEN OFF/ON FIRST"
    items = [(big, INFO_BIG, (255, 255, 255), 0, 12),
             (detail, 4, (255, 255, 255), x2, 12),
             (f"{clock_khz / 1000:.1f} MHZ   {timings.upper()}", 4, (170, 170, 170), x2, 52),
             (f"BRIDGE BUILD {build[2:].upper()}   PANEL READS {'ON' if reads else 'OFF'}", 4, GREY, x2, 92)]
    status = (last or "LAST SWITCH: -") + f"   FAULTS SO FAR: {faults}"
    items.append((status, 3, (255, 90, 90) if faults else (150, 150, 150), 0, 128))
    # the legend in two columns of three rows
    for n, (keys, meaning, rgb) in enumerate(REFRESH_LEGEND):
        col, row = divmod(n, 3)
        x, y = col * 900, 162 + row * 30
        items.append((keys, 3, rgb, x, y))
        items.append((meaning, 3, rgb, x + 340, y))
    if note:
        items.append((note, 4, (255, 60, 60), 0, 254))
    return items


# Timing from the bridge's own counters (E9-based builds), polled over AUX. DPCD
# 0x330-0x33B: 0 sleeps, 3 asleep, 4 wakes, 6 full restarts, 9 EC start-ups,
# 10 hold, 11 bridge start-ups. The sleep counter goes up when the sleep has
# FINISHED (display off, 45 ticks, sleep in, 107 ticks, command mode); the wake
# counter just BEFORE the wake table runs (160 ticks of waits, display on near
# the end). 1 bridge tick = 1.13 ms (measured).
TIMING_BUILDS = ("0xe9", "0xeb", "0xf8", "0xf9", "0xfa", "0xfc")
TICK_S = 0.00113
SLEEP_TAIL_S = (45 + 107) * TICK_S + 0.005      # display off -> sleep counter
WAKE_TABLE_S = 160 * TICK_S + 0.005             # wake counter -> display on
START_TABLE_S = 233 * TICK_S + 0.005            # bridge start-up counter -> display on (E10's start)
TIMING_SPAN = (0x330, 13)                       # ... 12 = E10's release status
POLL_S = 0.004


class BridgeWatch(threading.Thread):
    """Reads DPCD 0x330-0x33B in one AUX transfer every few ms and keeps the
    changes: [(monotonic seconds, bytes)]. Stops after the limit, or a little
    after the picture should be back."""

    def __init__(self, path, limit=5.0):
        super().__init__(daemon=True)
        self.path, self.limit = path, limit
        self.samples, self.errors = [], 0
        self.done = threading.Event()

    def run(self):
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError:
            self.errors += 1
            return
        try:
            end = time.monotonic() + self.limit
            while not self.done.is_set() and time.monotonic() < end:
                try:
                    data = os.pread(fd, TIMING_SPAN[1], TIMING_SPAN[0])
                except OSError:
                    self.errors += 1
                    time.sleep(0.02)
                    continue
                if len(data) != TIMING_SPAN[1]:
                    self.errors += 1
                    time.sleep(0.02)
                    continue
                now = time.monotonic()
                if not self.samples or self.samples[-1][1] != data:
                    self.samples.append((now, data))
                time.sleep(POLL_S)
        finally:
            os.close(fd)

    def stop(self):
        self.done.set()
        self.join(1.0)


def first_change(samples, index, after=None):
    """Time the byte at index first differs from its first sample."""
    if not samples:
        return None
    base = samples[0][1][index]
    for t, data in samples:
        if data[index] != base and (after is None or t >= after):
            return t
    return None


def switch_timing(samples, t_start, t_mode, t_mode_done):
    """Estimated times (ms) for one switch. t_start: the output went off (off/on
    switches) or the mode change began; t_mode: the mode change call."""
    if not samples:
        return None
    out = {"modeset_ms": round((t_mode_done - t_mode) * 1000)}
    slept = first_change(samples, 0)
    woke = first_change(samples, 4)
    started = first_change(samples, 11)
    if slept is not None:
        out["dark_from_ms"] = round((slept - SLEEP_TAIL_S - t_start) * 1000)
    if woke is not None:
        out["picture_ms"] = round((woke + WAKE_TABLE_S - t_start) * 1000)
    elif started is not None:
        out["picture_ms"] = round((started + START_TABLE_S - t_start) * 1000)
    if "dark_from_ms" in out and "picture_ms" in out:
        out["dark_ms"] = out["picture_ms"] - out["dark_from_ms"]
    return out


START_BUILDS = ("0xea", "0xf9", "0xfa", "0xfc")  # E10 / Fix v3.2: the bridge starts the panel at power-up


def wake_start_up(samples, t_return, build):
    """Who started the panel after this wake, from the counters right after it.
    The bridge powers up, so its counters start again from 0 at every wake."""
    if not samples:
        return None
    first = samples[0][1]
    out = {"ec_starts": first[9], "first_look_ms": round((samples[0][0] - t_return) * 1000)}
    if build in START_BUILDS:
        out.update(bridge_starts=first[11], hold=first[10], release=first[12])
        if first[10]:                           # still holding when we looked: time the release
            done = first_change(samples, 11)
            if done is not None:
                out["picture_ms"] = round((done + START_TABLE_S - t_return) * 1000)
        last = samples[-1][1]
        out.update(bridge_starts=last[11], hold=last[10], release=last[12])
    return out


def start_up_text(info):
    if not info:
        return "?"
    if "bridge_starts" not in info:
        return f"EC x{info['ec_starts']}"
    if info["bridge_starts"]:
        ok = info["release"] & 0x0F == 0x05
        return f"bridge {info['release']:#04x}" + ("" if ok else " QUEUED")
    return "HELD" if info["hold"] else "EC only"


def timing_lines(holds):
    """Averages and extremes, switches and off/on separately."""
    lines = []
    for kind, pick in (("rate switches", lambda h: not h["off_on"]), ("off/on switches", lambda h: h["off_on"])):
        rows = [h for h in holds if h["index"] and pick(h) and (h.get("timing") or {}).get("picture_ms") is not None]
        if not rows:
            continue
        pic = [h["timing"]["picture_ms"] for h in rows]
        dark = [h["timing"]["dark_ms"] for h in rows if "dark_ms" in h["timing"]]
        slow = max(rows, key=lambda h: h["timing"]["picture_ms"])
        text = (f"  {kind}: picture back {sum(pic) / len(pic):.0f} ms on average after the change began "
                f"(slowest {slow['timing']['picture_ms']} ms, {slow['hz']} Hz, switch {slow['index']})")
        if dark:
            text += f"; panel dark {sum(dark) / len(dark):.0f} ms on average ({min(dark)}-{max(dark)})"
        lines.append(text)
    if lines:
        lines.insert(0, "Timing (estimated from the bridge's counters, about +-10 ms):")
    return lines


class Ball:
    def __init__(self, w, h, top, x_range=None):
        self.lo_x, self.hi_x = x_range or (BALL_R, w - BALL_R - 1)
        self.lo_y, self.hi_y = top + BALL_R, h - BALL_R - 1
        self.x, self.y = float(w // 3), float((self.lo_y + self.hi_y) // 2)
        self.vx, self.vy = BALL_SPEED * math.cos(0.6), BALL_SPEED * math.sin(0.6)

    def step(self, seconds):
        self.x += self.vx * seconds
        self.y += self.vy * seconds
        for axis, lo, hi in (("x", self.lo_x, self.hi_x), ("y", self.lo_y, self.hi_y)):
            v = "v" + axis
            pos = getattr(self, axis)
            while pos < lo or pos > hi:
                pos = 2 * lo - pos if pos < lo else 2 * hi - pos
                setattr(self, v, -getattr(self, v))
            setattr(self, axis, pos)
        return int(self.x), int(self.y)


def pixel(rgb):
    r, g, b = rgb
    return bytes([b, g, r, 0])                  # XRGB8888, little endian


class Canvas:
    """Colour bars with a black strip of frame boxes, a ball drawn and erased per
    frame. buf: the mapped framebuffer (or a bytearray in tests)."""

    def __init__(self, buf, w, h, pitch, flip=False):
        self.buf, self.w, self.h, self.pitch, self.flip = buf, w, h, pitch, flip
        self.band_h = (h - STRIP) // len(BANDS)
        self.span = [round(math.sqrt(BALL_R * BALL_R - dy * dy)) for dy in range(-BALL_R, BALL_R + 1)]
        self.ball_pos = self.lit = None
        self.info_wanted = self.info_drawn = None
        self.info_x = (0, INFO_H) if flip else (w - INFO_H, w)     # framebuffer columns of the info band
        pad = bytes(pitch - 4 * w)
        black = pixel((0, 0, 0)) * w + pad
        for y in range(h):
            buf[y * pitch:(y + 1) * pitch] = black if y < STRIP else self.colour(y) * w + pad
        self.clear_info()
        for i in range(BOXES):
            self.box(i, BOX_OFF)

    def ball_x_range(self):
        """Where the ball's centre may go: clear of the info band."""
        if self.flip:
            return INFO_H + BALL_R, self.w - BALL_R - 1
        return BALL_R, self.w - INFO_H - BALL_R - 1

    def screen_rect(self, sx, sy, sw, sh, rgb):
        """Fill a rectangle given in screen coordinates (landscape, 0,0 top left).
        The panel is mounted right side up (like the stock Deck's, KWin Rotated270):
        screen x = framebuffer row, screen y = framebuffer columns from the right.
        flip turns it 180 degrees."""
        if self.flip:
            y0, x0 = self.h - sx - sw, sy
        else:
            y0, x0 = sx, self.w - sy - sh
        y0, y1 = max(0, y0), min(self.h, y0 + sw)
        x0, x1 = max(0, x0), min(self.w, x0 + sh)
        if y1 <= y0 or x1 <= x0:
            return
        line = pixel(rgb) * (x1 - x0)
        for y in range(y0, y1):
            at = y * self.pitch + 4 * x0
            self.buf[at:at + 4 * (x1 - x0)] = line

    def text(self, text, scale, rgb, sx, sy):
        for i, ch in enumerate(text):
            for col, row, n in glyph_runs(ch):
                self.screen_rect(sx + (6 * i + col) * scale, sy + row * scale, scale, n * scale, rgb)

    def clear_info(self):
        x0, x1 = self.info_x
        line = pixel((0, 0, 0)) * (x1 - x0)
        for y in range(STRIP, self.h):
            at = y * self.pitch + 4 * x0
            self.buf[at:at + 4 * (x1 - x0)] = line

    def draw_info(self, items):
        self.clear_info()
        left = 30 if self.flip else STRIP + 30          # clear of the frame-box column
        for text, scale, rgb, sx, sy in items:
            self.text(text, scale, rgb, left + sx, sy)
        self.info_wanted = self.info_drawn = items

    def colour(self, y):
        return pixel(BANDS[min((y - STRIP) // self.band_h, len(BANDS) - 1)])

    def box(self, i, rgb):
        gap = self.w // BOXES
        x0 = i * gap + (gap - BOX_W) // 2
        line = pixel(rgb) * BOX_W
        for y in range(BOX_Y, BOX_Y + BOX_H):
            at = y * self.pitch + 4 * x0
            self.buf[at:at + 4 * BOX_W] = line

    def ball(self, pos, erase=False):
        cx, cy = pos
        dot = pixel(BALL)
        for dy, half in zip(range(-BALL_R, BALL_R + 1), self.span):
            y = cy + dy
            x0, x1 = max(0, cx - half), min(self.w, cx + half + 1)
            at = y * self.pitch + 4 * x0
            self.buf[at:at + 4 * (x1 - x0)] = (self.colour(y) if erase else dot) * (x1 - x0)

    def frame(self, frame_no, pos):
        if self.info_wanted is not None and self.info_wanted is not self.info_drawn:
            self.draw_info(self.info_wanted)
        if self.ball_pos is not None:
            self.ball(self.ball_pos, erase=True)
        if self.lit is not None:
            self.box(self.lit, BOX_OFF)
        self.lit = frame_no % BOXES
        self.box(self.lit, BOX_ON)
        self.ball(pos)
        self.ball_pos = pos


def panel_values(reads, data, counts, done):
    """{command: reply bytes or None} from the reader's RAM."""
    out, at = {}, 0
    for i, (cmd, length) in enumerate(reads):
        reply = data[at:at + length]
        at += length
        out[cmd] = bytes(reply) if i < done and counts[i] else None
    return out


def judge(holds, final_ok=True, after_kernel=()):
    """(problems, notes) from the hold records. A hold: rate, measured Hz, flips,
    faults (your keys), panel (the read that covers it), link, kernel."""
    problems, notes = [], []
    reference = {}
    reads_used = any(h.get("panel") for h in holds)
    for h in holds:
        where = f"{h['hz']} Hz (switch {h['index']})" if h["index"] else "the desktop before the test"
        for label, t in h.get("faults", []):
            problems.append(f"you flagged {label} at {where}, {t:.1f} s in")
        p = h.get("panel")
        if p is None:
            if h["index"] and reads_used:
                notes.append(f"no panel read covers {where}")
        elif "error" in p:
            problems.append(f"panel read for {where}: {p['error']}")
        else:
            v = {int(k, 16): (bytes.fromhex(x) if x is not None else None) for k, x in p["values"].items()}
            # before the test: errors from earlier use (e.g. Game Mode), worth knowing, not a test failure
            found = problems if h["index"] else notes
            if v.get(0x05) and v[0x05][0] & 0x7F:
                n = v[0x05][0] & 0x7F
                found.append(f"panel counted {n} DSI error{'s' if n > 1 else ''}"
                                f"{' (overflowed)' if v[0x05][0] & 0x80 else ''} at {where}")
            if v.get(0x0E) and v[0x0E][0] & 1:
                found.append(f"panel flagged a DSI error (0E) at {where}")
            if p.get("silent"):
                problems.append(f"panel didn't answer {p['silent']} read(s) at the wake after {where}")
            for cmd in (0x0A, 0x0F, 0x8F, 0x54):
                if v.get(cmd) is None:
                    continue
                if cmd not in reference:
                    reference[cmd] = (v[cmd], where)
                elif v[cmd] != reference[cmd][0]:
                    problems.append(f"panel {cmd:02X}h = {v[cmd].hex()} at {where} "
                                    f"(was {reference[cmd][0].hex()} at {reference[cmd][1]})")
        if not h["index"]:
            continue
        link = h.get("link")
        errors = [e for e in (link or {}).get("symbol_errors") or [] if e]
        if errors:
            problems.append(f"eDP symbol errors {errors} at {where}")
        if link is not None and link.get("link_ok") is False:
            problems.append(f"eDP link not locked/aligned at {where}: lanes {link.get('lane_status')}")
        bad = [line for line in h.get("kernel") or [] if kernel_bad(line)]
        if bad:
            problems.append(f"{len(bad)} kernel error message(s) at {where}: {bad[0][:120]}")
        else:
            other = [line for line in h.get("kernel") or [] if not KERNEL_HARMLESS.search(line)]
            if other:
                notes.append(f"{len(other)} kernel message(s) at {where}: {other[0][:120]}")
        if h.get("error"):
            problems.append(f"{h['error']} at {where}")
        measured = h.get("measured_hz")
        if measured and abs(measured - h["hz"]) > max(0.5, h["hz"] * 0.01):
            problems.append(f"measured {measured:.2f} Hz at {where}")
        if h.get("missed"):
            notes.append(f"{h['missed']} frame(s) not flipped by this script at {where} (host timing, "
                         "not the panel)")
    if not final_ok:
        notes.append("the read after the desktop came back wasn't collected")
    bad = [line for line in after_kernel if kernel_bad(line)]
    if bad:
        notes.append(f"{len(bad)} kernel error message(s) while the desktop came back: {bad[0][:120]}")
    return problems, notes


def summary_lines(meta, holds, problems, notes):
    lines = [f"DeckSight refresh suite {meta['started']}  ({meta['duration']:.0f} s)",
             f"bridge build {meta['build']}, timings {meta['timings']}, "
             f"{meta['switches_done']}/{meta['switches']} switches, {meta['hold']:g} s each"
             + (f", stopped early ({meta['stopped']})" if meta.get("stopped") else ""),
             "",
             " #  rate   via      measured  flips miss  panel 05 0A 0E 0F 8F 54   link  picture  dark  you"]
    for h in holds:
        p = h.get("panel") or {}
        if "values" in p:
            vals = " ".join((p["values"].get(f"{c:02x}") or "--")[:2] for c, _ in READS)
        else:
            vals = "  ".join(["--"] * len(READS)) if not p else "read error"
        if not h["index"]:
            lines.append(f"    desktop before the test                    {vals}")
            continue
        link = h.get("link") or {}
        link_text = "ok" if link.get("link_ok") else ("BAD" if link else "?")
        hz = f"{h['measured_hz']:.2f}" if h.get("measured_hz") else "-"
        faults = ",".join(sorted({f for f, _ in h.get("faults", [])})) or "-"
        timing = h.get("timing") or {}
        picture = f"{timing['picture_ms']}" if "picture_ms" in timing else "-"
        dark = f"{timing['dark_ms']}" if "dark_ms" in timing else "-"
        lines.append(f"{h['index']:2d}  {h['hz']:3d}   {'off/on' if h['off_on'] else 'switch':7}  {hz:>8}  "
                     f"{h.get('flips', 0):5d} {h.get('missed', 0):4d}        {vals}   {link_text:4}  "
                     f"{picture:>7}  {dark:>4}  {faults}")
    lines.append("")
    lines.append("RESULT: " + ("PASS, nothing found" if not problems else f"{len(problems)} problem(s)"))
    lines += [f"  ! {p}" for p in problems]
    lines += [f"  - {n}" for n in notes]
    lines += timing_lines(holds)
    if any(h.get("timing") for h in holds):
        lines.append("picture/dark: ms from the change starting (off/on: the output going off) to the picture "
                     "back, and how long the panel was dark (bridge counters, estimated).")
    lines.append("Panel columns: the read at the NEXT wake, so they cover the time at that rate "
                 "(05 = DSI errors, cleared by each read).")
    return lines


# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------

class Screen:
    """Two page-flipped canvases on the eDP CRTC."""

    def __init__(self, mc, fd, w, h, flip=False):
        self.mc, self.fd, self.w, self.h = mc, fd, w, h
        self.bufs = []
        mc.drm.drmModePageFlip.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32,
                                           ctypes.c_uint32, ctypes.c_void_p]
        for _ in range(2):
            req = bytearray(struct.pack("<IIIIIIQ", h, w, 32, 0, 0, 0, 0))
            fcntl.ioctl(fd, mc.DRM_IOCTL_MODE_CREATE_DUMB, req)
            _, _, _, _, handle, pitch, size = struct.unpack("<IIIIIIQ", req)
            fb = ctypes.c_uint32()
            if mc.drm.drmModeAddFB(fd, w, h, 24, 32, pitch, handle, ctypes.byref(fb)):
                raise OSError(ctypes.get_errno(), "drmModeAddFB failed")
            mreq = bytearray(struct.pack("<IIQ", handle, 0, 0))
            fcntl.ioctl(fd, mc.DRM_IOCTL_MODE_MAP_DUMB, mreq)
            offset = struct.unpack("<IIQ", mreq)[2]
            mem = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_WRITE | mmap.PROT_READ, offset=offset)
            self.bufs.append({"handle": handle, "fb": fb.value, "mem": mem,
                              "canvas": Canvas(mem, w, h, pitch, flip)})
        self.front = 0

    def set_info(self, items, now=False):
        """Show new info text: drawn into each buffer the next time it is drawn,
        or straight away into both (now=True, before a modeset)."""
        for b in self.bufs:
            b["canvas"].info_wanted = items
            if now:
                b["canvas"].draw_info(items)

    def destroy(self):
        for b in self.bufs:
            b["mem"].close()
            self.mc.drm.drmModeRmFB(self.fd, b["fb"])
            fcntl.ioctl(self.fd, self.mc.DRM_IOCTL_MODE_DESTROY_DUMB, bytearray(struct.pack("<I", b["handle"])))


class Inputs:
    def __init__(self, mc):
        self.mc = mc
        self.fds = mc.open_inputs()
        self.last = {}
        self.nodes, self.next_look = self._nodes(), 0.0

    @staticmethod
    def _nodes():
        """The input devices there are now. A device that comes back has a new inode, even under its old name."""
        out = set()
        for path in glob.glob("/dev/input/event*"):
            try:
                out.add((path, os.stat(path).st_ino))
            except OSError:
                pass
        return out

    def _look_again(self):
        """Open keyboards and pads that (re)appeared, e.g. a Bluetooth keyboard that slept. Once a second."""
        now = time.monotonic()
        if now < self.next_look:
            return
        self.next_look, nodes = now + 1.0, self._nodes()
        if nodes == self.nodes:
            return
        self.nodes, known = nodes, {os.fstat(fd).st_ino for fd in self.fds}
        for fd, name in self.mc.open_inputs().items():
            if os.fstat(fd).st_ino in known:
                os.close(fd)
            else:
                self.fds[fd] = name
                print(f"   input device back: {name}")

    def flush(self):
        for fd in list(self.fds):
            while self.mc.read_events(self.fds, fd):
                pass

    def handle(self, ready):
        """Labels pressed ('quit' to stop)."""
        out = []
        for fd in ready:
            if fd == sys.stdin.fileno():
                ans = sys.stdin.readline().strip().lower()
                out.append("quit" if ans == "q" else STDIN_KEYS.get(ans))
                continue
            if fd not in self.fds:
                continue
            data = self.mc.read_events(self.fds, fd)
            size = self.mc.EVENT.size
            for off in range(0, len(data) - size + 1, size):
                _, _, typ, code, val = self.mc.EVENT.unpack_from(data, off)
                if typ == EV_KEY and val == 1:
                    out.append("quit" if code in QUIT_KEYS else FAULT_KEYS.get(code))
                elif typ == EV_ABS and code in (ABS_HAT0X, ABS_HAT0Y) and val in (-1, 1):
                    out.append({(ABS_HAT0Y, -1): "cross-feed", (ABS_HAT0Y, 1): "static",
                                (ABS_HAT0X, -1): "stutter", (ABS_HAT0X, 1): "other"}[(code, val)])
        now, labels = time.time(), []
        for label in filter(None, out):
            if label != "quit" and now - self.last.get(label, 0) < DEBOUNCE:
                continue
            self.last[label] = now
            labels.append(label)
        return labels

    def watch(self):
        self._look_again()
        return list(self.fds) + ([sys.stdin.fileno()] if sys.stdin.isatty() else [])


class Quit(Exception):
    pass


class PanelReader:
    """Fix v3.1's reader: our list, a request before each wake, the reply after."""

    def __init__(self, pr):
        self.pr = pr
        self.bridge = pr.Bridge()                       # checks build 0xF8/0xF9, services, EC idle
        if self.bridge.ram(pr.RAM_MARK, 1)[0] != pr.RAM_MARK_VALUE:
            self.bridge.close()
            raise pr.ReadError("0x340-0x37F isn't RAM on this boot (the power-up mark is missing)")
        self.saved_list = self.bridge.ram(pr.LIST & 0xFF, 2 * pr.MAX_COMMANDS)
        self.how = self.bridge.write_list(pr.encode(READS))

    def request(self):
        aux, pr = self.bridge.aux, self.pr
        aux.write(pr.REQUEST, bytes([aux.read(pr.REQUEST, 1)[0] | pr.READ_BIT]))

    def collect(self):
        pr, b = self.pr, self.bridge
        try:
            if b.aux.read(pr.REQUEST, 1)[0] & pr.READ_BIT:
                return {"error": "no panel wake since the request (still requested)"}
            deadline = time.time() + IDLE_WAIT_SECONDS
            while b.mailbox.display_state() not in (0x16, 0x19):
                if time.time() > deadline:
                    return {"error": f"EC display state {b.mailbox.display_state():#04x}, not idle"}
                time.sleep(0.1)
            status = b.aux.read(pr.STATUS, 1)[0]
            done = b.ram(pr.DONE, 1)[0]
            data = b.ram(pr.DATA, sum(n for _, n in READS))
            counts = b.ram(pr.COUNTS, len(READS))
        except (OSError, TimeoutError, pr.ReadError) as error:
            return {"error": str(error)}
        values = panel_values(READS, data, counts, done)
        return {"values": {f"{c:02x}": (v.hex() if v is not None else None) for c, v in values.items()},
                "done": done, "silent": status >> 4}

    def close(self):
        try:
            self.bridge.write_list(self.saved_list)
        except Exception:
            pass
        self.bridge.close()


def user_home():
    return pwd.getpwnam(os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name).pw_dir


def output_paths(kind=""):
    folder = os.path.join(user_home(), SUITE_DIR)
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + kind
    base = os.path.join(folder, stamp)
    n = 1
    while os.path.exists(base + ".jsonl") or os.path.exists(base + "-summary.txt"):
        n += 1
        base = os.path.join(folder, f"{stamp}-{n}")
    return folder, base + ".jsonl", base + "-summary.txt"


def chown(*paths):
    if os.environ.get("SUDO_UID"):
        for p in paths:
            try:
                os.chown(p, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
            except OSError:
                pass


def hold_rate(mc, screen, crtc, ball, hz, seconds, inputs, frame_no, t_start, on_fault=None):
    """Animate for `seconds` at the mode just set. Returns (stats, faults, error, frame_no)."""
    stats, faults = FlipStats(), []
    fd, end = screen.fd, time.time() + seconds
    last_t = None
    error = None
    while select.select([fd], [], [], 0)[0]:        # a late flip event from a stalled hold
        os.read(fd, 4096)
    while time.time() < end:
        back = 1 - screen.front
        canvas = screen.bufs[back]["canvas"]
        canvas.frame(frame_no, ball.step(0 if last_t is None else 1.0 / hz))
        if mc.drm.drmModePageFlip(fd, crtc, screen.bufs[back]["fb"], DRM_MODE_PAGE_FLIP_EVENT, None):
            error = f"page flip failed: {os.strerror(ctypes.get_errno())}"
            break
        flipped = False
        deadline = time.time() + FLIP_TIMEOUT
        while not flipped:
            left = deadline - time.time()
            if left <= 0:
                error = "page flip never completed (display stalled)"
                break
            ready, _, _ = select.select([fd] + inputs.watch(), [], [], left)
            for label in inputs.handle([r for r in ready if r != fd]):
                if label == "quit":
                    raise Quit()
                faults.append((label, time.time() - t_start))
                if on_fault:
                    on_fault(label, faults[-1][1], False)
            if fd in ready:
                for t, seq in parse_flip_events(os.read(fd, 4096)):
                    flipped = True
                    if last_t is not None and stats.last is not None:
                        # advance the ball by any vblanks we missed, so its speed stays honest
                        skipped = seq - stats.last[1] - 1
                        if skipped > 0:
                            ball.step(skipped / hz)
                    stats.add(t, seq)
                    last_t = t
        if error:
            break
        screen.front = back
        frame_no += 1
    return stats, faults, error, frame_no


def warm_up(mc, fd, crtc, conn, screen, ball, inputs, timings, build, total, reads, frame_no):
    """The uncounted first switch (see WARM_UP_HZ). Returns (rate, frame_no);
    nothing here is judged. A stall is printed, not counted."""
    mode = mc.make_mode(WARM_UP_HZ)
    screen.set_info(info_items(WARM_UP_HZ, 0, total, None, False, mode.clock, timings, build, reads), now=True)
    screen.front = 0
    if mc.drm.drmModeSetCrtc(fd, crtc, screen.bufs[0]["fb"], 0, 0, ctypes.byref(conn), 1, ctypes.byref(mode)):
        print(f"warm-up: the kernel rejected {WARM_UP_HZ} Hz ({os.strerror(ctypes.get_errno())}); going on")
        return None, frame_no
    time.sleep(1.0)
    t0 = time.time()
    stats, faults, error, frame_no = hold_rate(mc, screen, crtc, ball, WARM_UP_HZ, WARM_UP_SECONDS, inputs,
                                               frame_no, t0)
    print(f"warm-up: {WARM_UP_HZ} Hz, {stats.flips} flips" + (f" ({error}, not counted)" if error else "")
          + "".join(f"; you flagged {label} (not counted)" for label, _ in faults))
    return WARM_UP_HZ, frame_no


def recover(seconds):
    """Start every run from a freshly powered bridge and panel: a system sleep and
    wake (the bridge loses power, the EC's normal resume brings everything back up).
    2026-12-07: a broken panel link survived the end of a run and made the next run
    meaningless. Done before systemd-inhibit, which blocks sleep, and before we take
    the display."""
    print(f"Recovery: sleeping for {seconds} s, then the Deck wakes itself "
          "(if it doesn't, press the power button).")
    subprocess.run(["sync"])
    started = time.time()
    result = subprocess.run(["rtcwake", "-m", "mem", "-s", str(seconds)], capture_output=True, text=True)
    if result.returncode:
        sys.exit("Recovery sleep failed: " + (result.stderr.strip() or f"rtcwake exit {result.returncode}")
                 + "\nSleep and wake the Deck with the power button, then rerun with --no-recover.")
    if time.time() - started < seconds - 1:
        sys.exit("The Deck didn't seem to sleep (rtcwake returned at once). Sleep and wake it with the "
                 "power button, then rerun with --no-recover.")
    print(f"Awake. Waiting {RESUME_SETTLE_SECONDS} s for the desktop and the bridge to settle...")
    time.sleep(RESUME_SETTLE_SECONDS)


SLEEP_TRIES = 3
WAKE_LABELS = {"": "ok", "c": "cross-feed", "s": "static", "o": "other"}
STOCK_RATE = "stock firmware: about 5 faults in 100 restarts (r04, 5/102)"


def upper_95(k, n):
    """Upper end of the 95% range for a fault rate of k in n (Clopper-Pearson)."""
    if n == 0 or k >= n:
        return 1.0

    def at_most_k(p):
        return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))
    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if at_most_k(mid) > 0.025:
            lo = mid
        else:
            hi = mid
    return hi


def wake_summary(meta, wakes):
    labelled = [w for w in wakes if w.get("label")]
    faults = [w for w in labelled if w["label"] != "ok"]
    n, k = len(labelled), len(faults)
    lines = [f"DeckSight wake test {meta['started']}  ({meta['duration']:.0f} s)",
             f"bridge build {meta['build']}, {n}/{meta['wakes']} wakes labelled, {meta['sleep']} s asleep each"
             + (f", stopped early ({meta['stopped']})" if meta.get("stopped") else ""),
             "",
             " #  you          link  woke after  started by       kernel"]
    for w in wakes:
        link = w.get("link") or {}
        link_text = "ok" if link.get("link_ok") else ("BAD" if link else "?")
        bad = [line for line in w.get("kernel") or [] if kernel_bad(line)]
        lines.append(f"{w['index']:2d}  {w.get('label') or '-':12} {link_text:4}  {w.get('slept', 0):6.1f} s   "
                     f"{start_up_text(w.get('start_up')):15}  " + (bad[0][:60] if bad else "-"))
    lines.append("")
    if n:
        lines.append(f"RESULT: {k} fault(s) in {n} wakes ({100 * k / n:.0f}%); the true rate is likely "
                     f"below {100 * upper_95(k, n):.0f}% (95%)")
        kinds = {}
        for w in faults:
            kinds[w["label"]] = kinds.get(w["label"], 0) + 1
        if kinds:
            lines.append("  faults: " + ", ".join(f"{v} {label}" for label, v in sorted(kinds.items())))
    else:
        lines.append("RESULT: no wakes labelled")
    starts = [w.get("start_up") for w in wakes if w.get("start_up") and "bridge_starts" in w["start_up"]]
    if starts:
        by_bridge = [st for st in starts if st["bridge_starts"]]
        queued = [st for st in by_bridge if st["release"] & 0x0F != 0x05]
        lines.append(f"  bridge start-up: {len(by_bridge)} of {len(starts)} wakes" +
                     (f"; {len(queued)} with the EC's packets left QUEUED (a double start)" if queued else
                      ", the EC's packets dropped every time" if by_bridge else ""))
        timed = [st["picture_ms"] for st in starts if "picture_ms" in st]
        if timed:
            rest = len(starts) - len(timed)
            lines.append(f"  picture back {sum(timed) / len(timed):.0f} ms on average after the system resumed "
                         f"({min(timed)}-{max(timed)} ms, timed on {len(timed)} of {len(starts)} wakes"
                         + (f"; on {rest} the start-up was over before the first look)" if rest else ")"))
        else:
            lines.append("  the bridge's start-up was always done before the first look, about "
                         f"{min(st['first_look_ms'] for st in starts)} ms after the system resumed, so its "
                         "length can't be timed from here")
    links = [w["index"] for w in wakes if (w.get("link") or {}).get("link_ok") is False]
    if links:
        lines.append(f"  ! eDP link not locked/aligned after wake(s) {links}")
    lines.append(f"  - for comparison, {STOCK_RATE}")
    return lines


# Wake test card: a normal full-screen window in the desktop (no mode change: a
# modeset restarts the panel and would hide the fault being looked for).
CARD_W, CARD_H = 1920, 1080
CARD_TOP = 460                                  # black band with the text; bars below
WAKE_KEYS = {
    28: "ok", 96: "ok", 304: "ok",                                               # Enter, keypad Enter, A
    46: "cross-feed", 103: "cross-feed", 544: "cross-feed", 308: "cross-feed",   # C, Up, d-pad up, Y (BTN_Y = 308)
    31: "static", 108: "static", 545: "static", 307: "static",                   # S, Down, d-pad down, X (BTN_X = 307)
    24: "other", 106: "other", 547: "other",                                     # O, Right, d-pad right
    1: "quit", 16: "quit", 305: "quit",                                          # Esc, Q, B
}
WAKE_HAT = {(ABS_HAT0Y, -1): "cross-feed", (ABS_HAT0Y, 1): "static", (ABS_HAT0X, 1): "other"}


def wake_event_label(typ, code, val):
    if typ == EV_KEY and val == 1:
        return WAKE_KEYS.get(code)
    if typ == EV_ABS:
        return WAKE_HAT.get((code, val))
    return None


class Card:
    """A landscape RGB picture: colour bars under a black band of text."""

    def __init__(self, w=CARD_W, h=CARD_H):
        self.w, self.h = w, h
        self.buf = bytearray(3 * w * h)
        band = w // len(BANDS)
        for x0 in range(0, w, band):
            self.rect(x0, CARD_TOP, band, h - CARD_TOP, BANDS[min(x0 // band, len(BANDS) - 1)])

    def rect(self, x, y, w, h, rgb):
        x0, x1, y0, y1 = max(0, x), min(self.w, x + w), max(0, y), min(self.h, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        line = bytes(rgb) * (x1 - x0)
        for yy in range(y0, y1):
            at = 3 * (yy * self.w + x0)
            self.buf[at:at + len(line)] = line

    def text(self, text, scale, rgb, x, y):
        self.extent = max(getattr(self, "extent", 0), x + text_width(text, scale))
        self.missing = getattr(self, "missing", set()) | {c for c in text.upper() if c != " " and c not in FONT_ROWS}
        for i, ch in enumerate(text):
            for col, row, n in glyph_runs(ch):
                self.rect(x + (6 * i + col) * scale, y + row * scale, scale, n * scale, rgb)

    def png(self):
        rows = b"".join(b"\0" + bytes(self.buf[3 * self.w * y:3 * self.w * (y + 1)]) for y in range(self.h))

        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def wake_card(index, total, last=None, faults=0, labelled=0, build="?", started=None):
    """started: who started the panel at the last wake (start_up_text)."""
    card = Card()
    card.text(f"WAKE {index} OF {total}", 10, (255, 255, 255), 60, 30)
    card.text(f"BRIDGE BUILD {build[2:].upper() if build.startswith('0x') else build}", 4, GREY, 900, 50)
    status = (f"LAST WAKE: {last.upper()}" + (f", STARTED BY {started.upper()}" if started else "")
              if last else "LAST WAKE: -") + f"   FAULTS SO FAR: {faults} OF {labelled}"
    card.text(status, 3, (255, 90, 90) if faults else (150, 150, 150), 60, 115)
    card.text("SLEEPS NOW AND WAKES ITSELF. AFTER THE WAKE, LOOK AT THE BARS BELOW:", 4, (200, 200, 200), 60, 150)
    card.text("RED  GREEN  BLUE  WHITE  GREY.  ANY OTHER COLOURS = CROSS-FEED.", 4, (200, 200, 200), 60, 190)
    for n, (keys, meaning, rgb) in enumerate(WAKE_LEGEND):
        y = 240 + n * 42
        card.text(keys, 5, rgb, 60, y)
        card.text(meaning, 5, rgb, 600, y)
    return card


class WakeScreen:
    """The card in a full-screen ffplay window in the user's desktop session."""

    def __init__(self, folder):
        from . import snapshot as repro
        self.session = repro.Session(False)
        self.path = os.path.join(folder, ".wake-card.png")
        self.proc = None

    def show(self, card):
        tmp = self.path + ".new"
        with open(tmp, "wb") as f:
            f.write(card.png())
        chown(tmp)
        os.replace(tmp, self.path)
        old = self.proc
        cmd = self.session._wrap(["env", "SDL_VIDEODRIVER=wayland", "ffplay", "-hide_banner", "-loglevel",
                                  "error", "-nostats", "-an", "-fs", "-window_title", "DeckSight wake test",
                                  self.path], True)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.5)                         # the new window is up before the old one goes
        if old is not None:
            old.terminate()
        if self.proc.poll() is not None:
            raise OSError("ffplay didn't start (is the desktop session running?)")

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def close(self):
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        for p in (self.path, self.path + ".new"):
            try:
                os.remove(p)
            except OSError:
                pass


def wait_wake_label(inputs):
    """Block until a label key or button (or a line in the terminal)."""
    watch = list(inputs.fds) + ([sys.stdin.fileno()] if sys.stdin.isatty() else [])
    while True:
        ready, _, _ = select.select(watch, [], [], 1.0)
        for fd in ready:
            if fd == sys.stdin.fileno():
                answer = sys.stdin.readline().strip().lower()
                if answer == "q":
                    return "quit"
                if answer in WAKE_LABELS:
                    return WAKE_LABELS[answer]
                continue
            data = inputs.mc.read_events(inputs.fds, fd)
            size = inputs.mc.EVENT.size
            for off in range(0, len(data) - size + 1, size):
                _, _, typ, code, val = inputs.mc.EVENT.unpack_from(data, off)
                label = wake_event_label(typ, code, val)
                if label:
                    return label


def read_build():
    """The bridge firmware's build byte ("0xf9"), or "?" (only when nothing else uses the mailbox)."""
    if not subprocess.run(["systemctl", "is-active", "--quiet", BRIGHTNESS_SERVICE]).returncode:
        return "?"
    try:
        from . import bridge as flash
        mailbox = flash.Mailbox()
        try:
            return f"{mailbox.read8(0x01, 0x99):#04x}"
        finally:
            mailbox.close()
    except Exception:
        return "?"


def wake_test(a):
    """Sleep and wake the Deck a.wake_test times. Before each sleep a full-screen
    card (colour bars + what to press) goes up as a normal desktop window, so it is
    on screen the moment the panel wakes, without any mode change of ours."""
    from . import drm as mc
    from . import snapshot as repro
    build = read_build()
    folder, log_path, summary_path = output_paths("-wake")
    started, wakes, stopped = time.time(), [], None
    dev = repro.aux_device()
    klog = repro.KernelLog()
    inputs = Inputs(mc)
    screen = WakeScreen(folder)
    print(f"Wake test: {a.wake_test} sleeps of {a.sleep_seconds} s. The test screen shows what to press "
          "(controller or keyboard). Input from: " + (", ".join(sorted(set(inputs.fds.values()))) or "the terminal only"))
    last, faults = None, 0
    try:
        for i in range(1, a.wake_test + 1):
            started_by = start_up_text(wakes[-1].get("start_up")) if wakes and wakes[-1].get("start_up") else None
            screen.show(wake_card(i, a.wake_test, last, faults, len([w for w in wakes if w.get("label")]),
                                  build, started_by))
            print(f"[{i}/{a.wake_test}] sleeping...", flush=True)
            subprocess.run(["sync"])
            for attempt in range(1, SLEEP_TRIES + 1):
                # The kernel refuses a sleep while a wake event is pending (2026-12-07: "rtcwake:
                # write error" right after a button press), so try again after a pause.
                time.sleep(1.0)
                inputs.flush()
                t0 = time.time()
                result = subprocess.run(["rtcwake", "-m", "mem", "-s", str(a.sleep_seconds)],
                                        capture_output=True, text=True)
                slept = time.time() - t0
                if not result.returncode and slept >= a.sleep_seconds - 1:
                    break
                print(f"  sleep attempt {attempt} failed: "
                      + (result.stderr.strip() or ("returned at once" if not result.returncode
                                                   else f"exit {result.returncode}")), flush=True)
                time.sleep(3.0)
            else:
                stopped = ("rtcwake failed: " + (result.stderr.strip() or f"exit {result.returncode}")
                           if result.returncode else "the Deck didn't sleep (rtcwake returned at once)")
                stopped += f" ({SLEEP_TRIES} tries)"
                break
            inputs.flush()                      # presses made while asleep (e.g. the power button)
            t_return = time.monotonic()
            watch = BridgeWatch(dev, limit=a.wake_settle)
            watch.run()                             # in this thread: polls for wake_settle seconds
            snap = repro.snapshot(dev)
            wake = {"index": i, "time": t0, "slept": round(slept, 1), "link": snap["decoded"],
                    "kernel": klog.new(), "card_shown": screen.alive(),
                    "start_up": wake_start_up(watch.samples, t_return, build),
                    "bridge_samples": [(round(t - t_return, 4), d.hex()) for t, d in watch.samples]}
            wakes.append(wake)
            if not wake["card_shown"]:
                print("  the test screen closed during the sleep; showing it again")
                screen.show(wake_card(i, a.wake_test, last, faults, len(wakes) - 1, build))
            print(f"  wake {i}: press on the controller or keyboard (or type Enter/c/s/o/q here)", flush=True)
            label = wait_wake_label(inputs)
            if label == "quit":
                stopped = "stopped by you"
                break
            wake["label"] = last = label
            faults += label != "ok"
            print(f"  wake {i}: {label}")
    except (KeyboardInterrupt, EOFError):
        stopped = "stopped by you"
        print()
    finally:
        screen.close()
    with open(log_path, "w") as f:
        for w in wakes:
            f.write(json.dumps(w) + "\n")
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "duration": time.time() - started, "build": build, "wakes": a.wake_test,
            "sleep": a.sleep_seconds, "stopped": stopped}
    lines = wake_summary(meta, wakes) + [f"full log {log_path}"]
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    chown(folder, log_path, summary_path)
    print("\n".join(lines))
    if wakes and wakes[-1].get("label") not in (None, "ok"):
        print("\nThe panel is still faulted: sleep and wake it, or change the refresh rate, to clear it.")
    print(f"\nsaved to {summary_path}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py test", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", "--switches", type=int, default=30, help="rate switches (default 30)")
    ap.add_argument("--hold", type=float, default=8.0, help="seconds at each rate (default 8)")
    ap.add_argument("--quick", action="store_true", help="10 switches, 5 s each")
    ap.add_argument("--rates", type=int, nargs="+", help="rates to use (default: every rate DeckSight.lua offers)")
    ap.add_argument("--off-every", type=int, default=5,
                    help="every Nth switch turns the output off first (screen off/on); 0 = never (default 5)")
    ap.add_argument("--off-seconds", type=float, default=1.0, help="how long the output stays off (default 1)")
    ap.add_argument("--settle", type=float, default=1.5,
                    help="seconds after each switch before the checks (default 1.5)")
    ap.add_argument("--seed", type=int, help="random seed, to repeat a sequence")
    ap.add_argument("--no-recover", action="store_true",
                    help="skip the sleep and wake at the start (only if the panel is known to be fine)")
    ap.add_argument("--sleep-seconds", type=int, default=6,
                    help="how long each sleep (the recovery one, or --wake-test's) lasts (default 6)")
    ap.add_argument("--keep-going", action="store_true",
                    help="don't stop when the panel stops answering reads or its DSI error count overflows")
    ap.set_defaults(panel_reads=False, no_panel_reads=False)   # reads at every wake broke the link (2026-12-07)
    ap.add_argument("--no-timing", action="store_true",
                    help="don't poll the bridge's counters over AUX to time each change")
    ap.add_argument("--no-warm-up", action="store_true",
                    help=f"skip the uncounted {WARM_UP_HZ} Hz switch before the plan")
    ap.add_argument("--flip-text", action="store_true",
                    help="turn the on-screen text 180 degrees (if it shows upside down)")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    ap.add_argument("--wake-test", type=int, metavar="N",
                    help="a SEPARATE test: sleep and wake the Deck N times. Colour bars and the buttons to "
                         "press are on screen (a desktop window, no mode change); label each wake with the "
                         "controller or keyboard. No rate switches")
    ap.add_argument("--wake-settle", type=float, default=3.0,
                    help="with --wake-test: seconds after each wake before the checks (default 3)")
    ap.add_argument("--dimming-test", action="store_true",
                    help="a SEPARATE test: is the panel's dimming off? (brightness jumps should be instant)")
    ap.add_argument("--adaptive-test", action="store_true",
                    help="a SEPARATE test: start a background log, then test Steam's adaptive brightness "
                         "in Game Mode; read it back with --adaptive-report")
    ap.add_argument("--adaptive-report", nargs="?", const="", metavar="LOG",
                    help="results of the last --adaptive-test (or of LOG)")
    ap.add_argument("--minutes", type=int, default=10, help="with --adaptive-test: how long to log (default 10)")
    ap.add_argument("--adaptive-log", help=argparse.SUPPRESS)          # the background logger itself
    ap.add_argument("--touch-diag-test", action="store_true",
                    help="a SEPARATE test: start a background log of the eDP link and the EC's DSI-side "
                         "panel registers (lane rate, burst mode) with the Game Mode flag, across a "
                         "Game Mode switch - no terminal needed there")
    ap.add_argument("--touch-diag-log", help=argparse.SUPPRESS)        # the background logger itself
    ap.add_argument("--touch-timing-test", action="store_true",
                    help="a SEPARATE test: cycle the panel through several blanking timings (direct DRM "
                         "modesets, Desktop Mode, no Game Mode switch needed), 20 s each, with a paint "
                         "trail under your finger - for the touchscreen-vs-blanking investigation")
    ap.add_argument("--touch-set", choices=("default", "blanking90", "linerate", "harmonic"), default="default",
                    help="with --touch-timing-test: which timings (blanking90 = 90 Hz blanking shapes; "
                         "linerate = 90 Hz's 176 kHz line rate at 80/85 Hz, with 85 Hz controls; "
                         "harmonic = 45 Hz, half that line rate)")
    ap.add_argument("--read-timing", action="store_true",
                    help="with --touch-timing-test: after each timing, read (only) the bridge's own measurement "
                         "of the incoming timing (0x20:48-83) and video M/N (0x22:90-A7)")
    ap.add_argument("--dry-run", action="store_true", help="show the plan only")
    a = ap.parse_args(argv)
    if a.adaptive_log:
        return features.adaptive_log(a.adaptive_log, a.minutes)
    if a.adaptive_test:
        return features.adaptive_start(sys.modules[__name__], a.minutes)
    if a.adaptive_report is not None:
        return features.adaptive_report(sys.modules[__name__], a.adaptive_report or None)
    if a.touch_diag_log:
        return features.touch_diag_log(a.touch_diag_log, a.minutes)
    if a.touch_diag_test:
        return features.touch_diag_start(sys.modules[__name__], a.minutes)
    if a.touch_timing_test:
        from . import touch_test
        return touch_test.run(sys.modules[__name__], a)
    if a.dimming_test:
        return features.dimming_test(sys.modules[__name__], a)
    if a.wake_test is not None:
        if a.wake_test < 1 or a.sleep_seconds < 3 or a.wake_settle < 0:
            ap.error("--wake-test needs N >= 1, --sleep-seconds >= 3")
        if os.getuid() != 0:
            sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
        return wake_test(a)
    if a.quick:
        a.switches, a.hold = 10, 5.0
    if a.switches < 1 or a.hold <= 0 or a.off_every < 0 or a.off_seconds < 0 or a.settle < 0:
        ap.error("switches >= 1, hold > 0, and no negative values")

    from . import drm as mc
    from . import snapshot as repro
    lua = mc.default_lua()
    lua_rates = mc.load_lua(lua)
    rates = sorted(set(a.rates or lua_rates))
    over = [hz for hz in rates if mc.make_mode(hz).clock > mc.BRIDGE_LIMIT_KHZ]
    if over:
        sys.exit(f"refusing: {', '.join(map(str, over))} Hz would be over the bridge's "
                 f"{mc.BRIDGE_LIMIT_KHZ / 1000:g} MHz pixel-clock limit")
    seed = a.seed if a.seed is not None else random.randrange(1 << 30)
    plan = make_plan(rates, a.switches, a.off_every, random.Random(seed))
    timings = f"H {mc.H_FP}/{mc.H_SYNC}/{mc.H_BP} V {mc.V_FP}/{mc.V_SYNC}/{mc.V_BP}"
    reexec = os.environ.get("DECKSIGHT_INHIBITED")
    if not reexec:
        print(f"{len(plan)} switches, {a.hold:g} s each, rates {min(rates)}-{max(rates)} Hz, seed {seed} "
              f"(about {len(plan) * (a.hold + a.settle + 1) / 60:.0f} min); timings {timings} from {lua}")
        print("plan: " + " ".join(f"{p['hz']}{'*' if p['off_on'] else ''}" for p in plan)
              + "   (* = output off and on first)"
              + ("" if a.no_warm_up else f"; first an uncounted {WARM_UP_HZ} Hz warm-up"))
    if a.dry_run:
        return 0
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not reexec and not a.no_recover:
        recover(a.sleep_seconds)
    if not reexec:
        # Suspending while we hold DRM master hung the Deck once: block sleep, and use
        # the power key as "stop".
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        argv = sys.argv + ([] if a.seed is not None else ["--seed", str(seed)])
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-refresh-suite",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *argv])

    started = time.time()
    paused = subprocess.run(["systemctl", "is-active", "--quiet", BRIGHTNESS_SERVICE]).returncode == 0
    if paused:
        subprocess.run(["systemctl", "stop", BRIGHTNESS_SERVICE], check=True)
        time.sleep(0.2)
    reader = None
    build = "?"
    try:
        pr = mc.load_tool("decksight-panel-read")
        flash = mc.load_tool("decksight-bridge-flash")
        mailbox = flash.Mailbox()
        try:
            build = f"{mailbox.read8(0x01, 0x99):#04x}"
        finally:
            mailbox.close()
        if a.panel_reads:
            reader = PanelReader(pr)
            reader.request()                            # the first switch's wake reads the desktop's time
    except SystemExit as error:                         # preflight's messages
        if paused:
            subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE])
        sys.exit(f"{error}\n(leave out --panel-reads to run without them)")
    except Exception as error:
        if paused:
            subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE])
        sys.exit(f"panel reads unavailable: {error}\n(leave out --panel-reads to run without them)")

    folder, log_path, summary_path = output_paths()
    log = open(log_path, "w")
    chown(folder, log_path)
    dev = repro.aux_device()
    klog = repro.KernelLog()
    inputs = Inputs(mc)
    print("input from: " + (", ".join(sorted(set(inputs.fds.values()))) or "none found (use the terminal: "
                                                                            "c/s/j/o + Enter, q to stop)"))
    orig_vt = mc.active_vt()
    gettys = [f"getty@tty{a.vt}.service", f"autovt@tty{a.vt}.service"]
    resume = f"; sleep {DESKTOP_SETTLE_SECONDS}; systemctl start {BRIGHTNESS_SERVICE}" if paused else ""
    subprocess.Popen(["sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; "
                                  f"systemctl unmask --runtime {' '.join(gettys)} >/dev/null 2>&1; "
                                  f"chvt {orig_vt}{resume}"], start_new_session=True)
    subprocess.run(["systemctl", "mask", "--runtime", *gettys], capture_output=True)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)
    print(f"switching to console {a.vt}; the desktop comes back at the end. "
          "Press C/S/J/O (or the d-pad) whenever you see a problem.")
    subprocess.run(["chvt", str(a.vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)

    class Legend(mc.Console):
        LEGEND = ("DeckSight refresh suite (the Deck shows bars, a ball and frame boxes)\r\n"
                  "  problem: C/Up = cross-feed  S/Down = static  J/Left = stutter  O/Right = other\r\n"
                  "  STOP: Esc / Q / B / power / Ctrl+Alt+F1 (the desktop is restored)\r\n\r\n")

    holds = [{"index": 0, "hz": None, "off_on": False}]
    fd = screen = saved = console = None
    stopped = None
    frame_no = 0
    done = 0
    final_ok = True
    try:
        console = Legend(a.vt)
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        if mc.drm.drmSetMaster(fd):
            raise OSError(ctypes.get_errno(), "drmSetMaster failed (is KWin still active on this console?)")
        conn_id, crtc_id, _ = mc.find_edp(fd)
        saved_p = mc.drm.drmModeGetCrtc(fd, crtc_id)
        saved = saved_p.contents if saved_p else None
        screen = Screen(mc, fd, mc.H_ACTIVE, mc.V_ACTIVE, a.flip_text)
        ball = Ball(mc.H_ACTIVE, mc.V_ACTIVE, STRIP, screen.bufs[0]["canvas"].ball_x_range())
        conn = ctypes.c_uint32(conn_id)
        previous = None
        if not a.no_warm_up:
            previous, frame_no = warm_up(mc, fd, crtc_id, conn, screen, ball, inputs, timings, build,
                                         len(plan), bool(reader), frame_no)
            holds[0]["warm_up"] = previous
        for i, step in enumerate(plan, 1):
            if mc.active_vt() != a.vt:
                stopped = "console switched away"
                break
            hz = step["hz"]
            if reader and i > 1:
                reader.request()
            watch = BridgeWatch(dev) if build in TIMING_BUILDS and not a.no_timing else None
            if watch:
                watch.start()
                time.sleep(2 * POLL_S)                 # a first sample before anything changes
            t_start = time.monotonic()
            if step["off_on"]:
                mc.drm.drmModeSetCrtc(fd, crtc_id, 0, 0, 0, None, 0, None)
                time.sleep(a.off_seconds)
            mode = mc.make_mode(hz)

            last_text = last_switch_text(holds[-1].get("timing")) if len(holds) > 1 else None
            flagged = sum(1 for h in holds if h.get("faults"))

            def info(note=None, i=i, hz=hz, step=step, previous=previous, mode=mode, last_text=last_text,
                     flagged=flagged):
                return info_items(hz, i, len(plan), previous, step["off_on"], mode.clock, timings, build,
                                  bool(reader), note, last_text, flagged + bool(note))

            def on_fault(label, t, now, info=info):
                screen.set_info(info(f"YOU FLAGGED {label} AT {t:.1f} S"), now)
            screen.set_info(info(), now=True)           # on the buffer the modeset shows
            t0 = time.time()
            screen.front = 0
            t_mode = time.monotonic()
            rc = mc.drm.drmModeSetCrtc(fd, crtc_id, screen.bufs[0]["fb"], 0, 0, ctypes.byref(conn), 1,
                                       ctypes.byref(mode))
            t_mode_done = time.monotonic()
            hold = {"index": i, "hz": hz, "from_hz": previous, "off_on": step["off_on"],
                    "clock_khz": mode.clock, "time": t0}
            if rc:
                hold["error"] = f"the kernel rejected {hz} Hz: {os.strerror(ctypes.get_errno())}"
                holds.append(hold)
                if watch:
                    watch.stop()
                continue
            # watch for keys while settling: a fault often shows right at the switch
            inputs.flush()
            faults = []
            settle_end = time.time() + a.settle
            while time.time() < settle_end:
                ready, _, _ = select.select(inputs.watch(), [], [], max(0.0, settle_end - time.time()))
                for label in inputs.handle(ready):
                    if label == "quit":
                        raise Quit()
                    faults.append((label, time.time() - t0))
                    on_fault(label, faults[-1][1], True)
            panel = reader.collect() if reader else None
            holds[-1]["panel"] = panel                  # this wake's read covers the previous rate
            broken = link_broken(panel)
            if broken and not a.keep_going:
                stopped = f"{broken} after {holds[-1]['hz'] or 'the desktop'} Hz: stopped to protect the panel"
                print(stopped)
                break
            snap = repro.snapshot(dev)
            hold["link"] = snap["decoded"]
            hold["kernel"] = klog.new()
            status = f"[{i}/{len(plan)}] {hz} Hz{' (off/on)' if step['off_on'] else ''}  link " \
                     f"{'ok' if snap['decoded'].get('link_ok') else 'BAD'}"
            if panel and "values" in panel:
                status += f"  panel 05={panel['values'].get('05')} 0E={panel['values'].get('0e')}"
            print(status)
            console.write(status + "\n")
            holds.append(hold)
            try:
                stats, more, error, frame_no = hold_rate(mc, screen, crtc_id, ball, hz, a.hold, inputs,
                                                         frame_no, t0, on_fault)
            except Quit:
                hold["faults"] = faults
                raise
            hold.update(faults=faults + more, flips=stats.flips, missed=stats.missed,
                        measured_hz=stats.hz(), max_gap_ms=round(stats.max_gap * 1000, 2))
            if watch:
                watch.stop()
                hold["timing"] = switch_timing(watch.samples, t_start, t_mode, t_mode_done)
                hold["bridge_samples"] = [(round(t - t_start, 4), d.hex()) for t, d in watch.samples]
            if error:
                hold["error"] = error
            for label, t in faults + more:
                console.write(f"   you flagged {label} at {t:.1f} s\n")
            previous = hz
            done = i
    except Quit:
        stopped = "stopped with a key"
    except mc.VTChanged:
        stopped = "console switched away"
    finally:
        if console is not None:
            console.close()
        if fd is not None:
            if reader and len(holds) > 1 and not (stopped or "").endswith("protect the panel"):
                try:
                    reader.request()                    # the restore's wake reads the last rate's time
                except OSError:
                    pass
            if saved is not None and saved.mode_valid:
                mc.drm.drmModeSetCrtc(fd, crtc_id, saved.buffer_id, saved.x, saved.y,
                                      ctypes.byref(ctypes.c_uint32(conn_id)), 1, ctypes.byref(saved.mode))
            if screen is not None:
                screen.destroy()
            mc.drm.drmDropMaster(fd)
            os.close(fd)
        subprocess.run(["systemctl", "unmask", "--runtime", *gettys], capture_output=True)
        if stopped == "console switched away":
            subprocess.run(["chvt", str(a.vt)])
            time.sleep(0.5)
        subprocess.run(["chvt", str(orig_vt)])

    if reader:
        if len(holds) > 1 and not (stopped or "").endswith("protect the panel"):
            time.sleep(DESKTOP_SETTLE_SECONDS)
            last = reader.collect()
            final_ok = "values" in last
            holds[-1]["panel"] = last
        reader.close()
    after_kernel = klog.new()
    if paused:
        subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE])
    for h in holds:
        log.write(json.dumps(h) + "\n")
    log.write(json.dumps({"kernel_after_restore": after_kernel}) + "\n")
    log.close()

    problems, notes = judge(holds, final_ok, after_kernel)
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "duration": time.time() - started, "build": build, "timings": timings, "switches": len(plan),
            "switches_done": done, "hold": a.hold, "stopped": stopped}
    lines = summary_lines(meta, holds, problems, notes)
    lines.append(f"seed {seed}; full log {log_path}")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    chown(summary_path)
    print("\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if problems else 0

