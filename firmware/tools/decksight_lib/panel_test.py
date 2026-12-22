"""`panel-test`: the DSC and panel-scaler tests built into Fix v3.6 (--panel-tests).

They sit idle until you pick one. DPCD 0x3BD chooses what the bridge's asleep hook
runs: 0 = the panel reads (normal), 1 = the DSC test (E22), 2 = the scaler test
(E15). A request is applied at the next panel wake: change the refresh rate, or
turn the screen off and on. A system sleep powers the bridge off and puts
everything back to normal.

  sudo python3 firmware/tools/decksight.py panel-test status
  sudo python3 firmware/tools/decksight.py panel-test mode dsc
  sudo python3 firmware/tools/decksight.py panel-test dsc --on --timing 2 --read
  sudo python3 firmware/tools/decksight.py panel-test dsc --bars          # the bridge's own colour bars
  sudo python3 firmware/tools/decksight.py panel-test dsc                 # everything off again
  sudo python3 firmware/tools/decksight.py panel-test mode scaler
  sudo python3 firmware/tools/decksight.py panel-test scaler --size 720 --commands --upscale 1 --read
  sudo python3 firmware/tools/decksight.py panel-test mode reads          # back to normal

Both tests turned the screen black or barred on the Deck (DSC: the encoder's FIFO
faults, 0x88; scaler: any 48 02 or 720 input). If the screen stays wrong, sleep
and wake the Deck. firmware/DSC-INVESTIGATION.md has the history.

DSC request bits (DPCD 0x33E, mode dsc): 1 DSC on, 2 one 1080-wide slice (else two
of 540), 3 bridge colour bars, 4-5 DSI timing (0-3, see ocm_patch.DSC_TIMINGS),
0 the panel reads in the wake (after the DSC commands).
Scaler request bits (mode scaler): 3 output 720x1280, 2 send 48/42 in the wake,
4-5 the 42h parameter (0 off, 1-3 on), 6 48 02 (GRAM) instead of 48 03, 7 send
2A/2B, 0 the panel reads in the wake.
"""
import argparse
import os
import sys

from . import panel_read

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bios"))
import ocm_patch  # noqa: E402

BUILDS = (0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)                  # Fix v3.6, E35
MODE = ocm_patch.TEST_MODE & 0x3FF     # DPCD 0x3BD
REQUEST, STATUS = ocm_patch.PROBE_REQUEST & 0x3FF, ocm_patch.PROBE_STATUS & 0x3FF
MODES = {"reads": ocm_patch.MODE_READS, "dsc": ocm_patch.MODE_DSC, "scaler": ocm_patch.MODE_SCALER}
RESULTS = (0x340, 0x3F)                # 0x340-0x37E: the tests' results (over the reads' list)
APPLY = "Applied at the next panel wake: change the refresh rate, or turn the screen off and on."


class TestError(Exception):
    pass


def mode_name(value):
    return next((n for n, v in MODES.items() if v == value), f"{value:#04x} (nothing runs)")


def dsc_request(on=False, one_slice=False, bars=False, timing=0, read=False):
    if not 0 <= timing <= 3:
        raise TestError("--timing: 0-3")
    if (one_slice or timing) and not on:
        raise TestError("--one-slice and --timing need --on")
    return ((ocm_patch.REQ_DSC if on else 0) | (ocm_patch.REQ_ONE_SLICE if one_slice else 0)
            | (ocm_patch.REQ_BARS if bars else 0) | timing << ocm_patch.REQ_TIMING_SHIFT
            | (ocm_patch.REQ_READ if read else 0))


def scaler_request(size=1080, commands=False, upscale=0, gram=False, window=False, read=False):
    if size not in (720, 1080):
        raise TestError("--size: 720 or 1080")
    if not 0 <= upscale <= 3:
        raise TestError("--upscale: 0-3")
    if (upscale or gram or window) and not commands:
        raise TestError("--upscale, --gram and --window need --commands")
    return ((ocm_patch.REQ_720 if size == 720 else 0) | (ocm_patch.REQ_COMMANDS if commands else 0)
            | upscale << ocm_patch.REQ_UPSCALE_SHIFT | (ocm_patch.REQ_GRAM if gram else 0)
            | (ocm_patch.REQ_WINDOW if window else 0) | (ocm_patch.REQ_READ if read else 0))


def still_running(mode, status):
    """What a test left running (status bits), or None: leave the mode only when off."""
    if mode == ocm_patch.MODE_DSC and status & (ocm_patch.REQ_DSC | ocm_patch.REQ_BARS):
        return "DSC or the colour bars"
    if mode == ocm_patch.MODE_SCALER and status & ocm_patch.REQ_720:
        return "the 720x1280 output"
    return None


def reads_defaults():
    """What the bridge sets at power-up for the reads: results, list, counts, page, skip."""
    raw = bytearray(RESULTS[1])
    listing = bytes(b for pair in ocm_patch.DEFAULT_READS for b in pair)
    at = ocm_patch.READS_LIST - ocm_patch.READS_DATA
    raw[at:at + len(listing)] = listing
    return bytes(raw)


