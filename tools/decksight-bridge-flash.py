#!/usr/bin/env python3
"""Read the DeckSight ANX bridge's SPI flash (read-only stage).

The bridge runs its own 8051 firmware ("OCM", 32 KB at bridge-flash offset
0x1000) from its own SPI flash. This tool reads that flash through the EC's
ANX mailbox (physical 0xFE700BA4), using the same flash-controller sequence as
the BIOS driver ANX7580OCMflash. See BRIDGE-FIRMWARE.md.

THIS VERSION NEVER ERASES OR PROGRAMS ANYTHING. The only bridge writes it can
make are the flash controller's address, length and command registers, and the
command register only ever receives 0x02 (read). Anything else raises before
reaching the mailbox.

  sudo systemctl stop decksight-brightnessctrl decksight-panel
  sudo python3 tools/decksight-bridge-flash.py dump --probe   # one 32-byte read
  sudo python3 tools/decksight-bridge-flash.py dump           # full OCM backup
  sudo systemctl start decksight-brightnessctrl decksight-panel

  python3 tools/decksight-bridge-flash.py check FILE          # offline image check
"""

import argparse
import mmap
import os
import subprocess
import sys
import time
import zlib

# --- EC mailbox (same layout as decksight-anx-status.py) --------------------
EC_PAGE = 0xFE700000
PAGE_SIZE = 0x1000
DISPLAY_STATE = 0x0FD2
ANXC, ANXD, ANXO, ANWD, ANRD = 0xBA4, 0xBA5, 0xBA6, 0xBA7, 0xBAB
READ8, WRITE8, READ32 = 0x81, 0x82, 0x83
BUSY = 0x80
IDLE_STATES = (0x16, 0x19)
MAILBOX_TIMEOUT = 0.2

# --- bridge flash controller, page 0x01 (from ANX7580OCMflash) --------------
PAGE = 0x01
REG_STATUS = 0x05        # bit 7 set = controller idle (the EC's "ready" byte)
REG_ADDR_MID = 0x0F
REG_ADDR_LO = 0x10
REG_ADDR_HI = 0x31
REG_LENGTH = 0x32        # length - 1
REG_COMMAND = 0x33
REG_READ_DATA = 0x60     # 0x60..0x7F hold the bytes of a read
CMD_READ = 0x02
CHUNK = 32
IDLE_TIMEOUT = 1.0

# Every write this tool may make: register -> allowed values (None = any byte).
READ_ONLY_WRITES = {
    REG_ADDR_MID: None,
    REG_ADDR_LO: None,
    REG_ADDR_HI: None,
    REG_LENGTH: {CHUNK - 1},
    REG_COMMAND: {CMD_READ},
}

# --- OCM image ---------------------------------------------------------------
OCM_BASE = 0x1000
OCM_SIZE = 0x8000
FLASH_LIMIT = 0x10000    # never address beyond this
CRC_OFFSET = OCM_SIZE - 4
VERSION_OFFSET = 0x100
SERVICES = ("decksight-brightnessctrl.service", "decksight-panel.service")


def ocm_crc(data: bytes) -> int:
    """CRC-32 used by the OCM image: poly 0x04C11DB7, reflected input, init
    0xFFFFFFFF, output not reflected, no final XOR. Verified on the stock and
    Galileo images; stored big-endian at 0x7FFC over bytes 0..0x7FFB."""
    reflected = zlib.crc32(data) ^ 0xFFFFFFFF
    return int(f"{reflected:032b}"[::-1], 2)


def check_image(data: bytes) -> list:
    """Return a list of problems with an OCM image (empty = looks valid)."""
    problems = []
    if len(data) != OCM_SIZE:
        problems.append(f"size is {len(data):#x}, expected {OCM_SIZE:#x}")
        return problems
    stored = int.from_bytes(data[CRC_OFFSET:], "big")
    computed = ocm_crc(data[:CRC_OFFSET])
    if stored != computed:
        problems.append(f"CRC mismatch: stored {stored:#010x}, computed {computed:#010x}")
    if data[0] != 0x02:
        problems.append(f"byte 0 is {data[0]:#04x}, expected 0x02 (8051 ljmp reset vector)")
    return problems


def describe_image(data: bytes) -> str:
    version = data[VERSION_OFFSET:VERSION_OFFSET + 3].hex(" ")
    crc = int.from_bytes(data[CRC_OFFSET:], "big")
    return f"version header {version}, CRC {crc:#010x}, reset vector ljmp {data[1]:02x}{data[2]:02x}"


