#!/usr/bin/env python3
"""Build DeckSight bridge (ANX OCM) firmware images from the stock image.

  python3 tools/bios/ocm_patch.py BASE OUT --version-build 0xD5 --audit

BASE is the stock 32 KB OCM image v1.06.04: the BIOS copy (FFS 9043a177-...)
or a dump of your own bridge (tools/decksight-bridge-flash.py dump); both are
byte-identical and checked by SHA-256. The image is not in the repo.

With no options the output is byte-identical to BASE. Every option is a named
patch that says exactly which bytes it changes; --audit lists them. The CRC-32
at 0x7FFC is recomputed last. Write the result with
tools/decksight-bridge-flash.py write OUT.

Patches:
  --version-build N   set header byte 0x102 (reported as bridge reg 0x01:0x99,
                      not visible to the host; 0x100/0x101 also go to DPCD
                      0x50A/0x50B, so they are left alone). Use it to tell our
                      images apart from stock: stock is 0x04.
  --probe-counters    diagnostic, no behaviour change: count Timer 0 ticks in
                      bridge regs 0x01:0xBA/0xBB and main-loop passes in
                      0x01:0xBC/0xBD (16-bit, little-endian). Reading them
                      twice (decksight-bridge-flash.py counters) gives the
                      real tick length and proves injected code runs.
  --panel-restart     THE FIX (includes the counters). After every "video
                      stable" the bridge itself runs the boot service's proven
                      sequence (decksight-dsi-restart.py steps("panel",
                      host_reset=True)): display off, sleep in, command mode,
                      r04 panel init, DSI reset around the switch to video,
                      with display-on moved after video starts (Valve's
                      order; avoids static). If the EC is doing its own init
                      (boot, wake) it waits until the EC is done. Delays are
                      DELAY_SCALE ticks per stated ms (1 tick = 1.13 ms). State/diagnostics in bridge regs 0x01:0xBE-0xC2;
                      write 0xD1 to 0x01:0xB9 to switch it off until reboot.

Experiments (D-PHY settings where r04 differs from the Linux driver):
  --fast-restart      Fix v1, internally fix4 (needs --panel-restart): settle 100 ticks instead of
                      250, display-off wait 20 instead of 64, sleep-in wait
                      108 instead of 150. Nothing else changes.
  --native-brightness Fix v2 (needs --panel-restart): when DPCD 0x32E bit
                      0 is set, send the level in DPCD 0x320 (millinits) to
                      the panel as DCS 0x51, limited to 0x280-0x900. Also
                      sent just before display-on in every panel restart.
                      Write 0xD2 to 0x01:0xB9 to switch it off until reboot.
                      Never run decksight-brightnessctrl at the same time.
  --advertise-oled    Fix v2 (needs --native-brightness): report OLED +
                      AUX backlight in DPCD 0x317, so the AMD driver uses the
                      registers above instead of PWM.
  --follow-panel-enable Fix v2 (needs --advertise-oled): watch DPCD 0x32F
                      (the driver's panel on/off signal). Never start a
                      restart while it's off, and if it goes off during or
                      after one, restart again for the next video.
  --sleep-on-panel-off EXPERIMENT (needs --follow-panel-enable): when the
                      driver clears 0x32F while the fix is idle or cooling
                      down, send display off and sleep in straight away,
                      while video is still running, so the bridge's DSI reset
                      happens with the panel asleep. The restart still runs.
                      Counters in DPCD 0x330 (sent) and 0x331 (last result).
  --brightness-gamma G  EXPERIMENT (needs --native-brightness): instead of
                      v2's straight line, use a curve for a panel whose light
                      follows level^G, matched to KDE's EDR so normal white
                      stays steady. Same 0x280-0x900 limits. G is not measured.
  --stop-wait N       PHY_STOP_WAIT_TIME (DSI 0xA4 bits 8-15) = N instead of
                      0 (Linux dw-mipi-dsi: 0x20). The DSI set-up (0x0103)
                      builds 0xA4 from the lane count with the other bytes
                      zero and writes it via 0x3832 at 0x03E8; that call is
                      redirected to set byte 1 first.
  --clock-noncontinuous
                      LPCLK_CTRL (DSI 0x94) = 3 (automatic clock-lane
                      control) instead of 1 (continuous HS clock). Both
                      writers change: the set-up (immediate at 0x0651) and
                      the DSI reset routine 0x2AF3 (immediate at 0x2BB9).
  --burst             DSI burst video mode (Valve's setting on the LCD and OLED
                      Decks) instead of r04's non-burst: the panel-table byte
                      SW_PANEL_INFO_1 (0x01:0xB1, from the EC) gets trans_mode
                      2 when the OCM reads it at 0x06A3 (f_0666), and the value
                      is written back so video_init's later read sees it too.
  --clean-reset       a gentler dsi_host_reset (needs --panel-restart for the
                      tick wait): hold the core in reset for CLEAN_HOLD_TICKS
                      between PWR_UP 0 and 1, and only request the HS clock
                      once PHY_STATUS shows the clock lane and all four data
                      lanes in stop state (bounded wait). Use with --stop-wait.
"""

import argparse
import hashlib
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "bridge_flash", os.path.join(os.path.dirname(HERE), "decksight-bridge-flash.py"))
bridge_flash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge_flash)

STOCK_SHA256 = bridge_flash.STOCK_SHA256
OCM_SIZE = bridge_flash.OCM_SIZE
CRC_OFFSET = bridge_flash.CRC_OFFSET
VERSION_BUILD = 0x102
STOCK_USED_END = 0x3E12          # stock code/data ends here; 0xFF up to the CRC
FREE_START, FREE_END = 0x3E20, CRC_OFFSET


class PatchError(Exception):
    pass


