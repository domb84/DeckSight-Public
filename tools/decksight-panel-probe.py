#!/usr/bin/env python3
"""E12/E13/E15/E22 (bridge builds 0xEC/0xED/0xEF/0xF6): ask the bridge to read
the panel's standard DCS registers, or to switch its DSC output, at the next
wake. E15 adds the panel upscaler test (720x1280 output, and the 48/42/2A/2B
commands). E16 replaces that with the bridge's own DSC encoder, panel told
(see the end).

  sudo python3 tools/decksight-panel-probe.py request --read
  sudo python3 tools/decksight-panel-probe.py request --dsc on      (--dsc off to undo)
  sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode      (the wake)
  sudo python3 tools/decksight-panel-probe.py results
  sudo python3 tools/decksight-panel-probe.py regs --label dsc-on

Nothing happens on the bridge until the next wake: the request (DPCD 0x33E,
bit 0 read, bit 1 DSC wanted) is acted on when the video comes back while
the panel is still asleep, before the wake is sent. Desktop mode's own
sleep/wake works, but suspend or a Game/Desktop switch powers the bridge off
and clears the request (and switches DSC off).

The reads are standard MIPI DCS only (no manufacturer registers): display ID
(04), ID1-3 (DA-DC), DDB (A1), power/address/pixel/image/signal modes and
self-diagnostic (0A-0F), DSI error count (05), compression mode (03),
brightness (52), control display (54), CABC (56).

DSC on is NOT told to the panel, so expect a broken picture (noise, colour,
or black) until `request --dsc off` and another wake. `regs` reads the bridge
registers the DSC flag changes and the DSC parameter block (page 0x02
0x80-0xEF) to see whether the hardware fills it in. Never reads page 0x01
0x80-0x8F or DSI 0xBC/0xC0.

`scan` dumps more, read-only (pages 0x01 0x40-0x4F and 0x90-0xBF, 0x02
0x00-0xFF, 0x20 0xE0-0xEF, 0x70 0x00-0xFF, and the DSI host's registers except
0x70 and 0xBC/0xC0); `scan --against FILE` lists what changed since an earlier
scan, e.g. DSC off vs on. The firmware never sets any DSC parameters (both
Deck and OLED Deck images), so the encoder runs on hardware defaults; a scan
diff is how to find where they show.

E15 (the upscaler test, ICNA3512 datasheet 42h WRUPSCM / 48h WRDSIM):

  sudo python3 tools/decksight-panel-probe.py request --size 720 --gram on --scaler 12 --read
  sudo python3 tools/display/drm_modecycle.py --size 720x1280 --rates 60 -n 1
  sudo python3 tools/decksight-panel-probe.py results

--size 720 switches the bridge's output to 720x1280 when the next video
starts (drm_modecycle --size 720x1280 sends that size, and puts everything
back before it returns to the desktop). Commands go out inside every wake while
asked for, right after the wake's own 48 03: 48 03 or 48 02 (--gram on: video
through the panel's memory), 42 with --scaler off|12|11|10 (on, x1.5 by the
write table = 12, by the read table = 11), and with --window on the column/page
addresses (2A/2B) for the size being sent. Reads (with 43h/49h, which read 42h
and 48h back) happen in the same wake, after sleep out and the commands. Only
these four commands are ever sent. Everything is volatile: suspend or a
Game/Desktop switch powers the bridge and panel off and clears it all.

E21 (build 0xF5; E16, 0xF0, dropped the eDP link; E17, 0xF1, used 1242-pixel lines; E18, 0xF2, had no 0x0A PPS packet; E19, 0xF3, ran the DSI non-burst; E20, 0xF4, burst) - the bridge's DSC encoder, 3:1, with the panel told):

  sudo python3 tools/decksight-panel-probe.py request --dsc on --read     (--slices 1 for one 1080-wide slice)
  sudo python3 tools/display/drm_modecycle.py --dsc -n 1
  sudo python3 tools/decksight-panel-probe.py results

At the next video start while the panel sleeps the bridge loads the compressed
table (360 wide), H_BLANK, DSC_EN and the PPS (two 540x20 slices, or one
1080x20 with --slices 1, 8 bpc / 8 bpp) and re-runs its own set-up. Every wake
while on then sends, after the wake's 9F 01: C6 11 8A (88 for one slice), the
PPS in C7/C8/C9 (Chipone's bench script for this panel), and compression mode
on (07 01). The GPU must send 1248-pixel lines (1080 + 168): drm_modecycle
--dsc does that at 60 Hz and switches DSC off again before the desktop returns.
Reads come after the DSC commands. E21 reads only commands the ICNA3512
datasheet lists, with page 0 selected (9F 00, then 9F 01 again): 0A, 0E (DSI
error), 0F (self-diagnostic), 05, 8F (error flags), 49, 54, 0B and A2 (the
PPS the panel holds). Before E21 the reads ran on page 1, and the panel has no
03h at all. Reads at the restore's wake show what the panel counted while DSC
video ran. E21 also has the bridge's own colour bars (Analogix VIDEO_BIST_MODE:
the bridge times the picture itself, the eDP input is ignored):

  sudo python3 tools/decksight-panel-probe.py request --bars on --read            (plain bars)
  sudo python3 tools/decksight-panel-probe.py request --bars on --dsc on --read   (bars through the encoder)

Only from the EC's own table; suspend powers it all off.

Results are printed and saved under ~/decksight-dsc/.
"""

import argparse
import datetime
import importlib.util
import os
import re
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
PROBE_BUILDS = (0xEC, 0xED, 0xEF, 0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6)   # E12, E13 (E13 reads like Galileo: data even with no status bit), E15, E16-E21
READS_FIXED = 0xED
SCALER_BUILD = 0xEF                  # E15: reads in the wake, the upscaler test (E14, 0xee, is broken)
DSC_BUILDS = (0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6)   # E16-E22: the bridge's DSC encoder, panel told; reads in the wake as E15
DSC_BUILD = 0xF6                     # E22: E21 + the DSI timing selectable (--timing). E21: E20 + the bridge's own colour bars (request bit 3), with or without DSC, and
                                     # panel reads on page 0 of documented commands only (use this one). E20: burst while DSC
