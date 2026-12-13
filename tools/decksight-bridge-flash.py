#!/usr/bin/env python3
"""Read, verify and (re)write the DeckSight ANX bridge firmware.

The bridge runs its own 8051 firmware ("OCM", 32 KB at bridge-flash offset
0x1000) from its own SPI flash. This tool reaches that flash through the EC's
ANX mailbox (physical 0xFE700BA4) using the same flash-controller sequence as
the BIOS driver ANX7580OCMflash. See BRIDGE-FIRMWARE.md.

Read-only commands:
  dump [--probe]       read bridge flash and save a backup (default: the OCM)
  verify IMAGE         compare bridge flash with an image, write nothing
  check IMAGE          validate an image file offline (size, CRC, reset vector)
  counters             read the --probe-counters registers twice (tick length,
                       main-loop rate); on stock firmware they just stay still
  fix-status           read the --panel-restart state (0x01:0xB9-0xC2, fix2 layout)
  fix-off / fix-on     switch the bridge's panel restart off/on until reboot
                       (writes only 0x01:0xB9)
  regtest              check whether page-1 0xB9-0xC2 hold a value: writes
                       0x5A/0xA5, reads back, restores the original (only
                       offsets Valve's firmware uses; never 0x80-0x8F)

Writing commands (each asks you to type FLASH first):
  install-v3           Fix v3.3 in one step: remove DeckSight Brightness Control,
                       decksight-panel and brightness-wrangler, flash
                       firmware/decksight-fix-v3.3.bin (--build: build it here
                       from your stock backup instead), install the 40-90 Hz
                       Gamescope/DeckSight.lua (your old one is kept as
                       DeckSight.lua.before-fix-v3)
  write IMAGE          erase and program the OCM region with IMAGE
  restore              write the stock image extracted from the BIOS
  write IMAGE --simulate   run the whole write sequence on a simulated bridge
  bios-restore-request set CMOS 0xF9 = 1 so the BIOS re-flashes the stock OCM
                       on the next boot (only acts if the bridge is not ready)
  --no-backup          (install-v3, write, restore) don't save the firmware
                       read before writing; it is still read, to compare

Recovery (--recovery on dump/verify/write/restore):
  If the bridge firmware is broken, the EC loops in display states 4/5 and the
  mailbox (which only runs in 0x16/0x19) is unavailable. --recovery then sets
  EC 0x0FD2 = 0x16, after which the mailbox works again (checked against the
  real EC code in the emulator). It refuses in any other state.

Diagnostics (pure reads through I2EC, ports 0x2E/0x2F):
  i2ec-status, i2ec-survey
  The BIOS driver can also reach the bridge through an EC I2C engine at
  0xCE00, but that memory is live at runtime (it changes every second, likely
  the EC's own battery/charger traffic), so this tool never acquires it.

Before any bridge access:
  sudo systemctl stop decksight-brightnessctrl decksight-panel
and afterwards:
  sudo systemctl start decksight-brightnessctrl

If a write fails part-way, DO NOT REBOOT: the old firmware is still running
from the bridge's RAM, so simply run the same command again.
"""

import argparse
import mmap
import os
import random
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
MAILBOX_TIMEOUT = 1.0      # one command
MAILBOX_DRAIN = 10.0       # after a timeout, wait this long for the EC to finish

# --- bridge flash controller, page 0x01 (from ANX7580OCMflash) --------------
PAGE = 0x01
REG_STATUS = 0x05          # bit 7 set = controller idle (the EC's "ready" byte)
REG_ADDR_MID = 0x0F
REG_ADDR_LO = 0x10
REG_DATA_IN = 0x11         # 0x11..0x30: bytes to program
REG_ADDR_HI = 0x31
REG_LENGTH = 0x32          # length - 1
REG_COMMAND = 0x33
REG_SR_VALUE = 0x34        # value for "write status register"
REG_OPCODE = 0x36          # SPI opcode for CMD_OPCODE
REG_ERASE_OPCODE = 0x37
REG_SR_READ = 0x38         # SPI status register as last read; bit 0 = write in progress
REG_SR_FETCH = 0x40        # set bit 7 to read the SPI status register into 0x38
REG_WP = 0x4B              # bit 0: allow status-register writes (set around WRSR)
REG_READ_DATA = 0x60       # 0x60..0x7F: bytes of a read
REG_MCU = 0x89             # bit 6 set by the BIOS before flashing (halts the MCU)
PAGE_MCU2, REG_MCU2 = 0x31, 0x40   # bit 5 cleared by the BIOS before flashing

CMD_PROGRAM, CMD_READ, CMD_WRSR, CMD_ERASE, CMD_OPCODE = 0x01, 0x02, 0x04, 0x20, 0x40
SPI_WREN, SPI_SECTOR_ERASE = 0x06, 0x20
SR_UNPROTECT, SR_PROTECT = 0x00, 0xFC
CHUNK = 32
SECTOR = 0x1000
IDLE_TIMEOUT = 1.0
WIP_TIMEOUT = 5.0          # sector erase can take a few hundred ms

ANY = None
READ_ONLY_WRITES = {
    (PAGE, REG_ADDR_MID): ANY,
    (PAGE, REG_ADDR_LO): ANY,
    (PAGE, REG_ADDR_HI): {0x00},
    (PAGE, REG_LENGTH): {CHUNK - 1},
    (PAGE, REG_COMMAND): {CMD_READ},
}
FLASH_WRITES = dict(READ_ONLY_WRITES)
FLASH_WRITES.update({
    (PAGE, REG_COMMAND): {CMD_PROGRAM, CMD_READ, CMD_WRSR, CMD_ERASE, CMD_OPCODE},
    (PAGE, REG_OPCODE): {SPI_WREN},
    (PAGE, REG_ERASE_OPCODE): {SPI_SECTOR_ERASE},
    (PAGE, REG_SR_VALUE): {SR_UNPROTECT, SR_PROTECT},
    (PAGE, REG_SR_FETCH): ANY,
    (PAGE, REG_WP): ANY,
    (PAGE, REG_MCU): ANY,
    (PAGE_MCU2, REG_MCU2): ANY,
})
FLASH_WRITES.update({(PAGE, REG_DATA_IN + i): ANY for i in range(CHUNK)})

# --- OCM image ---------------------------------------------------------------
OCM_BASE = 0x1000
OCM_SIZE = 0x8000
OCM_END = OCM_BASE + OCM_SIZE
FLASH_LIMIT = 0x10000
CRC_OFFSET = OCM_SIZE - 4
VERSION_OFFSET = 0x100
SERVICES = ("decksight-brightnessctrl.service", "decksight-panel.service")
NATIVE_BRIGHTNESS_BUILDS = (0xE1, 0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF8, 0xF9, 0xFA, 0xFC)   # images built with --native-brightness
HBR2_BUILD = 0xEB                   # Fix v3: eDP advertised as 2 x 5.4 Gbps; needs the 40-90 Hz Lua
READS_BUILD = 0xF8                  # Fix v3.1 (E24): Fix v3 + the panel reader (tools/decksight-panel-read.py)
V32_BUILD = 0xF9                    # Fix v3.2 (E25): Fix v3.1 + the bridge owns the start-up (E10)
NO_DIMMING_BUILD = 0xFA             # E26: Fix v3.2 with the panel's dimming off (53 61, --no-panel-dimming)
V33_BUILD = 0xFC                    # Fix v3.3 (E28): E26 + its name at DPCD 0x380 (--name)
PROBE_BUILDS = (0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6)   # E12-E22 tests: Fix v3 + panel reads and a DSC switch on request (E14/E15: + upscaler test; E16/E17: the DSC encoder, panel told)
BROKEN_BUILDS = {0xEE: "E14 loses the end of every wake (black screen after boot and switches): use E15 (0xef)",
                 0xF0: "E16's DSC switch drops the eDP link (it rewrote DPCD 0x100 to 1.62 Gbps): use E22 (0xf6)"}
