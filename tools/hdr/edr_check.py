#!/usr/bin/env python3
"""Check whether KDE's EDR starts for a real HDR (PQ) video. No sudo.

  python3 tools/hdr/edr_check.py [--brightness 40] [--full]

Turns automatic brightness off, sets the brightness, plays the highlights clip
in ffplay (its Vulkan renderer tells KWin the video is PQ) and records the
screen's brightness value. When EDR starts, KWin raises that value. Your
brightness settings are put back at the end, even after Ctrl+C.

At 40% or lower, 203 nits (the 4th of 8 patches) should match white and the
patches to its right should be brighter. Keep another window with a white background visible while it runs, and watch
whether its brightness changes.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hdr_test  # noqa: E402

FOLDER = os.path.expanduser("~/Downloads/decksight-hdr-test")
# clip and its peak nits. KWin only raises the screen as far as the peak needs
# (peak / 203), so the 400-nit clip asks for less than the full boost.
EXACT, FULL = ("exact.mp4", 400), ("levels.mp4", 1000)
REFERENCE = 203
BACKLIGHT = "/sys/class/backlight/amdgpu_bl0/"
BEFORE, PLAY, AFTER, STEP = 3.0, 12.0, 8.0, 0.25
RISE = 1.10                         # more than a 10% rise counts as EDR starting


def expected_peak(slider, maximum, peak_nits=1000):
    """The value KWin 6.7.3 should ramp to for a clip with this peak."""
    headroom = min(1.04 / (0.04 + slider), 3.0, peak_nits / REFERENCE)
    return round(min((0.04 + slider) * headroom - 0.04, 1.0) * maximum), headroom


def verdict(samples):
    """samples: (phase, value) pairs. Returns (started, came back down, text)."""
    def values(phase):
        return [v for p, v in samples if p == phase]
    if not all(values(p) for p in ("before", "playing", "after")):
        return False, False, "Not enough readings: the test didn't finish."
    baseline, highest, final = max(values("before")), max(values("playing")), values("after")[-1]
    started = highest > baseline * RISE
    returned = final <= baseline * 1.02
    text = f"before {baseline}, highest while playing {highest} ({highest / max(baseline, 1):.2f}x), at the end {final}\n"
    if not started:
        text += "EDR DID NOT START: the brightness value didn't rise."
    elif returned:
        text += "EDR STARTED, then stopped after the video."
    else:
        text += "EDR STARTED, but the value hasn't come back down yet."
    return started, returned, text


class System:
    def __init__(self, clip=EXACT):
        self.kde = hdr_test.Kde()
        self.clip, self.peak_nits = os.path.join(FOLDER, clip[0]), clip[1]

    def brightness(self):
        with open(BACKLIGHT + "brightness") as f:
            return int(f.read())

    def maximum(self):
        with open(BACKLIGHT + "max_brightness") as f:
            return int(f.read())

    def night_light(self):
        result = subprocess.run(["busctl", "--user", "get-property", "org.kde.KWin", "/org/kde/KWin/NightLight",
                                 "org.kde.KWin.NightLight", "running"], capture_output=True, text=True)
        return result.stdout.strip() == "b true"

    def play(self):
        self.log = open("/tmp/decksight-edr-ffplay.log", "w")
        return subprocess.Popen(
            ["ffplay", "-hide_banner", "-loglevel", "verbose", "-nostats", "-an", "-loop", "0",
             "-enable_vulkan", "-x", "1000", "-y", "250", "-window_title", "DeckSight EDR check", self.clip],
            env={**os.environ, "SDL_VIDEODRIVER": "wayland"},
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)

    def sleep(self, seconds):
        time.sleep(seconds)


def slider(text):
    match = re.search(r"Brightness control: supported, set to (\d+)%", hdr_test.panel_section(text))
    if not match:
        raise hdr_test.HdrError("KDE doesn't report a brightness slider for this panel")
    return int(match.group(1))


def run(system, percent, out=print):
    kde = system.kde
    text = hdr_test.panel_section(kde.describe())
    if hdr_test.hdr_state(kde) != "incapable":
        raise hdr_test.HdrError('EDR is only available while HDR is "incapable": undo the HDR test and restart first')
    if not re.search(r"Allow EDR:\s*always", text):
        raise hdr_test.HdrError("EDR is turned off in KDE")
    automatic, original = hdr_test.saved(kde)["automaticBrightness"], slider(text)
    if system.night_light():
        out("Night Light is ON. EDR can still start, but the colours will look warm.")
    samples, player = [], None

    def record(phase, seconds):
        for _ in range(round(seconds / STEP)):
            if phase == "playing" and player.poll() is not None:
                raise hdr_test.HdrError(f"ffplay stopped early (exit code {player.returncode}); "
                                        "see /tmp/decksight-edr-ffplay.log")
            samples.append((phase, system.brightness()))
            system.sleep(STEP)

    try:
        kde.change("autoBrightness.disable", f"brightness.{percent}")
        system.sleep(2)
        peak, headroom = expected_peak(percent / 100, system.maximum(), system.peak_nits)
        out(f"Slider {percent}%, {system.peak_nits}-nit video. If EDR starts, the value should rise to about {peak} ({headroom:.2f}x).")
        record("before", BEFORE)
        out("Playing: compare the patches with a white window, and watch that window's brightness.")
        player = system.play()
        record("playing", PLAY)
        player.terminate()
        player.wait(timeout=5)
        out("Stopped. Waiting for the brightness to settle.")
        record("after", AFTER)
    finally:
        try:
            if player and player.poll() is None:
                player.kill()
        finally:
            kde.change(f"brightness.{original}", f"autoBrightness.{'enable' if automatic else 'disable'}")
            out(f"Restored: brightness {original}%, automatic brightness {'on' if automatic else 'off'}.")
    for phase in ("before", "playing", "after"):
        out(f"{phase:8}" + " ".join(str(v) for p, v in samples if p == phase))
    result = verdict(samples)
    out(result[2])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--brightness", type=int, default=40, help="slider position, 10-80 (default 40)")
    parser.add_argument("--full", action="store_true",
                        help="use the 1000-nit clip, for KDE's full boost: only judge whether white stays "
                             "steady (KDE compresses the patches, so 203 nits looks darker than white)")
    args = parser.parse_args()
    if os.geteuid() == 0:
        sys.exit("Run this WITHOUT sudo.")
    system = System(FULL if args.full else EXACT)
    if not 10 <= args.brightness <= 80:
        parser.error("--brightness must be 10-80 (there is no headroom near 100%)")
    if not os.path.exists(system.clip):
        sys.exit(f"{system.clip} is missing: run python3 tools/hdr/make_test_media.py")

    def interrupted(*_):
        raise KeyboardInterrupt
    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, interrupted)
    try:
        run(system, args.brightness)
    except (hdr_test.HdrError, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"error: {error}")
    except KeyboardInterrupt:
        sys.exit("\ninterrupted")
    print("\nffplay's renderer messages:")
    with open("/tmp/decksight-edr-ffplay.log", errors="replace") as f:
        wanted = re.compile(r"vulkan|placebo|surface|swapchain|color ?space|st2084|hdr|bt\.?2020|error|fail", re.I)
        print("".join([line for line in f if wanted.search(line)][-25:]) or "(none)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
