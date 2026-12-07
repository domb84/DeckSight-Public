#!/usr/bin/env python3
"""One-run refresh-rate test: bouncing ball, automatic rate switches, error checks.

  sudo python3 tools/display/decksight-refresh-suite.py            # 30 switches, 8 s each (~6 min)
  sudo python3 tools/display/decksight-refresh-suite.py --quick    # 10 switches, 5 s each (~1.5 min)

Desktop mode, from a terminal. Like drm_modecycle.py it switches to a spare text
console, takes the display itself and does Game Mode's full modesets with the
installed DeckSight.lua timings. The desktop comes back at the end (and if the
script dies). --panel-reads needs Fix v3.1 (bridge build 0xF8).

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
  - with --panel-reads (OFF by default: reads at every wake broke the panel link
    on 2026-12-07), panel registers read by the bridge before each wake:
    05 DSI error count, 0A power mode, 0E DSI error flag, 0F self-diagnostic,
    8F error flags, 54 control display. Each read covers the time at the
    previous rate, so errors are put against the rate they happened at.
  - eDP link status over AUX (lanes locked and aligned)
  - new amdgpu/DRM kernel messages
  - page-flip timing: the measured refresh rate and frames the GPU didn't flip

Before anything else the Deck sleeps for a few seconds and wakes itself
(--no-recover skips it), so each run starts from a freshly powered panel. The
run stops by itself if the panel stops answering reads or its error count
overflows (--keep-going to carry on); without --panel-reads
nothing can spot a broken panel link, so watch the screen.

At the end the desktop is restored, the last rate's panel read is collected and
a summary is printed and saved in ~/decksight-suite/ (plus a full .jsonl log).
Paste the summary.
"""

import argparse
import ctypes
import datetime
import fcntl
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
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Panel reads (Fix v3.1). 52h and the IDs aren't useful here; 8F is the error-flag register.
READS = ((0x05, 1), (0x0A, 1), (0x0E, 1), (0x0F, 1), (0x8F, 1), (0x54, 1))
SUITE_DIR = "decksight-suite"
BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"
DESKTOP_SETTLE_SECONDS = 4
RESUME_SETTLE_SECONDS = 10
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
INFO_H = 210                                    # info band along the screen's top edge
INFO_BIG = 14                                   # the rate's font scale (7 x 14 = 98 px tall)
BALL_SPEED = 900                                # pixels per second, constant at every rate
BANDS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (128, 128, 128)]
BOX_OFF, BOX_ON, BALL = (48, 48, 48), (255, 255, 255), (0, 0, 0)

# Keys: evdev codes -> label
FAULT_KEYS = {
    46: "cross-feed", 103: "cross-feed", 544: "cross-feed", 307: "cross-feed",   # C, Up, dpad up, Y
    31: "static", 108: "static", 545: "static", 308: "static",                   # S, Down, dpad down, X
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
# Pure parts (tested offline in tools/test_refresh_suite.py)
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


def info_items(hz, index, total, previous, off_on, clock_khz, timings, build, reads, note=None):
    """What the info band shows: (text, scale, colour, x, y) in screen coordinates
    (landscape, from the band's top-left corner)."""
    big = f"{hz} HZ"
    x2 = text_width(big, INFO_BIG) + 50
    detail = f"SWITCH {index} OF {total}" + (f"   FROM {previous} HZ" if previous else "   FROM THE DESKTOP")
    if off_on:
        detail += "   SCREEN OFF/ON FIRST"
    items = [(big, INFO_BIG, (255, 255, 255), 0, 12),
             (detail, 4, (255, 255, 255), x2, 12),
             (f"{clock_khz / 1000:.1f} MHZ   {timings.upper()}", 4, (170, 170, 170), x2, 52),
             (f"BRIDGE BUILD {build[2:].upper()}   PANEL READS {'ON' if reads else 'OFF'}", 4,
              (170, 170, 170), x2, 92),
             ("C/UP CROSS-FEED   S/DOWN STATIC   J/LEFT STUTTER   O/RIGHT OTHER   ESC/B STOP", 3,
              (255, 210, 0), 0, 140)]
    if note:
        items.append((note, 4, (255, 60, 60), 0, 172))
    return items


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
             " #  rate   via      measured  flips miss  panel 05 0A 0E 0F 8F 54   link  you"]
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
        lines.append(f"{h['index']:2d}  {h['hz']:3d}   {'off/on' if h['off_on'] else 'switch':7}  {hz:>8}  "
                     f"{h.get('flips', 0):5d} {h.get('missed', 0):4d}        {vals}   {link_text:4}  {faults}")
    lines.append("")
    lines.append("RESULT: " + ("PASS, nothing found" if not problems else f"{len(problems)} problem(s)"))
    lines += [f"  ! {p}" for p in problems]
    lines += [f"  - {n}" for n in notes]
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
        return list(self.fds) + ([sys.stdin.fileno()] if sys.stdin.isatty() else [])


