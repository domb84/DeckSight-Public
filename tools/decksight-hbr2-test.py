#!/usr/bin/env python3
"""One live test: can the eDP link between the APU and the bridge run at
5.4 Gbps per lane (HBR2) instead of 2.7?

  sudo python3 tools/decksight-hbr2-test.py            # after a sleep/wake
  sudo python3 tools/decksight-hbr2-test.py --watch 10 # stay 10 minutes, watching errors
  sudo python3 tools/decksight-hbr2-test.py --lanes 4  # optional second test

Flashes nothing and saves nothing on the Deck: it asks amdgpu (debugfs
link_settings) to retrain the internal panel's link at 5.4 Gbps, records
what happened, and switches back to 2 x 2.7 Gbps after KEEP_SECONDS unless
you type "keep". A reboot always undoes it.

The bridge only advertises 5.4 Gbps after a sleep/wake (its own defaults;
r04's BIOS table says 2.7 at boot), so the test refuses to run before one.

If the screen goes black: wait; it switches back by itself after
KEEP_SECONDS. If it is still black after that, hold the power button.
The log is saved under ~/decksight-dsc/.
"""

import argparse
import datetime
import glob
import os
import re
import select
import subprocess
import sys
import time

HBR, HBR2 = 0x0A, 0x14
KEEP_SECONDS = 20
SETTLE_SECONDS = 2.0
LINK_RE = re.compile(r"Current:\s+(\d+)\s+0x([0-9a-fA-F]+)")


def current_link(text):
    """(lanes, rate code) from amdgpu's link_settings, or None."""
    match = LINK_RE.search(text)
    return (int(match.group(1)), int(match.group(2), 16)) if match else None


def lanes_ok(status, lanes):
    """DPCD 0x202-0x204: clock recovery, equalisation and symbol lock on every
    lane in use (bits 0-2 per nibble), and inter-lane alignment (0x204 bit 0)."""
    if len(status) < 3:
        return False
    nibbles = [status[0] & 0xF, status[0] >> 4, status[1] & 0xF, status[1] >> 4]
    return all(n & 0x7 == 0x7 for n in nibbles[:lanes]) and bool(status[2] & 0x01)


def symbol_errors(raw, lanes):
    """DPCD 0x210-0x217: per-lane 15-bit error counts (bit 15 = count valid)."""
    return [int.from_bytes(raw[2 * i:2 * i + 2], "little") & 0x7FFF for i in range(lanes)]


class Test:
    def __init__(self, out):
        self.out = out
        dirs = sorted(glob.glob("/sys/kernel/debug/dri/*/eDP-1"))
        if not dirs:
            sys.exit("amdgpu debugfs for eDP-1 not found")
        self.settings = os.path.join(dirs[0], "link_settings")
        aux = glob.glob("/sys/class/drm/card*-eDP-1/drm_dp_aux*")
        if len(aux) != 1:
            sys.exit(f"expected one eDP AUX device, found {aux}")
        self.aux = "/dev/" + os.path.basename(aux[0])

    def dpcd(self, address, length):
        fd = os.open(self.aux, os.O_RDONLY)
        try:
            return os.pread(fd, length, address)
        finally:
            os.close(fd)

    def link_text(self):
        with open(self.settings) as f:
            return f.read().strip()

    def snapshot(self, when, lanes):
        text = self.link_text()
        status = self.dpcd(0x202, 3)
        self.out(f"[{when}] link_settings: {' '.join(text.split())}")
        self.out(f"[{when}] DPCD 0x100 (rate, lanes) = {self.dpcd(0x100, 2).hex(' ')}; "
                 f"0x202-0x204 lane status = {status.hex(' ')} "
                 f"({'trained and aligned' if lanes_ok(status, lanes) else 'NOT trained/aligned'})")
        return current_link(text), status

    def request(self, lanes, rate):
        self.out(f"requesting {lanes} lanes x {'5.4' if rate == HBR2 else '2.7'} Gbps")
        with open(self.settings, "w") as f:
            f.write(f"{lanes} {rate:#x}\n")
        time.sleep(SETTLE_SECONDS)


def kernel_log():
    return subprocess.run(["dmesg"], capture_output=True, text=True).stdout.splitlines()


