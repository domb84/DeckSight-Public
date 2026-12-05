#!/usr/bin/env python3
"""E12/E13/E15 (bridge builds 0xEC/0xED/0xEF): ask the bridge to read the panel's
standard DCS registers, or to switch its DSC output, at the next wake. E15 adds
the panel upscaler test (720x1280 output, and the 48/42/2A/2B commands).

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

Results are printed and saved under ~/decksight-dsc/.
"""

import argparse
import datetime
import importlib.util
import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
PROBE_BUILDS = (0xEC, 0xED, 0xEF)    # E12, E13 (E13 reads like Galileo: data even with no status bit), E15
READS_FIXED = 0xED
SCALER_BUILD = 0xEF                  # E15: reads in the wake, the upscaler test (E14, 0xee, is broken)
RAM_MARK, RAM_MARK_VALUE = 0x7F, 0x5A   # page 0x13: E15 writes it at power-up if 0x340-0x37F is RAM
REQUEST, STATUS = 0x33E, 0x33F
DATA, BASELINE, COUNTS = 0x40, 0x5A, 0x60   # bridge page 0x13 (XDATA 0x13xx): past the AUX zones
READ_DATA, READ_DSC = 0x01, 0x02
REQ_COMMANDS, REQ_720, REQ_GRAM, REQ_WINDOW = 0x04, 0x08, 0x40, 0x80
UPSCALE_SHIFT = 4
UPSCALE = {"off": 0, "12": 1, "11": 2, "10": 3}          # index -> 42h parameter in the firmware
UPSCALE_PARAMS = (0x00, 0x12, 0x11, 0x10)
SENT = 0x70                          # page 0x13: 48 sent, 42 sent, window, CMD_PKT_STATUS, wakes, switches
SCALER_READS = ((0x43, 1, "scaler (42h read back)"), (0x49, 1, "DSI mode (48h read back)"),
                (0x0A, 1, "power mode"), (0x0B, 1, "address mode"), (0x0C, 1, "pixel format"),
                (0x0D, 1, "display mode"), (0x0E, 1, "signal mode"), (0x0F, 1, "self-diagnostic"),
                (0x05, 1, "DSI error count"), (0x54, 1, "control display"), (0x56, 2, "CABC"),
                (0x52, 2, "brightness"), (0x45, 3, "scanline"), (0x04, 3, "display ID"))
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
            raise ProbeError(f"needs the E13 or E15 bridge firmware (build {READS_FIXED:#04x}/{SCALER_BUILD:#04x}); "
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


def cmd_request(bridge, args, out):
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
    scaler = getattr(bridge, "build", None) == SCALER_BUILD
    out(describe_state(request, status, getattr(bridge, "build", None)))
    if scaler:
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
    reads = SCALER_READS if scaler else READS
    data, counts = bridge.page13(DATA, 26), bridge.page13(COUNTS, len(reads))
    fixed = getattr(bridge, "build", READS_FIXED) in (READS_FIXED, SCALER_BUILD)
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
    out(f"  0x01:0xB1 EC table info1 (bit 1 DSC)    {mb.read8(0x01, 0xB1):#04x}")
    for offset, name in DSI_REGS:
        assert offset not in NEVER_DSI
        out(f"  DSI {offset:#04x} {name:20} {int.from_bytes(mb.read32(0xC0, offset), 'little'):#010x}")
    pll = bytes(mb.read8(0x70, r) for r in range(0x00, 0x20))
    out(f"  0x70:0x00-0x1F (0x10 bit 6 clear with DSC on)  {pll.hex(' ')}")
    pps = bytes(mb.read8(0x02, r) for r in range(0x80, 0xF0))
    out("  0x02:0x80-0xEF (DSC parameters?)" + ("  all zero" if not any(pps) else ""))
    for i in range(0, len(pps), 16):
        out(f"      {0x80 + i:#04x}: {pps[i:i + 16].hex(' ')}")
    return 0


def save(lines, label):
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(folder, f"{stamp}-probe" + (f"-{label}" if label else "") + ".txt")
    with open(path, "x") as f:
        f.write("\n".join(lines) + "\n")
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
    sub.add_parser("results", help="show the last reads")
    regs = sub.add_parser("regs", help="read the bridge registers DSC changes")
    sc = sub.add_parser("scan", help="read-only wide register dump (pages 0x01/0x02/0x20/0x70, DSI host)")
    sc.add_argument("--against", metavar="FILE", help="an earlier saved scan to compare with")
    sc.add_argument("--input-pages", action="store_true",
                    help="also read pages 0x20 and 0x22 in full (the eDP input side), read-only")
    for p in (req, sub.choices["results"], regs, sc):
        p.add_argument("--label", default="", help="added to the saved file name")
    args = parser.parse_args(argv)
    if args.command == "request" and not (args.read or args.dsc or args.cancel or args.size or args.commands
                                          or args.gram or args.scaler or args.window):
        parser.error("request: give --read, --dsc, --cancel, or (E15) --size/--commands/--gram/--scaler/--window")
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
        result = {"request": cmd_request, "results": cmd_results, "regs": cmd_regs, "scan": cmd_scan}[args.command](bridge, args, out)
    except ProbeError as error:
        sys.exit(f"error: {error}")
    finally:
        bridge.close()
    print(f"saved to {save(lines, args.label)}")
    return result or 0


if __name__ == "__main__":
    sys.exit(main())
