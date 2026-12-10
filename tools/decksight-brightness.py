#!/usr/bin/env python3
"""Check and test native brightness (the AMD driver's AUX backlight registers).

  status       read-only: what the registers hold, over AUX and inside the bridge
  zones        read-only: which DPCD blocks the bridge lets the host write
  unlock       temporarily open DPCD 0x300-0x33F (Valve's zones 2 and 3) so
               regtest can run on Fix v1. Undone by a full power-off
  regtest      check the registers hold values (writes test values, restores
               them; never asks the bridge to change the panel)
  set PERCENT  send one level by hand, exactly as the driver would. Only with
               the test firmware (0xE1), which doesn't tell the driver about it
  watch        read-only: record changes in the panel restart, panel link and
               driver signals to ~/decksight-bridge/watch-*.log. Start it with
               systemd-run so it keeps going across a Game/Desktop switch
  order A|B    E6 test firmware only: how the panel is woken after an early
               sleep (A: no link reset, B: link reset as video starts).
               Back to A at the next power-off
  off / on     stop or allow brightness commands until the next power-off
               ("on" also clears fix-off; "off" leaves the panel restart on)

Run as root with the old service stopped (both would set the panel brightness):
  sudo systemctl disable --now decksight-brightnessctrl

Registers (DPCD): 0x317 capabilities, 0x320-0x323 level in millinits,
0x324-0x325 transition time, 0x32E bit 0 = new level, 0x32F = panel enable.
Levels are the driver's nominal scale; real light output has not been measured.
"""

import argparse
import glob
import importlib.util
import os
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))

SINK_CAP, LEVEL, CONTROL, ENABLE = 0x317, 0x320, 0x32E, 0x32F
OLED_BIT = 0x10
DPCD_PAGE = 0x13                    # bridge page for DPCD 0x300-0x3FF
MIN_MILLINITS, MAX_MILLINITS = 1000, 496_000
MANUAL_BUILD, NATIVE_BUILDS = 0xE1, (0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF8, 0xF9, 0xFA)
WAKE_BUILD, PROPER_BUILD, VALVE_BUILD, ONLY_BUILD, START_BUILD, WAKE_ORDER = 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0x332
V32_BUILDS = (0xF9, 0xFA)            # Fix v3.2 (E25); 0xFA = E26, the same with the panel's dimming off
HBR2_BUILD, READS_BUILD, PROBE_BUILDS = 0xEB, 0xF8, (0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6)   # E9 + eDP link advertised as 2 x 5.4 Gbps; E12-E22 = that + probe      # E6: 0x332 order (0 A, 1 B), 0x333 asleep, 0x334-0x336 counters
# Floating DPCD zones, bridge page 0x31: (low, high) registers for zones 0-3.
# Each value is DPCD address >> 5 (a 32-byte block). Only zones 2 and 3 are
# ever written, with the values Valve's Galileo firmware writes there.
ZONE_PAGE = 0x31
ZONE_REGISTERS = ((0x80, 0x84), (0x88, 0x8C), (0x90, 0x94), (0x98, 0x9C))
STOCK_ZONES = (0x29, 0x08)          # zones 0 and 1, in both firmwares
BRIGHTNESS_ZONES = (0x18, 0x19)     # zones 2 and 3: DPCD 0x300-0x33F
SLEEP_RESULTS = {0x00: "none yet", 0x01: "sent", 0x81: "skipped: command mode",
                 0x82: "skipped: host in reset", 0x83: "skipped: no stable video",
                 0x84: "skipped: queue busy", 0x85: "stopped after display off"}
BL_OFF = 0xD2                       # same register as fix-off (0xD1)
# Only registers the AMD driver itself uses. 0x32E is tested with bit 0 clear,
# because bit 0 asks the bridge to apply the level.
REGTEST = ((LEVEL, bytes.fromhex("a55a3c01c312")), (CONTROL, b"\x02"),
           (SINK_CAP, b"\x02"), (ENABLE, b"\x01"))


class BrightnessError(Exception):
    pass


