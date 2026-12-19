"""`test abm-stats`: does the Deck's display engine measure how bright each frame is?

Van Gogh's display engine has an ABM block per pipe with a luma-statistics unit: the
sum of luma, the min and max, a count of near-white pixels and a histogram, measured in
hardware on every frame. amdgpu sets it up but never reads it. If it tracks the picture,
a small kernel patch could read it and tell the bridge to hold full-screen white under
the supply's limit while small highlights stay bright (BRIGHTNESS-INVESTIGATION.md).

By default this test only READS registers (debugfs amdgpu_regs, root). It shows black,
white, windows and grey on the console in turn, at the current brightness, and prints
what the block saw for each.

The kernel leaves ABM off for a panel with AUX brightness (it treats it as OLED), so the
statistics unit idles with a sample rate of 0. --enable writes the kernel's own start-up
values (dmub_abm_init) to the block's six statistics registers, runs the patterns, then
writes the old values back. Nothing else on the GPU is written, and nothing goes to the
bridge or the panel; a reboot also clears it.

  sudo python3 firmware/tools/decksight.py test abm-stats            # ABM0, reads only
  sudo python3 firmware/tools/decksight.py test abm-stats --enable   # switch the statistics on
  sudo python3 firmware/tools/decksight.py test abm-stats --block 1  # another pipe's block
"""

import argparse
import datetime
import glob
import json
import os
import select
import struct
import sys
import time

from . import brightness, brightness_power as bp, features, refresh as rs

SW, SH = features.SW, features.SH

# DCN 3.0.1 (dcn_3_0_1_offset.h): ABM0's DC_ABM1_CNTL is 0x0e83 in segment 3 (base 0x9000,
# vangogh_ip_offset.h); ABM1-3 follow every 0x41 dwords.
SEG3 = 0x9000
ABM0_CNTL = 0x0E83
ABM_STRIDE = 0x41
REGS = {                     # dword offsets from DC_ABM1_CNTL
    "CNTL": 0x00, "IPCSC_COEFF_SEL": 0x01, "READ_PROGRESS": 0x0B, "HG_MISC_CTRL": 0x0C, "LS_SUM_OF_LUMA": 0x0D,
    "LS_MIN_MAX_LUMA": 0x0E, "LS_FILTERED_MIN_MAX": 0x0F, "LS_PIXEL_COUNT": 0x10,
    "LS_MIN_MAX_THRES": 0x11, "LS_MIN_PIXEL_COUNT": 0x12, "LS_MAX_PIXEL_COUNT": 0x13,
    "HG_SAMPLE_RATE": 0x14, "LS_SAMPLE_RATE": 0x15}
HG_RESULT_1 = 0x1B           # HG_RESULT_1 .. HG_RESULT_24
HG_BINS = 24

# --enable: dmub_abm_init's writes to the statistics registers, in its order (dmub_abm_lcd.c).
# Sample rate: bit 0 count enable, bit 1 reset the frame counter, frame count 0 = every frame.
ENABLE_WRITES = (
    ("HG_SAMPLE_RATE", 0x3), ("HG_SAMPLE_RATE", 0x1),
    ("LS_SAMPLE_RATE", 0x3), ("LS_SAMPLE_RATE", 0x1),
    ("HG_MISC_CTRL", 0x1 << 8),                          # HG_VMAX_SEL 1, 16 bins, bit width 0
    ("IPCSC_COEFF_SEL", 2 << 16 | 4 << 8 | 2),           # luma = R 2, G 4, B 2
    ("LS_MIN_MAX_THRES", 1000 << 16),                    # near-white = luma >= 1000 of 1023
    ("READ_PROGRESS", 1 << 16 | 1 << 24 | 1 << 31))      # clear the missed-frame flags
RESTORE = ("HG_SAMPLE_RATE", "LS_SAMPLE_RATE", "HG_MISC_CTRL", "IPCSC_COEFF_SEL", "LS_MIN_MAX_THRES")

HOLD_SECONDS = 3.0
SAMPLES = 10


def find_regs():
    """The amdgpu debugfs register file."""
    for path in sorted(glob.glob("/sys/kernel/debug/dri/*/amdgpu_regs")):
        try:
            with open(os.path.join(os.path.dirname(path), "name")) as f:
                if "amdgpu" in f.read():
                    return path
        except OSError:
            continue
    raise OSError("no /sys/kernel/debug/dri/*/amdgpu_regs (is debugfs mounted?)")