class Image:
    """A stock image being patched. Every change is recorded for the audit."""

    def __init__(self, base: bytes):
        if len(base) != OCM_SIZE:
            raise PatchError(f"base is {len(base):#x} bytes, expected {OCM_SIZE:#x}")
        self.data = bytearray(base)
        self.changes = []            # (address, old bytes, new bytes, why)
        self.free = FREE_START

    def put(self, address, old: bytes, new: bytes, why):
        """Replace bytes at address, checking they are what we expect first."""
        if len(old) != len(new):
            raise PatchError(f"{why}: old/new length differ")
        current = bytes(self.data[address:address + len(old)])
        if current != old:
            raise PatchError(f"{why}: expected {old.hex(' ')} at {address:#06x}, found {current.hex(' ')}")
        if address + len(new) > CRC_OFFSET:
            raise PatchError(f"{why}: would overwrite the CRC")
        self.data[address:address + len(new)] = new
        self.changes.append((address, old, new, why))

    def place(self, source, why, symbols=None, align=1):
        """Assemble source into free space (which must still be 0xFF). Returns labels."""
        start = (self.free + align - 1) // align * align
        code, labels = asm8051.assemble(source, start, symbols)
        if start + len(code) > FREE_END:
            raise PatchError(f"{why}: out of free space")
        self.put(start, b"\xff" * len(code), code, why)
        self.free = start + len(code)
        return labels

    def finish(self) -> bytes:
        crc = bridge_flash.ocm_crc(bytes(self.data[:CRC_OFFSET]))
        old = bytes(self.data[CRC_OFFSET:])
        new = crc.to_bytes(4, "big")
        if old != new:
            self.data[CRC_OFFSET:] = new
            self.changes.append((CRC_OFFSET, old, new, "CRC-32"))
        problems = bridge_flash.check_image(bytes(self.data))
        if problems:
            raise PatchError("built image failed validation: " + "; ".join(problems))
        return bytes(self.data)


def check_base(base: bytes, allow_other=False):
    digest = hashlib.sha256(base).hexdigest()
    if digest != STOCK_SHA256 and not allow_other:
        raise PatchError(f"base SHA-256 {digest} is not the stock v1.06.04 image")
    return digest


def patch_version_build(image: Image, value: int):
    if not 0 <= value <= 0xFF:
        raise PatchError("--version-build must be a byte")
    old = bytes(image.data[VERSION_BUILD:VERSION_BUILD + 1])
    if old[0] != value:
        image.put(VERSION_BUILD, old, bytes([value]), f"version build byte {old[0]:#04x} -> {value:#04x}")


# Hook points in the stock image (see BRIDGE-FIRMWARE.md).
T0_VECTOR = 0x000B               # ljmp 0x29f9 (Timer 0 ISR: reloads 0xE5A2, counts soft timers)
T0_ISR = 0x29F9
MAIN_LOOP_CALL = 0x382D          # lcall 0x3779 inside "0x382a: lcall 0x3057; lcall 0x3779; sjmp 0x382a"
MAIN_LOOP_TARGET = 0x3779
# Page 0x01 registers. 0xE0-0xE9 (used by fix1) turned out not to hold values
# on the Deck; Valve's Galileo firmware uses 0xB9-0xC2 on this chip family
# (reads 0xB9-0xBD as EC-written inputs, writes 0xBE-0xC2), and neither our
# stock OCM nor the EC table touches them.
ENABLE = 0x01B9                  # host-written switch: 0xD1 = fix off (until power cycle)
TICK_COUNTER = 0x01BA            # 16-bit Timer 0 ticks
LOOP_COUNTER = 0x01BC            # 16-bit main-loop passes


def _redirect(image: Image, at, target, new_target, opcode, why):
    old = bytes([opcode, target >> 8, target & 0xFF])
    image.put(at, old, bytes([opcode, new_target >> 8, new_target & 0xFF]), why)


TICK_RAW, TICK_SEEN = 0x1E, 0x1F   # internal RAM, bank 3 R6/R7: the firmware never uses bank 3

# --panel-restart state, page 0x01 registers next to the counters
STATE, DEADLINE, RESTARTS, REASON = 0x01BE, 0x01BF, 0x01C1, 0x01C2
DISABLED = 0xD1
VIDEO_STABLE_TAIL = 0x3C43        # "mov dptr,#0xa044; movx a,@dptr; orl a,#1; movx @dptr,a; ret"
DSI_PAGE = 0xC0
MODE_CFG, PWR_UP, CMD_PKT_STATUS, GEN_HDR = 0x34, 0x04, 0x74, 0x6C
DELAY_RECORD, END_RECORD = 0xAA, 0xFF
DELAY_SCALE = 1                   # ticks per stated ms. Measured on the Deck: 1 tick = 1.13 ms
                                  # (fix2), so 1 tick per ms meets every stated minimum
DISPLAY_ON = (GEN_HDR, 0x29 << 8 | 0x05)   # DCS short write 0x29 (set_display_on)
DISPLAY_ON_DELAY_MS = 40          # ~2 frames of video before display-on
SETTLE_MS, EC_TIMEOUT_MS, POST_EC_MS, COOLDOWN_MS = 250, 1000, 100, 500
FIFO_TICKS = 20

# --fast-restart (fix4, released as Fix v1). Wait values are ticks (1.13 ms each).
# Settle must still outlast the EC starting its own init (emulated: +29 ms).
FAST_SETTLE_MS = 100
# Sleep-in to sleep-out must be >= 120 ms (DCS); 108 ticks = 122 ms, and the
# first tick can be short, but two packets' pacing also falls in between.
# The sleep-out (60) and display-on (40) waits stay as they are: r04's 60 is
# already below the Linux driver's 120.
FAST_WAITS = {64: 20, 150: 108}   # after display-off, after sleep-in

# --native-brightness: AMD's AUX backlight protocol, as Valve's Galileo OCM
# implements it (DPCD 0x3xx = XDATA 0x13xx; Linux names DP_SOURCE_*).
SINK_CAP = 0x1317                 # DPCD 0x317: bit 0/1 SDR/HDR AUX backlight, bit 4 OLED
SINK_CAP_OLED = 0x13              # what Galileo reports
BL_LEVEL = 0x1320                 # DPCD 0x320: level in millinits, 32-bit little-endian
BL_CONTROL = 0x132E               # DPCD 0x32E: bit 0 = new level (we clear it, like Galileo)
BL_CLEAR_BYTES = 15               # 0x320-0x32E: level, transition, read-back, control
BL_OFF = 0xD2                     # ENABLE value: brightness off (panel restart stays on)
PANEL_ENABLE = 0x132F             # DPCD 0x32F bit 0: the driver wants the panel on
# --sleep-on-panel-off: the driver clears 0x32F about 0.1-0.15 s before the
# video stops (recorded on the Deck). Sleep the panel in that window, so the
# bridge's DSI reset happens with the panel asleep.
SLEEP_COUNT = 0x1330              # DPCD 0x330 (zone 3 RAM): number of early sleeps sent
SLEEP_RESULT = 0x1331             # DPCD 0x331: last attempt, 1 = sent, 0x8N = skipped (N = reason)
DISPLAY_OFF_TICKS = 20            # display off -> sleep in (r04 waits 64 ms; fix4 20)
FOLLOW_MS = 1000                  # state A5: panel enabled this long (1130 ms) with no new "video
                                  # stable". On the Deck it came up to about 635 ms after enable