def load_flash_tool():
    spec = importlib.util.spec_from_file_location(
        "bridge_flash", os.path.join(HERE, "decksight-bridge-flash.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def millinits(percent):
    if not 1 <= percent <= 100:
        raise BrightnessError("PERCENT must be between 1 and 100")
    return MIN_MILLINITS + round((MAX_MILLINITS - MIN_MILLINITS) * percent / 100)


def set_order(aux, mailbox, order, out=print):
    build = mailbox.read8(0x01, 0x99)
    if build != WAKE_BUILD:
        raise BrightnessError(f"order needs the E6 test firmware (build {build:#04x})")
    value = b"\x00" if order == "A" else b"\x01"
    aux.write(WAKE_ORDER, value)
    ok = aux.read(WAKE_ORDER, 1) == value == bridge_bytes(mailbox, WAKE_ORDER, 1)
    out(f"wake order {order}" + ("" if ok else ": the value didn't stick. Run unlock, then try again."))
    return ok


def status(aux, mailbox, out=print):
    out(f"bridge firmware build byte = {mailbox.read8(0x01, 0x99):#04x}"
        "  (0xde Fix v1, 0xe1 brightness test, 0xe2 native brightness, 0xe3 Fix v2, 0xe4 2.2-curve test, 0xe5 early sleep test, 0xe6 wake order test, 0xe7 proper wake test, 0xe8 Valve design test, 0xe9 Valve-only (reference), 0xea bridge start-up test, 0xeb E9 + 5.4 Gbps link (Fix v3), 0xec/0xed Fix v3 + panel probe E12/E13, 0xef E15 upscaler test, 0xf0 E16 DSC test (drops the link), 0xf1 E17 DSC test, 0xf2 E18 DSC test, 0xf3 E19 DSC test, 0xf4 E20 DSC test (burst), 0xf5 E21 DSC + colour-bar test, 0xf6 E22 DSC timing test, 0xf8 Fix v3.1, 0xf9 Fix v3.2: v3.1 + bridge start-up, 0xfa E26 = v3.2 with the panel's dimming off)")
    out(f"switch 0x01:0xB9 = {mailbox.read8(0x01, 0xB9):#04x}  (0x00 all on, 0xd1 fix off, 0xd2 brightness off)")
    out(f"AUX device {aux.path}")
    same = True
    wake_bytes = 11 if mailbox.read8(0x01, 0x99) in (START_BUILD, *V32_BUILDS) else 8    # E10 adds 0x33A-0x33C
    for name, address, length in (("capabilities", SINK_CAP, 1), ("level", LEVEL, 4),
                                  ("transition", LEVEL + 4, 2), ("read-back", 0x326, 8),
                                  ("control", CONTROL, 1), ("panel enable", ENABLE, 1),
                                  ("early sleep", 0x330, 2), ("wake test", WAKE_ORDER, wake_bytes)):
        a, b = aux.read(address, length), bridge_bytes(mailbox, address, length)
        same &= a == b
        note = f"  = {int.from_bytes(a, 'little') / 1000:g} nits" if address == LEVEL else ""
        note += (f"  ({a[0]} sent; last: {SLEEP_RESULTS.get(a[1], hex(a[1]))})"
                 if address == 0x330 and mailbox.read8(0x01, 0x99) in (0xE5, WAKE_BUILD, PROPER_BUILD, VALVE_BUILD, ONLY_BUILD, START_BUILD, HBR2_BUILD, READS_BUILD, *V32_BUILDS, *PROBE_BUILDS) else "")
        build = mailbox.read8(0x01, 0x99)
        note += (f"  (order {'AB'[a[0]] if a[0] < 2 else hex(a[0])}, asleep {a[1]}; wakes A {a[2]}, B {a[3]}; full restarts {a[4]})"
                 if address == WAKE_ORDER and build == WAKE_BUILD else "")
        note += (f"  (asleep {a[1]}; wakes {a[3]}; full restarts {a[4]}; safety-net wakes {a[5]})"
                 if address == WAKE_ORDER and build == PROPER_BUILD else "")
        note += (f"  (asleep {a[1]}; wakes {a[2]}; full restarts {a[4]}; safety-net wakes {a[5]}; light resets {a[6]})"
                 if address == WAKE_ORDER and build == VALVE_BUILD else "")
        note += (f"  (asleep {a[1]}; wakes {a[2]}; EC start-ups {a[7]}; restarts not sent {a[4]}; "
                 f"safety-net wakes {a[5]}; light resets {a[6]})"
                 if address == WAKE_ORDER and build in (ONLY_BUILD, HBR2_BUILD, *PROBE_BUILDS) else "")
        if address == WAKE_ORDER and build in (START_BUILD, *V32_BUILDS):
            hold = {0: "none", 1: "armed, never used", 2: "HOLDING"}.get(a[8], hex(a[8]))
            # CMD_PKT_STATUS: bit 0 command FIFO empty, bit 2 write-payload FIFO empty (bits 1/3 = full);
            # bit 4 = read FIFO empty, set on the real chip (0x15 on the Deck, 2026-12-07), not in the emulator
            release = (f"{a[10]:#04x}" + (" (FIFOs empty: the EC's packets were dropped)" if a[10] & 0x0F == 0x05
                                          else " (EC packets left queued)")
                       + (", RELEASED EARLY by something else" if a[10] & 0x80 else "")) if a[9] else "none yet"
            note += (f"  (EC start-ups {a[7]}; bridge start-ups {a[9]}; hold {hold}; release {release}; "
                     f"asleep {a[1]}; wakes {a[2]}; restarts not sent {a[4]}; safety-net wakes {a[5]}; "
                     f"light resets {a[6]})")
        note += "  (OLED: the driver uses AUX brightness)" if address == SINK_CAP and a[0] & OLED_BIT else ""
        out(f"  {name:13}{address:#05x}  AUX {a.hex(' '):24} bridge {b.hex(' '):24}"
            f"{'same' if a == b else 'DIFFERENT'}{note}")
    if mailbox.read8(0x01, 0x99) in (HBR2_BUILD, READS_BUILD, *V32_BUILDS, *PROBE_BUILDS):
        a, b = aux.read(0x001, 2), bytes(mailbox.read8(0x10, r) for r in (0x01, 0x02))
        link = aux.read(0x100, 2)
        same &= a == b
        rates = {0x0A: "2.7", 0x14: "5.4"}
        out(f"  link caps    0x001  AUX {a.hex(' '):24} bridge {b.hex(' '):24}{'same' if a == b else 'DIFFERENT'}"
            f"  (advertised {a[1] & 0x1F} lanes x {rates.get(a[0], hex(a[0]))} Gbps; in use {link[1] & 0x1F} x "
            f"{rates.get(link[0], hex(link[0]))}; put back {bridge_bytes(mailbox, 0x33D, 1)[0]} times)")
    if mailbox.read8(0x01, 0x99) in (READS_BUILD, *V32_BUILDS, *PROBE_BUILDS):
        a, b = aux.read(0x33E, 2), bridge_bytes(mailbox, 0x33E, 2)
        same &= a == b
        out(f"  panel probe  0x33e  AUX {a.hex(' '):24} bridge {b.hex(' '):24}{'same' if a == b else 'DIFFERENT'}"
            f"  (request {a[0]:#04x}; reads {'done' if a[1] & 1 else 'not done'}, DSC output "
            f"{'ON' if a[1] & 2 else 'off'}; see decksight-panel-probe.py)")
    for path in sorted(glob.glob("/sys/class/backlight/amdgpu_bl*")):
        values = []
        for name in ("brightness", "max_brightness", "scale"):
            with open(os.path.join(path, name)) as f:
                values.append(f"{name} {f.read().strip()}")
        out(f"  {os.path.basename(path)}: " + ", ".join(values))
    return same


def zones(mailbox, out=print):
    values = []
    for number, (low, high) in enumerate(ZONE_REGISTERS):
        value = mailbox.read8(ZONE_PAGE, low) | mailbox.read8(ZONE_PAGE, high) << 8
        values.append(value)
        out(f"  zone {number}: {value:#06x}  (DPCD {value << 5:#05x}-{(value << 5) + 31:#05x}, "
            "if the block size is right)")
    return values


def unlock(mailbox, out=print):
    """Write zones 2 and 3 only, and only if zones 0 and 1 prove the layout."""
    before = zones(mailbox, out)
    if tuple(before[:2]) != STOCK_ZONES:
        raise BrightnessError("zones 0 and 1 are not 0x29 and 0x08, so this chip's registers may be "
                              "laid out differently: nothing written")
    if tuple(before[2:]) == BRIGHTNESS_ZONES:
        out("Zones 2 and 3 are already set: nothing written.")
        return True
    for (low, high), value in zip(ZONE_REGISTERS[2:], BRIGHTNESS_ZONES):
        mailbox.write8(ZONE_PAGE, low, value)
        mailbox.write8(ZONE_PAGE, high, 0)
    out("after:")
    ok = tuple(zones(mailbox, out)) == STOCK_ZONES + BRIGHTNESS_ZONES
    out("Zones set until the next full power-off. Check the picture, then run regtest." if ok else
        "The zones did NOT hold these values. Stop here, power the Deck off fully, and share this output.")
    return ok


def check_register(aux, mailbox, address, pattern, out):
    saved = aux.read(address, len(pattern))
    problem, a, b = None, b"", b""
    try:
        aux.write(address, pattern)
        a, b = aux.read(address, len(pattern)), bridge_bytes(mailbox, address, len(pattern))
    except OSError as error:
        problem = f"AUX access failed ({error.strerror or error})"
    finally:
        # A refused write changes nothing (and restoring would be refused too),
        # so only restore when the value really changed. Never hide the first error.
        try:
            if aux.read(address, len(pattern)) != saved:
                aux.write(address, saved)
            restored = aux.read(address, len(pattern)) == saved
        except (OSError, BrightnessError) as error:
            restored = False
            out(f"  {address:#05x}: could not restore {saved.hex(' ')}: {error}")
    ok = problem is None and a == pattern and b == pattern and restored
    detail = problem or f"AUX {a.hex(' ')}, bridge {b.hex(' ')}"
    out(f"  {address:#05x}: wrote {pattern.hex(' ')}: {detail}; original value "
        f"{'in place' if restored else 'NOT RESTORED'}: {'OK' if ok else 'FAILED'}")
    return ok


def regtest(aux, mailbox, out=print):
    """Write, compare over AUX and in the bridge, and always restore."""
    if aux.read(SINK_CAP, 1)[0] & OLED_BIT:
        raise BrightnessError("the driver is already using these registers: not testing them")
    if aux.read(CONTROL, 1)[0] & 1:
        raise BrightnessError("a level is waiting to be applied (0x32E bit 0): not testing")
    return all([check_register(aux, mailbox, address, pattern, out) for address, pattern in REGTEST])


# (name, bridge page, register): all plain reads, none of them clear-on-read.
WATCH = (("state", 0x01, 0xBE), ("restarts", 0x01, 0xC1), ("reason", 0x01, 0xC2),
         ("panel_enable", 0x13, 0x2F), ("new_level", 0x13, 0x2E), ("set_power", 0x16, 0x00),
         ("sink_status", 0x12, 0x05), ("command_mode", 0xC0, 0x34), ("host_on", 0xC0, 0x04),
         ("fifo", 0xC0, 0x74))
FIFO_EMPTY = 0x05                   # both generic FIFOs empty


def watch(mailbox, idle_states, seconds, out, now=time.monotonic, sleep=time.sleep):
    """Write one line whenever anything changes, and one every 5 seconds.

    Reads only while the EC is idle: it doesn't service the mailbox during
    boot, sleep or wake, and a request made then would be left hanging."""
    start = now()
    last, last_line, samples = None, None, 0
    while now() - start < seconds:
        t = now() - start
        if mailbox.display_state() not in idle_states:
            values = {"ec": f"{mailbox.display_state():#04x} (busy: not reading)"}
            sleep(0.05)
        else:
            values = {name: mailbox.read8(page, register) for name, page, register in WATCH}
            samples += 1
        if values != last or last_line is None or t - last_line >= 5:
            text = " ".join(f"{k}={v:#04x}" if isinstance(v, int) else f"{k}={v}" for k, v in values.items())
            if values.get("fifo", FIFO_EMPTY) & FIFO_EMPTY != FIFO_EMPTY:
                text += "  <- panel commands waiting"
            out(f"{t:8.3f}s {time.strftime('%H:%M:%S')} {text}")
            last, last_line = values, t
    out(f"finished after {now() - start:.1f} s, {samples} samples")
    return samples > 0


def watch_to_file(flash, mailbox, seconds):
    uid, gid, home = flash.owner()
    folder = os.path.join(home, "decksight-bridge")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"watch-{time.strftime('%Y%m%d-%H%M%S')}.log")
    with open(path, "x") as log:
        os.chown(path, uid, gid)

        def out(line):
            log.write(line + "\n")
            log.flush()
            print(line, flush=True)
        out(f"build {mailbox.read8(0x01, 0x99):#04x}, recording for {seconds:g} s")
        try:
            return watch(mailbox, flash.IDLE_STATES, seconds, out)
        except flash.FlashError as error:
            out(f"stopped: {error}")
            return False


def set_level(aux, mailbox, percent, out=print, sleep=time.sleep):
    level = millinits(percent)
    build = mailbox.read8(0x01, 0x99)
    if build != MANUAL_BUILD:
        raise BrightnessError(f"bridge firmware is {build:#04x}, not the test firmware ({MANUAL_BUILD:#04x})"
                              + (": use the normal brightness slider" if build in NATIVE_BUILDS else ""))
    if aux.read(SINK_CAP, 1)[0] & OLED_BIT:
        raise BrightnessError("0x317 says OLED, so the driver may be using these registers: not writing")
    aux.write(LEVEL, level.to_bytes(4, "little") + b"\0\0")     # the driver's order: level first,
    aux.write(CONTROL, b"\x01")                                  # then "new level"
    for _ in range(20):
        sleep(0.05)
        if not aux.read(CONTROL, 1)[0] & 1:
            out(f"{percent:g}% = {level / 1000:g} nominal nits: taken by the bridge. Did the brightness change?")
            return True
    out("The bridge has NOT taken the level (0x32E bit 0 is still set). It stays pending until "
        "the panel link is ready, or forever if brightness is off.")
    return False


def switch(mailbox, value, out=print):
    if mailbox.read8(0x01, 0x99) not in (MANUAL_BUILD, *NATIVE_BUILDS):
        raise BrightnessError("this bridge firmware has no native brightness")
    mailbox.write8(0x01, 0xB9, value)
    now = mailbox.read8(0x01, 0xB9)
    out(f"0x01:0xB9 = {now:#04x}: brightness commands {'OFF' if now == BL_OFF else 'on'} "
        "(until the next power-off; the panel restart is on)")
    return now == value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="read-only")
    sub.add_parser("zones", help="read-only: DPCD blocks open to the host")
    sub.add_parser("unlock", help="open DPCD 0x300-0x33F until the next power-off")
    sub.add_parser("regtest", help="check that the registers hold values, then restore them")
    sub.add_parser("set", help="send one level by hand (0xE1 firmware only)").add_argument("percent", type=float)
    watcher = sub.add_parser("watch", help="read-only: record changes to a log file")
    watcher.add_argument("--seconds", type=float, default=90)
    sub.add_parser("order", help="E6 only: wake order A or B").add_argument("order", choices=("A", "B", "a", "b"))
    sub.add_parser("off", help="stop brightness commands until the next power-off")
    sub.add_parser("on", help="allow brightness commands again")
    args = parser.parse_args(argv)
    if args.command == "set":
        try:
            millinits(args.percent)
        except BrightnessError as error:
            parser.error(str(error))
    if args.command == "watch" and not 1 <= args.seconds <= 600:
        parser.error("--seconds must be between 1 and 600")

    flash = load_flash_tool()
    flash.require_root()
    mailbox = aux = None
    try:
        mailbox = flash.Mailbox()
        flash.preflight(mailbox)
        if args.command == "watch":
            return 0 if watch_to_file(flash, mailbox, args.seconds) else 1
        aux = Aux(find_aux())
        if args.command == "status":
            ok = status(aux, mailbox)
            print("\nAUX and the bridge agree." if ok else
                  "\nAUX and the bridge DISAGREE. Stop here and share this output.")
        elif args.command == "zones":
            ok = len(zones(mailbox)) == 4
        elif args.command == "unlock":
            ok = unlock(mailbox)
        elif args.command == "regtest":
            ok = regtest(aux, mailbox)
            print("\nAll registers hold values." if ok else
                  "\nAt least one check FAILED. Don't flash brightness firmware; share this output.")
        elif args.command == "set":
            ok = set_level(aux, mailbox, args.percent)
        elif args.command == "order":
            ok = set_order(aux, mailbox, args.order.upper())
        else:
            ok = switch(mailbox, BL_OFF if args.command == "off" else 0x00)
    except (BrightnessError, flash.FlashError, OSError) as error:
        sys.exit(f"error: {error}")
    finally:
        if aux:
            aux.close()
        if mailbox:
            mailbox.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
