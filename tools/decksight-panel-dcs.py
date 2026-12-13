#!/usr/bin/env python3
"""Send one DCS write command to the DeckSight panel through the EC mailbox.

This is the same path decksight-brightnessctrl uses for brightness: the EC
mailbox at physical 0xFE700BA4 asks the EC to write DesignWare DSI host
registers on ANX slave 0xC0 (MIPI port 0):

  short write, 0 params:  GEN_HDR (0x6C) = cmd << 8 | 0x05
  short write, 1 param:   GEN_HDR (0x6C) = p1 << 16 | cmd << 8 | 0x15
  long write:             GEN_PLD_DATA (0x70) <- payload in 4-byte words,
                          then GEN_HDR (0x6C) = length << 8 | 0x39

The command is sent in video mode during blanking, exactly like a brightness
change; expect the same brief one-line glitch. Nothing is read back (DCS reads
need a bus turnaround, which disturbed the scan position in earlier tests).

Only write commands are accepted. Commands outside KNOWN_COMMANDS need
--experimental. The EC must be idle (display state 0x16 or 0x19).
decksight-brightnessctrl is stopped while the mailbox is used and restarted
afterwards (which re-applies brightness).

Undo any change with: sudo python3 tools/decksight-display-cycle.py
(it re-runs the firmware's panel init, which sends 0x48 0x03 again).

  sudo python3 tools/decksight-panel-dcs.py 48 00
"""

import argparse
import mmap
import os
import subprocess
import sys
import time

EC_PAGE = 0xFE700000
PAGE_SIZE = 0x1000
DISPLAY_STATE = 0x0FD2
ANXC, ANXD, ANXO, ANWD = 0x0BA4, 0x0BA5, 0x0BA6, 0x0BA7
WRITE32_COMMAND = 0x84
MIPI_PORT0_SLAVE = 0xC0
GEN_HDR, GEN_PLD_DATA = 0x6C, 0x70
IDLE_STATES = (0x16, 0x19)
BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"

# Write commands seen in the r04 init sequence (see tools/bios/decksight_panel.py).
KNOWN_COMMANDS = {
    0x48: "ICNA35xx refresh-rate select (r04 sends 0x03)",
    0x51: "set_display_brightness",
    0x53: "write_control_display (r04 sends 0x69)",
}
# What the r04 init sends, used by --hold to revert.
R04_VALUES = {0x48: bytes([0x48, 0x03]), 0x53: bytes([0x53, 0x69])}
# Observed 2026-11-28: 48 00 made the panel brighten steadily to full white
# with a bar ~15% from the left; 48 03 restored it immediately.
# DCS reads and commands that would blank or sleep the panel.
REFUSED_COMMANDS = {0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D,
                    0x0E, 0x0F, 0x10, 0x28, 0x2E, 0x3E, 0x45, 0x52, 0x54, 0x56,
                    0x5F, 0xA1, 0xA8, 0xDA, 0xDB, 0xDC}


def mailbox_write32(page, slave: int, register: int, value: int) -> None:
    page[ANXD] = slave
    page[ANXO] = register
    page[ANWD:ANWD + 4] = value.to_bytes(4, "little")
    page[ANXC] = WRITE32_COMMAND
    for _ in range(200):
        if not page[ANXC] & 0x80:
            return
        time.sleep(0.001)
    raise TimeoutError(f"EC mailbox busy for 200 ms writing 0x{slave:02x}:0x{register:02x}")


def encode(payload: bytes, force_long: bool) -> list:
    """(register, value) mailbox writes for one DCS write."""
    command, parameters = payload[0], payload[1:]
    if not parameters and not force_long:
        return [(GEN_HDR, command << 8 | 0x05)]
    if len(parameters) == 1 and not force_long:
        return [(GEN_HDR, parameters[0] << 16 | command << 8 | 0x15)]
    writes = []
    for offset in range(0, len(payload), 4):
        word = payload[offset:offset + 4].ljust(4, b"\0")
        writes.append((GEN_PLD_DATA, int.from_bytes(word, "little")))
    writes.append((GEN_HDR, len(payload) << 8 | 0x39))
    return writes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bytes", nargs="+", help="command and parameters in hex, e.g. 48 00")
    parser.add_argument("--long", action="store_true", help="always use a DCS long write")
    parser.add_argument("--experimental", action="store_true",
                        help="allow commands outside the known list")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--hold", type=float, metavar="SECONDS",
                        help="send, wait this long, then send the r04 value back "
                             "(0x48 -> 03, 0x53 -> 69); Ctrl+C reverts at once")
    arguments = parser.parse_args()

    payload = bytes(int(value, 16) for value in arguments.bytes)
    command = payload[0]
    if command in REFUSED_COMMANDS:
        print(f"refusing 0x{command:02x}: read, sleep or display-off command", file=sys.stderr)
        return 2
    if command not in KNOWN_COMMANDS and not arguments.experimental:
        print(f"0x{command:02x} is not a known r04 command; add --experimental", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("Run as root.", file=sys.stderr)
        return 1

    writes = encode(payload, arguments.long)
    description = KNOWN_COMMANDS.get(command, "experimental")
    print(f"DCS write {payload.hex(' ')}  ({description})")
    for register, value in writes:
        print(f"  mailbox: 0xC0:0x{register:02X} <- 0x{value:08x}")

    memory = open("/dev/mem", "r+b", buffering=0)
    page = mmap.mmap(memory.fileno(), PAGE_SIZE, flags=mmap.MAP_SHARED,
                     prot=mmap.PROT_READ | mmap.PROT_WRITE, offset=EC_PAGE)
    restart_brightness = False
    try:
        state = page[DISPLAY_STATE]
        if state not in IDLE_STATES:
            print(f"EC display state is 0x{state:02x}, not idle; refusing", file=sys.stderr)
            return 3
        if not arguments.yes and input("send it? [y/N] ").strip().lower() != "y":
            return 0
        restart_brightness = subprocess.run(
            ["systemctl", "is-active", "--quiet", BRIGHTNESS_SERVICE]).returncode == 0
        if restart_brightness:
            subprocess.run(["systemctl", "stop", BRIGHTNESS_SERVICE], check=True)
            time.sleep(0.2)
        if page[ANXC] & 0x80:
            print("EC mailbox is busy; nothing sent", file=sys.stderr)
            return 4
        for register, value in writes:
            mailbox_write32(page, MIPI_PORT0_SLAVE, register, value)
        print("sent")
        if arguments.hold:
            revert = R04_VALUES.get(command)
            if revert is None:
                print("no r04 value known for this command; not reverting", file=sys.stderr)
                return 0
            try:
                for remaining in range(int(arguments.hold), 0, -1):
                    print(f"  reverting in {remaining}s (Ctrl+C = now)", end="\r", flush=True)
                    time.sleep(1)
                time.sleep(arguments.hold - int(arguments.hold))
            except KeyboardInterrupt:
                pass
            for register, value in encode(revert, False):
                mailbox_write32(page, MIPI_PORT0_SLAVE, register, value)
            print(f"\nreverted to {revert.hex(' ')}")
        return 0
    except TimeoutError as error:
        print(error, file=sys.stderr)
        return 5
    finally:
        if restart_brightness:
            subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE], check=False)
        page.close()
        memory.close()


if __name__ == "__main__":
    sys.exit(main())