STOCK_IMAGE = "/home/deck/Dev/rea-work/bios/ocm_stock.bin"   # extracted from the BIOS (developer copy)
STOCK_SHA256 = "ee18a7cee281ffc31587f989445ad49b16579b64a6519a5c625a39b293aba9cf"   # stock OCM v1.06.04

# install-v3
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import decksight_version  # noqa: E402
REPO = os.path.dirname(HERE)
# install-v3 installs Fix v3.3 (E28, the reference build); firmware/decksight-fix-v3.2.bin (0xF9),
# decksight-fix-v3.1.bin (0xF8) and decksight-fix-v3.bin (0xEB) stay as fallbacks
FIX_V3_IMAGE = os.path.join(REPO, "firmware", "decksight-fix-v3.3.bin")
FIX_V3_SHA256 = "bddff5b083c2cf97ee5ca0a99b70e0b4494900f9ca4b5668cb0f2a71e8635bb8"
FIX_V3_OPTIONS = dict(version_build=0xFC, panel_probe=True, panel_reads=True, panel_restart=True, fast_restart=True, native_brightness=True,
                      advertise_oled=True, follow_panel_enable=True, bridge_start=True, advertise_hbr2=True,
                      panel_dimming=False, name="DeckSight Fix v3.3")
FIX_V3_LUA = os.path.join(REPO, "Gamescope", "DeckSight.lua")
LUA_KEEP_SUFFIX = ".before-fix-v3"
PANEL_SCRIPT = os.path.join(HERE, "install-panel-service.sh")
BRIGHTNESSCTRL_FILES = ("/etc/systemd/system/decksight-brightnessctrl.service",
                        "/var/local/bin/decksight-brightnessctrl", "/usr/local/bin/decksight-brightnessctrl")
PANEL_FILES = ("/etc/systemd/system/decksight-panel.service", "/var/local/lib/decksight-panel",
               "/var/lib/decksight-panel")
WRANGLER_FILES = (".config/systemd/user/brightness-wrangler.service", ".local/bin/brightness-wrangler.sh")
SECONDS_PER_OP = 77.5 / (1024 * 14)   # measured: full dump, 14 mailbox ops per chunk


class FlashError(Exception):
    pass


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
        return [f"size is {len(data):#x}, expected {OCM_SIZE:#x}"]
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
    return (f"{decksight_version.describe_image(data)}; version header {version}, CRC {crc:#010x}, "
            f"reset vector ljmp {data[1]:02x}{data[2]:02x}")


# --- transports -----------------------------------------------------------------

class Mailbox:
    """EC ANX mailbox. One mapping for the whole session; bounded waits. A
    command the EC has not finished is never abandoned: the EC retries failed
    transfers on its own, so after a timeout we wait for it to drain and stop."""

    def __init__(self):
        self._file = open("/dev/mem", "r+b", buffering=0)
        self._page = mmap.mmap(self._file.fileno(), PAGE_SIZE, flags=mmap.MAP_SHARED,
                               prot=mmap.PROT_READ | mmap.PROT_WRITE, offset=EC_PAGE)
        self.ops = 0

    def close(self):
        self._page.close()
        self._file.close()

    def display_state(self) -> int:
        return self._page[DISPLAY_STATE]

    def force_idle(self):
        """Recovery only: move the EC from its 4/5 'wait for bridge' loop to
        idle 0x16 so it services the mailbox again."""
        self._page[DISPLAY_STATE] = 0x16

    def _wait(self, seconds):
        deadline = time.monotonic() + seconds
        while self._page[ANXC] & BUSY:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.0005)
        return True

    def _run(self, command, slave, register, what):
        if self._page[ANXC] & BUSY:
            raise FlashError("EC mailbox is already busy; is another tool using it?")
        self._page[ANXD] = slave
        self._page[ANXO] = register
        self._page[ANXC] = command
        self.ops += 1
        if not self._wait(MAILBOX_TIMEOUT):
            drained = self._wait(MAILBOX_DRAIN)
            raise FlashError(f"EC mailbox timed out {what} {slave:#04x}:{register:#04x}"
                             + ("" if drained else " and is STILL busy"))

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


class SimulatedBridge:
    """Model of the bridge flash controller as the BIOS driver uses it, over a
    64 KB SPI NOR flash. It enforces write-enable, block protection,
    erase-before-program (NOR: programming only clears bits) and busy time,
    so a wrong sequence leaves the simulated flash wrong."""

    def __init__(self, flash, busy_polls=2):
        self.flash = bytearray(flash)
        self.regs = {(PAGE, REG_STATUS): 0xF2, (PAGE, REG_MCU): 0x00, (PAGE_MCU2, REG_MCU2): 0x20,
                     (PAGE, REG_WP): 0x00}
        self.sr = SR_PROTECT           # protected, like after the BIOS's relock
        self.wel = False
        self.busy_polls = busy_polls
        self.ctrl_busy = 0
        self.wip = 0
        self.writes = []
        self.erased = []
        self.programmed = []

    def _address(self):
        r = self.regs
        return r.get((PAGE, REG_ADDR_HI), 0) << 16 | r.get((PAGE, REG_ADDR_MID), 0) << 8 | r.get((PAGE, REG_ADDR_LO), 0)

    def _protected(self):
        return bool(self.sr & 0x7C)

    def write(self, page, register, value):
        self.writes.append((page, register, value))
        self.regs[page, register] = value
        if (page, register) == (PAGE, REG_SR_FETCH) and value & 0x80:
            self.regs[PAGE, REG_SR_READ] = self.sr | (1 if self.wip else 0)
            self.regs[PAGE, REG_SR_FETCH] = value & 0x7F
            return
        if (page, register) != (PAGE, REG_COMMAND):
            return
        self.ctrl_busy = self.busy_polls
        address = self._address()
        if value == CMD_OPCODE:
            if self.regs.get((PAGE, REG_OPCODE)) == SPI_WREN:
                self.wel = True
        elif value == CMD_READ:
            length = self.regs[PAGE, REG_LENGTH] + 1
            for i in range(length):
                self.regs[PAGE, REG_READ_DATA + i] = self.flash[address + i]
        elif value == CMD_WRSR:
            if self.wel and self.regs.get((PAGE, REG_WP), 0) & 1:
                self.sr = self.regs[PAGE, REG_SR_VALUE]
                self.wip = self.busy_polls
            self.wel = False
        elif value == CMD_ERASE:
            if self.wel and not self._protected() and self.regs.get((PAGE, REG_ERASE_OPCODE)) == SPI_SECTOR_ERASE:
                base = address & ~(SECTOR - 1)
                self.flash[base:base + SECTOR] = b"\xff" * SECTOR
                self.erased.append(base)
                self.wip = self.busy_polls * 3
            self.wel = False
        elif value == CMD_PROGRAM:
            if self.wel and not self._protected():
                length = self.regs[PAGE, REG_LENGTH] + 1
                for i in range(length):
                    self.flash[address + i] &= self.regs.get((PAGE, REG_DATA_IN + i), 0xFF)
                self.programmed.append(address)
                self.wip = self.busy_polls
            self.wel = False

    def read(self, page, register):
        if (page, register) == (PAGE, REG_STATUS):
            if self.ctrl_busy:
                self.ctrl_busy -= 1
                return 0x72
            return 0xF2
        if (page, register) == (PAGE, REG_SR_READ):
            value = self.regs.get((page, register), 0)
            if self.wip:
                self.wip -= 1
            return value
        return self.regs.get((page, register), 0)