BL_RECORD = 0xAB                  # restart-table record: send the current level
STREAM_STABLE = 0x66              # IRAM: 1 while a stable stream is seen
# "Floating DPCD zones": 32-byte blocks (DPCD address >> 5) the host can use.
# Stock sets zones 0-1 (0x29, 0x08) just before INIT_CALL. Galileo also sets
# zones 2-7; these are its zones 2 and 3, which cover 0x300-0x33F.
DPCD_ZONES = ((0x3190, 0x300 >> 5), (0x3194, 0), (0x3198, 0x320 >> 5), (0x319C, 0))
INIT_CALL, INIT_TARGET = 0x200A, 0x3C99   # video_init, before it waits for the EC (HPD still low)
DBV_MIN, DBV_MAX = 0x280, 0x900   # decksight-brightnessctrl's range; never exceed 0x900
MAX_NITS = 496                    # what the driver computes from the r04 EDID (max FALL 106)
KWIN_ZERO_LIGHT = 0.04            # KWin 6.7.3: light at slider 0, relative to full
BL_TABLE_ENTRIES = 1024           # one per 512 millinits (covers 0-524 nits)


def _counters_asm(tail):
    """Timer 0 hook + main-loop hook. `tail` is assembled after the counting
    and must end the hook (a jump). Adds no stack in the interrupt; the loop
    hook is entered from main's lcall and must leave with a jump to 0x3779."""
    return f"""
    t0_hook:    inc   {TICK_RAW:#04x}
                ljmp  {T0_ISR:#06x}

    loop_hook:  lcall fold
                mov   dptr, #{LOOP_COUNTER:#06x}
                movx  a, @dptr
                add   a, #1
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
    {tail}

    ; fold the ISR's 8-bit tick count into the 16-bit counter (uses A, R6, R7, DPTR)
    fold:       mov   a, {TICK_RAW:#04x}
                mov   r6, a
                clr   c
                subb  a, {TICK_SEEN:#04x}
                mov   {TICK_SEEN:#04x}, r6
                mov   r7, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, r7
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
                ret
    """


def patch_probe_counters(image: Image):
    """Adds no stack anywhere: the Timer 0 hook only does `inc 0x1e` (no
    flags, no registers) and the main-loop hook ends in a tail jump, so the
    stock routines run at their original depth (the stack is only 0xF0-0xFF).
    The main loop folds the 8-bit count into 16-bit counters in bridge regs
    0x01:0xBA..0xBD."""
    labels = image.place(_counters_asm(f"ljmp  {MAIN_LOOP_TARGET:#06x}"),
                         "probe counters: Timer 0 tick and main-loop counters")
    _redirect(image, T0_VECTOR, T0_ISR, labels["t0_hook"], 0x02, "Timer 0 vector -> tick counter hook")
    _redirect(image, MAIN_LOOP_CALL, MAIN_LOOP_TARGET, labels["loop_hook"], 0x12,
              "main loop call -> loop counter hook")
    return labels