class Regs:
    def __init__(self, path, block, write=False):
        self.fd = os.open(path, os.O_RDWR if write else os.O_RDONLY)
        self.base = SEG3 + ABM0_CNTL + ABM_STRIDE * block
        self.saved = None

    def read(self, dword):
        data = os.pread(self.fd, 4, dword * 4)
        if len(data) != 4:
            raise OSError(f"short read at dword {dword:#x}")
        return struct.unpack("<I", data)[0]

    def write(self, name, value):
        if os.pwrite(self.fd, struct.pack("<I", value), (self.base + REGS[name]) * 4) != 4:
            raise OSError(f"short write to {name}")

    def enable(self):
        """Switch the statistics on with the kernel's start-up values; returns what reads back."""
        if self.saved is None:              # a second call (after a sleep) keeps the first values
            self.saved = {name: self.read(self.base + REGS[name]) for name in RESTORE}
        for name, value in ENABLE_WRITES:
            self.write(name, value)
        return {name: self.read(self.base + REGS[name]) for name in RESTORE}

    def restore(self):
        if self.saved:
            for name in reversed(RESTORE):
                self.write(name, self.saved[name])
            self.saved = None

    def snapshot(self):
        raw = {name: self.read(self.base + off) for name, off in REGS.items()}
        raw["HG"] = [self.read(self.base + HG_RESULT_1 + i) for i in range(HG_BINS)]
        return raw

    def close(self):
        os.close(self.fd)


def bins(words):
    """The 24 result registers hold 32 packed 24-bit counts, dark to bright (checked 2026-12-19)."""
    packed = sum(word << 32 * i for i, word in enumerate(words))
    return [packed >> 24 * i & 0xFFFFFF for i in range(32)]


def decode(raw):
    count = raw["LS_PIXEL_COUNT"] & 0xFFFFFF
    total = (raw["LS_PIXEL_COUNT"] >> 24) << 32 | raw["LS_SUM_OF_LUMA"]
    return {"en": raw["CNTL"] & 1, "bypass": raw["CNTL"] >> 4 & 1,
            "count": count, "mean": total / count if count else None,
            "min": raw["LS_MIN_MAX_LUMA"] & 0x3FF, "max": raw["LS_MIN_MAX_LUMA"] >> 16 & 0x3FF,
            "near_white": raw["LS_MAX_PIXEL_COUNT"] & 0xFFFFFF, "hg": bins(raw["HG"])}