class SimulatedMailbox:
    def __init__(self, bridge, state=0x16):
        self.bridge = bridge
        self.state = state
        self.ops = 0

    def display_state(self):
        return self.state

    def read8(self, slave, register):
        self.ops += 1
        return self.bridge.read(slave, register)

    def read32(self, slave, register):
        self.ops += 1
        return bytes(self.bridge.read(slave, register + i) for i in range(4))

    def write8(self, slave, register, value):
        self.ops += 1
        self.bridge.write(slave, register, value)

    def close(self):
        pass


# --- I2EC, read-only diagnostics (the BIOS driver's path; never acquired here) ---
# SuperIO index/data 0x2E/0x2F -> D2 registers 0x10/0x11 (EC address low/high)
# and 0x12 (data). From ANX7580OCMflash fcn 0x10930 (acquire/release) and
# 0x10AD0 (transfer). The engine block at 0xCC00/0xCE00 is live at runtime
# (see BRIDGE-FIRMWARE.md), so only the read-only commands use I2EC.
SIO_INDEX, SIO_DATA = 0x2E, 0x2F
D2_ADDR_LO, D2_ADDR_HI, D2_DATA = 0x10, 0x11, 0x12
ENG_CTRL, ENG_PORT, ENG_ENABLE = 0x1060, 0xCC00, 0xCE00
ENG_START = 0xCE01          # write the 8-bit I2C address to start; reads 0 when done
ENG_WLEN_HI, ENG_WLEN_LO = 0xCE02, 0xCE03
ENG_RLEN_HI, ENG_RLEN_LO = 0xCE04, 0xCE05
ENG_WPTR, ENG_RPTR = 0xCE06, 0xCE08   # big-endian pointers to the buffers below
ENG_MISC, ENG_RESULT = 0xCE0A, 0xCE0B  # result 1 = success
ENG_WBUF, ENG_RBUF = 0xCE80, 0xCEB0
I2C_PAGE_SELECT, I2C_REGISTERS = 0x47, 0x43
EC_READABLE = frozenset({ENG_CTRL, ENG_PORT, DISPLAY_STATE} | set(range(0xCE00, 0xCE0C)))


class DevPort:
    def __init__(self):
        self.fd = os.open("/dev/port", os.O_RDWR)

    def outb(self, port, value):
        os.pwrite(self.fd, bytes([value]), port)

    def inb(self, port):
        return os.pread(self.fd, 1, port)[0]

    def close(self):
        os.close(self.fd)


class I2ec:
    """EC-internal address space through D2, read-only (no write method)."""

    def __init__(self, port):
        self.port = port

    def _d2_select(self, register):
        self.port.outb(SIO_INDEX, SIO_INDEX)
        self.port.outb(SIO_DATA, register)
        self.port.outb(SIO_INDEX, SIO_DATA)

    def _d2_write(self, register, value):
        self._d2_select(register)
        self.port.outb(SIO_DATA, value)

    def _address(self, address):
        self._d2_write(D2_ADDR_HI, address >> 8)
        self._d2_write(D2_ADDR_LO, address & 0xFF)

    def read(self, address):
        if address not in EC_READABLE:
            raise PermissionError(f"refusing EC read at {address:#06x}")
        self._address(address)
        self._d2_select(D2_DATA)
        return self.port.inb(SIO_DATA)


SURVEY_RANGES = ((0x1050, 0x1070), (0xCC00, 0xCC10), (0xCE00, 0xCF00))


def i2ec_survey_read(ec, address):
    """Pure read for the survey only (this tool never writes EC memory via I2EC)."""
    if not any(lo <= address < hi for lo, hi in SURVEY_RANGES):
        raise PermissionError(f"refusing EC read at {address:#06x}")
    ec._address(address)
    ec._d2_select(D2_DATA)
    return ec.port.inb(SIO_DATA)


# --- flash access -----------------------------------------------------------------

class FlashReader:
    """All bridge writes go through _write, which enforces self.allowed."""

    allowed = READ_ONLY_WRITES

    def __init__(self, mailbox, wide=True):
        self.mailbox = mailbox
        self.wide = wide

    def _write(self, register, value, page=PAGE):
        if (page, register) not in self.allowed:
            raise PermissionError(f"refusing bridge write {page:#04x}:{register:#04x} = {value:#04x}")
        values = self.allowed[page, register]
        if values is not ANY and value not in values:
            raise PermissionError(f"refusing bridge write {page:#04x}:{register:#04x} = {value:#04x}")
        self.mailbox.write8(page, register, value)

    def _read(self, register, page=PAGE):
        return self.mailbox.read8(page, register)

    def wait_idle(self):
        deadline = time.monotonic() + IDLE_TIMEOUT
        while True:
            status = self._read(REG_STATUS)
            if status & 0x80:
                return status
            if time.monotonic() > deadline:
                raise FlashError(f"bridge flash controller not idle (status {status:#04x})")

    def _set_address(self, address):
        # BIOS order: mid, low, then high (always 0 here).
        self._write(REG_ADDR_MID, (address >> 8) & 0xFF)
        self._write(REG_ADDR_LO, address & 0xFF)
        self._write(REG_ADDR_HI, (address >> 16) & 0xFF)

    def read_chunk(self, address, wide=None) -> bytes:
        if address < 0 or address + CHUNK > FLASH_LIMIT or address % CHUNK:
            raise ValueError(f"bad flash address {address:#x}")
        wide = self.wide if wide is None else wide
        self.wait_idle()
        self._set_address(address)
        self._write(REG_LENGTH, CHUNK - 1)
        self._write(REG_COMMAND, CMD_READ)
        self.wait_idle()
        if wide:
            return b"".join(self.mailbox.read32(PAGE, REG_READ_DATA + i) for i in range(0, CHUNK, 4))
        return bytes(self._read(REG_READ_DATA + i) for i in range(CHUNK))

    def read(self, start, length, verify=False, progress=None) -> bytes:
        out = bytearray()
        for address in range(start, start + length, CHUNK):
            chunk = self.read_chunk(address)
            if verify and self.read_chunk(address) != chunk:
                raise FlashError(f"two reads of {address:#x} differ")
            out += chunk
            if progress:
                progress(address + CHUNK - start, length)
        return bytes(out)