class Quit(Exception):
    pass


class PanelReader:
    """Fix v3.1's reader: our list, a request before each wake, the reply after."""

    def __init__(self, pr):
        self.pr = pr
        self.bridge = pr.Bridge()                       # checks build 0xF8, services, EC idle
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


def output_paths():
    folder = os.path.join(user_home(), SUITE_DIR)
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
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
                    help="how long the recovery sleep lasts before the Deck wakes itself (default 6)")
    ap.add_argument("--keep-going", action="store_true",
                    help="don't stop when the panel stops answering reads or its DSI error count overflows")
    ap.add_argument("--panel-reads", action="store_true",
                    help="read the panel's error registers at every wake (Fix v3.1). OFF by default: on "
                         "2026-12-07 reads at every wake broke the panel link at a 90 -> 40 Hz switch")
    ap.add_argument("--no-panel-reads", action="store_true", help=argparse.SUPPRESS)   # the old default's opt-out
    ap.add_argument("--flip-text", action="store_true",
                    help="turn the on-screen text 180 degrees (if it shows upside down)")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    ap.add_argument("--dry-run", action="store_true", help="show the plan only")
    a = ap.parse_args()
    if a.quick:
        a.switches, a.hold = 10, 5.0
    if a.switches < 1 or a.hold <= 0 or a.off_every < 0 or a.off_seconds < 0 or a.settle < 0:
        ap.error("switches >= 1, hold > 0, and no negative values")

    import drm_modecycle as mc
    import greencast_repro as repro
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
              + "   (* = output off and on first)")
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
        for i, step in enumerate(plan, 1):
            if mc.active_vt() != a.vt:
                stopped = "console switched away"
                break
            hz = step["hz"]
            if reader and i > 1:
                reader.request()
            if step["off_on"]:
                mc.drm.drmModeSetCrtc(fd, crtc_id, 0, 0, 0, None, 0, None)
                time.sleep(a.off_seconds)
            mode = mc.make_mode(hz)

            def info(note=None, i=i, hz=hz, step=step, previous=previous, mode=mode):
                return info_items(hz, i, len(plan), previous, step["off_on"], mode.clock, timings, build,
                                  bool(reader), note)

            def on_fault(label, t, now, info=info):
                screen.set_info(info(f"YOU FLAGGED {label} AT {t:.1f} S"), now)
            screen.set_info(info(), now=True)           # on the buffer the modeset shows
            t0 = time.time()
            screen.front = 0
            rc = mc.drm.drmModeSetCrtc(fd, crtc_id, screen.bufs[0]["fb"], 0, 0, ctypes.byref(conn), 1,
                                       ctypes.byref(mode))
            hold = {"index": i, "hz": hz, "from_hz": previous, "off_on": step["off_on"],
                    "clock_khz": mode.clock, "time": t0}
            if rc:
                hold["error"] = f"the kernel rejected {hz} Hz: {os.strerror(ctypes.get_errno())}"
                holds.append(hold)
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


if __name__ == "__main__":
    sys.exit(main())
