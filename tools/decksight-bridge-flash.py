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

Writing commands (each asks you to type FLASH first):
  write IMAGE          erase and program the OCM region with IMAGE
  restore              write the stock image extracted from the BIOS
  write IMAGE --simulate   run the whole write sequence on a simulated bridge
  bios-restore-request set CMOS 0xF9 = 1 so the BIOS re-flashes the stock OCM
                       on the next boot (only acts if the bridge is not ready)

Transports (--transport, default mailbox):
  mailbox  the EC firmware's ANX mailbox. Needs the EC idle (display on).
  i2ec     the BIOS driver's own path: I2EC (ports 0x2E/0x2F) into an EC
           hardware I2C engine at 0xCE00 that the EC firmware never uses.
           Works whatever state the EC's display code is in, so it is the
           recovery path if the bridge firmware is ever broken (--recovery).
  i2ec-status          read the engine's registers (pure reads, no acquire)
  i2ec-survey          read 0x1050-0x106F, 0xCC00-0xCC0F, 0xCE00-0xCEFF twice
                       (pure reads) to see what that EC memory really is
  i2ec-release         release the engine, ONLY if it is currently acquired
                       (0x1060 = 0x80); otherwise does nothing

Before any bridge access:
  sudo systemctl stop decksight-brightnessctrl decksight-panel
and afterwards:
  sudo systemctl start decksight-brightnessctrl decksight-panel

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
STOCK_IMAGE = "/home/deck/Dev/rea-work/bios/ocm_stock.bin"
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
    return f"version header {version}, CRC {crc:#010x}, reset vector ljmp {data[1]:02x}{data[2]:02x}"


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


# --- I2EC transport (the BIOS driver's path) ---------------------------------------
# SuperIO index/data 0x2E/0x2F -> D2 registers 0x10/0x11 (EC address low/high)
# and 0x12 (data). From ANX7580OCMflash fcn 0x10930 (acquire/release) and
# 0x10AD0 (transfer). The bridge sits behind I2C 0x47 (register 0 = page) and
# 0x43 (register/data).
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
EC_WRITABLE = frozenset({ENG_CTRL, ENG_PORT} | set(range(0xCE00, 0xCE0C)) | set(range(0xCE80, 0xCEA0)))
EC_READABLE = frozenset(EC_WRITABLE | set(range(0xCEB0, 0xCEC0)) | {DISPLAY_STATE})
I2EC_TIMEOUT = 0.1
I2EC_ATTEMPTS = 3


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
    """EC-internal address space through D2. Only EC_READABLE/EC_WRITABLE."""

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

    def write(self, address, value):
        if address not in EC_WRITABLE:
            raise PermissionError(f"refusing EC write at {address:#06x}")
        self._address(address)
        self._d2_write(D2_DATA, value)


SURVEY_RANGES = ((0x1050, 0x1070), (0xCC00, 0xCC10), (0xCE00, 0xCF00))


def i2ec_survey_read(ec, address):
    """Pure read for the survey only; writes stay restricted to EC_WRITABLE."""
    if not any(lo <= address < hi for lo, hi in SURVEY_RANGES):
        raise PermissionError(f"refusing EC read at {address:#06x}")
    ec._address(address)
    ec._d2_select(D2_DATA)
    return ec.port.inb(SIO_DATA)


def i2ec_release(ec):
    """The BIOS's release, in its order. NOTE: these locations are not zero
    before an acquire (seen live: 0xCC00 = 0x19, 0xCE00 = 0xF4), so this is
    the BIOS's end state, not a restore. Only call it after our own acquire."""
    ec.write(ENG_PORT, 0x00)
    ec.write(ENG_ENABLE, 0x00)
    ec.write(ENG_CTRL, 0x00)