def results(mode, raw):
    """Lines describing the results area for a mode."""
    def reads_out(table):
        lines, at = [], 0
        for cmd, n in table:
            lines.append(f"  {cmd:02X}h: {raw[at:at + n].hex(' ')}")
            at += n
        return lines
    base = lambda a: a - ocm_patch.PROBE_DATA
    if mode == ocm_patch.MODE_DSC:
        sent = raw[base(ocm_patch.DSC_SENT):base(ocm_patch.DSC_SENT) + 5]
        debug = raw[base(ocm_patch.DSC_DEBUG_AT):base(ocm_patch.DSC_DEBUG_AT) + 4]
        return (["reads in the wake (last run):"] + reads_out(ocm_patch.DSC_READS)
                + [f"status after the DSC commands {sent[0]:#04x}, OR of payload words {sent[1]:#04x}",
                   f"wakes with DSC {sent[2]}, switches {sent[3]}, refusals {sent[4]}",
                   "DSC_DEBUG_2 (bits 7-4 overflow, 3-0 underflow): before the switch {:#04x}, after it {:#04x}, "
                   "after the wake's commands {:#04x}, after the reads {:#04x}".format(*debug)])
    if mode == ocm_patch.MODE_SCALER:
        s = raw[base(ocm_patch.SCALER_SENT):base(ocm_patch.SCALER_SENT) + 6]
        return (["reads in the wake (last run):"] + reads_out(ocm_patch.SCALER_READS)
                + [f"sent: 48 {s[0]:02X}, 42 {s[1]:02X}, window {('none', '720', '1080')[s[2]] if s[2] < 3 else s[2]}",
                   f"status after them {s[3]:#04x}; wakes with commands {s[4]}, size switches {s[5]}"])
    return ["mode reads: see `decksight.py panel-read results`"]


class Bridge(panel_read.Bridge):
    def __init__(self):
        super().__init__()
        if self.build not in BUILDS:
            self.close()
            raise TestError(f"needs Fix v3.6 (build 0xc4), E35 (0xc5), E36 (0xc6), E37 (0xc7), E38 (0xc8), E39 (0xc9), Fix v3.7 (0xca), E40 (0xcb), E41 (0xcc), E42 (0xcd) or Fix v3.8 (0xce); this one is {self.build:#04x}")

    def byte(self, address):
        return self.ram(address & 0xFF, 1)[0]

    def put(self, address, value):
        return self.write_ram(address, bytes([value]))


def cmd_status(bridge, args):
    mode, request, status = bridge.byte(MODE), bridge.byte(REQUEST), bridge.byte(STATUS)
    print(f"test mode (DPCD 0x3BD): {mode_name(mode)}")
    print(f"request (0x33E) {request:#04x}, status (0x33F) {status:#04x}")
    for line in results(mode, bridge.ram(RESULTS[0] & 0xFF, RESULTS[1])):
        print(line)


def cmd_mode(bridge, args):
    old, new = bridge.byte(MODE), MODES[args.name]
    if old == new:
        print(f"already in mode {args.name}")
        return
    left = still_running(old, bridge.byte(STATUS))
    if left:
        raise TestError(f"{left} still running: send the test's request with everything off "
                        f"(e.g. `panel-test dsc`), let a wake apply it, then change mode. Or sleep the Deck.")
    bridge.put(REQUEST, 0)
    bridge.put(MODE, ocm_patch.MODE_READS)              # never a test with a half-set results area
    bridge.put(STATUS, 0)
    if new == ocm_patch.MODE_READS:
        bridge.write_ram(RESULTS[0], reads_defaults())
    else:
        bridge.write_ram(RESULTS[0], bytes(RESULTS[1]))
    bridge.put(MODE, new)
    print(f"test mode: {args.name}" + ("" if new == ocm_patch.MODE_READS else
                                       ". Nothing happens until you send a request."))


def cmd_request(bridge, args, mode, value):
    if bridge.byte(MODE) != mode:
        raise TestError(f"not in mode {mode_name(mode)}: run `panel-test mode {mode_name(mode)}` first")
    bridge.put(REQUEST, value)
    print(f"request {value:#04x}. {APPLY}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py panel-test", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="mode, request, status and the results")
    m = sub.add_parser("mode", help="reads (normal), dsc or scaler")
    m.add_argument("name", choices=tuple(MODES))
    d = sub.add_parser("dsc", help="mode dsc: what to run (nothing given = everything off)")
    d.add_argument("--on", action="store_true", help="the bridge's DSC encoder, 3:1, and the panel told")
    d.add_argument("--one-slice", action="store_true", help="one 1080-wide slice (AYN's) instead of two of 540")
    d.add_argument("--bars", action="store_true", help="the bridge's own colour bars (eDP input ignored)")
    d.add_argument("--timing", type=int, default=0, help="DSI timing while DSC runs, 0-3 (default 0)")
    d.add_argument("--read", action="store_true", help="read the panel's status in the wake")
    s = sub.add_parser("scaler", help="mode scaler: what to run (nothing given = 1080, no commands)")
    s.add_argument("--size", type=int, default=1080, help="bridge output: 720 or 1080 (default)")
    s.add_argument("--commands", action="store_true", help="send 48 and 42 in the wake")
    s.add_argument("--upscale", type=int, default=0, help="42h parameter: 0 off, 1-3 on (modes 2/1/0)")
    s.add_argument("--gram", action="store_true", help="48 02 (through GRAM) instead of 48 03")
    s.add_argument("--window", action="store_true", help="send 2A/2B for the output size")
    s.add_argument("--read", action="store_true", help="read the panel's status in the wake")
    args = ap.parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    try:
        if args.command == "dsc":
            value = dsc_request(args.on, args.one_slice, args.bars, args.timing, args.read)
        elif args.command == "scaler":
            value = scaler_request(args.size, args.commands, args.upscale, args.gram, args.window, args.read)
        bridge = Bridge()
    except (TestError, panel_read.ReadError, OSError) as error:
        sys.exit(f"error: {error}")
    try:
        if args.command == "status":
            cmd_status(bridge, args)
        elif args.command == "mode":
            cmd_mode(bridge, args)
        else:
            cmd_request(bridge, args, MODES[args.command], value)
    except (TestError, panel_read.ReadError, OSError) as error:
        sys.exit(f"error: {error}")
    finally:
        bridge.close()
    return 0