RAM_MARK, RAM_MARK_VALUE = 0x7F, 0x5A   # page 0x13: E15/E16 write it at power-up if 0x340-0x37F is RAM
REQUEST, STATUS = 0x33E, 0x33F
DATA, BASELINE, COUNTS = 0x40, 0x5A, 0x60   # bridge page 0x13 (XDATA 0x13xx): past the AUX zones
READ_DATA, READ_DSC = 0x01, 0x02
REQ_COMMANDS, REQ_720, REQ_GRAM, REQ_WINDOW = 0x04, 0x08, 0x40, 0x80
UPSCALE_SHIFT = 4
UPSCALE = {"off": 0, "12": 1, "11": 2, "10": 3}          # index -> 42h parameter in the firmware
UPSCALE_PARAMS = (0x00, 0x12, 0x11, 0x10)
SENT = 0x70                          # page 0x13: 48 sent, 42 sent, window, CMD_PKT_STATUS, wakes, switches
DETAIL = 0x75                        # E18+, page 0x13: panel 05 after each DSC packet, then 4 DSC_DEBUG_2 samples
DSC_PACKETS = {0xF2: ("C6", "C7", "C8", "C9", "07 01"),                 # E18
               0xF3: ("C6", "C7", "C8", "C9", "0A PPS", "07 01"),       # E19: + the standard PPS packet
               0xF4: ("C6", "C7", "C8", "C9", "0A PPS", "07 01")}       # E20: same packets, burst mode
DETAIL_BUILDS = tuple(DSC_PACKETS)
DEBUG_POINTS = ("before the switch", "after it", "after the wake's DSC packets", "after its reads")
SCALER_READS = ((0x43, 1, "scaler (42h read back)"), (0x49, 1, "DSI mode (48h read back)"),
                (0x0A, 1, "power mode"), (0x0B, 1, "address mode"), (0x0C, 1, "pixel format"),
                (0x0D, 1, "display mode"), (0x0E, 1, "signal mode"), (0x0F, 1, "self-diagnostic"),
                (0x05, 1, "DSI error count"), (0x54, 1, "control display"), (0x56, 2, "CABC"),
                (0x52, 2, "brightness"), (0x45, 3, "scanline"), (0x04, 3, "display ID"))
DSC_READS = ((0x03, 1, "compression mode"), (0x49, 1, "DSI mode (48h read back)"), (0x0A, 1, "power mode"),
             (0x0B, 1, "address mode"), (0x0C, 1, "pixel format"), (0x0D, 1, "display mode"),
             (0x0E, 1, "signal mode"), (0x0F, 1, "self-diagnostic"), (0x05, 1, "DSI error count"),
             (0x54, 1, "control display"), (0x52, 2, "brightness"), (0x04, 3, "display ID"))
DSC_READS_E19 = DSC_READS + ((0xC5, 1, "page 1 C5 (Chipone: 01 = DSC off)"),)
# E21: what the ICNA3512 datasheet lists, read with page 0 selected (E16-E20 read on page 1, and the
# panel has no 03h, 0Ch or 0Dh: those values meant nothing)
DSC_READS_E21 = ((0x0A, 1, "power mode"), (0x0E, 1, "signal mode (bit 0 = error on DSI)"),
                 (0x0F, 1, "self-diagnostic"), (0x05, 1, "DSI error count"), (0x8F, 1, "error flags (8Fh)"),
                 (0x49, 1, "DSI mode (48h read back)"), (0x54, 1, "control display"), (0x0B, 1, "address mode"),
                 (0xA2, 8, "PPS held by the panel (A2h RDPPS)"))
OUR_PPS = bytes([0x11, 0x00, 0x00, 0x89, 0x30, 0x80, 0x07, 0x80])   # 8 bpc, 8 bpp, 1920 lines (both layouts)
OTP_PPS = bytes([0x12, 0x00, 0x00, 0xA0, 0x30, 0xA0, 0x07, 0x80])   # Chipone's 10-bit example table
POWER_UP_PPS = bytes([0x12, 0x00, 0x00, 0x89, 0x30, 0x80, 0x0A, 0x50])   # read on the Deck after power-up (E21 test 0):
                                                                      # DSC 1.2, 8 bpc, 8 bpp, 2640 lines
BARS_BUILD = 0xF5
BARS_BUILDS = (0xF5, 0xF6)           # E21, E22: bars, page-0 reads
TIMING_BUILD = 0xF6                  # E22: request bits 4-5 = the DSI timing while DSC runs
REQ_TIMING_SHIFT, REQ_TIMING = 4, 0x30
TIMINGS = {"e20": 0, "burst-matched": 1, "events-exact": 2, "e19": 3}
TIMING_NAMES = ("E20: burst, lanes 1.23x, line 1.2x (2.4% short)", "burst, lanes and line 1.2x (matched)",
                "events, lanes exactly 2x the data, line 312 (exact)", "E19: events, lanes 1.23x (19% short)")
REQ_BARS = 0x08                      # E21: the bridge's own colour bars (VIDEO_BIST_MODE): eDP input ignored
REQ_ONE_SLICE = 0x04                 # E16: one 1080-wide slice instead of two 540-wide
DSC_BITS = READ_DSC | REQ_ONE_SLICE | REQ_BARS | REQ_TIMING
READS = ((0x04, 3, "display ID"), (0xDA, 1, "ID1 (manufacturer)"), (0xDB, 1, "ID2 (version)"),
         (0xDC, 1, "ID3 (driver)"), (0xA1, 8, "DDB start (supplier, model, revision)"),
         (0x0A, 1, "power mode"), (0x0B, 1, "address mode"), (0x0C, 1, "pixel format"),
         (0x0D, 1, "display mode"), (0x0E, 1, "signal mode"), (0x0F, 1, "self-diagnostic"),
         (0x05, 1, "DSI error count"), (0x03, 1, "compression mode"), (0x52, 2, "brightness"),
         (0x54, 1, "control display"), (0x56, 1, "CABC"))