def ask_keep(seconds):
    print(f"\nIs the picture normal? Type keep + Enter within {seconds} s to stay at this speed "
          "(until the next reboot); anything else, or nothing, switches back.", flush=True)
    ready, _, _ = select.select([sys.stdin], [], [], seconds)
    return bool(ready) and sys.stdin.readline().strip().lower() == "keep"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", type=float, metavar="MINUTES",
                        help="if it trains, stay at 5.4 Gbps this long (1-60 min), checking lock and "
                             "error counters every 2 s, then switch back")
    parser.add_argument("--lanes", type=int, choices=(2, 4), default=2,
                        help="lanes to request (default 2: the lanes known to be wired)")
    args = parser.parse_args(argv)
    if args.watch is not None and not 1 <= args.watch <= 60:
        parser.error("--watch must be 1-60 minutes")
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    lines = []

    def out(text):
        print(text, flush=True)
        lines.append(text)

    test = Test(out)
    caps = test.dpcd(0x000, 3)
    out(f"decksight-hbr2-test {datetime.datetime.now().isoformat(timespec='seconds')} lanes {args.lanes}")
    out(f"advertised maximum (DPCD 0x001/0x002) = {caps[1:3].hex(' ')}")
    if caps[1] < HBR2 or (caps[2] & 0x1F) < args.lanes:
        sys.exit("The bridge doesn't advertise this speed yet (it does only after a sleep/wake). "
                 "Sleep and wake the Deck with the power button, then run this again.")
    before, _ = test.snapshot("before", 2)
    if before != (2, HBR):
        sys.exit(f"expected the normal 2 x 2.7 Gbps link first, found {before}; not touching it")
    log_before = len(kernel_log())

    test.request(args.lanes, HBR2)
    after, status = test.snapshot("at 5.4 Gbps", args.lanes)
    worked = after == (args.lanes, HBR2) and lanes_ok(status, args.lanes)
    out("RESULT: the link " + ("TRAINED at 5.4 Gbps" if worked else "did NOT train at 5.4 Gbps")
        + f" (driver reports {after})")
    if worked and args.watch:
        keep = False
        test.dpcd(0x210, 8)                       # the counts clear when read: start from zero
        end, total, unlocked, last = time.time() + args.watch * 60, [0] * args.lanes, 0, 0
        out(f"watching for {args.watch:g} min: play a video, use the Deck normally. Ctrl+C ends early "
            "(it still switches back)")
        try:
            while time.time() < end:
                time.sleep(2)
                status = test.dpcd(0x202, 3)
                errors = symbol_errors(test.dpcd(0x210, 8), args.lanes)
                total = [t + e for t, e in zip(total, errors)]
                if not lanes_ok(status, args.lanes):
                    unlocked += 1
                    out(f"  {time.strftime('%H:%M:%S')} LINK NOT LOCKED: lane status {status.hex(' ')}")
                if any(errors):
                    out(f"  {time.strftime('%H:%M:%S')} symbol errors per lane: {errors}")
                if time.time() - last >= 60:
                    last = time.time()
                    out(f"  {time.strftime('%H:%M:%S')} still {test.link_text().split('Verified')[0].strip()}; "
                        f"errors so far {total}, unlocked readings {unlocked}")
        except KeyboardInterrupt:
            out("stopped early")
        out(f"WATCH RESULT: symbol errors per lane {total}, readings with the link not locked: {unlocked}")
    else:
        keep = worked and ask_keep(KEEP_SECONDS)
    if not worked:
        time.sleep(3)
    if keep:
        out("kept at 5.4 Gbps until the next reboot. To go back sooner: "
            f"echo '2 0xa' | sudo tee {test.settings}")
    else:
        test.request(2, HBR)
        back, _ = test.snapshot("back", 2)
        out("switched back: " + ("OK, 2 x 2.7 Gbps" if back == (2, HBR) else
                                 f"driver reports {back}; if the screen is wrong, reboot"))
    new = kernel_log()[log_before:]
    relevant = [line for line in new if re.search(r"amdgpu|drm|link|dp|edp", line, re.I)]
    out(f"kernel messages during the test: {len(relevant)}")
    for line in relevant[-40:]:
        out("  " + line)

    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-hbr2-x{args.lanes}.txt")
    with open(path, "x") as f:
        f.write("\n".join(lines) + "\n")
    if os.environ.get("SUDO_UID"):
        for p in (folder, path):
            os.chown(p, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
    print(f"saved to {path}")
    return 0 if worked else 1


if __name__ == "__main__":
    sys.exit(main())