class FlashWriter(FlashReader):
    """The BIOS driver's erase/program sequence. Only ever touches 0x1000..0x8FFF."""

    allowed = FLASH_WRITES

    def __init__(self, mailbox, wide=True):
        super().__init__(mailbox, wide)
        self.saved_mcu2 = None

    def _modify(self, register, set_bits=0, clear_bits=0, page=PAGE):
        value = self._read(register, page)
        self._write(register, (value | set_bits) & ~clear_bits & 0xFF, page)
        return value

    def _fetch_sr(self):
        self._modify(REG_SR_FETCH, set_bits=0x80)
        return self._read(REG_SR_READ)

    def wait_write_done(self):
        deadline = time.monotonic() + WIP_TIMEOUT
        while True:
            sr = self._fetch_sr()
            if not sr & 0x01:
                return sr
            if time.monotonic() > deadline:
                raise FlashError(f"SPI flash still busy (status register {sr:#04x})")

    def write_enable(self):
        self._write(REG_OPCODE, SPI_WREN)
        self._write(REG_COMMAND, CMD_OPCODE)

    def _write_status(self, value, clear_wp_after):
        self._modify(REG_WP, set_bits=0x01)
        self.wait_idle()
        self.write_enable()
        self._write(REG_SR_VALUE, value)
        self._write(REG_COMMAND, CMD_WRSR)
        self.wait_write_done()
        if clear_wp_after:
            self._modify(REG_WP, clear_bits=0x01)
        self.wait_idle()
        sr = self._fetch_sr()
        self.wait_idle()
        return sr

    def unprotect(self):
        sr = self._write_status(SR_UNPROTECT, clear_wp_after=False)
        if sr & 0x7C:
            raise FlashError(f"flash protection did not clear (status register {sr:#04x})")

    def protect(self):
        return self._write_status(SR_PROTECT, clear_wp_after=True)

    def halt_mcu(self):
        self._modify(REG_MCU, set_bits=0x40)
        self.saved_mcu2 = self._modify(REG_MCU2, clear_bits=0x20, page=PAGE_MCU2)
        time.sleep(0.05)

    def resume_mcu(self):
        if self.saved_mcu2 is not None:
            self._write(REG_MCU2, self.saved_mcu2, page=PAGE_MCU2)

    @staticmethod
    def _check_range(address, size):
        if address < OCM_BASE or address + size > OCM_END or address % size:
            raise PermissionError(f"refusing to modify flash at {address:#x} (outside the OCM region)")

    def erase_sector(self, address):
        self._check_range(address, SECTOR)
        self.write_enable()
        self._write(REG_ADDR_HI, 0x00)
        self._write(REG_ADDR_LO, address & 0xFF)
        self._write(REG_ADDR_MID, (address >> 8) & 0xFF)
        self._write(REG_ERASE_OPCODE, SPI_SECTOR_ERASE)
        self._write(REG_COMMAND, CMD_ERASE)
        self.wait_write_done()
        self.wait_idle()

    def program_chunk(self, address, data):
        self._check_range(address, CHUNK)
        if len(data) != CHUNK:
            raise ValueError("chunk must be 32 bytes")
        self.write_enable()
        self._set_address(address)
        self._write(REG_LENGTH, CHUNK - 1)
        for i, byte in enumerate(data):
            self._write(REG_DATA_IN + i, byte)
        self.wait_write_done()
        self._write(REG_COMMAND, CMD_PROGRAM)
        self.wait_write_done()
        self.wait_idle()

    def write_image(self, image, progress=None):
        """Halt, erase, program with per-chunk read-back, protect, full verify."""
        if check_image(image):
            raise FlashError("image failed validation: " + "; ".join(check_image(image)))
        self.halt_mcu()
        try:
            self.unprotect()
            for sector in range(OCM_BASE, OCM_END, SECTOR):
                self.erase_sector(sector)
                if progress:
                    progress("erase", sector - OCM_BASE + SECTOR, OCM_SIZE)
            self.protect()
            time.sleep(0.1)
            self.unprotect()
            for offset in range(0, OCM_SIZE, CHUNK):
                address = OCM_BASE + offset
                data = image[offset:offset + CHUNK]
                if data != b"\xff" * CHUNK:        # erased flash already reads 0xFF
                    self.program_chunk(address, data)
                if self.read_chunk(address) != data:
                    raise FlashError(f"read-back mismatch at {address:#06x}")
                if progress:
                    progress("program", offset + CHUNK, OCM_SIZE)
            self.protect()
            final = self.read(OCM_BASE, OCM_SIZE)
            if final != image:
                bad = next(i for i in range(OCM_SIZE) if final[i] != image[i])
                raise FlashError(f"final verify failed at {OCM_BASE + bad:#06x}")
        finally:
            self.resume_mcu()


# --- command line -----------------------------------------------------------------

def service_active(name):
    return subprocess.run(["systemctl", "is-active", "--quiet", name]).returncode == 0


def owner():
    uid = int(os.environ.get("SUDO_UID", os.getuid()))
    gid = int(os.environ.get("SUDO_GID", os.getgid()))
    user = os.environ.get("SUDO_USER")
    return uid, gid, os.path.expanduser(f"~{user}" if user else "~")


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


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def load_reference(path):
    return read_file(path) if path and os.path.exists(path) else None


def require_root():
    if os.geteuid():
        sys.exit("Run as root.")


RECOVERY_STATES = (0x04, 0x05)


def preflight(mailbox, recovery=False):
    running = [s for s in SERVICES if service_active(s)]
    if running:
        sys.exit("Stop these first (they also talk to the bridge): sudo systemctl stop " + " ".join(running))
    state = mailbox.display_state()
    if state in IDLE_STATES:
        return
    if not recovery:
        sys.exit(f"EC display state is {state:#04x}; the mailbox only works in 0x16/0x19 (panel on and idle)."
                 + (" The EC is waiting for the bridge firmware: if it is broken, add --recovery."
                    if state in RECOVERY_STATES else ""))
    if state not in RECOVERY_STATES:
        sys.exit(f"EC display state is {state:#04x}; --recovery only applies to states 4/5 "
                 "(EC waiting for a bridge firmware that never reports ready).")
    for attempt in range(5):
        mailbox.force_idle()
        time.sleep(0.05)
        state = mailbox.display_state()
        if state in IDLE_STATES:
            print(f"RECOVERY: EC moved from its bridge-wait loop to idle ({state:#04x}).")
            return
    sys.exit(f"RECOVERY: could not move the EC to idle (state {state:#04x}).")


def install_signal_handlers():
    import signal

    def stop(signum, frame):
        raise SystemExit(f"stopped by signal {signum}")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)


def confirm(prompt):
    if not sys.stdin.isatty():
        sys.exit("This command needs an interactive terminal to confirm.")
    answer = input(f"{prompt}\nType FLASH to continue, anything else to stop: ")
    if answer.strip() != "FLASH":
        sys.exit("Stopped; nothing was written.")


def timestamp():
    return time.strftime("%Y%m%d-%H%M%S")


def make_progress(began):
    def progress(*args):
        stage, done, total = args if len(args) == 3 else ("read", *args)
        if done % 0x400 == 0 or done == total:
            rate = done / max(time.monotonic() - began, 1e-6)
            print(f"\r  {stage:8} {done:#07x}/{total:#07x} bytes  ({rate:.0f} B/s)   ", end="", flush=True)
    return progress


def compare(data, reference):
    diffs = [i for i in range(min(len(data), len(reference))) if data[i] != reference[i]]
    if len(data) != len(reference):
        return f"sizes differ ({len(data):#x} vs {len(reference):#x})"
    return "byte-identical" if not diffs else f"differs in {len(diffs)} bytes, first at offset {diffs[0]:#06x}"