DSI_REGS = ((0x04, "PWR_UP"), (0x34, "MODE_CFG"), (0x38, "VID_MODE_CFG"), (0x3C, "VID_PKT_SIZE"),
            (0x48, "VID_HSA"), (0x4C, "VID_HBP"), (0x50, "VID_HLINE"), (0x54, "VID_VSA"),
            (0x58, "VID_VBP"), (0x5C, "VID_VFP"), (0x60, "VID_VACTIVE"), (0x68, "CMD_MODE_CFG"),
            (0x74, "CMD_PKT_STATUS"), (0xF0, "vendor 0xF0 (DSC)"), (0xF4, "vendor 0xF4"),
            (0xF8, "vendor 0xF8"), (0xFC, "vendor 0xFC"))
NEVER_DSI = {0xBC, 0xC0}             # INT_ST0/INT_ST1: clear on read


class ProbeError(Exception):
    pass


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def decode(results):
    """results: {cmd: bytes}. Plain-language notes for the fields DCS defines."""
    notes = {}
    p = results.get(0x0A)
    if p:
        v = p[0]
        notes[0x0A] = ", ".join(f"{name} {'on' if v & bit else 'off'}" for bit, name in
                                ((0x80, "booster"), (0x40, "idle"), (0x20, "partial"), (0x10, "sleep-out"),
                                 (0x08, "normal mode"), (0x04, "display")))
    p = results.get(0x0C)
    if p:
        notes[0x0C] = {0x77: "24 bpp", 0x66: "18 bpp", 0x55: "16 bpp"}.get(p[0], "")
    p = results.get(0x03)
    if p:
        notes[0x03] = "compression " + ("ON" if p[0] & 1 else "off")
    p = results.get(0x52)
    if p:
        notes[0x52] = f"{int.from_bytes(p, 'big'):#x}"
    p = results.get(0x0E)
    if p and len(p) == 1:
        notes[0x0E] = "DSI ERROR flagged" if p[0] & 1 else "no DSI error flagged"
    p = results.get(0x0F)
    if p:
        v = p[0]
        notes[0x0F] = (f"OTP/registers {'same' if v & 0x80 else 'NOT same'}, booster/timing "
                       f"{'met' if v & 0x40 else 'NOT met'}, checksum {'DIFFERS' if v & 1 else 'same'}")
    p = results.get(0x8F)
    if p:
        notes[0x8F] = "no flags" if not p[0] else "FLAGS SET (bits undocumented)"
    p = results.get(0xA2)
    if p and len(p) == 8:
        fields = (f"DSC {p[0] >> 4}.{p[0] & 15}, {p[3] >> 4} bpc, {((p[4] & 3) << 8 | p[5]) / 16:g} bpp, "
                  f"{int.from_bytes(p[6:8], 'big')} lines")
        notes[0xA2] = fields + (": = OUR PPS, the panel took it" if bytes(p) == OUR_PPS else
                                ": = Chipone's 10-bit example" if bytes(p) == OTP_PPS else
                                f": NOT ours ({OUR_PPS.hex(' ')})" + (
                                    " = the panel's power-up table (E21 test 0)" if bytes(p) == POWER_UP_PPS else ""))
    p = results.get(0xC5)
    if p:
        notes[0xC5] = {0x00: "(not 01: DSC not switched off here?)", 0x01: "= Chipone's 'DSC off' value"}.get(p[0], "")
    p = results.get(0x05)
    if p:
        notes[0x05] = f"{p[0] & 0x7F} errors" + (" (overflowed)" if p[0] & 0x80 else "")
    p = results.get(0x43)
    if p:
        v = p[0]
        mode = v & 3
        notes[0x43] = (f"scaler {'ON' if v & 0x10 else 'off'}, mode {mode} (x" +
                       {0: "2 by the read table / x1.33 by the write table",
                        1: "1.5 by the read table / x2 by the write table",
                        2: "1.33 by the read table / x1.5 by the write table"}.get(mode, "? reserved") + ")")
    p = results.get(0x49)
    if p:
        v = p[0]
        notes[0x49] = ({0: "command mode (through GRAM)", 1: "reserved", 2: "video through GRAM",
                        3: "video bypassing GRAM"}[v & 3] + f", refresh mode {(v >> 4) & 3}")
    p = results.get(0xA1)
    if p and len(p) >= 4:
        notes[0xA1] = f"supplier {int.from_bytes(p[0:2], 'big'):#06x}, ID {p[2:].hex(' ')}"
    return notes


class Bridge:
    def __init__(self, any_build=False):
        self.brightness = load("decksight_brightness", "decksight-brightness.py")
        self.flash = load("bridge_flash", "decksight-bridge-flash.py")
        self.aux = self.brightness.Aux(self.brightness.find_aux())
        self.mailbox = self.flash.Mailbox()
        self.flash.preflight(self.mailbox)
        build = self.mailbox.read8(0x01, 0x99)
        self.build = build
        if build not in PROBE_BUILDS and not any_build:
            self.close()
            raise ProbeError(f"needs the E13, E15 or E16 bridge firmware (build {READS_FIXED:#04x}/"
                             f"{SCALER_BUILD:#04x}/{DSC_BUILD:#04x}); "
                             f"this one is {build:#04x}")
        self.build = build

    def close(self):
        self.mailbox.close()
        self.aux.close()

    def page13(self, register, length):
        return bytes(self.mailbox.read8(0x13, register + i) for i in range(length))

    def state(self):
        return self.aux.read(REQUEST, 1)[0], self.aux.read(STATUS, 1)[0]