class I2ecTransport:
    """Bridge register access through the EC's host I2C engine. Same interface
    as Mailbox. Acquires the engine on open; close() always releases it."""

    def __init__(self, port=None):
        self.port = port or DevPort()
        self.ec = I2ec(self.port)
        self.ops = 0
        self.acquired = False
        try:
            for address, value in ((ENG_CTRL, 0x10), (ENG_CTRL, 0x80), (ENG_ENABLE, 0x01), (ENG_PORT, 0x80)):
                self.acquired = True
                self.ec.write(address, value)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.acquired:
            self.acquired = False
            i2ec_release(self.ec)
        if isinstance(self.port, DevPort):
            self.port.close()

    def display_state(self):
        return self.ec.read(DISPLAY_STATE)

    def transfer(self, address7, data, read_length):
        if len(data) > 0x20 or read_length > 0x10:
            raise ValueError("transfer too long for the engine buffers")
        for attempt in range(I2EC_ATTEMPTS):
            if self.ec.read(ENG_START):
                raise FlashError("EC I2C engine busy")
            for i, byte in enumerate(data):
                self.ec.write(ENG_WBUF + i, byte)
            for address, value in ((ENG_ENABLE, 0x01), (ENG_RLEN_HI, 0x00), (ENG_RLEN_LO, read_length),
                                   (ENG_WLEN_HI, 0x00), (ENG_WLEN_LO, len(data)),
                                   (ENG_WPTR, ENG_WBUF >> 8), (ENG_WPTR + 1, ENG_WBUF & 0xFF),
                                   (ENG_RPTR, ENG_RBUF >> 8), (ENG_RPTR + 1, ENG_RBUF & 0xFF),
                                   (ENG_MISC, 0x00), (ENG_START, address7 << 1)):
                self.ec.write(address, value)
            self.ops += 1
            deadline = time.monotonic() + I2EC_TIMEOUT
            while self.ec.read(ENG_START):
                if time.monotonic() > deadline:
                    raise FlashError(f"EC I2C engine did not finish (I2C {address7:#04x})")
            if self.ec.read(ENG_RESULT) == 0x01:
                return bytes(self.ec.read(ENG_RBUF + i) for i in range(read_length))
        raise FlashError(f"I2C {address7:#04x} transfer failed {I2EC_ATTEMPTS} times "
                         f"(result {self.ec.read(ENG_RESULT):#04x})")

    def _select(self, page):
        self.transfer(I2C_PAGE_SELECT, bytes([0x00, page]), 0)

    def read8(self, page, register):
        self._select(page)
        return self.transfer(I2C_REGISTERS, bytes([register]), 1)[0]

    def read32(self, page, register):
        self._select(page)
        return self.transfer(I2C_REGISTERS, bytes([register]), 4)

    def write8(self, page, register, value):
        self._select(page)
        self.transfer(I2C_REGISTERS, bytes([register, value]), 0)