class Mailbox:
    """EC ANX mailbox. One mapping for the whole session; bounded waits."""

    def __init__(self):
        self._file = open("/dev/mem", "r+b", buffering=0)
        self._page = mmap.mmap(self._file.fileno(), PAGE_SIZE, flags=mmap.MAP_SHARED,
                               prot=mmap.PROT_READ | mmap.PROT_WRITE, offset=EC_PAGE)

    def close(self):
        self._page.close()
        self._file.close()

    def display_state(self) -> int:
        return self._page[DISPLAY_STATE]

    def _run(self, command, slave, register, what):
        if self._page[ANXC] & BUSY:
            raise TimeoutError("EC mailbox is already busy; is another tool using it?")
        self._page[ANXD] = slave
        self._page[ANXO] = register
        self._page[ANXC] = command
        deadline = time.monotonic() + MAILBOX_TIMEOUT
        while self._page[ANXC] & BUSY:
            if time.monotonic() > deadline:
                raise TimeoutError(f"EC mailbox stayed busy {what} {slave:#04x}:{register:#04x}")
            time.sleep(0.0005)

    def read8(self, slave, register) -> int:
        self._page[ANRD:ANRD + 4] = b"\0\0\0\0"
        self._run(READ8, slave, register, "reading")
        return self._page[ANRD]

    def read32(self, slave, register) -> bytes:
        self._page[ANRD:ANRD + 4] = b"\0\0\0\0"
        self._run(READ32, slave, register, "reading")
        return bytes(self._page[ANRD:ANRD + 4])

    def write8(self, slave, register, value):
        self._page[ANWD] = value
        self._run(WRITE8, slave, register, "writing")


class FlashReader:
    """Reads bridge flash. All writes go through _write, which enforces
    READ_ONLY_WRITES."""

    def __init__(self, mailbox, wide=True):
        self.mailbox = mailbox
        self.wide = wide

    def _write(self, register, value):
        allowed = READ_ONLY_WRITES.get(register, ())
        if register not in READ_ONLY_WRITES or (allowed is not None and value not in allowed):
            raise PermissionError(f"refusing bridge write {PAGE:#04x}:{register:#04x} = {value:#04x}"
                                  " (read-only tool)")
        self.mailbox.write8(PAGE, register, value)

    def wait_idle(self):
        deadline = time.monotonic() + IDLE_TIMEOUT
        while True:
            status = self.mailbox.read8(PAGE, REG_STATUS)
            if status & 0x80:
                return status
            if time.monotonic() > deadline:
                raise TimeoutError(f"bridge flash controller not idle (status {status:#04x})")

    def read_chunk(self, address, wide=None) -> bytes:
        if address < 0 or address + CHUNK > FLASH_LIMIT or address % CHUNK:
            raise ValueError(f"bad flash address {address:#x}")
        wide = self.wide if wide is None else wide
        self.wait_idle()
        # Same order as the BIOS read-back: mid, low, high, length, command.
        self._write(REG_ADDR_MID, (address >> 8) & 0xFF)
        self._write(REG_ADDR_LO, address & 0xFF)
        self._write(REG_ADDR_HI, (address >> 16) & 0xFF)
        self._write(REG_LENGTH, CHUNK - 1)
        self._write(REG_COMMAND, CMD_READ)
        self.wait_idle()
        if wide:
            return b"".join(self.mailbox.read32(PAGE, REG_READ_DATA + i) for i in range(0, CHUNK, 4))
        return bytes(self.mailbox.read8(PAGE, REG_READ_DATA + i) for i in range(CHUNK))

    def read(self, start, length, verify=False, progress=None) -> bytes:
        out = bytearray()
        for address in range(start, start + length, CHUNK):
            chunk = self.read_chunk(address)
            if verify:
                again = self.read_chunk(address)
                if again != chunk:
                    raise IOError(f"two reads of {address:#x} differ")
            out += chunk
            if progress:
                progress(address + CHUNK - start, length)
        return bytes(out)


# --- command line ---------------------------------------------------------------

def service_active(name):
    return subprocess.run(["systemctl", "is-active", "--quiet", name]).returncode == 0


def owner():
    uid = int(os.environ.get("SUDO_UID", os.getuid()))
    gid = int(os.environ.get("SUDO_GID", os.getgid()))
    home = os.path.expanduser(f"~{os.environ.get('SUDO_USER', '')}") if os.environ.get("SUDO_USER") else os.path.expanduser("~")
    return uid, gid, home


def save(data, name):
    uid, gid, home = owner()
    directory = os.path.join(home, "decksight-bridge")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "xb") as f:
        f.write(data)
    for p in (directory, path):
        try:
            os.chown(p, uid, gid)
        except OSError:
            pass
    return path