def describe_state(request, status, build=None):
    if build in DSC_BUILDS:
        slices = lambda bits: "one 1080-wide slice" if bits & REQ_ONE_SLICE else "two 540-wide slices"
        timing = lambda bits: (", timing " + TIMING_NAMES[bits >> REQ_TIMING_SHIFT & 3]) \
            if build == TIMING_BUILD else ""
        bars = lambda bits: (", bars ON (the bridge's own picture)" if bits & REQ_BARS else ", bars off") \
            if build in BARS_BUILDS else ""
        return (f"request {request:#04x}: read {'yes' if request & READ_DATA else 'no'}, DSC "
                + (f"ON ({slices(request)}{timing(request)})" if request & READ_DSC else "off") + bars(request)
                + f"\nstatus {status:#04x}: reads {'done' if status & 1 else 'not done'}, bridge DSC encoder "
                + (f"ON ({slices(status)}{timing(status)}), panel told at every wake" if status & READ_DSC else "off")
                + bars(status) + f", {status >> 4} reads with no reply shown by the status bit")
    if build == SCALER_BUILD:
        up = UPSCALE_PARAMS[request >> UPSCALE_SHIFT & 3]
        return (f"request {request:#04x}: read {'yes' if request & READ_DATA else 'no'}, DSC "
                f"{'on' if request & READ_DSC else 'off'}, size {'720x1280' if request & REQ_720 else 'full'}, "
                + (f"commands at every wake: 48 {0x02 if request & REQ_GRAM else 0x03:02x}, 42 {up:02x}"
                   + (", 2A/2B window" if request & REQ_WINDOW else "") if request & REQ_COMMANDS else "no commands")
                + f"\nstatus {status:#04x}: reads {'done' if status & 1 else 'not done'}, DSC output "
                f"{'ON' if status & 2 else 'off'}, output {'720x1280' if status & REQ_720 else 'full size'}, "
                f"commands {'sent' if status & REQ_COMMANDS else 'not sent'} at the last wake, "
                f"{status >> 4} reads with no reply shown by the status bit")
    return (f"request {request:#04x} (read {'yes' if request & READ_DATA else 'no'}, DSC wanted "
            f"{'on' if request & READ_DSC else 'off'}); status {status:#04x} (reads "
            f"{'done' if status & 1 else 'not done'}, DSC output {'ON' if status & 2 else 'off'}, "
            f"{status >> 4} with no reply shown by the status bit)")


def scaler_request(request, args):
    """The new request byte for E15's options (None = unchanged)."""
    new = request
    if args.size:
        new = new | REQ_720 if args.size == "720" else new & ~REQ_720
    if args.commands:
        new = new | REQ_COMMANDS if args.commands == "on" else new & ~REQ_COMMANDS
    if args.gram:
        new = (new | REQ_GRAM if args.gram == "on" else new & ~REQ_GRAM) | REQ_COMMANDS
    if args.scaler:
        new = new & ~(3 << UPSCALE_SHIFT) | UPSCALE[args.scaler] << UPSCALE_SHIFT | REQ_COMMANDS
    if args.window:
        new = new | REQ_WINDOW if args.window == "on" else new & ~REQ_WINDOW
    return new


def dsc_request(bridge, args, out):
    """E16: --dsc on|off, --slices 1|2, --read, --cancel."""
    request, status = bridge.state()
    new = request
    if args.read:
        new |= READ_DATA
    if args.dsc:
        new = new | READ_DSC if args.dsc == "on" else new & ~READ_DSC
    if getattr(args, "slices", None):
        new = new | REQ_ONE_SLICE if args.slices == "1" else new & ~REQ_ONE_SLICE
    if getattr(args, "bars", None):
        if bridge.build not in BARS_BUILDS:
            raise ProbeError(f"--bars needs the E21 firmware (build {BARS_BUILD:#04x})")
        new = new | REQ_BARS if args.bars == "on" else new & ~REQ_BARS
    if getattr(args, "timing", None):
        if bridge.build != TIMING_BUILD:
            raise ProbeError(f"--timing needs the E22 firmware (build {TIMING_BUILD:#04x})")
        new = new & ~REQ_TIMING | TIMINGS[args.timing] << REQ_TIMING_SHIFT
    if args.cancel:
        new = status & DSC_BITS
    if not new & READ_DSC:
        new &= ~(REQ_ONE_SLICE | REQ_TIMING)
    bridge.aux.write(REQUEST, bytes([new]))
    back, via_mailbox = bridge.aux.read(REQUEST, 1)[0], bridge.page13(REQUEST & 0xFF, 1)[0]
    if back != new or via_mailbox != new:
        raise ProbeError(f"the request didn't stick (AUX {back:#04x}, bridge {via_mailbox:#04x})")
    out(describe_state(new, status, DSC_BUILD))
    wanted = new & DSC_BITS if new & READ_DSC else new & REQ_BARS
    if wanted != status & DSC_BITS and wanted & REQ_BARS and not wanted & READ_DSC:
        out("The bridge switches to its own colour bars at the next video start while the panel sleeps;")
        out("drm_modecycle --dsc does that (desktop-length lines at 60 Hz) and puts them off again afterwards:")
        out("  sudo python3 tools/display/drm_modecycle.py --dsc -n 1")
        out("then: sudo python3 tools/decksight-panel-probe.py results")
    elif wanted != status & DSC_BITS and wanted:
        out("The bridge switches at the next video start while the panel sleeps. The GPU must then send")
        out("1248-pixel lines; drm_modecycle --dsc does (60 Hz), and puts DSC off again afterwards:")
        out("  sudo python3 tools/display/drm_modecycle.py --dsc -n 1")
        out("then: sudo python3 tools/decksight-panel-probe.py results")
    elif wanted != status & DSC_BITS:
        out("DSC goes off at the next wake with the normal timing, e.g.")
        out("  sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode")
    elif new & READ_DATA:
        out("Read at the next wake, e.g. sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode"
            + (" (DSC is on: use --dsc instead of --same-mode)" if status & READ_DSC else ""))
    else:
        out("nothing to do at the next wake")


