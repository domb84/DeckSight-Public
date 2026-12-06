#!/usr/bin/env python3
"""Full-screen white for measuring the panel's brightness with a phone light meter.

  python3 tools/display/decksight-white.py [--brightness 100]

Desktop Mode, WITHOUT sudo. Turns automatic brightness off, sets the slider,
and shows full-screen white until you press Esc or q. Your brightness settings
stay as they are until you press Enter afterwards, so you can read the panel's
brightness value first, then they are put back (also after Ctrl+C).

Reading a phone meter at ISO 100: nits ~= 0.125 x 2^EV.
  EV 11.0 = 256, 11.4 = 340, 12.0 = 512, 12.6 = 800, 13.0 = 1024 nits.
"""
import argparse
import os
import re
import signal
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hdr"))
import hdr_test  # noqa: E402

BACKLIGHT = "/sys/class/backlight/amdgpu_bl0/"
SIZE = "1080x1920"


def slider(text):
    match = re.search(r"Brightness control: supported, set to (\d+)%", text)
    if not match:
        raise hdr_test.HdrError("KDE doesn't report a brightness slider for the panel")
    return int(match.group(1))


def backlight():
    try:
        values = []
        for name in ("brightness", "actual_brightness", "max_brightness"):
            with open(BACKLIGHT + name) as f:
                values.append(f.read().strip())
        return "backlight {} (actual {}) of {}".format(*values)
    except OSError:
        return "backlight value unavailable"


def night_light():
    result = subprocess.run(["busctl", "--user", "get-property", "org.kde.KWin", "/org/kde/KWin/NightLight",
                             "org.kde.KWin.NightLight", "running"], capture_output=True, text=True)
    return result.stdout.strip() == "b true"


def show_white(level):
    colour = f"0x{level:02X}{level:02X}{level:02X}"
    return subprocess.run(
        ["ffplay", "-hide_banner", "-loglevel", "error", "-nostats", "-an", "-fs",
         "-window_title", "DeckSight white", "-f", "lavfi", "-i", f"color=c={colour}:s={SIZE}:r=10"],
        env={**os.environ, "SDL_VIDEODRIVER": "wayland"}, stdin=subprocess.DEVNULL).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--brightness", type=int, default=100, help="slider position, 1-100 (default 100)")
    parser.add_argument("--level", type=int, default=255, help="grey level 0-255 (default 255 = white)")
    args = parser.parse_args()
    if os.geteuid() == 0:
        sys.exit("Run this WITHOUT sudo.")
    if not 1 <= args.brightness <= 100:
        parser.error("--brightness must be 1-100")
    if not 0 <= args.level <= 255:
        parser.error("--level must be 0-255")

    def interrupted(*_):
        raise KeyboardInterrupt
    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, interrupted)

    kde = hdr_test.Kde()
    try:
        text = hdr_test.panel_section(kde.describe())
        if hdr_test.hdr_state(kde) == "enabled":
            print("Note: HDR is ON, so KDE scales white itself. Measure with HDR off for the panel's own value.")
        automatic, original = hdr_test.saved(kde)["automaticBrightness"], slider(text)
    except hdr_test.HdrError as error:
        sys.exit(f"error: {error}")
    if night_light():
        print("Night Light is ON: turn it off first, it changes white.")

    try:
        kde.change("autoBrightness.disable", f"brightness.{args.brightness}")
        print(f"Slider {args.brightness}%, automatic brightness off, {backlight()}.")
        print("Showing white. Measure from a few cm away, 3 readings. Esc or q to close.")
        code = show_white(args.level)
        if code:
            print(f"ffplay exited with code {code}.")
        print(f"Still at slider {args.brightness}%: {backlight()}.")
        print("Now, in another terminal (read-only):  sudo python3 tools/decksight-brightness.py status")
        input("Press Enter to put your brightness settings back. ")
    except KeyboardInterrupt:
        print()
    except hdr_test.HdrError as error:
        print(f"error: {error}")
    finally:
        try:
            kde.change(f"brightness.{original}", f"autoBrightness.{'enable' if automatic else 'disable'}")
            print(f"Restored: slider {original}%, automatic brightness {'on' if automatic else 'off'}.")
        except hdr_test.HdrError as error:
            print(f"Could not restore ({error}): set the slider back to {original}% by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