def load_reference(path):
    if path and os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    return None


def preflight(mailbox):
    running = [s for s in SERVICES if service_active(s)]
    if running:
        sys.exit("Stop these first (they share the EC mailbox): sudo systemctl stop "
                 + " ".join(running))
    state = mailbox.display_state()
    if state not in IDLE_STATES:
        sys.exit(f"EC display state is {state:#04x}; the mailbox only works in 0x16/0x19 "
                 "(panel on and idle).")


def cmd_dump(args):
    reference = load_reference(args.reference)
    start, length = args.start, args.length
    if start % CHUNK or length % CHUNK or length <= 0 or start + length > FLASH_LIMIT:
        sys.exit("start/length must be multiples of 32 and stay below 0x10000.")
    if os.geteuid():
        sys.exit("Run as root.")
    mailbox = Mailbox()
    try:
        preflight(mailbox)
        reader = FlashReader(mailbox)
        if args.probe:
            narrow = reader.read_chunk(start, wide=False)
            wide = reader.read_chunk(start, wide=True)
            print(f"8-bit reads  @ {start:#06x}: {narrow.hex(' ')}")
            print(f"32-bit reads @ {start:#06x}: {wide.hex(' ')}")
            print("8-bit and 32-bit reads", "AGREE" if narrow == wide else "DIFFER")
            if reference and OCM_BASE <= start < OCM_BASE + OCM_SIZE:
                offset = start - OCM_BASE
                expected = reference[offset:offset + CHUNK]
                print(f"BIOS image   @ {offset:#06x}: {expected.hex(' ')}")
                print("matches the BIOS copy" if narrow == expected else "DIFFERS from the BIOS copy")
            print(f"controller status after reads: {reader.wait_idle():#04x}")
            print("\nCheck the OLED. If it still looks normal, run without --probe.")
            return 0

        reader.wide = not args.narrow
        began = time.monotonic()

        def progress(done, total):
            if done % 0x400 == 0 or done == total:
                rate = done / max(time.monotonic() - began, 1e-6)
                print(f"\r  {done:#07x}/{total:#07x} bytes  ({rate:.0f} B/s)", end="", flush=True)

        print(f"Reading bridge flash {start:#06x}..{start + length - 1:#06x}"
              f"{' (each chunk twice)' if args.verify else ''}")
        data = reader.read(start, length, verify=args.verify, progress=progress)
        print(f"\n  done in {time.monotonic() - began:.1f} s")
    finally:
        mailbox.close()

    path = save(data, f"bridge-flash-{start:05x}-{start + length:05x}-{time.strftime('%Y%m%d-%H%M%S')}.bin")
    print(f"Saved {path}")
    if (start, length) == (OCM_BASE, OCM_SIZE):
        problems = check_image(data)
        print("OCM image:", describe_image(data))
        print("  valid (size, CRC, reset vector)" if not problems else "  PROBLEMS: " + "; ".join(problems))
        if reference:
            diffs = [i for i in range(OCM_SIZE) if data[i] != reference[i]]
            if not diffs:
                print("  byte-identical to the BIOS copy")
            else:
                print(f"  differs from the BIOS copy in {len(diffs)} bytes, first at {diffs[0]:#06x}")
    return 0


def cmd_check(args):
    with open(args.file, "rb") as f:
        data = f.read()
    problems = check_image(data)
    if len(data) == OCM_SIZE:
        print(describe_image(data))
    print("valid" if not problems else "PROBLEMS: " + "; ".join(problems))
    return 0 if not problems else 1


def number(text):
    return int(text, 0)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    dump = sub.add_parser("dump", help="read bridge flash (read-only)")
    dump.add_argument("--probe", action="store_true", help="read one 32-byte chunk and stop")
    dump.add_argument("--start", type=number, default=OCM_BASE, help="flash offset (default 0x1000)")
    dump.add_argument("--length", type=number, default=OCM_SIZE, help="bytes (default 0x8000)")
    dump.add_argument("--verify", action="store_true", help="read every chunk twice and compare")
    dump.add_argument("--narrow", action="store_true", help="use 8-bit reads only (slower)")
    dump.add_argument("--reference", default="/home/deck/Dev/rea-work/bios/ocm_stock.bin",
                      help="OCM image to compare against (the BIOS copy)")
    dump.set_defaults(func=cmd_dump)
    check = sub.add_parser("check", help="validate an OCM image file (offline)")
    check.add_argument("file")
    check.set_defaults(func=cmd_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