def cmd_request(bridge, args, out):
    if getattr(bridge, "build", None) in DSC_BUILDS:
        if any(getattr(args, k, None) for k in ("size", "commands", "gram", "scaler", "window")):
            raise ProbeError("--size/--commands/--gram/--scaler/--window are E15's: E16-E20 have the DSC test instead")
        return dsc_request(bridge, args, out)
    if getattr(args, "slices", None):
        raise ProbeError(f"--slices needs the E20 firmware (build {DSC_BUILD:#04x})")
    request, status = bridge.state()
    scaler = getattr(bridge, "build", None) == SCALER_BUILD
    wants_scaler = any(getattr(args, k, None) for k in ("size", "commands", "gram", "scaler", "window"))
    if wants_scaler and not scaler:
        raise ProbeError(f"--size/--commands/--gram/--scaler/--window need the E15 firmware (build {SCALER_BUILD:#04x})")
    new = scaler_request(request, args) if scaler else request
    if args.read:
        new |= READ_DATA
    if args.dsc:
        new = new | READ_DSC if args.dsc == "on" else new & ~READ_DSC
    if args.cancel:
        new = status & (READ_DSC | (REQ_720 if scaler else 0))
    bridge.aux.write(REQUEST, bytes([new]))
    back, via_mailbox = bridge.aux.read(REQUEST, 1)[0], bridge.page13(REQUEST & 0xFF, 1)[0]
    if back != new or via_mailbox != new:
        raise ProbeError(f"the request didn't stick (AUX {back:#04x}, bridge {via_mailbox:#04x})")
    out(describe_state(new, status, getattr(bridge, "build", None)))
    if scaler:
        if (new ^ status) & REQ_720:
            out("The size changes when the next video starts. For 720x1280 use drm_modecycle --size 720x1280:")
            out("  sudo python3 tools/display/drm_modecycle.py --size 720x1280 --rates 60 -n 1")
            out("then: sudo python3 tools/decksight-panel-probe.py results")
        elif new & (READ_DATA | REQ_COMMANDS) or (new ^ status) & READ_DSC:
            out("Acted on at the next wake, e.g. sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode")
        else:
            out("nothing to do at the next wake")
        if new & REQ_COMMANDS and not new & REQ_720 and new & (0x30 | REQ_GRAM):
            out("Note: the scaler or 48 02 at full size is a test too: expect a wrong picture until undone.")
        return
    if new & READ_DATA or (new ^ status) & READ_DSC:
        out("Now make the panel sleep and wake without powering the bridge off, e.g.:")
        out("  sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode")
        out("then: sudo python3 tools/decksight-panel-probe.py results")
        if (new ^ status) & READ_DSC and new & READ_DSC:
            out("DSC on is not told to the panel: expect a broken picture until --dsc off and another wake.")
    else:
        out("nothing to do at the next wake")


def cmd_results(bridge, args, out):
    request, status = bridge.state()
    build = getattr(bridge, "build", None)
    scaler = build in (SCALER_BUILD, *DSC_BUILDS)          # E16 reads in the wake as E15
    out(describe_state(request, status, build))
    if build in DSC_BUILDS:
        mark = bridge.page13(RAM_MARK, 1)[0]
        if mark != RAM_MARK_VALUE:
            out(f"WARNING: the results area doesn't hold data (marker {mark:#04x}, expected {RAM_MARK_VALUE:#04x}):")
            out("the values below are not real. The request and status above are.")
        sent = bridge.page13(SENT, 5)
        out(f"  DSC: wakes with the panel commands {sent[2]}, bridge switches {sent[3]}, refused {sent[4]}"
            + (" (the EC's table wasn't 1080 + 136/1/24)" if sent[4] else ""))
        if sent[2]:
            out(f"  last wake: CMD_PKT_STATUS after the commands {sent[0]:#04x}; seen while writing the PPS "
                f"{sent[1]:#04x}" + ("  PAYLOAD FIFO FULL: some PPS bytes may not have reached the panel"
                                    if sent[1] & 0x08 else "  (the payload FIFO never filled)"))
        if build in BARS_BUILDS:
            extra = bridge.page13(DETAIL + 6, len(DEBUG_POINTS))
            out("  DSC_DEBUG_2 (bits 7-4 FIFO overflow, 3-0 underflow): "
                + ", ".join(f"{name} {value:#04x}" for name, value in zip(DEBUG_POINTS, extra))
                + "  (all 00 if not reached yet; may hold the first error, not prove ongoing ones)")
        if build in DETAIL_BUILDS:
            packets = DSC_PACKETS[build]
            extra = bridge.page13(DETAIL, len(packets) + len(DEBUG_POINTS))
            if sent[2]:
                out("  panel 05 (DSI error count) after each DSC packet: "
                    + ", ".join(f"{name} {value:#04x}" for name, value in zip(packets, extra))
                    + "  (00 = no error; the first non-zero one is the packet the panel disliked)")
            out("  DSC_DEBUG_2 (bits 7-4 FIFO overflow, 3-0 underflow): "
                + ", ".join(f"{name} {value:#04x}" for name, value in zip(DEBUG_POINTS, extra[len(packets):]))
                + "  (all 00 if not reached yet)")
    elif scaler:
        mark = bridge.page13(RAM_MARK, 1)[0]
        if mark != RAM_MARK_VALUE:
            out(f"WARNING: the results area doesn't hold data (marker {mark:#04x}, expected {RAM_MARK_VALUE:#04x}):")
            out("the values below are not real. The request and status above are.")
        sent = bridge.page13(SENT, 6)
        window = {0: "none", 1: "720x1280", 2: "1080x1920"}.get(sent[2], f"{sent[2]:#04x}?")
        out(f"  last commands sent: 48 {sent[0]:02x}, 42 {sent[1]:02x}, window {window}; "
            f"CMD_PKT_STATUS after them {sent[3]:#04x}; wakes with commands {sent[4]}, size switches {sent[5]}")
    if not status & 1:
        out("no reads done since the bridge powered up" + (" (one is requested: wake the panel)"
                                                           if request & READ_DATA else ""))
        return 1
    reads = (DSC_READS_E21 if build in BARS_BUILDS else DSC_READS_E19 if build in (0xF3, 0xF4) else DSC_READS) \
        if build in DSC_BUILDS else \
        SCALER_READS if scaler else READS
    data, counts = bridge.page13(DATA, 26), bridge.page13(COUNTS, len(reads))
    fixed = getattr(bridge, "build", READS_FIXED) in (READS_FIXED, SCALER_BUILD, *DSC_BUILDS)
    if fixed:
        out(f"  data register before the first read: {bridge.page13(BASELINE, 4).hex(' ')}"
            "  (a reply equal to this may be a leftover, not an answer)")
    results, offset = {}, 0
    for (cmd, size, _), count in zip(reads, counts):
        results[cmd] = data[offset:offset + (size if fixed else min(count, size))]
        offset += size
    notes = decode(results)
    for (cmd, size, name), count in zip(reads, counts):
        got = results[cmd]
        if fixed:
            mark = f"  [status bit: {count} of {(size + 3) // 4} words]"
        else:
            mark = "" if count >= size else f"  (got {count} of {size}{': no reply' if not count else ''})"
        out(f"  {cmd:02X} {name:40} {got.hex(' ') or '-':24}{notes.get(cmd, '')}{mark}")
    if fixed:
        out("All bytes are read whatever the status bit says (as Galileo does); on the Deck the bit may never")
        out("show a reply (E12 got nothing), so judge the values: e.g. pixel format 77 = 24 bpp is a real answer.")
    return 0