def cmd_dump(args):
    reference = load_reference(args.reference)
    start, length = args.start, args.length
    if start % CHUNK or length % CHUNK or length <= 0 or start + length > FLASH_LIMIT:
        sys.exit("start/length must be multiples of 32 and stay below 0x10000.")
    require_root()
    mailbox = Mailbox()
    try:
        preflight(mailbox, args.recovery)
        reader = FlashReader(mailbox)
        if args.probe:
            narrow = reader.read_chunk(start, wide=False)
            wide = reader.read_chunk(start, wide=True)
            print(f"8-bit reads  @ {start:#06x}: {narrow.hex(' ')}")
            print(f"32-bit reads @ {start:#06x}: {wide.hex(' ')}")
            print("8-bit and 32-bit reads", "AGREE" if narrow == wide else "DIFFER")
            if reference and OCM_BASE <= start < OCM_END:
                offset = start - OCM_BASE
                expected = reference[offset:offset + CHUNK]
                print(f"BIOS image   @ {offset:#06x}: {expected.hex(' ')}")
                print("matches the BIOS copy" if narrow == expected else "DIFFERS from the BIOS copy")
            print(f"controller status after reads: {reader.wait_idle():#04x}")
            print("\nCheck the OLED. If it still looks normal, run without --probe.")
            return 0
        reader.wide = not args.narrow
        began = time.monotonic()
        print(f"Reading bridge flash {start:#06x}..{start + length - 1:#06x}"
              f"{' (each chunk twice)' if args.verify else ''}")
        data = reader.read(start, length, verify=args.verify, progress=make_progress(began))
        print(f"\n  done in {time.monotonic() - began:.1f} s")
    finally:
        mailbox.close()
    path = save(data, f"bridge-flash-{start:05x}-{start + length:05x}-{timestamp()}.bin")
    print(f"Saved {path}")
    if (start, length) == (OCM_BASE, OCM_SIZE):
        problems = check_image(data)
        print("OCM image:", describe_image(data))
        print("  valid (size, CRC, reset vector)" if not problems else "  PROBLEMS: " + "; ".join(problems))
        if reference:
            print("  compared with the BIOS copy:", compare(data, reference))
    elif start == 0:
        nonblank = sum(1 for b in data if b != 0xFF)
        print(f"  {nonblank} of {len(data)} bytes are not 0xff")
        print("  first 64 bytes:", data[:64].hex(" "))
    return 0


def cmd_verify(args):
    image = read_file(args.image)
    problems = check_image(image)
    print("Image:", describe_image(image) if len(image) == OCM_SIZE else "", "valid" if not problems else problems)
    require_root()
    mailbox = Mailbox()
    try:
        preflight(mailbox, args.recovery)
        reader = FlashReader(mailbox)
        print("Registers the write path will use (read only):")
        print(f"  0x01:0x05 (controller status) = {reader._read(REG_STATUS):#04x}")
        print(f"  0x01:0x4B (status-write enable) = {reader._read(REG_WP):#04x}")
        print(f"  0x01:0x89 (MCU control)        = {reader._read(REG_MCU):#04x}")
        print(f"  0x31:0x40 (MCU control 2)      = {reader._read(REG_MCU2, PAGE_MCU2):#04x}")
        print(f"  0x01:0x38 (last SPI status)    = {reader._read(REG_SR_READ):#04x}")
        began = time.monotonic()
        data = reader.read(OCM_BASE, OCM_SIZE, progress=make_progress(began))
        print(f"\n  read in {time.monotonic() - began:.1f} s")
    finally:
        mailbox.close()
    print("Bridge flash vs image:", compare(data, image))
    return 0 if data == image else 1


def inhibit_sleep():
    """Re-run this command under systemd-inhibit (once), so nothing suspends or
    powers off the Deck while the bridge flash is being written."""
    if os.environ.get("DECKSIGHT_BRIDGE_INHIBITED") == "1":
        return
    env = dict(os.environ, DECKSIGHT_BRIDGE_INHIBITED="1")
    command = ["systemd-inhibit", "--what=sleep:idle:shutdown:handle-power-key:handle-suspend-key:"
               "handle-hibernate-key:handle-lid-switch", "--who=decksight-bridge-flash",
               "--why=Writing the display bridge firmware", "--mode=block",
               sys.executable] + sys.argv
    os.execvpe("systemd-inhibit", command, env)


def run_write(image, simulate_from=None, recovery=False, save_backup=True, confirmed=False, notes=True):
    """Write image to the bridge. save_backup=False (--no-backup) still reads the
    current firmware, to compare and to skip an identical write, but doesn't save
    it. confirmed=True: the caller already asked for FLASH. notes=False: leave
    the follow-up advice to the caller."""
    if simulate_from is not None:
        flash = bytearray(b"\xff" * FLASH_LIMIT)
        flash[OCM_BASE:OCM_END] = simulate_from
        flash[0:16] = b"\x5a" * 16         # stand-in for whatever lives below 0x1000
        bridge = SimulatedBridge(flash)
        mailbox = SimulatedMailbox(bridge)
        writer = FlashWriter(mailbox)
        began = time.monotonic()
        writer.write_image(image, progress=make_progress(began))
        print()
        ok = bytes(bridge.flash[OCM_BASE:OCM_END]) == image
        untouched = bytes(bridge.flash[:OCM_BASE]) == bytes(flash[:OCM_BASE])
        print(f"Simulation: OCM region {'matches the image' if ok else 'WRONG'}; "
              f"flash below 0x1000 {'untouched' if untouched else 'MODIFIED'}; "
              f"protection {'restored' if bridge.sr == SR_PROTECT else 'NOT restored'}; "
              f"MCU control 2 {'restored' if bridge.regs[PAGE_MCU2, REG_MCU2] == 0x20 else 'NOT restored'}")
        print(f"  {mailbox.ops} mailbox operations; on the Deck that is about "
              f"{mailbox.ops * SECONDS_PER_OP / 60:.1f} minutes")
        return 0 if ok and untouched else 1

    require_root()
    inhibit_sleep()
    if not save_backup:
        warn_no_stock_backup()
    mailbox = Mailbox()
    try:
        preflight(mailbox, recovery)
        writer = FlashWriter(mailbox)
        print("Reading the current bridge firmware" + (" for a backup..." if save_backup else " to compare..."))
        current = writer.read(OCM_BASE, OCM_SIZE, progress=make_progress(time.monotonic()))
        print()
        state = f"{describe_image(current)}; {'valid' if not check_image(current) else 'NOT a valid image'}"
        if save_backup:
            path = save(current, f"bridge-flash-01000-09000-before-write-{timestamp()}.bin")
            print(f"Backup saved: {path}\n  {state}")
        else:
            path = "not saved (--no-backup)"
            print(f"Current firmware (not saved, --no-backup): {state}")
        print("New image:  ", describe_image(image))
        print("Current vs new:", compare(current, image))
        if current == image:
            print("\nThe bridge already has this firmware: nothing to write.")
            return 0
        if not confirmed:
            confirm("\nThis erases and rewrites the bridge firmware (flash 0x1000-0x8FFF).\n"
                    "The internal display may freeze or go dark until you power-cycle the Deck.\n"
                    "Do not suspend, shut down or touch the power button until it finishes.")
        began = time.monotonic()
        try:
            writer.write_image(image, progress=make_progress(began))
        except (FlashError, PermissionError, TimeoutError) as error:
            print(f"\n\nWRITE FAILED: {error}")
            print("DO NOT REBOOT. The previous firmware is still running from the bridge's RAM.")
            print("Run the same command again. Your backup is", path)
            return 2
        print(f"\n  written and verified in {time.monotonic() - began:.1f} s")
    finally:
        mailbox.close()
    if notes:
        print_write_notes(image)
    return 0