class SimulatedPort:
    """SuperIO + D2 + the EC's host I2C engine, wired to a SimulatedBridge."""

    def __init__(self, bridge, display_state=0x16, busy_polls=2, fail_every=0):
        self.bridge = bridge
        self.mem = {address: 0 for address in EC_READABLE}
        self.mem[DISPLAY_STATE] = display_state
        self.sel = self.d2 = 0
        self.address = 0
        self.page = 0
        self.busy_polls = busy_polls
        self.busy = 0
        self.fail_every = fail_every
        self.transfers = 0
        self.ec_writes = []

    def outb(self, port, value):
        if port == SIO_INDEX:
            self.sel = value
        elif port == SIO_DATA and self.sel == SIO_INDEX:
            self.d2 = value
        elif port == SIO_DATA and self.sel == SIO_DATA:
            if self.d2 == D2_ADDR_HI:
                self.address = (self.address & 0xFF) | value << 8
            elif self.d2 == D2_ADDR_LO:
                self.address = (self.address & 0xFF00) | value
            elif self.d2 == D2_DATA:
                self._ec_write(self.address, value)

    def inb(self, port):
        if port == SIO_DATA and self.sel == SIO_DATA and self.d2 == D2_DATA:
            if self.address == ENG_START and self.busy:
                self.busy -= 1
                return self.mem[ENG_START] or 0x86
            if self.address == ENG_START:
                return 0
            return self.mem.get(self.address, 0xFF)
        return 0xFF

    def acquired(self):
        return self.mem[ENG_CTRL] == 0x80 and self.mem[ENG_ENABLE] == 0x01 and self.mem[ENG_PORT] == 0x80

    def _ec_write(self, address, value):
        self.ec_writes.append((address, value))
        self.mem[address] = value
        if address != ENG_START or not value:
            return
        self.transfers += 1
        self.busy = self.busy_polls
        if not self.acquired() or (self.fail_every and self.transfers % self.fail_every == 0):
            self.mem[ENG_RESULT] = 0x02
            return
        target = value >> 1
        wlen, rlen = self.mem[ENG_WLEN_LO], self.mem[ENG_RLEN_LO]
        data = [self.mem[ENG_WBUF + i] for i in range(wlen)]
        if target == I2C_PAGE_SELECT and wlen == 2 and data[0] == 0:
            self.page = data[1]
        elif target == I2C_REGISTERS and wlen == 2 and rlen == 0:
            self.bridge.write(self.page, data[0], data[1])
        elif target == I2C_REGISTERS and wlen == 1:
            for i in range(rlen):
                self.mem[ENG_RBUF + i] = self.bridge.read(self.page, data[0] + i)
        else:
            self.mem[ENG_RESULT] = 0x02
            return
        self.mem[ENG_RESULT] = 0x01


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


def open_transport(kind):
    return I2ecTransport() if kind == "i2ec" else Mailbox()


def preflight(transport, kind="mailbox", recovery=False):
    running = [s for s in SERVICES if service_active(s)]
    if running:
        sys.exit("Stop these first (they also talk to the bridge): sudo systemctl stop " + " ".join(running))
    state = transport.display_state()
    if state in IDLE_STATES:
        return
    if kind == "mailbox":
        sys.exit(f"EC display state is {state:#04x}; the mailbox only works in 0x16/0x19 "
                 "(panel on and idle). If the bridge firmware is broken, use --transport i2ec --recovery.")
    if not recovery:
        sys.exit(f"EC display state is {state:#04x}, not idle. Only continue with --recovery, "
                 "and only if the bridge firmware is broken.")
    print(f"RECOVERY: EC display state is {state:#04x}; continuing over I2EC.")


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
    mailbox = open_transport(args.transport)
    try:
        preflight(mailbox, args.transport, args.recovery)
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
    mailbox = open_transport(args.transport)
    try:
        preflight(mailbox, args.transport, args.recovery)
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