# `scan`: read-only, byte registers by (page, first, last), and 32-bit DSI host
# registers. Skipped on purpose: page 0x01 0x80-0x8F, DSI 0x70 (GEN_PLD_DATA:
# reading pops the read FIFO) and 0xBC-0xC0 (INT_ST0/1: clear on read).
SCAN_BYTES = ((0x01, 0x40, 0x4F), (0x01, 0x90, 0xBF), (0x02, 0x00, 0xFF), (0x20, 0xE0, 0xEF),
              (0x70, 0x00, 0xFF))
SCAN_DSI = tuple(r for r in range(0x00, 0x100, 4) if r != 0x70 and r not in NEVER_DSI)


# --input-pages: the eDP side, to find where the bridge measures the incoming
# picture (720p work). Both pages are only ever read-modify-written or read by
# the firmware (0x22F0 is write-1-to-clear: reading is fine, never write back).
INPUT_PAGES = ((0x20, 0x00, 0xFF), (0x22, 0x00, 0xFF))


def scan(mailbox, input_pages=False):
    """{"PP:RR": byte} plus {"DSI:RR": 32-bit value}."""
    values = {}
    for page, first, last in SCAN_BYTES + (INPUT_PAGES if input_pages else ()):
        for register in range(first, last + 1):
            assert not (page == 0x01 and 0x80 <= register <= 0x8F)
            values[f"{page:02X}:{register:02X}"] = mailbox.read8(page, register)
    for register in SCAN_DSI:
        assert register != 0x70 and register not in NEVER_DSI
        values[f"DSI:{register:02X}"] = int.from_bytes(mailbox.read32(0xC0, register), "little")
    return values


def load_scan(path):
    values = {}
    with open(path) as f:
        for line in f:
            parts = line.split()
            if len(parts) == 3 and parts[0] == "scan":
                values[parts[1]] = int(parts[2], 16)
    if not values:
        raise ProbeError(f"{path}: no scan lines")
    return values


def diff_scans(a, b):
    return [(key, a.get(key), b.get(key)) for key in sorted(set(a) | set(b)) if a.get(key) != b.get(key)]


def cmd_scan(bridge, args, out):
    out(f"bridge firmware build {bridge.build:#04x}")
    if bridge.build in PROBE_BUILDS:
        out(describe_state(*bridge.state(), bridge.build))
    values = scan(bridge.mailbox, args.input_pages)
    for key, value in values.items():
        out(f"scan {key} {value:0{8 if key.startswith('DSI') else 2}x}")
    out(f"{len(values)} registers read")
    if args.against:
        changes = diff_scans(load_scan(args.against), values)
        out(f"compared with {args.against}: {len(changes)} differ")
        for key, old, new in changes:
            out(f"  {key}  {old if old is None else hex(old)} -> {new if new is None else hex(new)}")
    return 0


def cmd_regs(bridge, args, out):
    request, status = bridge.state()
    out(describe_state(request, status, bridge.build))
    mb = bridge.mailbox
    out(f"  0x01:0x48 (0x15 with DSC on, emulated)  {mb.read8(0x01, 0x48):#04x}")
    info1 = mb.read8(0x01, 0xB1)
    mode = {0: "non-burst pulses", 1: "non-burst events (the EC's)", 2: "BURST (E20 with DSC)"}.get(info1 >> 2 & 3, "?")
    out(f"  0x01:0xB1 EC table info1 (bit 1 DSC)    {info1:#04x}  (bits 3-2 transmit mode: {mode})")
    factor = mb.read8(0x01, 0x9F)
    out(f"  0x01:0x9F lane factor                    {factor:#04x}  ("
        + ("the EC's: lanes 1.23x" if factor == 0x7B else "0: lanes 1.2x in burst, exactly 1x otherwise (E22)"
           if factor == 0 else "?") + ")")
    for offset, name in DSI_REGS:
        assert offset not in NEVER_DSI
        out(f"  DSI {offset:#04x} {name:20} {int.from_bytes(mb.read32(0xC0, offset), 'little'):#010x}")
    pll = bytes(mb.read8(0x70, r) for r in range(0x00, 0x20))
    out(f"  0x70:0x00-0x1F (0x10 bit 6 clear with DSC on)  {pll.hex(' ')}")
    pps = bytes(mb.read8(0x02, r) for r in range(0x80, 0xF0))
    out("  0x02:0x80-0xEF (DSC parameters?)" + ("  all zero" if not any(pps) else ""))
    for i in range(0, len(pps), 16):
        out(f"      {0x80 + i:#04x}: {pps[i:i + 16].hex(' ')}")
    if bridge.build in DSC_BUILDS:
        regs_dsc(mb, status, pps, out)
    return 0


def expected_pps(one_slice):
    sys.path.insert(0, os.path.join(HERE, "bios"))
    import dsc_pps
    return dsc_pps.pack(dsc_pps.config_8bpp(1080 if one_slice else 540))[:0x70]


