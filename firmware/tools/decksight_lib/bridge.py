"""Read and write the DeckSight bridge's firmware (decksight.py install, backup,
restore, write, bios-restore-request).

The ANX7580 bridge runs its own 8051 firmware ("OCM", 32 KB at bridge-flash
offset 0x1000) from its own SPI flash. This reaches that flash through the EC's
ANX mailbox (physical 0xFE700BA4) with the same flash-controller sequence as the
BIOS driver ANX7580OCMflash. Every write is checked against an allow-list, every
chunk is read back, and the image's CRC, size and reset vector are checked first.

Recovery (--recovery): if the bridge firmware is broken, the EC loops in display
states 4/5 and the mailbox (which only runs in 0x16/0x19) is unavailable.
--recovery then sets EC 0x0FD2 = 0x16, after which the mailbox works again
(checked against the real EC code in the emulator). It refuses in any other state.

If a write fails part-way, DO NOT REBOOT: the old firmware is still running from
the bridge's RAM, so run the same command again.
"""

import mmap
import os
import random
import shlex
import shutil
import subprocess
import sys
import time
import zlib

from . import version as decksight_version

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
NATIVE_BRIGHTNESS_BUILDS = decksight_version.NATIVE_BRIGHTNESS_BUILDS
FIX_BUILD = 0xCE                    # Fix v3.8 (Fix v3.5, 0xFE, is withdrawn: see V36_OPTIONS)
STOCK_SHA256 = "ee18a7cee281ffc31587f989445ad49b16579b64a6519a5c625a39b293aba9cf"   # stock OCM v1.06.04

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
FIRMWARE = os.path.dirname(TOOLS)
REPO = os.path.dirname(FIRMWARE)
# Fix v3.6 (2026-12-17) = Fix v3.3 (E28) with the brightness range tuned on E35: top 0x09E8 (r04: 0x900; the
# panel is no brighter above it with 53 61), bottom 0x0005 (was 0x280; no dimmer below it), and every
# diagnostic built in, idle until a tool uses it. Fix v3.5 (E31 = Fix v3.3 + the panel
# oscillator trim CE 06) fixed 90 Hz touch but turned the screen green below ~16% brightness, and 90 Hz
# touch can't be fixed (the panel's ~176 kHz line rate; firmware/TOUCH-TIMING-RESULTS.md), so it is
# withdrawn and the Game Mode range is 40-85 Hz.
V36_OPTIONS = dict(version_build=0xC4, brightness_max=0x09E8, brightness_min=0x0005, panel_probe=True, panel_reads=True, panel_restart=True, fast_restart=True, native_brightness=True,
                   advertise_oled=True, follow_panel_enable=True, bridge_start=True, advertise_hbr2=True,
                   panel_dimming=False, panel_writes=True, panel_diag=True, brightness_raw=True, panel_tests=True,
                   name="DeckSight Fix v3.6")
# Fix v3.7 (2026-12-19) = Fix v3.6 + the bridge's own EDID (the Game Mode script's modes, the measured
# colours, peak 488), the HBM1 range (53 E0) with the top just under where a sudden white screen gives
# rolling bars, and a measured brightness curve. Tested as E39 (0xC9); only the names and build differ.
# Kept so it still rebuilds byte for byte (firmware/decksight-fix-v3.7.bin); E40-E42 are built on it.
V37_IMAGE = os.path.join(FIRMWARE, "decksight-fix-v3.7.bin")
V37_SHA256 = "edfa7c50aabf92ff10622c78f8a8553ca70d172ad6c55db2082572b143a87b4f"
V37_OPTIONS = dict(V36_OPTIONS, version_build=0xCA, name="DeckSight Fix v3.7", brightness_max=0x0A6A, hbm1=True,
                   brightness_measured=True, own_edid=True, edid_modes=[60, 85, 75, 72, 50, 48],
                   edid_colour="measured", edid_peak=488)
