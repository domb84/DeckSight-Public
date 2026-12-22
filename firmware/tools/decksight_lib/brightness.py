"""`decksight status`: what the bridge firmware is and whether native brightness,
the fast eDP link and the bridge's own panel start-up are working.

Read-only. Each DPCD register is read twice: over AUX (what the AMD driver
sees) and inside the bridge (through the EC mailbox), and the two must agree.

Registers (DPCD): 0x317 capabilities, 0x320-0x323 level in millinits,
0x324-0x325 transition time, 0x32E bit 0 = new level, 0x32F = panel enable,
0x332-0x33C the bridge's wake counters, 0x380 the firmware's name.
"""

import glob
import os

from . import version as decksight_version

SINK_CAP, LEVEL, CONTROL, ENABLE, WAKE = 0x317, 0x320, 0x32E, 0x32F, 0x332
OLED_BIT = 0x10
DPCD_PAGE = 0x13                    # bridge page for DPCD 0x300-0x3FF
FIX_BUILD = 0xFC                    # Fix v3.3
V33_BUILDS = (FIX_BUILD, 0xFD, 0xFE, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)   # Fix v3.3, E29, the withdrawn Fix v3.5, E32-E34, Fix v3.6, E35: same registers
RATES = {0x0A: "2.7", 0x14: "5.4"}


class BrightnessError(Exception):
    pass


def find_aux():
    """The internal panel's AUX device (never an external display's)."""
    found = glob.glob("/sys/class/drm/card*-eDP-1/drm_dp_aux*")
    if len(found) != 1:
        raise BrightnessError(f"expected one AUX device for eDP-1, found {found}")
    return "/dev/" + os.path.basename(found[0])


class Aux:
    def __init__(self, path):
        self.path = path
        self._fd = os.open(path, os.O_RDWR)

    def read(self, address, length):
        data = os.pread(self._fd, length, address)
        if len(data) != length:
            raise BrightnessError(f"short AUX read at {address:#x}")
        return data

    def write(self, address, data):
        if os.pwrite(self._fd, data, address) != len(data):
            raise BrightnessError(f"short AUX write at {address:#x}")

    def close(self):
        os.close(self._fd)


def bridge_bytes(mailbox, address, length):
    return bytes(mailbox.read8(DPCD_PAGE, (address & 0xFF) + i) for i in range(length))


def wake_note(a):
    """The wake counters at 0x332-0x33C (Fix v3.2 and later)."""
    # CMD_PKT_STATUS when the bridge released the EC's held packets: bits 0/2 =
    # command / payload FIFO empty (0x15 on the real chip: also read FIFO empty)
    release = "none yet"
    if a[9]:
        release = f"{a[10]:#04x} " + ("(FIFOs empty: the EC's packets were dropped)" if a[10] & 0x0F == 0x05
                                      else "(EC packets left queued)")
        if a[10] & 0x80:
            release += ", RELEASED EARLY by something else"
    return f"bridge start-ups {a[9]}, release {release}; wakes {a[2]}, EC start-ups {a[7]}"


SLEEPS = 0x330                    # DPCD 0x330: early sleeps sent since the bridge powered up; 0x331: the last try
SLEEP_RESULTS = {0x00: "none tried yet", 0x01: "sent", 0x81: "skipped: command mode (someone else busy)",
                 0x82: "skipped: DSI host in reset", 0x83: "skipped: no stable video",
                 0x84: "skipped: packet queue never emptied", 0x85: "skipped: queue stuck after display off"}


def sleep_note(a):
    """The early-sleep counters at 0x330-0x331 (Fix v3.3 and later; E42 retries a skip)."""
    return f"{a[0]} sent since the bridge powered up; last try {a[1]:#04x} = {SLEEP_RESULTS.get(a[1], 'unknown')}"


def status(aux, mailbox, out=print):
    """Print the status; True if AUX and the bridge agree on every register."""
    build, name = decksight_version.read_live(mailbox)
    out(f"bridge firmware: {decksight_version.describe(build, name)}")
    if build not in V33_BUILDS:
        out("  (not Fix v3.3 or later: install it with  sudo python3 firmware/tools/decksight.py install)")
        if build not in decksight_version.NATIVE_BRIGHTNESS_BUILDS:
            return True
    same = True

    def row(label, address, length, note=""):
        nonlocal same
        a, b = aux.read(address, length), bridge_bytes(mailbox, address, length)
        same &= a == b
        out(f"  {label:14}{address:#05x}  AUX {a.hex(' '):24} bridge {b.hex(' '):24}"
            f"{'same' if a == b else 'DIFFERENT'}{note(a) if callable(note) else note}")
        return a

    if name:
        seen = decksight_version.parse_name(aux.read(decksight_version.NAME_DPCD, decksight_version.NAME_SIZE))
        same &= seen == name
        out(f"  {'name':14}0x380  AUX {seen!r}  ({'same' if seen == name else 'DIFFERENT'})")
    row("capabilities", SINK_CAP, 1, lambda a: "  (OLED: the driver uses AUX brightness)" if a[0] & OLED_BIT
        else "  (not OLED: the driver doesn't use AUX brightness)")
    row("level", LEVEL, 4, lambda a: f"  = {int.from_bytes(a, 'little') / 1000:g} nits")
    row("new level", CONTROL, 1, lambda a: "  (waiting to be applied)" if a[0] & 1 else "")
    row("panel enable", ENABLE, 1)
    if build in V33_BUILDS:
        row("sleeps", SLEEPS, 2, lambda a: "  (" + sleep_note(a) + ")")
        row("wake counters", WAKE, 11, lambda a: "  (" + wake_note(a) + ")")
        caps, link = aux.read(0x001, 2), aux.read(0x100, 2)
        bridge = bytes(mailbox.read8(0x10, r) for r in (0x01, 0x02))
        same &= caps == bridge
        out(f"  {'link caps':14}0x001  AUX {caps.hex(' '):24} bridge {bridge.hex(' '):24}"
            f"{'same' if caps == bridge else 'DIFFERENT'}  (advertised {caps[1] & 0x1F} lanes x "
            f"{RATES.get(caps[0], hex(caps[0]))} Gbps; in use {link[1] & 0x1F} x {RATES.get(link[0], hex(link[0]))}; "
            f"put back {bridge_bytes(mailbox, 0x33D, 1)[0]} times)")
    for path in sorted(glob.glob("/sys/class/backlight/amdgpu_bl*")):
        values = []
        for item in ("brightness", "max_brightness"):
            with open(os.path.join(path, item)) as f:
                values.append(f"{item} {f.read().strip()}")
        out(f"  {os.path.basename(path)}: " + ", ".join(values) + "  (max_brightness: 496000 = r04 EDID, 520000 = E38, E40-E42, Fix v3.8, 488000 = E39)")
    return same