def print_write_notes(image):
    print("\nDone. Shut the Deck down completely, then power it on, so the bridge loads the new firmware.")
    if image[0x102] in NATIVE_BRIGHTNESS_BUILDS:
        print("This image sets the brightness itself: DeckSight Brightness Control must stay removed "
              "(see BRIDGE-FIX.md step 1).")
    else:
        print("If brightness control isn't running afterwards: sudo systemctl enable --now decksight-brightnessctrl")
    if image[0x102] in PROBE_BUILDS:
        print("E12-E22 test build: Fix v3, plus tools/decksight-panel-probe.py (nothing changes until it is used).")
    if image[0x102] == READS_BUILD:
        print("Fix v3.1: Fix v3 plus the panel reader (tools/decksight-panel-read.py; nothing changes until it is used).")
    if image[0x102] == V32_BUILD:
        print("Fix v3.2: Fix v3.1, and the bridge starts the panel itself after every power-up (wake "
              "from sleep, boot, Game/Desktop switch): about 0.2-0.3 s more black there. "
              "Check: sudo python3 tools/decksight-brightness.py status")
    if image[0x102] == NO_DIMMING_BUILD:
        print("E26 test: Fix v3.2 with the panel's dimming off (53 61): brightness changes take effect at once "
              "instead of fading. Back to Fix v3.2: write firmware/decksight-fix-v3.2.bin")
    if image[0x102] == V33_BUILD:
        print("Fix v3.3: Fix v3.2 with the panel's dimming off (brightness changes take effect at once), and "
              "the firmware carries its name. Check: sudo python3 tools/decksight-brightness.py status")
    if image[0x102] in (HBR2_BUILD, READS_BUILD, V32_BUILD, NO_DIMMING_BUILD, V33_BUILD, *PROBE_BUILDS):
        print("For 81-90 Hz in Game Mode: cp Gamescope/DeckSight.lua ~/.config/gamescope/scripts/DeckSight.lua")
    print("Fix v1-v3 don't need decksight-panel. To remove it: sudo bash tools/install-panel-service.sh uninstall")
    print("(Only the stock bridge firmware needs it, for the older software fix.)")


def warn_no_stock_backup():
    if not (os.path.exists(STOCK_IMAGE) or stock_backup()):
        print("WARNING: --no-backup, and there is no stock bridge backup in ~/decksight-bridge.\n"
              "  'restore' needs one to go back to the stock firmware. Without one, going back means\n"
              "  'bios-restore-request' (only works while the bridge isn't starting) or another Deck's backup.\n"
              "  To make one, run this without --no-backup while the stock firmware is still on the bridge.")


def cmd_write(args):
    image = read_file(args.image)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    if image[0x102] in BROKEN_BUILDS and not args.simulate:
        sys.exit(f"Refusing: build {image[0x102]:#04x}: {BROKEN_BUILDS[image[0x102]]}")
    if args.simulate:
        start = read_file(args.simulate_from) if args.simulate_from else bytes(
            random.Random(1).randrange(256) for _ in range(OCM_SIZE))
        return run_write(image, simulate_from=start)
    return run_write(image, recovery=args.recovery, save_backup=not args.no_backup)


def stock_backup():
    """Newest backup in ~/decksight-bridge whose contents are the stock v1.06.04
    image (so a backup taken after flashing a fix is never picked)."""
    import glob
    import hashlib
    _, _, home = owner()
    for path in sorted(glob.glob(os.path.join(home, "decksight-bridge", "bridge-flash-01000-09000-*.bin")),
                       key=os.path.getmtime, reverse=True):
        if hashlib.sha256(read_file(path)).hexdigest() == STOCK_SHA256:
            return path
    return None


def cmd_restore(args):
    path = args.image
    if path is None:
        path = STOCK_IMAGE if os.path.exists(STOCK_IMAGE) else stock_backup()
        if path is None:
            sys.exit("No stock image found: run 'dump' on the stock bridge first, or pass --image FILE.")
        print(f"Stock image: {path}")
    image = read_file(path)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    if args.simulate:
        return run_write(image, simulate_from=bytes(random.Random(2).randrange(256) for _ in range(OCM_SIZE)))
    return run_write(image, recovery=args.recovery, save_backup=not args.no_backup)