# Test build E40 (2026-12-21, not installed by anything): Fix v3.7 + ELVSS offset 8B in every wake's 51
# (test elvss: 8A/8B full white clean to 0x0BA0, bars at 0x0BC0; 8B 0.18 W under 8A), top 0x0B6B = 3% of light
# under that edge, as E39's. About 546 nits (603 measured without the offset, about 9.5% less with 8B: INF), so
# the EDID says 520, the most the brightness table can index; the measured curve is stretched to the top.
E40_IMAGE = os.path.expanduser("~/decksight-bridge/ocm-v1.06.CB-E40-elvss-8b.bin")
E40_OPTIONS = dict(V37_OPTIONS, version_build=0xCB, name="DeckSight E40", brightness_max=0x0B6B, edid_peak=520,
                   elvss_offset=0x8B)
# Test build E41 (2026-12-22, not installed by anything): E40 + --hardening, the 2026-12-22 code review's
# low-risk fixes (writes/reads lengths checked again, brightness 0 = the bottom, link caps also before HPD).
# Nothing in the wake order changes, so it should run exactly like E40.
E41_IMAGE = os.path.expanduser("~/decksight-bridge/ocm-v1.06.CC-E41-hardening.bin")
E41_OPTIONS = dict(E40_OPTIONS, version_build=0xCC, name="DeckSight E41", hardening=True)
# Test build E42 (2026-12-22, not installed by anything): E41 + --wake-fixes, the review's sleep/wake fixes
# (sleep on a screen-off in A1, A5 retries a skipped sleep, backup wakes only with stable video).
E42_IMAGE = os.path.expanduser("~/decksight-bridge/ocm-v1.06.CD-E42-wake-fixes.bin")
E42_OPTIONS = dict(E41_OPTIONS, version_build=0xCD, name="DeckSight E42", wake_fixes=True)
# decksight.py install: Fix v3.8 (2026-12-22) = E42 under its release name: brighter (top 0x0B6B, EDID 520),
# ELVSS offset 8B (less power for the same light), the review's hardening and sleep/wake fixes, and the link
# caps written before HPD. Only the name and build differ from E42.
FIX_V3_IMAGE = os.path.join(FIRMWARE, "decksight-fix-v3.8.bin")
FIX_V3_SHA256 = "5fbcab5ad624db373b8400623fb41ec1dfdf8f289d706b97236b6ae8a32aa0cf"
FIX_V3_OPTIONS = dict(E42_OPTIONS, version_build=FIX_BUILD, name="DeckSight Fix v3.8")
FIX_NAME = "Fix v3.8"
FIX_V3_LUA = os.path.join(REPO, "Gamescope", "DeckSight-85hz.lua")   # installed as DeckSight.lua
LUA_KEEP_SUFFIX = ".before-fix-v3"
# decksight.py install: KDE HDR (optional)
HDR_ICC = os.path.join(REPO, "ICC", "DeckSight.icc")
HDR_ENV_CONF = ".config/environment.d/decksight-hdr.conf"           # takes effect next login
HDR_AUTOSTART = ".config/autostart/decksight-hdr-enable.desktop"    # runs once, then deletes itself
HDR_SCRIPT = ".local/share/decksight/hdr-enable.sh"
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
            final = self.read(OCM_BASE, OCM_SIZE,
                              progress=progress and (lambda done, total: progress("verify", done, total)))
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