def run_write(image, simulate_from=None, kind="mailbox", recovery=False):
    if simulate_from is not None:
        flash = bytearray(b"\xff" * FLASH_LIMIT)
        flash[OCM_BASE:OCM_END] = simulate_from
        flash[0:16] = b"\x5a" * 16         # stand-in for whatever lives below 0x1000
        bridge = SimulatedBridge(flash)
        port = SimulatedPort(bridge) if kind == "i2ec" else None
        mailbox = I2ecTransport(port) if port else SimulatedMailbox(bridge)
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
        if port:
            mailbox.close()
            print(f"  {port.transfers} I2C transfers over I2EC; engine released: {not port.acquired()}")
            return 0 if ok and untouched and not port.acquired() else 1
        print(f"  {mailbox.ops} mailbox operations; on the Deck that is about "
              f"{mailbox.ops * SECONDS_PER_OP / 60:.1f} minutes")
        return 0 if ok and untouched else 1

    require_root()
    if os.environ.get("DECKSIGHT_BRIDGE_INHIBITED") != "1":
        env = dict(os.environ, DECKSIGHT_BRIDGE_INHIBITED="1")
        command = ["systemd-inhibit", "--what=sleep:idle:shutdown:handle-power-key:handle-suspend-key:"
                   "handle-hibernate-key:handle-lid-switch", "--who=decksight-bridge-flash",
                   "--why=Writing the display bridge firmware", "--mode=block",
                   sys.executable] + sys.argv
        os.execvpe("systemd-inhibit", command, env)
    mailbox = open_transport(kind)
    try:
        preflight(mailbox, kind, recovery)
        writer = FlashWriter(mailbox)
        print("Reading the current bridge firmware for a backup...")
        current = writer.read(OCM_BASE, OCM_SIZE, progress=make_progress(time.monotonic()))
        print()
        path = save(current, f"bridge-flash-01000-09000-before-write-{timestamp()}.bin")
        print(f"Backup saved: {path}\n  {describe_image(current)}; "
              f"{'valid' if not check_image(current) else 'NOT a valid image'}")
        print("New image:  ", describe_image(image))
        print("Current vs new:", compare(current, image))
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
    print("\nDone. Shut the Deck down completely, then power it on, so the bridge loads the new firmware.")
    print("Then restart the services: sudo systemctl start decksight-brightnessctrl decksight-panel")
    return 0


def cmd_write(args):
    image = read_file(args.image)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    if args.simulate:
        start = read_file(args.simulate_from) if args.simulate_from else bytes(
            random.Random(1).randrange(256) for _ in range(OCM_SIZE))
        return run_write(image, simulate_from=start, kind=args.transport)
    return run_write(image, kind=args.transport, recovery=args.recovery)


def cmd_restore(args):
    image = read_file(args.image)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    if args.simulate:
        return run_write(image, simulate_from=bytes(random.Random(2).randrange(256) for _ in range(OCM_SIZE)),
                         kind=args.transport)
    return run_write(image, kind=args.transport, recovery=args.recovery)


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


def cmd_i2ec_release(args):
    require_root()
    port = DevPort()
    try:
        ec = I2ec(port)
        control = ec.read(ENG_CTRL)
        if control != 0x80:
            print(f"0x1060 = {control:#04x}: the engine is not acquired, nothing to release.")
            return 0
        i2ec_release(ec)
        print("Released: 0xCC00, 0xCE00, 0x1060 =",
              " ".join(f"{ec.read(a):#04x}" for a in (ENG_PORT, ENG_ENABLE, ENG_CTRL)))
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
    restore.add_argument("--image", default=STOCK_IMAGE)
    restore.add_argument("--simulate", action="store_true", help="run on a simulated bridge only")
    restore.set_defaults(func=cmd_restore)

    request = sub.add_parser("bios-restore-request", help="ask the BIOS to re-flash stock on next boot")
    request.set_defaults(func=cmd_bios_restore_request)

    check = sub.add_parser("check", help="validate an OCM image file (offline)")
    check.add_argument("file")
    check.set_defaults(func=cmd_check)

    for command in (dump, verify, write, restore):
        command.add_argument("--transport", choices=("mailbox", "i2ec"), default="mailbox",
                             help="how to reach the bridge (default: mailbox)")
        command.add_argument("--recovery", action="store_true",
                             help="with --transport i2ec: allow a non-idle EC (broken bridge firmware)")

    status = sub.add_parser("i2ec-status", help="read the EC host I2C engine registers (pure reads)")
    status.set_defaults(func=cmd_i2ec_status)
    survey = sub.add_parser("i2ec-survey", help="read the EC memory around the engine (pure reads)")
    survey.set_defaults(func=cmd_i2ec_survey)
    release = sub.add_parser("i2ec-release", help="release the engine, only if it is acquired")
    release.set_defaults(func=cmd_i2ec_release)

    args = parser.parse_args(argv)
    if getattr(args, "recovery", False) and args.transport != "i2ec":
        parser.error("--recovery needs --transport i2ec")
    install_signal_handlers()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
