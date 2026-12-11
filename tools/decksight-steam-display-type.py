#!/usr/bin/env python3
"""DIAGNOSTIC ONLY: show Steam a Steam Deck display identity.

NOT NEEDED for adaptive brightness (2026-12-11): with the panel's own identity
(type 0) adaptive brightness works once it is turned off and back on in Steam's
display settings. As an OLED (type 4) Steam also writes DPCD 0x320 over AUX
itself, assuming the OLED Deck's 600 nits (the bridge stops at 496).

  sudo python3 tools/decksight-steam-display-type.py status
  sudo python3 tools/decksight-steam-display-type.py try [--as oled|lcd]   # until reboot or undo
  sudo python3 tools/decksight-steam-display-type.py undo

Why: Steam (steamclient.so, client 1794536281, 2026-12-11) decides its display
type from /sys/class/drm/card0/card0-eDP-1/edid: vendor ANX product 0x7539 or VLV
0x3001/0x3002 = LCD, VLV 0x3003/0x3004 = OLED, anything else = 0 ("ERROR detecting
internal display type. Unidentified EDID"). The DeckSight EDID is DSO 0x5001, so
type 0. That was suspected when adaptive brightness never changed anything; it
turned out the setting was on but idle until toggled.

'try' bind-mounts a copy of the EDID with only the vendor and product changed (and
the checksum) over that one sysfs file. Only programs that read the file see it:
the kernel, KWin and gamescope read the EDID through DRM and still see DeckSight.
Nothing is written to the panel, the BIOS or the bridge. A reboot or 'undo' ends it.
Steam reads the file when Game Mode starts, so switch to Game Mode after 'try'.
"""
import argparse
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
STEAM_PATH = "/sys/class/drm/card0/card0-eDP-1/edid"      # the path steamclient.so opens
COPY = "/run/decksight/edid-for-steam.bin"
IDENTITIES = {"oled": ("VLV", 0x3003), "lcd": ("VLV", 0x3001)}
HEADER = bytes.fromhex("00ffffffffffff00")


def vendor_of(edid):
    m = edid[8] << 8 | edid[9]
    return "".join(chr(((m >> s) & 31) + 64) for s in (10, 5, 0))


def product_of(edid):
    return edid[10] | edid[11] << 8


def steam_type(edid):
    """What Steam makes of this EDID (the same checks as steamclient.so)."""
    if len(edid) < 128 or edid[:8] != HEADER:
        return 0
    vendor, product = vendor_of(edid), product_of(edid)
    if vendor == "ANX" and product == 0x7539:
        return 1
    if vendor == "VLV":
        return {0x3001: 1, 0x3002: 2, 0x3003: 4, 0x3004: 5}.get(product, 0)
    return 0


TYPE_NAMES = {0: "unknown (no adaptive brightness curve)", 1: "Steam Deck LCD", 2: "Steam Deck LCD",
              4: "Steam Deck OLED", 5: "Steam Deck OLED"}


def with_identity(edid, vendor, product):
    """The EDID with block 0's vendor and product replaced and its checksum fixed."""
    if len(edid) < 128 or edid[:8] != HEADER:
        raise ValueError("not an EDID")
    out = bytearray(edid)
    code = sum((ord(c) - 64) << s for c, s in zip(vendor, (10, 5, 0)))
    out[8], out[9] = code >> 8, code & 0xFF
    out[10], out[11] = product & 0xFF, product >> 8
    out[127] = -sum(out[:127]) & 0xFF
    return bytes(out)


def target():
    return os.path.realpath(STEAM_PATH)


def mounted(path, mountinfo="/proc/self/mountinfo"):
    """Is something mounted on path? (findmnt didn't see the sysfs bind mount, 2026-12-11.)
    Field 5 of mountinfo is the mount point, with spaces etc. escaped as \\ooo."""
    with open(mountinfo) as f:
        for line in f:
            point = line.split()[4]
            if re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), point) == path:
                return True
    return False


def describe(edid):
    t = steam_type(edid)
    return f"{vendor_of(edid)} {product_of(edid):#06x} -> Steam display type {t}: {TYPE_NAMES.get(t, '?')}"


def cmd_status(_):
    path = target()
    with open(path, "rb") as f:
        edid = f.read()
    print(f"{STEAM_PATH}\n  -> {path}")
    print(("  copy for Steam mounted: " if mounted(path) else "  the panel's own EDID: ") + describe(edid))
    return 0


def cmd_try(args):
    path = target()
    if mounted(path):
        sys.exit("already mounted: run 'undo' first")
    with open(path, "rb") as f:
        edid = f.read()
    vendor, product = IDENTITIES[args.as_]
    copy = with_identity(edid, vendor, product)
    os.makedirs(os.path.dirname(COPY), exist_ok=True)
    with open(COPY, "wb") as f:
        f.write(copy)
    subprocess.run(["mount", "--bind", "-o", "ro", COPY, path], check=True)
    print(f"Steam will now see: {describe(copy)}  (was {describe(edid)})")
    print("Until reboot or 'undo'. Next: switch to Game Mode, check Steam's log says the new display type:\n"
          "  grep 'display type' ~/.local/share/Steam/logs/systemmanager.txt | tail -1\n"
          "then run the adaptive brightness test.")
    return 0


def cmd_undo(_):
    path = target()
    if not mounted(path):
        print("nothing mounted")
        return 0
    subprocess.run(["umount", path], check=True)
    print("removed; Steam sees the panel's own EDID again from the next Game Mode start")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("status").set_defaults(func=cmd_status)
    t = sub.add_parser("try")
    t.add_argument("--as", dest="as_", choices=sorted(IDENTITIES), default="oled",
                   help="which Deck Steam should think this is (default oled: the panel is an OLED and the "
                        "bridge already speaks the OLED Deck's AUX brightness)")
    t.set_defaults(func=cmd_try)
    sub.add_parser("undo").set_defaults(func=cmd_undo)
    args = ap.parse_args()
    if args.command != "status" and os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