def ask_yes_no(prompt, default):
    if not sys.stdin.isatty():
        return default
    answer = input(f"{prompt} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def timestamp():
    return time.strftime("%Y%m%d-%H%M%S")


# Mailbox operations per step, counted in the simulation (without busy waits): what the progress bar and its time left go by.
OPS_READ_CHUNK, OPS_PROGRAM_CHUNK, OPS_ERASE_SECTOR = 15, 46, 11
BAR_WIDTH, DRAW_EVERY = 30, 0.25


def read_plan(length, verify=False):
    """[(stage, operations of each step)] for Progress."""
    return [("read", [OPS_READ_CHUNK * (2 if verify else 1)] * (length // CHUNK))]


def write_plan(image):
    blank = b"\xff" * CHUNK                         # not programmed, only read back
    return [("erase", [OPS_ERASE_SECTOR] * (OCM_SIZE // SECTOR)),
            ("program", [OPS_READ_CHUNK + (OPS_PROGRAM_CHUNK if image[i:i + CHUNK] != blank else 0)
                         for i in range(0, OCM_SIZE, CHUNK)]),
            ("verify", [OPS_READ_CHUNK] * (OCM_SIZE // CHUNK))]


def clock_text(seconds):
    seconds = max(0, round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class Progress:
    """A progress bar with the time left; called as progress(done, total) or progress(stage, done, total).
    The time left starts from the measured mailbox speed and follows the real one after a few seconds.
    It never raises: a closed terminal must not stop a write half-way."""

    LABELS = {"read": "Reading", "erase": "Erasing", "program": "Writing", "verify": "Checking"}

    def __init__(self, plan, clock=time.monotonic, out=None):
        import itertools
        self.clock, self.out, self.began = clock, out or sys.stdout, clock()
        self.before, self.steps, self.total = {}, {}, 0
        for stage, ops in plan:
            self.before[stage], self.steps[stage] = self.total, [0, *itertools.accumulate(ops)]
            self.total += self.steps[stage][-1]
        self.drawn, self.tenth = None, -1

    def left(self, done_ops, elapsed):
        pace = SECONDS_PER_OP
        if elapsed > 0 and done_ops:
            trust = min(1.0, done_ops / (0.05 * self.total))       # the real pace counts fully after 5%
            pace += trust * (elapsed / done_ops - pace)
        return (self.total - done_ops) * pace

    def __call__(self, *args):
        stage, done, total = args if len(args) == 3 else ("read", *args)
        steps = self.steps[stage]
        ops = self.before[stage] + steps[min(len(steps) - 1, done * (len(steps) - 1) // total)]
        now, finished = self.clock(), ops >= self.total
        if not finished and self.drawn is not None and now - self.drawn < DRAW_EVERY:
            return
        self.drawn = now
        share, elapsed = ops / self.total, now - self.began
        filled = int(share * BAR_WIDTH)
        time_text = f"done in {clock_text(elapsed)}" if finished else f"about {clock_text(self.left(ops, elapsed))} left"
        text = f"  {self.LABELS[stage]:<9}[{'#' * filled}{'.' * (BAR_WIDTH - filled)}] {int(share * 100):3d}%  {time_text}"
        try:
            if self.out.isatty():
                self.out.write(f"\r{text:<70}")
            elif int(share * 10) > self.tenth:      # a log file: one line every 10%
                self.tenth = int(share * 10)
                self.out.write(text + "\n")
            self.out.flush()
        except (OSError, ValueError):
            pass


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
        print(f"Reading bridge flash {start:#06x}..{start + length - 1:#06x}"
              f"{' (each chunk twice)' if args.verify else ''}")
        data = reader.read(start, length, verify=args.verify, progress=Progress(read_plan(length, args.verify)))
        print()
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


GUARD_ENV = "DECKSIGHT_BRIDGE_GUARDED"
# A transient scope that shutdown must wait for: SteamOS powers off with a root `poweroff`
# (no terminal, so inhibitor locks are skipped) and gives programs only 10 s
# (DefaultTimeoutStopSec) before killing them; a flash takes minutes. Stopping this
# scope sends SIGCONT (harmless) and waits with no limit and no SIGKILL, so a shutdown
# waits until the write is verified; poweroff.target still forces off after 30 min.
GUARD_SCOPE = ["systemd-run", "--scope", "--quiet", "--collect", "--description=DeckSight bridge flash",
               "-p", "TimeoutStopSec=infinity", "-p", "KillSignal=SIGCONT", "-p", "SendSIGKILL=no",
               "-p", "SendSIGHUP=no", "--"]
GUARD_INHIBIT = ["systemd-inhibit", "--what=sleep:idle:shutdown:handle-power-key:handle-suspend-key:"
                 "handle-hibernate-key:handle-lid-switch", "--who=decksight-bridge-flash",
                 "--why=Writing the display bridge firmware", "--mode=block"]


def guard_command(argv, have=None):
    """The command line that re-runs `argv` guarded: in the scope (if systemd-run is
    there) and under the inhibitor lock (if systemd-inhibit is), or None."""
    have = have or shutil.which
    command = list(argv)
    if have("systemd-inhibit"):
        command = GUARD_INHIBIT + command
    if have("systemd-run"):
        command = GUARD_SCOPE + command
    return None if command == list(argv) else command


def inhibit_sleep():
    """Re-run this command (once) so nothing suspends or powers off the Deck while the
    bridge flash is written: a lock against suspend, the lid and the power keys, and a
    scope that makes a shutdown (even Steam's) wait for the write."""
    if os.environ.get(GUARD_ENV) == "1":
        return
    command = guard_command([sys.executable] + sys.argv)
    if command:
        os.execvpe(command[0], command, dict(os.environ, **{GUARD_ENV: "1"}))


BATTERY_MIN = 20                  # percent, unless the charger is in


def power_problem(root="/sys/class/power_supply"):
    """A reason not to start a flash now, or None: battery below BATTERY_MIN and no charger."""
    try:
        supplies = os.listdir(root)
    except OSError:
        return None

    def read(name, key):
        try:
            with open(os.path.join(root, name, key)) as f:
                return f.read().strip()
        except OSError:
            return None
    mains = [n for n in supplies if read(n, "type") == "Mains"]
    if any(read(n, "online") == "1" for n in mains):
        return None
    levels = [int(v) for n in supplies if read(n, "type") == "Battery" and (v := read(n, "capacity")) and v.isdigit()]
    if levels and min(levels) < BATTERY_MIN:
        return (f"The battery is at {min(levels)}% and the charger isn't plugged in. Plug it in "
                f"(or charge above {BATTERY_MIN}%) first: running out half-way would leave the screen dark.")
    return None


class FlashGuard:
    """While the flash is erased and written: a shutdown signal (SIGTERM), a closed
    terminal (SIGHUP) or Ctrl-C waits until the write is finished and verified,
    then the command stops. If the terminal went away, the rest of the output goes
    to a log file in ~/decksight-bridge."""

    SIGNALS = ("SIGTERM", "SIGHUP", "SIGINT")

    def __init__(self, log_name=None):
        self.log_name = log_name or f"bridge-flash-{timestamp()}.log"
        self.pending, self.saved, self.log = [], {}, None

    def _note(self, signum, frame):
        import signal
        self.pending.append(signum)
        if signum == signal.SIGHUP and self.log is None:
            try:
                self.log = open(save(b"", self.log_name), "w", buffering=1)
                sys.stdout = sys.stderr = self.log
            except OSError:
                devnull = open(os.devnull, "w")
                sys.stdout = sys.stderr = devnull
        try:
            print(f"\n  {signal.Signals(signum).name}: finishing the write first, then stopping."
                  " Don't hold the power button.")
        except Exception:
            pass

    def __enter__(self):
        import signal
        for name in self.SIGNALS:
            sig = getattr(signal, name)
            self.saved[sig] = signal.signal(sig, self._note)
        return self

    def __exit__(self, *exc):
        import signal
        for sig, handler in self.saved.items():
            signal.signal(sig, handler)
        return False

    def stop_if_asked(self):
        """After the write: a signal that came during it stops the command now."""
        if self.pending:
            import signal
            raise SystemExit(f"stopped by {signal.Signals(self.pending[0]).name} after the write finished")


FLASH_WARNING = ("Don't suspend, shut down or hold the power button until it finishes. A shutdown or\n"
                 "sleep from the menus waits for the write (the Deck may look frozen for a few minutes);\n"
                 "only holding the power button can still cut it off.")


def flash_minutes(image):
    """'about N minutes' for writing `image`, from the measured mailbox speed."""
    ops = sum(n for _, plan in write_plan(image) for n in plan)
    return f"about {max(1, round(ops * SECONDS_PER_OP / 60))} minutes"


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
        writer.write_image(image, progress=Progress(write_plan(image)))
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
        current = writer.read(OCM_BASE, OCM_SIZE, progress=Progress(read_plan(OCM_SIZE)))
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
        problem = power_problem()
        if problem:
            sys.exit(problem + "\nNothing was written.")
        if not confirmed:
            confirm(f"\nThis erases and rewrites the bridge firmware (flash 0x1000-0x8FFF), {flash_minutes(image)}.\n"
                    "The internal display may freeze or go dark until you power-cycle the Deck.\n"
                    + FLASH_WARNING)
        with FlashGuard() as guard:
            try:
                writer.write_image(image, progress=Progress(write_plan(image)))
            except (FlashError, PermissionError, TimeoutError) as error:
                print(f"\n\nWRITE FAILED: {error}")
                print("DO NOT REBOOT. The previous firmware is still running from the bridge's RAM.")
                print("Run the same command again. Your backup is", path)
                return 2
            print("\n  written and verified")
        guard.stop_if_asked()
    finally:
        mailbox.close()
    if notes:
        print_write_notes(image)
    return 0


def print_write_notes(image):
    print("\nDone. Shut the Deck down completely, then power it on, so the bridge loads the new firmware:\n"
          "  sudo systemctl poweroff")
    if image[0x102] in NATIVE_BRIGHTNESS_BUILDS:
        print("This firmware sets the brightness itself: keep DeckSight Brightness Control uninstalled.")
    else:
        print("Stock firmware needs DeckSight Brightness Control for the brightness slider (see firmware/README.md).")


def warn_no_stock_backup():
    if not stock_backup():
        print("WARNING: no backup this time, and there is no stock bridge backup in ~/decksight-bridge.\n"
              "  'restore' needs one to go back to the stock firmware. Without one, going back means\n"
              "  'bios-restore-request' (only works while the bridge isn't starting) or another Deck's backup.\n"
              "  To make one, run this again and save the backup while the stock firmware is still on the bridge.")


def cmd_write(args):
    image = read_file(args.image)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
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
        path = stock_backup()
        if path is None:
            sys.exit("No stock image found: run 'decksight.py backup' on the stock bridge first, or pass --image FILE.")
        print(f"Stock image: {path}")
    image = read_file(path)
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    if args.simulate:
        return run_write(image, simulate_from=bytes(random.Random(2).randrange(256) for _ in range(OCM_SIZE)))
    rc = run_write(image, recovery=args.recovery, save_backup=not args.no_backup)
    if not rc:
        _, _, home = owner()
        note = remove_hdr(home)
        if note:
            print("\nKDE HDR: " + note)
    return rc


def cmd_hdr_uninstall(args):
    require_root()
    if not os.environ.get("SUDO_USER") or os.environ.get("SUDO_USER") == "root":
        sys.exit("Run it with sudo from your normal user (it undoes install_hdr's files in your home).")
    _, _, home = owner()
    note = remove_hdr(home)
    print(note or "KDE HDR wasn't installed: nothing to do.")
    return 0


def sha256(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def fix_v3_image(build=False):
    """The release image (FIX_NAME): the copy in the repository, or (build=True) built here
    from the stock image with ocm_patch.py. Either way it must match FIX_V3_SHA256."""
    if not build:
        if not os.path.exists(FIX_V3_IMAGE):
            sys.exit(f"{FIX_V3_IMAGE} is missing: update the repository, or use --build.")
        image, source = read_file(FIX_V3_IMAGE), os.path.relpath(FIX_V3_IMAGE, REPO)
    else:
        base = stock_backup()
        if base is None:
            sys.exit("--build needs a stock bridge backup in ~/decksight-bridge: run 'decksight.py backup' on the stock "
                     "firmware first, or leave out --build to use the repository's copy.")
        sys.path.insert(0, os.path.join(TOOLS, "bios"))
        import ocm_patch
        try:
            image = ocm_patch.build(read_file(base), **FIX_V3_OPTIONS).finish()
        except ocm_patch.PatchError as error:
            sys.exit(f"Building {FIX_NAME} from {base} failed: {error}")
        source = f"built from {base}"
    if sha256(image) != FIX_V3_SHA256:
        sys.exit(f"Refusing: the {FIX_NAME} image ({source}) has SHA-256 {sha256(image)}, expected {FIX_V3_SHA256}.")
    problems = check_image(image)
    if problems:
        sys.exit("Refusing: " + "; ".join(problems))
    return image, source


def old_services(home):
    """What install would remove (only things that are there)."""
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
        run_quiet(["systemctl", "disable", "--now", "decksight-panel.service"])
        for p in PANEL_FILES:
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
        run_quiet(["systemctl", "daemon-reload"])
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
    """Copy the 40-85 Hz Game Mode script into place, keeping the user's current
    one as DeckSight.lua.before-fix-v3 (only the first time). Returns a summary."""
    folder = os.path.join(home, ".config", "gamescope", "scripts")
    for p in (os.path.join(home, ".config"), os.path.dirname(folder), folder):
        if not os.path.isdir(p):
            os.mkdir(p)
            os.chown(p, uid, gid)
    target = os.path.join(folder, "DeckSight.lua")
    new = read_file(FIX_V3_LUA)
    if os.path.exists(target) and read_file(target) == new:
        return f"{target} is already the 40-85 Hz script"
    kept = ""
    if os.path.exists(target) and not os.path.exists(target + LUA_KEEP_SUFFIX):
        os.rename(target, target + LUA_KEEP_SUFFIX)
        kept = f" (your previous script is kept as {target + LUA_KEEP_SUFFIX})"
    with open(target, "wb") as f:
        f.write(new)
    os.chown(target, uid, gid)
    return f"installed {target}{kept}"


def install_hdr(uid, gid, home):
    """Enable KDE's HDR mode (wide colour gamut + the measured ICC profile).
    KWin only reports this panel HDR-capable once KWIN_FORCE_ASSUME_HDR_SUPPORT
    is set, and that needs a fresh Plasma session - so this writes the env
    override for next login, plus a one-shot autostart entry that runs the
    actual kscreen-doctor enable once a session with it sees it, then removes
    itself. Returns a summary."""
    for rel in (os.path.dirname(HDR_ENV_CONF), os.path.dirname(HDR_AUTOSTART), os.path.dirname(HDR_SCRIPT)):
        folder = os.path.join(home, rel)
        if not os.path.isdir(folder):
            os.makedirs(folder)
            os.chown(folder, uid, gid)
    env_path = os.path.join(home, HDR_ENV_CONF)
    with open(env_path, "w") as f:
        f.write("KWIN_FORCE_ASSUME_HDR_SUPPORT=1\n")
    os.chown(env_path, uid, gid)
    script_path, desktop_path = os.path.join(home, HDR_SCRIPT), os.path.join(home, HDR_AUTOSTART)
    with open(script_path, "w") as f:
        f.write("#!/bin/sh\n"
                 "kscreen-doctor output.eDP-1.hdr.enable output.eDP-1.wcg.enable \\\n"
                 f'    \'output.eDP-1.hdrIccProfile."{HDR_ICC}"\' output.eDP-1.hdrColorProfileSource.ICC\n'
                 f"rm -f {shlex.quote(desktop_path)} \"$0\"\n")
    os.chmod(script_path, 0o755)
    os.chown(script_path, uid, gid)
    with open(desktop_path, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=DeckSight HDR enable (one-time)\n"
                 f"Exec=sh {shlex.quote(script_path)}\nX-KDE-autostart-phase=1\nNoDisplay=true\n")
    os.chown(desktop_path, uid, gid)
    return (f"wrote {env_path} (takes effect next login) and a one-time autostart entry: next time you log "
            f"into Desktop Mode, HDR, wide colour gamut and {HDR_ICC} turn on automatically")


def remove_hdr(home):
    """Undo install_hdr: delete the pending env/autostart/script files, and (if
    a desktop session is already running) turn HDR off right now too. Returns
    a summary, or None if it was never installed."""
    removed = [rel for rel in (HDR_ENV_CONF, HDR_AUTOSTART, HDR_SCRIPT) if os.path.exists(os.path.join(home, rel))]
    for rel in removed:
        os.remove(os.path.join(home, rel))
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        uid, _, _ = owner()
        bus = f"/run/user/{uid}"
        env = ["env", f"XDG_RUNTIME_DIR={bus}", f"DBUS_SESSION_BUS_ADDRESS=unix:path={bus}/bus"]
        run_quiet(["runuser", "-u", user, "--", *env, "systemctl", "--user", "unset-environment",
                   "KWIN_FORCE_ASSUME_HDR_SUPPORT"])
        run_quiet(["runuser", "-u", user, "--", *env, "kscreen-doctor", "output.eDP-1.hdr.disable",
                   "output.eDP-1.wcg.disable", 'output.eDP-1.hdrIccProfile.""',
                   "output.eDP-1.hdrColorProfileSource.EDID"])
    if not removed:
        return None
    return "removed " + ", ".join(removed) + "; turned HDR off for the current session too"


def install_tests(uid):
    """Add the Game Mode test menu to Steam as the desktop user (it refuses root and
    needs the user's session to reach Steam). Returns a summary; never fails the install."""
    user = os.environ.get("SUDO_USER")
    env = [f"XDG_RUNTIME_DIR=/run/user/{uid}", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"]
    env += [f"{k}={os.environ[k]}" for k in ("DISPLAY", "WAYLAND_DISPLAY") if os.environ.get(k)]
    cmd = ["sudo", "-u", user, "-H", "env", *env, sys.executable, os.path.join(TOOLS, "decksight.py"),
           "menu", "--add-to-steam"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    last = (result.stdout + result.stderr).strip().splitlines()
    if result.returncode:
        return ("couldn't add it (" + (last[-1] if last else f"exit {result.returncode}") + "); run without sudo: "
                "python3 firmware/tools/decksight.py menu --add-to-steam")
    return last[-1] if last else "added"


def cmd_install_v3(args):
    image, source = fix_v3_image(args.build)
    if not os.path.exists(FIX_V3_LUA):
        sys.exit(f"{FIX_V3_LUA} is missing: update the repository.")
    if args.simulate:
        print(f"{FIX_NAME} image: {source}\n  {describe_image(image)}; SHA-256 matches")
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
    want_lua = ask_yes_no("\nInstall the 40-85 Hz Game Mode script (Gamescope/DeckSight-85hz.lua)?", True)
    want_tests = ask_yes_no("Add the DeckSight Tests menu to Steam (controller screen tests for Game Mode)?", True)
    if not args.no_backup:
        have = stock_backup()
        args.no_backup = not ask_yes_no(
            "Save the current bridge firmware to ~/decksight-bridge before flashing? "
            + (f"(You already have a stock backup: {have})" if have
               else "(Recommended: there's no stock backup yet, and restore needs one.)"), True)
    want_hdr = ask_yes_no("Enable KDE's HDR mode (wide colour gamut + the measured ICC profile)? This is "
                          "experimental and trades off against KDE's EDR highlights - you can turn it off "
                          "again later.", False)
    print(f"\n{FIX_NAME} install. This will:")
    print("  1. remove " + (", ".join(what for _, what in found) if found
                            else "the old brightness/panel services (none found: nothing to remove)"))
    print(f"  2. flash {FIX_NAME} ({source}), {flash_minutes(image)};"
          + (" the current firmware is saved to ~/decksight-bridge first" if not args.no_backup
             else " the current firmware is NOT saved (backup skipped)"))
    if want_lua:
        print("  3. install the 40-85 Hz Game Mode script (Gamescope/DeckSight-85hz.lua)")
    if want_tests:
        print("  4. add the DeckSight Tests menu to Steam (Game Mode screen tests)")
    if want_hdr:
        print("  5. enable KDE's HDR mode (wide colour gamut + the measured ICC profile) next time you log in")
    if args.no_backup:
        warn_no_stock_backup()
    problem = power_problem()
    if problem:
        sys.exit(problem + "\nNothing was changed.")
    confirm(f"\nThe internal display may freeze or go dark while the bridge is written ({flash_minutes(image)}).\n"
            + FLASH_WARNING)
    print("\n1. Removing the old services")
    remove_old_services(found, uid, home)
    if not found:
        print("  nothing to remove")
    print(f"\n2. Flashing {FIX_NAME}")
    rc = run_write(image, recovery=args.recovery, save_backup=not args.no_backup, confirmed=True, notes=False)
    if rc:
        print(f"\nThe old services are removed, but {FIX_NAME} isn't written. Run the same command again "
              "(DO NOT REBOOT first).")
        return rc
    if want_lua:
        print("\n3. Game Mode script\n  " + install_lua(uid, gid, home))
    if want_tests:
        print("\n4. DeckSight Tests\n  " + install_tests(uid))
    if want_hdr:
        print("\n5. KDE HDR\n  " + install_hdr(uid, gid, home))
    print("\nDone. Now shut down fully (a restart isn't enough):  sudo systemctl poweroff")
    print("Wait 10 seconds, then turn the Deck on. Brightness and the 40-85 Hz range work from then on"
          + (", and KDE HDR turns itself on the first time you reach Desktop Mode." if want_hdr else "."))
    print("Don't install DeckSight Brightness Control again: untick it if you rerun DeckSight's install.sh.")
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


def number(text):
    return int(text, 0)