def regs_dsc(mb, status, pps, out):
    """E16: what the switch writes, read back (never page 0x01 0x80-0x8F)."""
    h = [mb.read8(0x01, 0xA0 + 2 * i) | mb.read8(0x01, 0xA1 + 2 * i) << 8 for i in range(4)]
    out(f"  0x01:0xA0-0xA7 table H active/FP/sync/BP  {h[0]} + {h[1]}/{h[2]}/{h[3]}"
        + ("  (E18-E20's 3:1 DSC table)" if h == [360, 47, 1, 8] else "  (E16/E17's 3:1 DSC table)"
           if h == [360, 45, 1, 8] else "  (the EC's table)" if h == [1080, 136, 1, 24] else ""))
    ctrl = mb.read8(0x01, 0x40)
    out(f"  0x01:0x40 R_DSC_CTRL_0 {ctrl:#04x}  (DSC_EN {'ON' if ctrl & 1 else 'off'})")
    blank = mb.read8(0x01, 0xEF) | mb.read8(0x01, 0xF0) << 8
    out(f"  0x01:0xEF-0xF0 H_BLANK {blank}  (E18-E20 write 202 = (47 + 1 + 8) x 3 x 1.2 + 1; E16/E17 195)")
    debug = mb.read8(0x02, 0x7C)
    out(f"  0x02:0x7C DSC_DEBUG_2 {debug:#04x}  (bits 7-4 FIFO overflow, 3-0 FIFO underflow, buffers 00-11)"
        + ("  ERRORS" if debug else ""))
    if status & READ_DSC:
        want = expected_pps(status & REQ_ONE_SLICE)
        out("  PPS: " + ("matches what E16 writes" if pps == want else
                         "DIFFERS from what E16 writes at " + ", ".join(
                             f"{0x80 + i:#04x}" for i in range(len(want)) if pps[i] != want[i])[:200]))


# `dsc-debug` (E19+): is DSC_DEBUG_2's 0x88 one latched event from the switch (the DSI
# host sits in command mode until the wake, so the encoder's buffer can over- and
# underflow then), or does it keep happening with the picture up? The only register
# this writes: 0x02:0x7C. Analogix's header gives no clear rule, so: write the set
# bits back (write-1-to-clear), and if they stay, write 00; then watch it.
DSC_DEBUG_REG = (0x02, 0x7C)
DSC_DEBUG_WATCH = (10, 0.5)          # samples, seconds apart


def cmd_dsc_debug(bridge, args, out, sleep=time.sleep):
    if bridge.build not in DSC_BUILDS:
        raise ProbeError(f"dsc-debug needs a DSC test build ({', '.join(f'{b:#04x}' for b in DSC_BUILDS)})")
    request, status = bridge.state()
    out(describe_state(request, status, bridge.build))
    mb = bridge.mailbox
    page, register = DSC_DEBUG_REG
    first = mb.read8(page, register)
    out(f"  DSC_DEBUG_2 now {first:#04x}")
    cleared = first == 0
    if first:
        mb.write8(page, register, first)
        after = mb.read8(page, register)
        out(f"  wrote {first:#04x} back (write-1-to-clear): reads {after:#04x}")
        if after:
            mb.write8(page, register, 0x00)
            after = mb.read8(page, register)
            out(f"  wrote 0x00: reads {after:#04x}")
        cleared = after == 0
    count, gap = DSC_DEBUG_WATCH
    seen = []
    for _ in range(count):
        sleep(gap)
        seen.append(mb.read8(page, register))
    out(f"  then every {gap} s: " + " ".join(f"{v:02x}" for v in seen))
    if not cleared and 0 in seen and any(seen):
        out("  -> it changes by itself (00 at times, then errors again): a LIVE status, or bits latched until "
            "the next video start (00 while no picture comes in, e.g. the output off). Writes can't clear it, "
            "so this alone can't tell ongoing errors from one at the start")
    elif not cleared:
        out("  -> it can't be cleared this way and never changed: still no telling whether the errors go on")
    elif any(seen):
        out(f"  -> the errors COME BACK with the picture up ({next(v for v in seen if v):#04x}): the encoder's "
            "buffer keeps over/underflowing (bridge side: timing, H_BLANK or the slices)")
    elif not first:
        out("  -> no encoder errors at any point" + ("" if status & READ_DSC else " (DSC is off: nothing to judge)"))
    else:
        out("  -> cleared and stays clear: the 0x88 was a one-off at the switch; the encoder runs clean "
            "(look at the panel side)")
    return 0


# `dsc-sweep` (E19+): DSC_DEBUG_2 is a live status (E19 on the Deck: 00 while the output
# was off, 88 whenever DSC video flowed), so try values live and watch it. Two settings
# that decide how the encoder's buffer fills and empties: H_BLANK (0x01:EF/F0; ours is
# Analogix's unproven formula, 202, while the GPU's blanking is 168) and the input FIFO
# threshold (0x20:E8/EC, from the stock set-up: 0x1A8). Writes only those four
# registers, and puts both back at the end.
H_BLANK_REGS = ((0x01, 0xEF), (0x01, 0xF0))
THRESHOLD_REGS = ((0x20, 0xE8), (0x20, 0xEC))
SWEEP_H_BLANK = (56, 68, 168, 174, 185, 195, 202, 215, 230, 260)   # compressed-side blank (x1.2 + 1), input blank, ...
SWEEP_THRESHOLD = (0x1A8, 0x1E0, 0x200, 0x210, 0x226, 0x240, 0x260, 0x280, 0x2C0)   # E20 burst: 0x226
SWEEP_SETTLE, SWEEP_SAMPLES = 0.3, (6, 0.25)


def _get16(mb, regs):
    return mb.read8(*regs[0]) | mb.read8(*regs[1]) << 8


def _put16(mb, regs, value):
    mb.write8(*regs[0], value & 0xFF)
    mb.write8(*regs[1], value >> 8 & 0xFF)


