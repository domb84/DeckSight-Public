#!/usr/bin/env python3
"""Read-only view of the EC's display power-sequencing state machine.

The ITE EC maps its XDATA RAM 1:1 at physical 0xFE700000 (the DSDT declares
XEC1..XECD at 0xFE700100-0xFE700DFF; the ANX mailbox at 0xFE700BA4 is XDATA
0x0BA4). Static analysis of the r04 EC image (bank 0, 0xF1F1-0xFB5C) found:

  XDATA 0x0100  system power state (0x10 and 0x30 are both used on power paths)
  XDATA 0x0FD2  display state (dispatcher at 0xF214, Keil CCASE table)
  XDATA 0x0FD3  loop index hi, 0x0FD4 loop index lo
  XDATA 0x0FD5  delay counter hi, 0x0FD6 delay counter lo
  XDATA 0x0FD7-0x0FDD  scratch for the current ANX transaction
  XDATA 0x0FDE  retry counter
  XDATA 0x0FE0  flags: bit4 = power-cycle requested (set by EC cmd 0xCB/DPCY)
                       bit5 = suspend in progress, bit6 = resume (skip EDID)

This tool only opens /dev/mem read-only and maps the page PROT_READ. It
never writes EC RAM, I/O ports or ANX registers. 0x0F00-0x0FFF is not declared
in the DSDT, so the first run checks whether the hardware window reaches it.
"""

import argparse
import mmap
import os
import sys
import time

EC_PAGE = 0xFE700000
PAGE_SIZE = 0x1000

POWER_STATE = 0x0100
DISPLAY_STATE = 0x0FD2
DELAY_HI, DELAY_LO = 0x0FD5, 0x0FD6
RETRY = 0x0FDE
FLAGS = 0x0FE0
ANX_MAILBOX_COMMAND = 0x0BA4

STATE_NAMES = {
    0x01: "power-on: rail GPI5",
    0x02: "power-on: rails GPI6/GPA5",
    0x03: "ANX SPI setup",
    0x04: "rail GPA5 / wait",
    0x05: "wait for ANX OCM ready (0x9440)",
    0x06: "push EDID to ANX",
    0x07: "OCM panel-info table (0x69AE)",
    0x08: "delay",
    0x09: "DP_IP 0x28 <- 0x08",
    0x0A: "wait for ANX ready GPIO (GPF4)",
    0x0B: "poll ANX status",
    0x0E: "ANX DP_TOP 0x44 <- 0x40",
    0x0F: "table 0x6A37",
    0x10: "init step 0x10",
    0x11: "init step 0x11",
    0x12: "init step 0x12",
    0x13: "panel DCS init table",
    0x14: "init step 0x14",
    0x15: "final step, raises GPC6",
    0x16: "ON / idle",
    0x17: "start of failure path, -> 0x18",
    0x18: "FAILED: stopped until the next cycle or wake",
    0x19: "ON / idle (mailbox used)",
    0x1C: "panel off DCS (DPCY / suspend)",
    0x1D: "power-cycle: drop GPI6, restart at 0x01",
    0x1E: "suspend: drop GPI6 + GPA5",
    0x1F: "ANX slave table (0x6965)",
}


def describe(state: int) -> str:
    return STATE_NAMES.get(state, "unknown")


def snapshot(page) -> dict:
    return {
        "power": page[POWER_STATE],
        "state": page[DISPLAY_STATE],
        "delay": (page[DELAY_HI] << 8) | page[DELAY_LO],
        "retry": page[RETRY],
        "flags": page[FLAGS],
        "mailbox": page[ANX_MAILBOX_COMMAND],
    }


def format_snapshot(values: dict) -> str:
    return (
        f"power=0x{values['power']:02x} state=0x{values['state']:02x} "
        f"({describe(values['state'])}) delay={values['delay']} "
        f"retry={values['retry']} flags=0x{values['flags']:02x} "
        f"anxc=0x{values['mailbox']:02x}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", action="store_true",
                        help="log every display-state change until Ctrl+C")
    parser.add_argument("--interval", type=float, default=0.002,
                        help="poll interval in seconds for --watch (default 0.002)")
    parser.add_argument("--dump", action="store_true",
                        help="also hex-dump XDATA 0x0FD0-0x0FEF")
    arguments = parser.parse_args()

    if os.geteuid() != 0:
        print("Run as root (needs read access to /dev/mem).", file=sys.stderr)
        return 1

    with open("/dev/mem", "rb", buffering=0) as memory:
        page = mmap.mmap(memory.fileno(), PAGE_SIZE, flags=mmap.MAP_SHARED,
                         prot=mmap.PROT_READ, offset=EC_PAGE)
        try:
            values = snapshot(page)
            print(format_snapshot(values))
            if arguments.dump:
                for base in (0x0FD0, 0x0FE0):
                    row = " ".join(f"{page[base + i]:02x}" for i in range(16))
                    print(f"  0x{base:04x}: {row}")
            window = bytes(page[0x0F00:0x1000])
            if window in (b"\xff" * 0x100, b"\x00" * 0x100):
                print("WARNING: 0x0F00-0x0FFF reads as all "
                      f"0x{window[0]:02x}; the H2RAM window probably does not "
                      "reach the display state.", file=sys.stderr)
                return 2
            if values["state"] not in STATE_NAMES:
                print("NOTE: state byte is not a known state; the window may "
                      "not map 0x0FD2 as expected.", file=sys.stderr)
            if not arguments.watch:
                return 0
            print("watching; Ctrl+C to stop", flush=True)
            last = values
            start = time.monotonic()
            while True:
                time.sleep(arguments.interval)
                values = snapshot(page)
                if (values["state"], values["power"], values["flags"]) != (
                        last["state"], last["power"], last["flags"]):
                    print(f"{time.monotonic() - start:9.3f}s {format_snapshot(values)}",
                          flush=True)
                    last = values
        except KeyboardInterrupt:
            return 0
        finally:
            page.close()


if __name__ == "__main__":
    sys.exit(main())