def window(percent):
    side = (percent / 100) ** 0.5
    w, h = round(SW * side), round(SH * side)
    return {"background": (0, 0, 0), "items": [("rect", (SW - w) // 2, (SH - h) // 2, w, h, (255, 255, 255))]}


PATTERNS = (("black", {"background": (0, 0, 0), "items": []}),
            ("white", {"background": (255, 255, 255), "items": []}),
            ("window 33%", window(33)),
            ("window 10%", window(10)),
            ("grey 128", {"background": (128, 128, 128), "items": []}),
            ("half white (left)", {"background": (0, 0, 0), "items": [("rect", 0, 0, SW // 2, SH, (255, 255, 255))]}),
            ("black again", {"background": (0, 0, 0), "items": []}))


def run(a, mc, display, inputs, regs, log):
    from .brightness_steps import read_keys
    for name, pattern in PATTERNS:
        display.show(pattern)
        shown = time.time()
        samples = []
        while time.time() - shown < HOLD_SECONDS:
            if mc.active_vt() != a.vt:
                raise rs.Quit()
            ready, _, _ = select.select(inputs.watch(), [], [], 0.05)
            if "quit" in read_keys(mc, inputs, ready):
                raise rs.Quit()
            if time.time() - shown >= HOLD_SECONDS / 2 and len(samples) < SAMPLES:
                samples.append(regs.snapshot())
                time.sleep(HOLD_SECONDS / 2 / SAMPLES)
        log.append({"pattern": name, "samples": samples})


def summarise(log, block, enabled=None):
    lines = [f"ABM{block} luma statistics (mean/min/max on a 0-1023 scale; near-white = pixels >= threshold)",
             f"{'pattern':<20}{'EN':>3}{'BYP':>4}{'pixels':>10}{'mean':>8}{'min':>6}{'max':>6}{'near-white':>12}"
             f"{'changing':>10}"]
    for entry in log:
        if not entry["samples"]:
            continue
        d = [decode(s) for s in entry["samples"]]
        last = d[-1]
        mean = f"{last['mean']:.1f}" if last["mean"] is not None else "-"
        changing = "yes" if len({(x["count"], x["mean"], x["near_white"]) for x in d}) > 1 else "no"
        lines.append(f"{entry['pattern']:<20}{last['en']:>3}{last['bypass']:>4}{last['count']:>10}{mean:>8}"
                     f"{last['min']:>6}{last['max']:>6}{last['near_white']:>12}{changing:>10}")
    for entry in log:
        if entry["samples"] and entry["pattern"] in ("black", "white", "window 33%"):
            lines.append(f"histogram, {entry['pattern']}: " + " ".join(str(v) for v in decode(entry["samples"][-1])["hg"]))
    raw = log[0]["samples"][-1] if log and log[0]["samples"] else None
    if raw:
        lines.append("raw control registers: " + "  ".join(f"{k} {raw[k]:#010x}" for k in REGS))
    if enabled is not None:
        lines.append("after --enable the registers read back: "
                     + "  ".join(f"{k} {v:#010x}" for k, v in enabled.items()))
    means = {e["pattern"]: decode(e["samples"][-1])["mean"] for e in log if e["samples"]}
    counted = any(decode(e["samples"][-1])["count"] for e in log if e["samples"])
    if means.get("black") is not None and means.get("white") is not None and means["white"] > means["black"] + 100:
        lines.append("RESULT: the statistics follow the picture. The lead holds.")
    elif enabled is not None and not (enabled["HG_SAMPLE_RATE"] & 1 and enabled["LS_SAMPLE_RATE"] & 1):
        lines.append("RESULT: the sample-rate registers don't keep what was written (power-gated or "
                     "owned by the display firmware). The lead is closed for a kernel-only fix.")
    elif enabled is not None and not counted:
        lines.append("RESULT: sampling is on but nothing is counted: this block isn't on the eDP pipe. "
                     "Try --enable --block 1 (then 2, 3).")
    elif not counted:
        lines.append("RESULT: pixel count 0 everywhere: the statistics unit is off (the kernel leaves ABM "
                     "off for this panel). Run again with --enable.")
    else:
        lines.append("RESULT: pixels are counted but the statistics don't follow the picture.")
    return lines


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test abm-stats", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--block", type=int, default=0, choices=range(4), help="ABM block 0-3 (default 0)")
    ap.add_argument("--enable", action="store_true",
                    help="write the kernel's start-up values to the six statistics registers for the test, "
                         "then write the old values back")
    ap.add_argument("--flip-text", action="store_true", help="turn the text 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-abm-stats",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    regs = Regs(find_regs(), a.block, write=a.enable)
    print(f"ABM{a.block}: registers at dword {regs.base:#06x}; first read: {decode(regs.snapshot())}")
    enabled = None
    aux = brightness.Aux(brightness.find_aux())
    log = []
    try:
        if a.enable:
            enabled = regs.enable()
            print("statistics switched on; read back: " + "  ".join(f"{k} {v:#010x}" for k, v in enabled.items()))
            time.sleep(0.1)
            print(f"one read after 100 ms: {decode(regs.snapshot())}")
        _, stopped = bp.console_phase(
            a, mc, aux, features.Backlight(), repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, regs, log),
            title="DeckSight ABM statistics (" + ("statistics on" if a.enable else "reads only") + "; B stops)")
    finally:
        try:
            if regs.saved:
                regs.restore()
                print("statistics registers put back: " + "  ".join(
                    f"{k} {regs.read(regs.base + REGS[k]):#010x}" for k in RESTORE))
        finally:
            aux.close()
            regs.close()
    meta = {"started": datetime.datetime.now().isoformat(timespec="seconds"), "block": a.block,
            "enable": a.enable, "enabled_readback": enabled, "stopped": stopped}
    folder, log_path, summary_path = rs.output_paths("-abm-stats")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    lines = summarise(log, a.block, enabled) + ([f"stopped: {stopped}"] if stopped else [])
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 0