def cmd_dsc_sweep(bridge, args, out, sleep=time.sleep, clock=time.monotonic):
    if bridge.build not in DSC_BUILDS:
        raise ProbeError(f"dsc-sweep needs a DSC test build ({', '.join(f'{b:#04x}' for b in DSC_BUILDS)})")
    request, status = bridge.state()
    out(describe_state(request, status, bridge.build))
    if not status & READ_DSC:
        raise ProbeError("the bridge isn't running DSC: nothing to sweep (run it while the DSC picture is up)")
    mb = bridge.mailbox
    start = clock()
    original = {"H_BLANK": _get16(mb, H_BLANK_REGS), "threshold": _get16(mb, THRESHOLD_REGS)}
    out(f"  now: H_BLANK {original['H_BLANK']}, input threshold {original['threshold']:#05x}")
    count, gap = SWEEP_SAMPLES
    clean = []

    def watch():
        sleep(SWEEP_SETTLE)
        seen = []
        for _ in range(count):
            sleep(gap)
            seen.append(mb.read8(*DSC_DEBUG_REG))
        return seen

    try:
        for name, regs, values, show in (("H_BLANK", H_BLANK_REGS, SWEEP_H_BLANK, str),
                                         ("threshold", THRESHOLD_REGS, SWEEP_THRESHOLD, lambda v: f"{v:#05x}")):
            for value in values:
                _put16(mb, regs, value)
                seen = watch()
                good = seen.count(0)
                out(f"  {clock() - start:5.1f} s  {name} {show(value):>6}: DSC_DEBUG_2 "
                    + " ".join(f"{v:02x}" for v in seen) + ("  <- CLEAN" if good == len(seen) else
                                                             f"  ({good} of {len(seen)} clean)" if good else ""))
                if good == len(seen):
                    clean.append(f"{name} {show(value)}")
            _put16(mb, regs, original[name])
    finally:
        _put16(mb, H_BLANK_REGS, original["H_BLANK"])
        _put16(mb, THRESHOLD_REGS, original["threshold"])
    back = (_get16(mb, H_BLANK_REGS), _get16(mb, THRESHOLD_REGS))
    out(f"  put back: H_BLANK {back[0]}, input threshold {back[1]:#05x}; DSC_DEBUG_2 now {mb.read8(*DSC_DEBUG_REG):#04x}")
    if clean:
        out("  -> clean with: " + ", ".join(clean) + " (did a picture show at that time?)")
    else:
        out("  -> no value made the encoder run clean (either neither setting is the cause, or they only "
            "take effect at the bridge's set-up: the next firmware can apply them there)")
    return 0


def save(lines, label):
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(folder, f"{stamp}-probe" + (f"-{label}" if label else ""))
    for n in range(1, 100):            # two saves with one label in the same second: -2, -3, ...
        path = base + (f"-{n}" if n > 1 else "") + ".txt"
        try:
            with open(path, "x") as f:
                f.write("\n".join(lines) + "\n")
            break
        except FileExistsError:
            continue
    else:
        raise ProbeError(f"could not find a free file name for {base}")
    if os.environ.get("SUDO_UID"):
        for p in (folder, path):
            os.chown(p, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    req = sub.add_parser("request", help="ask for reads and/or a DSC change at the next wake")
    req.add_argument("--read", action="store_true", help="read the panel's DCS registers")
    req.add_argument("--dsc", choices=("on", "off"), help="the bridge's DSC output")
    req.add_argument("--cancel", action="store_true",
                     help="drop a pending read, DSC change and (E15) the commands; size stays as it is")
    req.add_argument("--size", choices=("720", "full"), help="E15: the bridge's output size from the next video start")
    req.add_argument("--commands", choices=("on", "off"), help="E15: send 48 and 42 (and 2A/2B) in every wake")
    req.add_argument("--gram", choices=("on", "off"), help="E15: 48 02 (video through GRAM) instead of 48 03")
    req.add_argument("--scaler", choices=tuple(UPSCALE), help="E15: 42 parameter: off (00), 12, 11 or 10")
    req.add_argument("--window", choices=("on", "off"), help="E15: also 2A/2B for the size being sent")
    req.add_argument("--slices", choices=("1", "2"), help="E16: with --dsc on: one 1080-wide slice or two "
                                                         "540-wide (default 2, Chipone's layout)")
    req.add_argument("--timing", choices=tuple(TIMINGS), help="E22: the DSI timing while DSC runs: e20 (default), "
                                                             "burst-matched, events-exact, e19")
    req.add_argument("--bars", choices=("on", "off"), help="E21: the bridge's own colour bars instead of the "
                                                           "eDP picture (with --dsc on: compressed)")
    sub.add_parser("results", help="show the last reads")
    regs = sub.add_parser("regs", help="read the bridge registers DSC changes")
    dd = sub.add_parser("dsc-debug", help="clear DSC_DEBUG_2 (0x02:0x7C, the only write) and watch whether "
                                          "the encoder's FIFO errors come back (E19+, with the DSC picture up)")
    dd.add_argument("--label", help="added to the saved file's name")
    sw = sub.add_parser("dsc-sweep", help="try H_BLANK and input-threshold values live while the DSC picture is "
                                          "up, watching DSC_DEBUG_2 (writes only 0x01:EF/F0 and 0x20:E8/EC, "
                                          "and puts them back)")
    sw.add_argument("--label", help="added to the saved file's name")
    sc = sub.add_parser("scan", help="read-only wide register dump (pages 0x01/0x02/0x20/0x70, DSI host)")
    sc.add_argument("--against", metavar="FILE", help="an earlier saved scan to compare with")
    sc.add_argument("--input-pages", action="store_true",
                    help="also read pages 0x20 and 0x22 in full (the eDP input side), read-only")
    for p in (req, sub.choices["results"], regs, sc):
        p.add_argument("--label", default="", help="added to the saved file name")
    args = parser.parse_args(argv)
    if args.command == "request" and not (args.read or args.dsc or args.cancel or args.size or args.commands
                                          or args.gram or args.scaler or args.window or args.slices or args.bars or args.timing):
        parser.error("request: give --read, --dsc, --cancel, (E15) --size/--commands/--gram/--scaler/--window "
                     "or (E16) --slices or (E21) --bars or (E22) --timing")
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", args.label):
        parser.error("--label: letters, digits, - and _ only")
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    lines = []

    def out(text):
        print(text)
        lines.append(text)
    out(f"decksight-panel-probe {args.command} {datetime.datetime.now().isoformat(timespec='seconds')}")
    try:
        bridge = Bridge(any_build=args.command == "scan")   # scan is read-only: any firmware
    except (ProbeError, OSError) as error:
        sys.exit(f"error: {error}")
    try:
        result = {"request": cmd_request, "results": cmd_results, "regs": cmd_regs, "scan": cmd_scan,
                  "dsc-debug": cmd_dsc_debug, "dsc-sweep": cmd_dsc_sweep}[args.command](bridge, args, out)
    except ProbeError as error:
        sys.exit(f"error: {error}")
    finally:
        bridge.close()
    print(f"saved to {save(lines, args.label)}")
    return result or 0


if __name__ == "__main__":
    sys.exit(main())