def _load_restart_tool():
    spec = importlib.util.spec_from_file_location(
        "dsi_restart", os.path.join(os.path.dirname(HERE), "decksight-dsi-restart.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def proven_records():
    """The boot service's proven 'panel --host-reset' sequence, unchanged."""
    tool = _load_restart_tool()
    records = []
    for step in tool.steps("panel", host_reset=True):
        if step[0] == "wait":
            records.append((DELAY_RECORD, round(step[1] * 1000)))
        elif step[0] == "write":
            register, value = step[1], step[2]
            if register not in (GEN_HDR, 0x70, MODE_CFG, PWR_UP):
                raise PatchError(f"unexpected register {register:#x} in the restart sequence")
            records.append((register, value))
        else:
            raise PatchError(f"unexpected step {step}")
    return records


def restart_records(fast=False, brightness=False):
    """The proven sequence with one change, as Valve's Galileo firmware does it:
    display-on (DCS 0x29) is sent after video has started (plus ~2 frames),
    not at the end of the init while still in command mode. Sent in command
    mode, the lit panel shows its internal memory (static) until video
    arrives. DCS in video mode works on the Deck (brightness uses it)."""
    records = proven_records()
    if records.count(DISPLAY_ON) != 1:
        raise PatchError("expected exactly one display-on in the proven sequence")
    records.remove(DISPLAY_ON)
    if fast:
        for old, new in FAST_WAITS.items():
            if records.count((DELAY_RECORD, old)) != 1:
                raise PatchError(f"expected exactly one {old} ms wait in the proven sequence")
            records[records.index((DELAY_RECORD, old))] = (DELAY_RECORD, new)
    # the current brightness goes out just before display-on, so the panel
    # never lights up at the init table's full brightness
    level = [(BL_RECORD, 0)] if brightness else []
    return records + [(DELAY_RECORD, DISPLAY_ON_DELAY_MS), *level, DISPLAY_ON]


def _table_asm(records):
    lines = ["restart_table:"]
    for register, value in records:
        lines.append(f"    db {register:#04x}, " + ", ".join(f"{(value >> (8 * i)) & 0xFF:#04x}" for i in range(4)))
    lines.append(f"    db {END_RECORD:#04x}, 0, 0, 0, 0")
    return "\n".join(lines)


def _ticks(ms):
    value = ms * DELAY_SCALE
    if not 0 < value < 0x8000:
        raise PatchError("delay out of range")
    return value


def brightness_table(gamma=None):
    """Panel level (DCS 0x51) for each 512-millinit step, DBV_MIN to DBV_MAX.

    gamma None (Fix v2): a straight line over 1..MAX_NITS, the same feel as the
    old service.
    gamma G: assumes the panel's light follows level ** G (NOT measured) and
    makes it follow what KWin's EDR assumes, (0.04 + b) / 1.04 of full light at
    slider position b. Then KWin's dimming cancels the rise in panel light and
    normal white stays steady. Valve's bridge uses the same kind of curve (2.2)."""
    low, high = 1000, MAX_NITS * 1000
    table = []
    for i in range(BL_TABLE_ENTRIES):
        # highest level this entry stands for, so full brightness reaches DBV_MAX
        level = min(max(i * 512 + 511, low), high)
        fraction = (level - low) / (high - low)
        if gamma is None:
            table.append(DBV_MIN + round(fraction * (DBV_MAX - DBV_MIN)))
        else:
            light = (KWIN_ZERO_LIGHT + fraction) / (1 + KWIN_ZERO_LIGHT)
            table.append(max(DBV_MIN, round(DBV_MAX * light ** (1 / gamma))))
    return table


def _brightness_asm(gamma=None):
    """(code after the state machine, routines). bl_send is a leaf: it calls
    nothing and leaves R0, R4 and R5 alone, so it fits where wait_tick does."""
    poll = f"""
                mov   dptr, #{BL_CONTROL:#06x}
                movx  a, @dptr
                jnb   acc.0, bl_exit                ; no new level
                mov   dptr, #{STATE:#06x}           ; idle or cooling down only: in A1-A3 the
                movx  a, @dptr                      ; EC may be using the panel link
                jz    bl_state_ok
                cjne  a, #0xa4, bl_exit
    bl_state_ok: mov  a, {STREAM_STABLE:#04x}
                cjne  a, #0x01, bl_exit
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                movx  a, @dptr
                jb    acc.0, bl_exit                ; command mode: someone else is busy
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                movx  a, @dptr
                jnb   acc.0, bl_exit                ; host in reset
                mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0x05
                cjne  a, #0x05, bl_exit             ; FIFOs not empty: try again next pass
                lcall bl_send
    bl_exit:    ljmp  {MAIN_LOOP_TARGET:#06x}
    """
    routines = f"""
    ; send the current level. Clears the request bit BEFORE reading the level
    ; (as Galileo does), so a newer level always leaves the bit set again.
    bl_send:    mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{BL_OFF:#04x}
                jz    bl_ret                        ; switched off: leave the request pending
                mov   dptr, #{BL_CONTROL:#06x}
                movx  a, @dptr
                anl   a, #0xfe
                movx  @dptr, a
                mov   dptr, #{BL_LEVEL:#06x}
                movx  a, @dptr
                mov   r7, a
                inc   dptr
                movx  a, @dptr
                mov   r6, a
                inc   dptr
                movx  a, @dptr
                mov   r3, a
                inc   dptr
                movx  a, @dptr
                mov   r2, a
                orl   a, r3
                orl   a, r6
                orl   a, r7
                jz    bl_ret                        ; 0 = never set: keep the panel's own level
                mov   a, r2
                jnz   bl_clamp
                mov   a, r3
                anl   a, #0xf8
                jz    bl_lookup
    bl_clamp:   mov   r3, #0x07                     ; above the table: last entry
                mov   r6, #0xff
    bl_lookup:  mov   a, r6                         ; table + 2 * (level >> 9)
                anl   a, #0xfe
                add   a, #low(bl_table)
                mov   dpl, a
                mov   a, r3
                addc  a, #high(bl_table)
                mov   dph, a
                clr   a
                movc  a, @a+dptr
                mov   r6, a
                mov   a, #1
                movc  a, @a+dptr
                mov   r7, a
                mov   dptr, #{DSI_PAGE << 8 | 0x70:#06x}   ; 51 hi lo (the old service's format)
                mov   a, #0x51
                movx  @dptr, a
                inc   dptr
                mov   a, r6
                movx  @dptr, a
                inc   dptr
                mov   a, r7
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}   ; DCS long write, 3 bytes
                mov   a, #0x39
                movx  @dptr, a
                inc   dptr
                mov   a, #0x03
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
    bl_ret:     ret

    rs_bl:      lcall bl_send                       ; restart-table record: then wait like any packet
                mov   r0, #{FIFO_TICKS}
                ljmp  rs_fifo
    """
    table = "bl_table:\n" + "\n".join(
        "    db " + ", ".join(f"{v >> 8:#04x}, {v & 0xFF:#04x}" for v in brightness_table(gamma)[i:i + 8])
        for i in range(0, BL_TABLE_ENTRIES, 8))
    return poll, routines + table


def patch_brightness_init(image: Image, advertise: bool, follow=False, sleep=False):
    """At video_init, before the EC is waited for and so before HPD rises:
    open DPCD 0x300-0x33F to the host (stock refuses AUX writes there), clear
    the backlight registers (RAM contents are unknown at power-up) and, if
    advertise, tell the driver this is an OLED with AUX backlight."""
    cap = f"""
                mov   dptr, #{SINK_CAP:#06x}
                mov   a, #{SINK_CAP_OLED:#04x}
                movx  @dptr, a""" if advertise else ""
    # "on" until the driver says otherwise, so BIOS and boot video still get restarts
    enable = f"""
                mov   dptr, #{PANEL_ENABLE:#06x}
                mov   a, #0x01
                movx  @dptr, a""" if follow else ""
    if sleep:                     # the early-sleep counters start at 0 (RAM is random at power-up)
        enable += f"""
                clr   a
                mov   dptr, #{SLEEP_COUNT:#06x}
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a"""
    zones = "".join(f"""
                mov   dptr, #{address:#06x}
                mov   a, #{value:#04x}
                movx  @dptr, a""" for address, value in DPCD_ZONES)
    labels = image.place(f"""
    bl_init:{zones}
                mov   dptr, #{BL_LEVEL:#06x}
                mov   r7, #{BL_CLEAR_BYTES}
                clr   a
    bl_clear:   movx  @dptr, a
                inc   dptr
                djnz  r7, bl_clear{cap}{enable}
                ljmp  {INIT_TARGET:#06x}
    """, "native brightness: open DPCD 0x300-0x33F, clear the backlight registers"
        + (" and report OLED + AUX backlight (DPCD 0x317)" if advertise else ""))
    _redirect(image, INIT_CALL, INIT_TARGET, labels["bl_init"], 0x12,
              "video_init: call the backlight set-up first")
    return labels


def _follow_asm(sleep=False):
    """--follow-panel-enable: (gate, rest). The gate goes in front of every
    decision in A1, A3 and A4: if the driver has switched the panel off, the
    current video is going away, so wait in A5 for the next "video stable"
    (vs_hook moves A5 to A1). It tests a level, not an event, and the driver's
    off period (about 0.5 s or more) outlasts a restart, so an off period that
    starts during a restart is still seen afterwards. Nothing the restart does
    changes the signal, so it can't trigger itself."""
    follow, ec_timeout = _ticks(FOLLOW_MS), _ticks(EC_TIMEOUT_MS)

    def gate(label, off="sm_off"):
        return f"""mov   dptr, #{PANEL_ENABLE:#06x}
                movx  a, @dptr
                jb    acc.0, {label}
                ljmp  {off}
    {label}:    """
    # Only idle and cooldown may sleep the panel: in A1-A3 the EC may be using the link.
    idle = """jnz   sm_a5_done                    ; another state
                mov   dptr, #0x132f
                movx  a, @dptr
                jb    acc.0, sm_a5_done             ; panel still wanted on
                mov   dptr, #0x01b9
                movx  a, @dptr
                xrl   a, #0xd1
                jz    sm_a5_done                    ; fix-off: stay idle, exactly like v2
                ljmp  sm_off_sleep""" if sleep else ""
    not_a5 = "sm_idle" if sleep else "sm_a5_done"
    idle_label = f"sm_idle:    {idle}" if sleep else ""
    sleep_asm = f"""
    sm_off_sleep: mov dptr, #{ENABLE:#06x}          ; fix-off (from A4): v2 goes to A5, without sleeping
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    sm_off_skip
                lcall panel_sleep
    sm_off_skip: ljmp sm_off

    ; display off, then sleep in, while the video is still running. Every check
    ; and wait is bounded; on any failure nothing more is sent (result 0x8N).
    panel_sleep: mov  r2, #0x81              ; result in R2: wait_tick changes R6/R7
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                movx  a, @dptr
                jb    acc.0, ps_result              ; command mode: someone else is busy
                inc   r2
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                movx  a, @dptr
                jnb   acc.0, ps_result              ; host in reset
                inc   r2
                mov   a, {STREAM_STABLE:#04x}
                cjne  a, #0x01, ps_result           ; no stable video
                inc   r2
                lcall ps_fifo
                jnz   ps_result                     ; queue never emptied
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}   ; 05 28: display off
                mov   a, #0x05
                lcall ps_send
                inc   r2
                lcall ps_fifo
                jnz   ps_result
                mov   r0, #{DISPLAY_OFF_TICKS}
    ps_off_wait: lcall wait_tick
                djnz  r0, ps_off_wait
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}   ; 05 10: sleep in
                mov   a, #0x05
                lcall ps_send2
                lcall ps_fifo
                mov   dptr, #{SLEEP_COUNT:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                mov   r2, #0x01
    ps_result:  mov   dptr, #{SLEEP_RESULT:#06x}
                mov   a, r2
                movx  @dptr, a
                ret

    ; short DCS write: A = data type at DPTR, then the command byte
    ps_send:    movx  @dptr, a
                inc   dptr
                mov   a, #0x28
                sjmp  ps_tail
    ps_send2:   movx  @dptr, a
                inc   dptr
                mov   a, #0x10
    ps_tail:    movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                ret

    ; wait (bounded) for both generic FIFOs to be empty: A = 0 if they are
    ps_fifo:    mov   r0, #{FIFO_TICKS}
    ps_fifo_chk: mov  dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0x05
                xrl   a, #0x05
                jz    ps_fifo_ok
                lcall wait_tick
                djnz  r0, ps_fifo_chk
                mov   a, #0x01
    ps_fifo_ok: ret
""" if sleep else ""
    rest = f"""
    sm_off:     mov   r7, #0xa5
                mov   r6, #{follow >> 8:#04x}
                mov   r5, #{follow & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a5:      cjne  a, #0xa5, {not_a5}
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}   ; the EC may start its own init here too
                movx  a, @dptr
                jnb   acc.0, sm_a5_video
                mov   r7, #0xa2
                mov   r6, #{ec_timeout >> 8:#04x}
                mov   r5, #{ec_timeout & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a5_video: {gate("sm_a5_on")}lcall expired   ; on: count down (restarted while off)
                jb    acc.7, sm_a5_done
                mov   dptr, #{REASON:#06x}
                mov   a, #0x03                      ; reason 3: on again, but no new video event
                movx  @dptr, a
                lcall restart
                mov   dptr, #{STATE:#06x}           ; idle, NOT cooldown: if the video event was just
                clr   a                             ; late, it must still get its own restart (that
                movx  @dptr, a                      ; one is followed by a cooldown, so no loop)
                ljmp  sm_done
    sm_a5_done: ljmp  sm_done
    {idle_label}
    """ + sleep_asm
    return gate, rest


def patch_panel_restart(image: Image, fast=False, brightness=False, follow=False, gamma=None, sleep=False):
    gate, follow_rest = _follow_asm(sleep) if follow else ((lambda label, off=None: ""), "")
    a4_else = "sm_a5_jump" if follow else "sm_done"
    a5_jump = "sm_a5_jump: ljmp  sm_a5" if follow else ""
    after, routines = _brightness_asm(gamma) if brightness else (f"ljmp  {MAIN_LOOP_TARGET:#06x}", "")
    bl_dispatch = f"""cjne  r1, #{BL_RECORD:#04x}, rs_notbl
                ljmp  rs_bl
    rs_notbl:   """ if brightness else ""
    settle_ms = FAST_SETTLE_MS if fast else SETTLE_MS
    settle, ec_timeout, post_ec, cooldown = (_ticks(m) for m in (settle_ms, EC_TIMEOUT_MS, POST_EC_MS, COOLDOWN_MS))
    state_machine = f"""
    sm:         mov   dptr, #{STATE:#06x}
                movx  a, @dptr
                cjne  a, #0xa1, sm_a2
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}   ; A1: is the EC starting its own init?
                movx  a, @dptr
                jnb   acc.0, sm_a1_wait
                mov   r7, #0xa2
                mov   r6, #{ec_timeout >> 8:#04x}
                mov   r5, #{ec_timeout & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a1_wait: {gate("sm_a1_on")}lcall expired
                jb    acc.7, sm_done_s1
                mov   r7, #0x01                  ; reason 1: no EC init (mode change)
                ljmp  sm_restart
    sm_done_s1: ljmp  sm_done
    sm_a2:      cjne  a, #0xa2, sm_a3
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}   ; A2: wait for the EC to return to video
                movx  a, @dptr
                jb    acc.0, sm_a2_wait
                mov   r7, #0xa3
                mov   r6, #{post_ec >> 8:#04x}
                mov   r5, #{post_ec & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a2_wait: lcall expired
                jb    acc.7, sm_done_s2
                mov   dptr, #{STATE:#06x}        ; the EC never finished: leave it alone
                clr   a
                movx  @dptr, a
    sm_done_s2: ljmp  sm_done
    sm_a3:      cjne  a, #0xa3, sm_a4
                {gate("sm_a3_on")}lcall expired                    ; A3: short pause after the EC's init
                jb    acc.7, sm_done
                mov   r7, #0x02                  ; reason 2: after the EC's own init
                sjmp  sm_restart
    sm_a4:      cjne  a, #0xa4, {a4_else}
                {gate("sm_a4_on", "sm_off_sleep" if sleep else "sm_off")}lcall expired                    ; A4: cooldown after a restart
                jb    acc.7, sm_done
                mov   dptr, #{STATE:#06x}
                clr   a
                movx  @dptr, a
                sjmp  sm_done
    {a5_jump}
    sm_restart: mov   dptr, #{REASON:#06x}
                mov   a, r7
                movx  @dptr, a
                lcall restart
                mov   r7, #0xa4
                mov   r6, #{cooldown >> 8:#04x}
                mov   r5, #{cooldown & 0xFF:#04x}
                lcall set_state
    sm_done:    {after}

    ; state = R7, deadline = now + R6:R5 ticks
    set_state:  mov   dptr, #{STATE:#06x}
                mov   a, r7
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, r5
                mov   r5, a
                inc   dptr
                movx  a, @dptr
                addc  a, r6
                mov   dptr, #{DEADLINE + 1:#06x}
                movx  @dptr, a
                mov   dptr, #{DEADLINE:#06x}
                mov   a, r5
                movx  @dptr, a
                ret

    ; A = high byte of (now - deadline): acc.7 set means not expired yet
    expired:    mov   dptr, #{DEADLINE:#06x}
                movx  a, @dptr
                mov   r5, a
                inc   dptr
                movx  a, @dptr
                mov   r6, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                clr   c
                subb  a, r5
                inc   dptr
                movx  a, @dptr
                subb  a, r6
                ret

    ; one Timer 0 tick (bounded, so a stopped timer cannot hang the main loop)
    wait_tick:  mov   a, {TICK_RAW:#04x}
                mov   r1, #0
                mov   b, #0
    wt_loop:    cjne  a, {TICK_RAW:#04x}, wt_done
                djnz  b, wt_loop
                djnz  r1, wt_loop
    wt_done:    ljmp  fold

    ; the proven sequence, then always video mode + host running (restore_video)
    restart:    mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                movx  a, @dptr
                jb    acc.0, rs_skip                ; not in video mode: send nothing
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                movx  a, @dptr
                jb    acc.0, rs_go                  ; host must be running
    rs_skip:    mov   dptr, #{REASON:#06x}
                movx  a, @dptr
                orl   a, #0x80
                movx  @dptr, a
                ret
    rs_go:      mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)
    rs_next:    mov   dph, r4
                mov   dpl, r5
                clr   a
                movc  a, @a+dptr
                mov   r1, a
                mov   a, #1
                movc  a, @a+dptr
                mov   r2, a
                mov   a, #2
                movc  a, @a+dptr
                mov   r3, a
                mov   a, #3
                movc  a, @a+dptr
                mov   r6, a
                mov   a, #4
                movc  a, @a+dptr
                mov   r7, a
                mov   a, r5
                add   a, #5
                mov   r5, a
                mov   a, r4
                addc  a, #0
                mov   r4, a
                cjne  r1, #{END_RECORD:#04x}, rs_notend
                ljmp  rs_end
    rs_notend:  {bl_dispatch}cjne  r1, #{DELAY_RECORD:#04x}, rs_write
    rs_delay:   mov   a, r2                         ; R3:R2 ms, DELAY_SCALE ticks each
                orl   a, r3
                jz    rs_next
                mov   r0, #{DELAY_SCALE}
    rs_ms:      lcall wait_tick
                djnz  r0, rs_ms
                mov   a, r2
                jnz   rs_nb
                dec   r3
    rs_nb:      dec   r2
                sjmp  rs_delay
    rs_write:   mov   dph, #{DSI_PAGE:#04x}         ; 32-bit DSI register, low byte first
                mov   dpl, r1
                mov   a, r2
                movx  @dptr, a
                inc   dptr
                mov   a, r3
                movx  @dptr, a
                inc   dptr
                mov   a, r6
                movx  @dptr, a
                inc   dptr
                mov   a, r7
                movx  @dptr, a
                cjne  r1, #{GEN_HDR:#04x}, rs_next
                mov   r0, #{FIFO_TICKS}             ; packet sent: wait (bounded) for empty FIFOs
    rs_fifo:    mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0x05
                xrl   a, #0x05
                jz    rs_sent
                lcall wait_tick
                djnz  r0, rs_fifo
    rs_sent:    lcall wait_tick                     ; and a tick of pacing, like the EC
                ljmp  rs_next
    rs_end:     mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                mov   a, #1
                movx  @dptr, a
                clr   a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{RESTARTS:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                ret

    ; replaces the end of the stock "video stable" routine (0x3c43): same EC
    ; interrupt, then arm the fix. Uses only A, DPTR and PSW, like the original.
    vs_hook:    mov   dptr, #0xa044
                movx  a, @dptr
                orl   a, #0x01
                movx  @dptr, a
                mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    vs_done
                mov   dptr, #{STATE:#06x}
                movx  a, @dptr
                xrl   a, #0xa4                      ; cooling down after a restart
                jz    vs_done
                mov   dptr, #{STATE:#06x}
                mov   a, #0xa1
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, #{settle & 0xFF:#04x}
                mov   dptr, #{DEADLINE:#06x}
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER + 1:#06x}
                movx  a, @dptr
                addc  a, #{settle >> 8:#04x}
                mov   dptr, #{DEADLINE + 1:#06x}
                movx  @dptr, a
    vs_done:    ret
    """
    source = _counters_asm(state_machine) + "\n" + follow_rest + routines + "\n" + _table_asm(restart_records(fast, brightness))
    labels = image.place(source, "panel restart: counters, state machine, restart routine and table")
    _redirect(image, T0_VECTOR, T0_ISR, labels["t0_hook"], 0x02, "Timer 0 vector -> tick counter hook")
    _redirect(image, MAIN_LOOP_CALL, MAIN_LOOP_TARGET, labels["loop_hook"], 0x12,
              "main loop call -> counters + panel restart state machine")
    image.put(VIDEO_STABLE_TAIL, bytes([0x90, 0xA0, 0x44]),
              bytes([0x02, labels["vs_hook"] >> 8, labels["vs_hook"] & 0xFF]),
              "video stable notify -> arm the panel restart")
    return labels


PHY_IF_CFG_CALL = 0x03E8          # lcall 0x3832 writing PHY_IF_CFG (value in IRAM 0x36..0x39, MSB first)
PHY_IF_CFG_WRITE = 0x3832
PHY_IF_CFG_BYTE1 = 0x38           # bits 8-15: PHY_STOP_WAIT_TIME
LPCLK_IMMEDIATES = (0x0651, 0x2BB9)   # immediates of "mov 0x45, #0x01" at 0x064F (set-up) and "mov 0x38, #0x01" at 0x2BB7 (DSI reset)


def patch_stop_wait(image: Image, value: int):
    if not 0 < value <= 0xFF:
        raise PatchError("--stop-wait must be 1..255")
    labels = image.place(f"""
    stop_wait:  mov   {PHY_IF_CFG_BYTE1:#04x}, #{value:#04x}
                ljmp  {PHY_IF_CFG_WRITE:#06x}
    """, f"PHY_STOP_WAIT_TIME = {value:#04x} before PHY_IF_CFG is written")
    _redirect(image, PHY_IF_CFG_CALL, PHY_IF_CFG_WRITE, labels["stop_wait"], 0x12,
              "DSI set-up: PHY_IF_CFG write -> stop-wait stub")


def patch_clock_noncontinuous(image: Image):
    for address in LPCLK_IMMEDIATES:
        image.put(address, b"\x01", b"\x03", f"LPCLK_CTRL 1 -> 3 (non-continuous clock) at {address:#06x}")


PANEL_INFO_1_READ = 0x06A3        # mov dptr,#0x01b1 (3 bytes), then movx a,@dptr at 0x06A6
PANEL_INFO_1 = 0x01B1
TRANS_MODE_MASK, TRANS_MODE_BURST = 0x0C, 2 << 2
WRITE32 = 0x384C                  # f_384c: 32-bit register write used by dsi_host_reset
RESET_RELEASE_CALL = 0x2B86       # lcall f_384c writing PWR_UP = 1
CLOCK_REQUEST_CALL = 0x2BDD       # lcall f_384c writing LPCLK_CTRL
DSI_BASE_HI = 0x33                # IRAM: high byte of the port's DSI base address (0xC0 for port 0)
PHY_STATUS_OFFSET = 0xB0
STOP_STATE_LO, STOP_STATE_HI = 0x94, 0x0A   # bits 2 (clock lane), 4, 7 (lanes 0, 1) | 9, 11 (lanes 2, 3)
CLEAN_HOLD_TICKS = 2
CLEAN_WAIT_TICKS = 20


def patch_burst(image: Image):
    labels = image.place(f"""
    burst:      mov   dptr, #{PANEL_INFO_1:#06x}
                movx  a, @dptr
                anl   a, #{~TRANS_MODE_MASK & 0xFF:#04x}
                orl   a, #{TRANS_MODE_BURST:#04x}
                movx  @dptr, a                  ; written back: video_init reads it again later
                ljmp  {PANEL_INFO_1_READ + 3:#06x}   ; the original movx a,@dptr re-reads it
    """, "burst: force SW_PANEL_INFO_1 trans_mode = 2")
    image.put(PANEL_INFO_1_READ, bytes([0x90, 0x01, 0xB1]),
              bytes([0x02, labels["burst"] >> 8, labels["burst"] & 0xFF]),
              "f_0666: SW_PANEL_INFO_1 read -> burst stub")


def patch_clean_reset(image: Image, wait_tick):
    labels = image.place(f"""
    ; between PWR_UP = 0 and PWR_UP = 1: hold the core in reset, then do the write
    hold:       mov   r0, #{CLEAN_HOLD_TICKS}
    hold_loop:  lcall {wait_tick:#06x}
                djnz  r0, hold_loop
                mov   r7, 0x34                  ; reload the DSI base for f_384c (wait_tick uses R6/R7)
                mov   r6, 0x33
                mov   r5, 0x32
                mov   r4, 0x31
                ljmp  {WRITE32:#06x}            ; tail call: f_384c runs at its stock depth

    ; before LPCLK_CTRL: wait (bounded) until clock lane and data lanes are in stop state
    clock_req:  mov   r0, #{CLEAN_WAIT_TICKS}
    clk_poll:   mov   dph, {DSI_BASE_HI:#04x}
                mov   dpl, #{PHY_STATUS_OFFSET:#04x}
                movx  a, @dptr
                anl   a, #{STOP_STATE_LO:#04x}
                xrl   a, #{STOP_STATE_LO:#04x}
                jnz   clk_wait
                inc   dptr
                movx  a, @dptr
                anl   a, #{STOP_STATE_HI:#04x}
                xrl   a, #{STOP_STATE_HI:#04x}
                jz    clk_go
    clk_wait:   lcall {wait_tick:#06x}
                djnz  r0, clk_poll
    clk_go:     mov   r7, 0x34
                mov   r6, 0x33
                mov   r5, 0x32
                mov   r4, 0x31
                ljmp  {WRITE32:#06x}
    """, "clean reset: reset hold time and stop-state wait before the HS clock")
    _redirect(image, RESET_RELEASE_CALL, WRITE32, labels["hold"], 0x12,
              "dsi_host_reset: PWR_UP = 1 write -> hold time first")
    _redirect(image, CLOCK_REQUEST_CALL, WRITE32, labels["clock_req"], 0x12,
              "dsi_host_reset: LPCLK_CTRL write -> wait for stop state first")
    return labels


def build(base: bytes, version_build=None, probe_counters=False, panel_restart=False,
          stop_wait=None, clock_noncontinuous=False, burst=False, clean_reset=False,
          allow_other_base=False, fast_restart=False,
          native_brightness=False, advertise_oled=False,
          follow_panel_enable=False, brightness_gamma=None, sleep_on_panel_off=False) -> Image:
    if sleep_on_panel_off and not follow_panel_enable:
        raise PatchError("--sleep-on-panel-off needs --follow-panel-enable")
    if brightness_gamma is not None and not native_brightness:
        raise PatchError("--brightness-gamma needs --native-brightness")
    if brightness_gamma is not None and not 1.0 <= brightness_gamma <= 3.0:
        raise PatchError("--brightness-gamma must be 1.0-3.0")
    if follow_panel_enable and not advertise_oled:
        raise PatchError("--follow-panel-enable needs --advertise-oled (the driver must send the signal)")
    if native_brightness and not panel_restart:
        raise PatchError("--native-brightness needs --panel-restart")
    if advertise_oled and not native_brightness:
        raise PatchError("--advertise-oled needs --native-brightness")
    if fast_restart and not panel_restart:
        raise PatchError("--fast-restart needs --panel-restart")
    check_base(base, allow_other_base)
    image = Image(base)
    if version_build is not None:
        patch_version_build(image, version_build)
    restart_labels = None
    if panel_restart:
        restart_labels = patch_panel_restart(image, fast_restart, native_brightness,
                                             follow_panel_enable, brightness_gamma, sleep_on_panel_off)          # includes the counters
    elif probe_counters:
        patch_probe_counters(image)
    if native_brightness:
        patch_brightness_init(image, advertise_oled, follow_panel_enable, sleep_on_panel_off)
    if stop_wait is not None:
        patch_stop_wait(image, stop_wait)
    if clock_noncontinuous:
        patch_clock_noncontinuous(image)
    if burst:
        patch_burst(image)
    if clean_reset:
        if restart_labels is None:
            raise PatchError("--clean-reset needs --panel-restart (it uses the tick wait)")
        patch_clean_reset(image, restart_labels["wait_tick"])
    image.finish()
    return image


def audit(image: Image) -> str:
    lines = []
    for address, old, new, why in image.changes:
        lines.append(f"  {address:#06x}+{len(new):<4} {why}")
        if len(new) <= 8:
            lines.append(f"            {old.hex(' ')} -> {new.hex(' ')}")
    return "\n".join(lines) if lines else "  no changes (byte-identical to the base)"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base", help="stock OCM image (32 KB)")
    parser.add_argument("output")
    parser.add_argument("--version-build", type=lambda t: int(t, 0), help="header byte 0x102")
    parser.add_argument("--probe-counters", action="store_true", help="diagnostic tick/loop counters")
    parser.add_argument("--panel-restart", action="store_true", help="the fix (includes the counters)")
    parser.add_argument("--fast-restart", action="store_true", help="shorter waits for --panel-restart (Fix v1)")
    parser.add_argument("--native-brightness", action="store_true",
                        help="set panel brightness from the driver's AUX backlight registers")
    parser.add_argument("--advertise-oled", action="store_true",
                        help="tell the driver to use them (needs --native-brightness)")
    parser.add_argument("--follow-panel-enable", action="store_true",
                        help="restart the panel only while the driver has it enabled")
    parser.add_argument("--sleep-on-panel-off", action="store_true",
                        help="experiment: sleep the panel as soon as the driver signals it's going off")
    parser.add_argument("--brightness-gamma", type=float, metavar="G",
                        help="experiment: brightness curve for a panel whose light follows level^G")
    parser.add_argument("--stop-wait", type=lambda t: int(t, 0), help="experiment: PHY_STOP_WAIT_TIME")
    parser.add_argument("--clock-noncontinuous", action="store_true", help="experiment: LPCLK_CTRL = 3")
    parser.add_argument("--burst", action="store_true", help="experiment: DSI burst video mode")
    parser.add_argument("--clean-reset", action="store_true", help="experiment: gentler dsi_host_reset")
    parser.add_argument("--audit", action="store_true", help="list every changed byte range")
    args = parser.parse_args(argv)
    with open(args.base, "rb") as f:
        base = f.read()
    try:
        image = build(base, version_build=args.version_build, probe_counters=args.probe_counters,
                      panel_restart=args.panel_restart, stop_wait=args.stop_wait,
                      clock_noncontinuous=args.clock_noncontinuous, burst=args.burst,
                      clean_reset=args.clean_reset, fast_restart=args.fast_restart,
                      native_brightness=args.native_brightness, advertise_oled=args.advertise_oled,
                      follow_panel_enable=args.follow_panel_enable,
                      brightness_gamma=args.brightness_gamma,
                      sleep_on_panel_off=args.sleep_on_panel_off)
    except PatchError as error:
        sys.exit(f"error: {error}")
    data = bytes(image.data)
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"{args.output}: {bridge_flash.describe_image(data)}")
    print(f"  SHA-256 {hashlib.sha256(data).hexdigest()}")
    if args.audit:
        print("Changes:")
        print(audit(image))
    return 0


if __name__ == "__main__":
    sys.exit(main())