def sha256(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def fix_v3_image(build=False):
    """The Fix v3.3 image: the copy in the repository, or (build=True) built here
    from the stock image with ocm_patch.py. Either way it must match FIX_V3_SHA256."""
    if not build:
        if not os.path.exists(FIX_V3_IMAGE):
            sys.exit(f"{FIX_V3_IMAGE} is missing: update the repository, or use --build.")
        image, source = read_file(FIX_V3_IMAGE), os.path.relpath(FIX_V3_IMAGE, REPO)
    else:
        base = STOCK_IMAGE if os.path.exists(STOCK_IMAGE) else stock_backup()
        if base is None:
            sys.exit("--build needs a stock bridge backup in ~/decksight-bridge: run 'dump' on the stock "
                     "firmware first, or leave out --build to use the repository's copy.")
        sys.path.insert(0, os.path.join(HERE, "bios"))
        import ocm_patch
        try:
            image = ocm_patch.build(read_file(base), **FIX_V3_OPTIONS).finish()
        except ocm_patch.PatchError as error:
            sys.exit(f"Building Fix v3.3 from {base} failed: {error}")
        source = f"built from {base}"
    if sha256(image) != FIX_V3_SHA256:
        sys.exit(f"Refusing: the Fix v3.3 image ({source}) has SHA-256 {sha256(image)}, expected {FIX_V3_SHA256}.")
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    return image, source


def old_services(home):
    """What install-v3 would remove (only things that are there)."""
    found = []
    if any(os.path.exists(p) for p in BRIGHTNESSCTRL_FILES) or service_active("decksight-brightnessctrl.service"):
        found.append(("brightnessctrl", "DeckSight Brightness Control (decksight-brightnessctrl)"))
    if any(os.path.exists(p) for p in PANEL_FILES) or service_active("decksight-panel.service"):
        found.append(("panel", "the old panel service (decksight-panel)"))
    if any(os.path.exists(os.path.join(home, p)) for p in WRANGLER_FILES):
        found.append(("wrangler", "brightness-wrangler (your user service)"))
    return found


def run_quiet(command):
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return done.returncode, done.stdout.strip()


def remove_old_services(found, uid, home):
    keys = {key for key, _ in found}
    if "brightnessctrl" in keys:
        run_quiet(["systemctl", "disable", "--now", "decksight-brightnessctrl.service"])
        for p in BRIGHTNESSCTRL_FILES:
            if os.path.exists(p):
                os.remove(p)
        run_quiet(["systemctl", "daemon-reload"])
        print("  removed DeckSight Brightness Control")
    if "panel" in keys:
        rc, output = run_quiet(["bash", PANEL_SCRIPT, "uninstall"])
        if rc:
            sys.exit(f"Removing decksight-panel failed (nothing was flashed):\n{output}")
        print("  removed decksight-panel")
    if "wrangler" in keys:
        user = os.environ["SUDO_USER"]
        bus = f"/run/user/{uid}"
        run_quiet(["runuser", "-u", user, "--", "env", f"XDG_RUNTIME_DIR={bus}",
                   f"DBUS_SESSION_BUS_ADDRESS=unix:path={bus}/bus",
                   "systemctl", "--user", "disable", "--now", "brightness-wrangler.service"])
        for p in WRANGLER_FILES:
            if os.path.exists(os.path.join(home, p)):
                os.remove(os.path.join(home, p))
        print("  removed brightness-wrangler")


def install_lua(uid, gid, home):
    """Copy the 40-90 Hz Game Mode script into place, keeping the user's current
    one as DeckSight.lua.before-fix-v3 (only the first time). Returns a summary."""
    folder = os.path.join(home, ".config", "gamescope", "scripts")
    for p in (os.path.join(home, ".config"), os.path.dirname(folder), folder):
        if not os.path.isdir(p):
            os.mkdir(p)
            os.chown(p, uid, gid)
    target = os.path.join(folder, "DeckSight.lua")
    new = read_file(FIX_V3_LUA)
    if os.path.exists(target) and read_file(target) == new:
        return f"{target} is already the 40-90 Hz script"
    kept = ""
    if os.path.exists(target) and not os.path.exists(target + LUA_KEEP_SUFFIX):
        os.rename(target, target + LUA_KEEP_SUFFIX)
        kept = f" (your previous script is kept as {target + LUA_KEEP_SUFFIX})"
    with open(target, "wb") as f:
        f.write(new)
    os.chown(target, uid, gid)
    return f"installed {target}{kept}"


def cmd_install_v3(args):
    image, source = fix_v3_image(args.build)
    if not os.path.exists(FIX_V3_LUA):
        sys.exit(f"{FIX_V3_LUA} is missing: update the repository.")
    if args.simulate:
        print(f"Fix v3.3 image: {source}\n  {describe_image(image)}; SHA-256 matches")
        print("Simulating the write only; no service, file or bridge is touched.")
        start = bytes(random.Random(3).randrange(256) for _ in range(OCM_SIZE))
        return run_write(image, simulate_from=start)
    require_root()
    if not os.environ.get("SUDO_USER") or os.environ.get("SUDO_USER") == "root":
        sys.exit("Run it with sudo from your normal user (it installs the Game Mode script in your home).")
    inhibit_sleep()
    uid, gid, home = owner()
    mailbox = Mailbox()                      # check the bridge can be reached before changing anything
    try:
        state = mailbox.display_state()
    finally:
        mailbox.close()
    if state not in IDLE_STATES and not (args.recovery and state in RECOVERY_STATES):
        sys.exit(f"EC display state is {state:#04x}: the bridge can't be reached now (nothing was changed)."
                 + (" If the bridge firmware is broken, add --recovery." if state in RECOVERY_STATES else ""))
    found = old_services(home)
    print("Fix v3.3 install. This will:")
    print("  1. remove " + (", ".join(what for _, what in found) if found
                            else "the old brightness/panel services (none found: nothing to remove)"))
    print(f"  2. flash Fix v3.3 ({source}), about 8 minutes;"
          + (" the current firmware is saved to ~/decksight-bridge first" if not args.no_backup
             else " the current firmware is NOT saved (--no-backup)"))
    print("  3. install the 40-90 Hz Game Mode script (Gamescope/DeckSight.lua)")
    if args.no_backup:
        warn_no_stock_backup()
    confirm("\nThe internal display may freeze or go dark while the bridge is written.\n"
            "Do not suspend, shut down or touch the power button until it says Done.")
    print("\n1. Removing the old services")
    remove_old_services(found, uid, home)
    if not found:
        print("  nothing to remove")
    print("\n2. Flashing Fix v3.3")
    rc = run_write(image, recovery=args.recovery, save_backup=not args.no_backup, confirmed=True, notes=False)
    if rc:
        print("\nThe old services are removed, but Fix v3.3 isn't written. Run the same command again "
              "(DO NOT REBOOT first).")
        return rc
    print("\n3. Game Mode script\n  " + install_lua(uid, gid, home))
    print("\nDone. Now shut down fully (a restart isn't enough):  sudo systemctl poweroff")
    print("Wait 10 seconds, then turn the Deck on. Brightness and the 40-90 Hz range work from then on.")
    print("Don't install DeckSight Brightness Control again: untick it if you rerun DeckSight's install.sh.")
    return 0


def cmd_i2ec_status(args):
    require_root()
    port = DevPort()
    try:
        ec = I2ec(port)
        print("EC host I2C engine (pure reads; nothing acquired or written):")
        for address, name in ((ENG_CTRL, "0x1060 control"), (ENG_PORT, "0xCC00 port"),
                              (ENG_ENABLE, "0xCE00 enable"), (ENG_START, "0xCE01 start/busy"),
                              (ENG_RESULT, "0xCE0B result"), (DISPLAY_STATE, "0x0FD2 EC display state")):
            print(f"  {name:24} = {ec.read(address):#04x}")
        print("  0xCE00-0xCE0B:", " ".join(f"{ec.read(a):02x}" for a in range(0xCE00, 0xCE0C)))
    finally:
        port.close()
    return 0


def cmd_i2ec_survey(args):
    require_root()
    port = DevPort()
    try:
        ec = I2ec(port)
        passes = []
        for n in range(2):
            passes.append({a: i2ec_survey_read(ec, a) for lo, hi in SURVEY_RANGES for a in range(lo, hi)})
            if n == 0:
                time.sleep(1.0)
        first, second = passes
        print("EC memory survey (pure reads, two passes 1 s apart; '*' = changed between passes):")
        for lo, hi in SURVEY_RANGES:
            for row in range(lo, hi, 16):
                cells = " ".join(f"{first[a]:02x}{'*' if second[a] != first[a] else ' '}" for a in range(row, min(row + 16, hi)))
                print(f"  {row:#06x}: {cells}")
        changed = [a for a in first if first[a] != second[a]]
        print(f"{len(changed)} bytes changed between passes" + (f": {', '.join(hex(a) for a in changed[:16])}" if changed else ""))
    finally:
        port.close()
    return 0


def cmd_bios_restore_request(args):
    require_root()
    confirm("This sets extended CMOS byte 0xF9 to 1. On the next boot the BIOS re-flashes the\n"
            "stock bridge firmware, but ONLY if the bridge is not reporting ready (EC display\n"
            "state 4 or 5). The BIOS clears the byte again on that boot.")
    with open("/dev/port", "r+b", buffering=0) as port:
        port.seek(0x72); port.write(bytes([0xF9]))
        port.seek(0x73); port.write(bytes([0x01]))
        port.seek(0x72); port.write(bytes([0xF9]))
        port.seek(0x73); value = port.read(1)[0]
    print(f"CMOS 0xF9 = {value:#04x}. Reboot to let the BIOS act on it.")
    return 0 if value == 1 else 1


PROBE_REGISTERS = (0xBA, 0xBB, 0xBC, 0xBD)     # ticks lo/hi, loop passes lo/hi (fix2 layout)


def read_probe(mailbox):
    v = [mailbox.read8(PAGE, r) for r in PROBE_REGISTERS]
    return time.monotonic(), v[0] | v[1] << 8, v[2] | v[3] << 8


def cmd_counters(args):
    require_root()
    mailbox = Mailbox()
    try:
        preflight(mailbox)
        t0, ticks0, loops0 = read_probe(mailbox)
        time.sleep(args.seconds)
        t1, ticks1, loops1 = read_probe(mailbox)
    finally:
        mailbox.close()
    elapsed = t1 - t0
    ticks, loops = (ticks1 - ticks0) & 0xFFFF, (loops1 - loops0) & 0xFFFF
    print(f"0x01:0xBA-0xBD first read : ticks {ticks0:#06x}, loops {loops0:#06x}")
    print(f"               after {elapsed:.2f} s: ticks {ticks1:#06x}, loops {loops1:#06x}")
    if not ticks and not loops:
        print("Not counting: this firmware has no probe counters (stock), or the registers are not storage.")
        return 1
    print(f"Timer 0: {ticks / elapsed:.1f} ticks/s -> {1000 * elapsed / ticks:.3f} ms per tick" if ticks
          else "Timer 0: no ticks counted")
    print(f"Main loop: {loops / elapsed:.0f} passes/s" + ("  (16-bit counter may have wrapped: use a shorter --seconds)"
                                                         if loops / elapsed > 0xFFFF / max(args.seconds, 1e-3) * 0.9 else ""))
    return 0


FIX_ENABLE, FIX_STATE, FIX_DEADLINE, FIX_RESTARTS, FIX_REASON = 0xB9, 0xBE, 0xBF, 0xC1, 0xC2
FIX_DISABLED = 0xD1
FIX_STATES = {0x00: "idle", 0xA1: "video started, watching for the EC's own init",
              0xA2: "EC is initialising the panel, waiting for it to finish",
              0xA3: "EC finished, short pause before the restart", 0xA4: "cooling down after a restart",
              0xA5: "the driver has (or had) the panel off, waiting for its next video"}
FIX_REASONS = {0x00: "none yet", 0x01: "mode change (no EC init)", 0x02: "after the EC's own init",
               0x03: "panel switched back on, but no new video event was seen"}


def cmd_fix_status(args):
    require_root()
    mailbox = Mailbox()
    try:
        preflight(mailbox)
        version, name = decksight_version.read_live(mailbox)
        r = {reg: mailbox.read8(PAGE, reg) for reg in range(0xB9, 0xC3)}
    finally:
        mailbox.close()
    reason = r[FIX_REASON]
    print(f"bridge firmware: {decksight_version.describe(version, name)}")
    print(f"ticks {r[0xBA] | r[0xBB] << 8:#06x}  loop passes {r[0xBC] | r[0xBD] << 8:#06x}")
    print(f"state    {r[FIX_STATE]:#04x}  {FIX_STATES.get(r[FIX_STATE], '?')}")
    print(f"restarts {r[FIX_RESTARTS]} (8-bit, since power-on)")
    print(f"last     {reason:#04x}  {FIX_REASONS.get(reason & 0x7F, '?')}"
          + ("  -- NOT attempted: DSI host was not in video mode/running" if reason & 0x80 else ""))
    print(f"switch   {r[FIX_ENABLE]:#04x}  {'OFF (fix-off)' if r[FIX_ENABLE] == FIX_DISABLED else 'on'}")
    return 0


def set_fix(value):
    require_root()
    mailbox = Mailbox()
    try:
        preflight(mailbox)
        mailbox.write8(PAGE, FIX_ENABLE, value)
        now = mailbox.read8(PAGE, FIX_ENABLE)
    finally:
        mailbox.close()
    print(f"0x01:0xB9 = {now:#04x}: panel restart {'OFF' if now == FIX_DISABLED else 'on'} (until the next power cycle)")
    return 0 if now == value else 1


# Only offsets that Valve's Galileo firmware itself writes or reads (0xB9-0xC2),
# i.e. known to exist as registers on this chip family and unused by our stock
# OCM and EC. NOT the 0x80-0x8F block: on 2026-11-29 writing 0x5A to 0x01:0x80
# made the bridge stop answering I2C until a power cycle (0x89 in that block
# is the BIOS's MCU-halt control, so it is a system-control block).
REGTEST_OFFSETS = (0xB9, 0xBA, 0xBB, 0xBC, 0xBD, 0xBE, 0xBF, 0xC0, 0xC1, 0xC2)


def cmd_regtest(args):
    require_root()
    mailbox = Mailbox()
    results = []
    try:
        preflight(mailbox)
        for reg in REGTEST_OFFSETS:
            original = mailbox.read8(PAGE, reg)
            seen = []
            for pattern in (0x5A, 0xA5):
                mailbox.write8(PAGE, reg, pattern)
                seen.append(mailbox.read8(PAGE, reg))
            mailbox.write8(PAGE, reg, original)
            restored = mailbox.read8(PAGE, reg)
            results.append((reg, original, seen, restored))
    finally:
        mailbox.close()
    storage = []
    for reg, original, seen, restored in results:
        ok = seen == [0x5A, 0xA5]
        if ok:
            storage.append(reg)
        print(f"  0x01:{reg:#04x}  was {original:#04x}  read back {seen[0]:#04x}/{seen[1]:#04x}  "
              f"{'STORAGE' if ok else 'no'}{'' if restored == original else f'  (now {restored:#04x})'}")
    print("holds values:", " ".join(f"{r:#04x}" for r in storage) or "none")
    return 0


def cmd_check(args):
    data = read_file(args.file)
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
    dump.add_argument("--reference", default=STOCK_IMAGE, help="OCM image to compare against")
    dump.set_defaults(func=cmd_dump)

    verify = sub.add_parser("verify", help="compare bridge flash with an image (read-only)")
    verify.add_argument("image")
    verify.set_defaults(func=cmd_verify)

    write = sub.add_parser("write", help="erase and program the bridge firmware")
    write.add_argument("image")
    write.add_argument("--simulate", action="store_true", help="run on a simulated bridge only")
    write.add_argument("--simulate-from", help="starting flash contents for --simulate (e.g. a dump)")
    write.set_defaults(func=cmd_write)

    restore = sub.add_parser("restore", help="write the stock bridge firmware from the BIOS")
    restore.add_argument("--image", help="default: the BIOS copy if present, else your newest stock backup "
                                         "in ~/decksight-bridge")
    restore.add_argument("--simulate", action="store_true", help="run on a simulated bridge only")
    restore.set_defaults(func=cmd_restore)

    request = sub.add_parser("bios-restore-request", help="ask the BIOS to re-flash stock on next boot")
    request.set_defaults(func=cmd_bios_restore_request)

    check = sub.add_parser("check", help="validate an OCM image file (offline)")
    check.add_argument("file")
    check.set_defaults(func=cmd_check)

    install = sub.add_parser("install-v3", help="Fix v3.3 in one step: remove the old brightness/panel "
                             "services, flash Fix v3, install the 40-90 Hz Game Mode script")
    install.add_argument("--build", action="store_true", help="build Fix v3 here from your stock backup "
                         "instead of using firmware/decksight-fix-v3.3.bin (same SHA-256 either way)")
    install.add_argument("--simulate", action="store_true", help="check the image and run the write on a "
                         "simulated bridge only; changes nothing")
    install.set_defaults(func=cmd_install_v3)

    for command in (dump, verify, write, restore, install):
        command.add_argument("--recovery", action="store_true",
                             help="bridge firmware broken (EC stuck in state 4/5): force the EC idle first")
    for command in (write, restore, install):
        command.add_argument("--no-backup", action="store_true",
                             help="don't save the current firmware before writing (it is still read, to "
                                  "compare); warns if you have no stock backup")

    status = sub.add_parser("i2ec-status", help="read the EC host I2C engine registers (pure reads)")
    status.set_defaults(func=cmd_i2ec_status)
    counters = sub.add_parser("counters", help="read the probe counters twice (read-only)")
    counters.add_argument("--seconds", type=float, default=1.0)
    counters.set_defaults(func=cmd_counters)

    fix_status = sub.add_parser("fix-status", help="read the bridge panel-restart state (read-only)")
    fix_status.set_defaults(func=cmd_fix_status)
    fix_off = sub.add_parser("fix-off", help="switch the bridge panel restart off until reboot")
    fix_off.set_defaults(func=lambda args: set_fix(FIX_DISABLED))
    fix_on = sub.add_parser("fix-on", help="switch the bridge panel restart back on")
    fix_on.set_defaults(func=lambda args: set_fix(0x00))

    regtest = sub.add_parser("regtest", help="find page-1 offsets that hold a value")
    regtest.set_defaults(func=cmd_regtest)

    survey = sub.add_parser("i2ec-survey", help="read the EC memory around the engine (pure reads)")
    survey.set_defaults(func=cmd_i2ec_survey)

    args = parser.parse_args(argv)
    install_signal_handlers()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
