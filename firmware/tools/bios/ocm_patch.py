#!/usr/bin/env python3
"""Build DeckSight bridge (ANX OCM) firmware images from the stock image.

  python3 firmware/tools/bios/ocm_patch.py BASE OUT --version-build 0xD5 --audit

BASE is the stock 32 KB OCM image v1.06.04: the BIOS copy (FFS 9043a177-...)
or a backup of your own bridge (firmware/tools/decksight.py backup); both are
byte-identical and checked by SHA-256. The image is not in the repo.

With no options the output is byte-identical to BASE. Every option is a named
patch that says exactly which bytes it changes; --audit lists them. The CRC-32
at 0x7FFC is recomputed last. Write the result with
firmware/tools/decksight.py write OUT.

Patches:
  --version-build N   set header byte 0x102 (reported as bridge reg 0x01:0x99,
                      not visible to the host; 0x100/0x101 also go to DPCD
                      0x50A/0x50B, so they are left alone). Use it to tell our
                      images apart from stock: stock is 0x04.
  --probe-counters    diagnostic, no behaviour change: count Timer 0 ticks in
                      bridge regs 0x01:0xBA/0xBB and main-loop passes in
                      0x01:0xBC/0xBD (16-bit, little-endian). Reading them
                      twice gives the real tick length and proves injected
                      code runs.
  --panel-restart     THE FIX (includes the counters). After every "video
                      stable" the bridge itself runs the boot service's proven
                      sequence (_restart_steps below): display off, sleep in, command mode,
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
  --wake-after-sleep  EXPERIMENT (needs --sleep-on-panel-off): one sequence.
                      After an early sleep, the restart skips display off /
                      sleep in and only wakes the panel: order A (DPCD 0x332
                      = 0, the default) without a link reset, order B (0x332
                      = 1) with the link reset as video starts. If the panel
                      wasn't put to sleep first (boot, wake, no "off"), it
                      does v2's full restart. Counters: 0x334 wakes A, 0x335
                      wakes B, 0x336 full restarts. It doesn't correct faults.
  --proper-wake       Game/Desktop switches and refresh changes in the Linux /
                      Valve order, once: when the driver turns the panel off,
                      display off, 50 ms, sleep in; when video is stable, wake
                      with the link reset as video starts and 120 ms after sleep
                      out. Safety net: asleep for 0.5 s while the driver wants
                      it on -> wake again (reason 4, counted in DPCD 0x337).
                      Boot and wake from suspend are unchanged from v2.
  --valve-wake        The OLED Deck's (Galileo) design on Game/Desktop switches
                      and refresh changes: when the driver turns the panel
                      off, display off, 50 ms, sleep in, 120 ms, command mode.
                      While it's asleep, the reset at video start only pulses
                      PWR_UP (no PHY or clock-lane rewrite). When video is
                      stable: sleep out, 120 ms, the init, video, level,
                      display on (no extra reset). Safety net as
                      --proper-wake. Counter: DPCD 0x338 light resets.
                      Boot and wake from suspend are unchanged.
  --valve-only        --valve-wake, but the reset at every video start is the
                      light one (Galileo sets up the PHY only at start-up), and
                      none of v2's restarts: after the EC's start-up, or video
                      without an "off" first, nothing is sent (counted in DPCD
                      0x336). DPCD 0x339 counts the EC's start-ups.
  --advertise-hbr2    with --valve-only: the eDP link capability the EC writes
                      at every bridge power-up (2 lanes x 2.7 Gbps) is put
                      back to 2 lanes x 5.4 Gbps in the main loop, so the
                      driver can send 8 bpc at 80 Hz. DPCD 0x33D counts it.
  --panel-probe       with --advertise-hbr2 (E12): test switches, nothing
                      happens until asked. Write DPCD 0x33E (bit 0 = read the
                      panel's standard DCS registers, bit 1 = DSC output
                      wanted); at the next wake (video back, panel still
                      asleep) the bridge does it before waking the panel.
                      DPCD 0x33F: bit 0 reads done, bit 1 DSC on, bits 4-7
                      short replies. Replies at 0x1340-0x1359 and byte counts
                      at 0x1360-0x136F (mailbox page 0x13). DSC on is not
                      told to the panel: expect a broken picture until off.
  --panel-dsc         --panel-probe (E16) with E15's wake reads, and instead of
                      E15's scaler test the bridge's own DSC encoder (3:1):
                      DPCD 0x33E bit 1 = DSC on, bit 2 = one 1080-wide slice
                      instead of two 540-wide. At the next video start while
                      the panel sleeps: the compressed table (360 wide),
                      H_BLANK, DSC_EN and the PPS, then the stock apply. In
                      every wake while on, after the wake's 9F 01: C6 11 8A
                      (88), the PPS in C7/C8/C9, then 07 01. The GPU must send
                      3x the table's line (E18: 360 + 47/1/8, so 1080 + 168).
                      E18 also reads the panel's 05 after each DSC packet
                      and DSC_DEBUG_2 before/after the switch, after the
                      wake's packets and after its reads. E19 adds the
                      standard DSI PPS packet (type 0x0A, 128 bytes) before
                      07 01, and reads page-1 C5 (05s at 0x375-0x37A,
                      DSC_DEBUG_2 at 0x37B-0x37E).
  --bridge-start     --valve-only, and the bridge owns the panel start-up, as
                      on Galileo: at the first video start after power-up the
                      DSI host is held off (PWR_UP = 0), so the EC's start-up
                      packets reach nothing; when the EC is done: command
                      mode, release, then the proven start once. Fallbacks
                      start anyway (reason 5). DPCD 0x33A hold state, 0x33B
                      bridge start-ups, 0x33C FIFO status at the release
                      (bit 7: the host had been released early).
  --wake-order A|B    with --wake-after-sleep: the order set at every start-up
                      (the bridge powers off on Game/Desktop switches)
  --brightness-gamma G  EXPERIMENT (needs --native-brightness): instead of
                      v2's straight line, use a curve for a panel whose light
                      follows level^G, matched to KDE's EDR so normal white
                      stays steady. Same 0x280-0x900 limits. G is not measured.
  --brightness-test-levels  TEST (needs --native-brightness): the table
                      entries above 496 nits, which the driver never asks for,
                      send higher panel levels (0x0A00-0x1FFF and r03's 99 19)
                      for `decksight.py test brightness-power`. Everyday
                      brightness is unchanged (0x280-0x900).
  --brightness-max DBV  (needs --native-brightness) the top panel level the
                      slider reaches, instead of 0x900 (r04's limit). At most
                      0x0A00: E32-E34 measured the panel flat from there up (its
                      calibrated HBM3 band). Fix v3.6 uses 0x09E8 (E35's pulse
                      test: the panel is no brighter above it).
  --hbm1              (needs --no-panel-dimming) E38: every start-up and wake
                      sends 53 E0 (HBM1 area, as AYN's and the Linux drivers)
                      instead of 53 61, which caps the panel at about 0x0A00.
                      --brightness-max may then go up to 0x0B80: full-screen
                      white breaks up above about 0x0BC0 (the supply's limit).
  --elvss-offset HEX  (needs --hbm1) E40: every wake's own 51 09 00 00 00 00
                      carries this ELVSS offset as its fifth byte (datasheet:
                      bit 7 on, bit 6 sign, bits 5-0 size): a smaller ELVSS,
                      less pixel power. 84-8C only (2026-12-19: 8D and up wrong
                      when dim, C4/C8 add load). The bridge's 3-byte level writes
                      leave it alone. The EC's boot start-up doesn't carry it.
  --hardening         E41: fixes from the 2026-12-22 code review, on Fix
                      v3.7's options; none changes when or how the panel
                      wakes. The writes list's length is checked again after
                      it is re-read; a read reply can't run past 0x135F; raw
                      brightness 0 and a driver level of 0 send the table's
                      bottom (at a wake, 0 still means never set); with
                      --own-edid and --advertise-hbr2, the link caps are also
                      written before HPD.
  --wake-fixes        E42: the 2026-12-22 review's sleep/wake fixes, on the
                      --valve-only design: a screen-off during A1 sleeps an
                      awake panel; A5 retries a skipped sleep while the panel
                      is awake and the video still runs; the A5 fallback and
                      the A6 safety net wake our sleeping panel only with
                      stable video.
  --brightness-measured  (needs --native-brightness) E38: the table sends
                      the panel level that gives the asked-for light, from the
                      camera measurement (MEASURED_LIGHT), so the driver's
                      millinits are real millinits. Not with --brightness-gamma.
  --brightness-min DBV  (needs --native-brightness) the bottom panel level,
                      instead of 0x280. At least 0x0001 (0 = off). Fix v3.6
                      uses 0x0005: the panel is no dimmer below it (E35).
  --brightness-raw    (needs --native-brightness) a DPCD 0x320 value
                      0x5A00hhll is sent to the panel as level hhll (13 bits),
                      skipping the table, for the brightness tests. The driver
                      never writes such values. In Fix v3.6.
  --panel-tests       (needs --panel-writes) E22's DSC test and E15's scaler
                      test built in beside the reads, dormant: DPCD 0x3BD
                      chooses what the asleep hook runs (0 reads, 1 DSC,
                      2 scaler; 0 at power-up). In Fix v3.6.
  --own-edid          the bridge serves its own EDID, as Valve's OLED Deck does
                      (Galileo copies one from its firmware to page 0x03): after
                      the EC has pushed r04's EDID and its panel table, and
                      before it releases HPD, video_init's table load (0x2078)
                      is redirected to copy R04_EDID (with --edid-name's
                      monitor name) over the EC's. Same EDID otherwise, so the
                      driver, KDE and Gamescope (DSO 5001) see the same display.
  --edid-name TEXT    with --own-edid: the EDID's monitor name (max 13
                      characters; r04: "DeckSight"), to prove whose EDID it is.
  --edid-modes LIST   with --own-edid: the EDID's refresh rates (e.g. 60,85,75,
                      72,50,48 = E37; the first is preferred), each with exactly
                      the timings Gamescope/DeckSight-85hz.lua makes and the
                      pixel clock rounded up to 10 kHz as the lua does, so KDE
                      and Game Mode run the same modes. Above 80 Hz needs
                      --advertise-hbr2.
  --edid-colour measured
                      with --own-edid: the EDID's colour data (R, G, B, white)
                      from the Gamescope script's measured set, as Game Mode.
  --edid-peak NITS    with --own-edid: the EDID's peak brightness (HDR block,
                      max CLL and max FALL; r04: 496.7). The driver's brightness
                      maximum follows max FALL (E38: 419 -> the driver's 416).
  --irc-abl SPEC      EXPERIMENTAL (hardware-ABL prototype). Needs
                      --bridge-start. On every cold boot and wake (after
                      9F 01 + B4, before --panel-writes so panel-write can
                      override live), writes group 12 IRC-GC C2 (DBV_SET0..2),
                      C3 (APL_SET0..2), all nine full 54-byte flat gain tables
                      C6-CE (GC0-GC8, 36 identical 11-bit taps each), enables
                      C0 = 0x01, and restores 9F 01 (aborts to 9F 01 without
                      C0 = 0x01 on FIFO timeout); hdr-band1 also disables
                      B7 Data Remap (needs --hbm1 and --elvss-offset). Uses a
                      2-step soft wake (caps pre-29h DBV at <= 0x0900, then
                      restores full DBV after SOFT_WAKE_MS). SPEC is a preset
                      (test-dim, hdr-band1, hdr) or custom
                      d0,d1,d2:a0,a1,a2:g0,...,g8 (each int base 0).
  --stop-wait N      PHY_STOP_WAIT_TIME (DSI 0xA4 bits 8-15) = N instead of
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
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402

sys.path.insert(0, os.path.dirname(HERE))
from decksight_lib import bridge as bridge_flash  # noqa: E402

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
        self.labels = {}             # every label placed so far (the emulator tests use them)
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
        self.labels.update(labels)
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


# Hook points in the stock image (see firmware/BRIDGE-REFERENCE.md).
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
# 53h WRCTRL. Datasheet: bit 3 = dimming. r04 sends 69 (dimming on). Seen on the Deck
# 2026-12-07: with 69 a brightness jump fades; with 61 (sent live) it is instant.
WRCTRL_R04 = (GEN_HDR, 0x69 << 16 | 0x53 << 8 | 0x15)
WRCTRL_NO_DIMMING = (GEN_HDR, 0x61 << 16 | 0x53 << 8 | 0x15)
# --hbm1 (E38): 53 E0, what AYN's and the Linux drivers send: bits 7-6 = 3 (HBM1 area), BCTL on,
# dimming off, HBM_EN off. Measured 2026-12-18 (phone app, 10% white box): 53 61 (HBM3 area)
# tops out at about 380 whatever 51h says; 53 E0 follows the same curve up to 0x0A00 and keeps
# rising to about 1000 at 0x1000. Full-screen white breaks up into rolling bars from about
# 0x0BC0-0x0BE0 (a third of the screen is fine at 0x0FFF): the panel's supply can't feed more
# (ACL/MCL, the ELVSS offset and AYN's VGL changed nothing). So with --hbm1 the top may go up
# to DBV_HBM1_SAFE, a margin under that edge.
WRCTRL_HBM1 = (GEN_HDR, 0xE0 << 16 | 0x53 << 8 | 0x15)
HBM1 = "hbm1"                     # restart_records' dimming value for 53 E0
DBV_HBM1_SAFE = 0x0B80            # only the option's limit: 2026-12-19 it did give bars on full white
# top of Band 1 (-3.0 V, < 0x0DBB): HW-verified bar-free on full white with --irc-abl hdr + 8B
# (B7 ON); with B7 OFF + 8B, 0x0DAA (~835 nits est. w/ 8B, ~922 nits pre-8B) passed gradual sweeps
# but barred on sudden 0%->100% cuts at 60 Hz and Doom Eternal's splash screen.
DBV_BAND1_MAX = 0x0DAA
# --elvss-offset (E40): 51h's fifth byte (datasheet p.169). The wake's 51 09 00 00 00 00 is a long write: payload
# word 51 09 00 00, then 00 00 (the fifth parameter is the second word's byte 1), then the header (6 bytes, 39).
# test elvss, 2026-12-19/20: 84-8C fine, 8D/8E wrong when dim, 8F bars; C4/C8 (sign bit) add load. 8A/8B: full
# white clean to 0x0BA0, bars at 0x0BC0; 8B -0.18 W against 8A, very slight purple in very dim greys.
ELVSS_OFFSETS = range(0x84, 0x8D)
# E39's top: no bars on any picture. `test auto-limit-check --max`, 85 Hz: 0x0A87 held three 20 s runs
# after 22 failures in a row above it (the edge drops as the panel is worked); this is 3% less light.
DBV_E39_TOP = 0x0A6A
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
# --wake-after-sleep (needs --sleep-on-panel-off): one sequence instead of
# v2's sleep + restart. DPCD 0x332-0x336 (zone 3 RAM), cleared at start-up.
WAKE_ORDER = 0x1332               # 0 = order A (no link reset at video start), 1 = order B
ASLEEP = 0x1333                   # 1 = we put the panel to sleep and nobody has woken it since
WAKES_A, WAKES_B, FULL_RESTARTS = 0x1334, 0x1335, 0x1336   # 8-bit counters
# --proper-wake: order B built in, Linux's waits, and a safety net (state A6):
# asleep while the driver wants the panel on -> wake it again after this long.
RETRY_WAKES = 0x1337              # 8-bit counter of safety-net wakes (reason 4)
RETRY_MS = 500
LINUX_DISPLAY_OFF_TICKS = 45      # 50 ms after display off (Linux), r04/fix4 use 20 ticks
LINUX_SLEEP_OUT_MS = 120          # after sleep out (Linux, AYN), r04 waits 60
# --valve-wake: the OLED Deck's (Galileo) design on top of the above.
# Galileo's stream-stable handler (0x2776) only pulses PWR_UP (0x5F1C); stock's
# dsi_host_reset (0x2AF3) also rewrites PHY_RSTZ (0xA0) and LPCLK_CTRL (0x94).
# Galileo sleeps the panel, waits 120 ms and switches to command mode when
# DPCD 0x32F drops, and wakes it with no extra reset.
VIDEO_EVENT_RESETS = (0x112B, 0x116B)   # video_event_handler: stream stable, recalculate
DSI_HOST_RESET = 0x2AF3
LIGHT_RESETS = 0x1338             # 8-bit counter: light resets done while asleep
VALVE_SLEEP_WAIT_TICKS = 107      # 120 ms after sleep in (Galileo 0x78), then command mode
# --valve-only: --valve-wake with the light reset at every video start (Galileo
# sets up the PHY only at start-up) and none of v2's restarts: a restart asked
# for while the panel is awake sends nothing (counted in FULL_RESTARTS).
EC_STARTS = 0x1339                # 8-bit counter: EC panel start-ups seen (state A2)
# --bridge-start (E10): --valve-only, and the bridge owns the panel start-up, as
# Galileo does. At the first video start after the bridge powers up, the DSI
# host is held in reset (PWR_UP = 0) instead of pulsed, so the EC's start-up
# packets reach nothing; when the EC is done, the bridge switches to command
# mode, releases the host and sends the proven start once.
HOLD = 0x133A                     # 0 = none, 1 = armed at power-up, 2 = holding PWR_UP = 0
BRIDGE_STARTS = 0x133B            # 8-bit counter: start-ups the bridge did itself
RELEASE_STATUS = 0x133C           # CMD_PKT_STATUS bits 0-6 just after the release (0x05 = FIFOs empty);
                                  # bit 7 = the host was already running (something released it early)
HOLD_MS = 2000                    # state A7: held this long with no "video stable": start anyway
# --advertise-hbr2: the EC's start-up writes DPCD 0x001/0x002 = 0a 82 (2 lanes x
# 2.7 Gbps); the main loop puts back 2 lanes x 5.4 Gbps (HBR2), with enhanced
# framing and TPS3 as the bridge's own defaults have. Soak-tested on the Deck
# by forcing the driver to 2 x 5.4 after a wake: 10 min, 0 symbol errors.
LINK_CAPS = 0x1001                # DPCD 0x001 MAX_LINK_RATE, 0x002 MAX_LANE_COUNT
HBR2_CAPS = (0x14, 0xC2)          # 5.4 Gbps; enhanced framing + TPS3 + 2 lanes
CAPS_FIXES = 0x133D               # 8-bit counter: times the caps were put back (DPCD 0x33D)
# --panel-probe (E12): on request, at the next wake (video started, panel still
# asleep, before the wake is sent), read the panel's standard DCS registers
# and/or switch the bridge's DSC output. Request and status are AUX-writable
# DPCD (zone 3); the results are past the zones, read them through the mailbox.
PROBE_REQUEST = 0x133E            # DPCD 0x33E: bit 0 = read the panel, bit 1 = DSC output wanted
PROBE_STATUS = 0x133F             # DPCD 0x33F: bit 0 = reads done, bit 1 = DSC output on,
                                  # bits 4-7 = commands the status bit never showed a reply for
PROBE_DATA = 0x1340               # the replies, in PROBE_READS order, each in a slot of its size
PROBE_BASELINE = 0x135A           # E13: 0xC070-0xC073 as read just before the first command
PROBE_COUNTS = 0x1360             # E13: FIFO words the status bit showed as arrived, per command
PROBE_CLEAR_BYTES = 0x30          # 0x1340-0x136F
# Standard (MIPI DCS) reads only, nothing manufacturer-specific: display ID,
# ID1-3, DDB start (supplier/model/revision), power/address/pixel/image/signal
# modes, self-diagnostic, DSI error count, compression mode, brightness,
# control display, CABC.
PROBE_READS = ((0x04, 3), (0xDA, 1), (0xDB, 1), (0xDC, 1), (0xA1, 8), (0x0A, 1), (0x0B, 1), (0x0C, 1),
               (0x0D, 1), (0x0E, 1), (0x0F, 1), (0x05, 1), (0x03, 1), (0x52, 2), (0x54, 1), (0x56, 1))
READ_TICKS = 34                   # Galileo 0x41B3: up to 0x22 polls, one per ms, then it reads the
                                  # word anyway. E12 skipped the read on a timeout and got nothing:
                                  # on the Deck the "read FIFO empty" bit stayed set (E13 reads anyway)
GEN_PLD_DATA = 0x70               # generic payload FIFO (read side), one 32-bit word per pop
WAKE_51 = ((GEN_PLD_DATA, 0x00000951), (GEN_PLD_DATA, 0x00000000), (GEN_HDR, 0x639))   # --elvss-offset
PLD_R_EMPTY = 4                   # CMD_PKT_STATUS bit: read payload FIFO empty
EC_INFO1, DSC_FLAG = 0x01B1, 0x02  # EC panel table byte 0xB1, bit 1 = DSC
# E20: 0xB1 bits 3-2 = the DSI transmit mode (Analogix's REG_PANEL_TRANS_MODE: 0 non-burst
# pulses, 1 non-burst events, 2 burst). The EC's table: 1. With DSC the bridge runs burst:
# the stock set-up then makes VID_MODE_CFG burst and the DSI line 1.2x faster (375 byte
# clocks for 312), the 1.2 in Analogix's H_BLANK formula. Emulated; E16-E19 ran non-burst,
# and the encoder's buffer over- and underflowed the whole time (DSC_DEBUG_2 live 0x88).
# Why it matters: this Deck's table has 0x9E bit 6 + 0x9F = 0x7B, so the DSI PLL (f_3387 in
# 0x13C0) always runs the lanes 1.23x faster than the pixels. Burst stretches the DSI line by
# 1.2 (f_38F0 in timing_recalc) to match: 375 byte clocks at 1.23x = the input line (-2%).
# Non-burst kept 312, a DSI line 19% shorter than the input's: fine for plain pixels, but
# the encoder can't produce a compressed line that early.
TRANS_MASK, TRANS_EVENTS, TRANS_BURST = 0x0C, 0x04, 0x08
DSC_IRAM = (0x9A, 0x9D)           # f_0666 sets both to 2 with the DSC flag, 1 without (emulated)
DSI_SETUP, TIMING_RECALC = 0x0103, 0x213F
DSI_DSC = 0xF0                    # bridge DSI register: dsi_setup writes 1 with DSC, nothing without
# --panel-scaler (E14): the panel's upscaler test (ICNA3512 datasheet: 42h WRUPSCM,
# 48h WRDSIM). Same request/status bytes; reads move into the wake, after sleep out.
REQ_READ, REQ_DSC, REQ_COMMANDS, REQ_720 = 0x01, 0x02, 0x04, 0x08
REQ_UPSCALE_SHIFT = 4             # bits 4-5: which 42h parameter (UPSCALE_PARAMS)
REQ_GRAM, REQ_WINDOW = 0x40, 0x80 # 48 02 (video through GRAM) instead of 48 03; send 2A/2B
UPSCALE_PARAMS = (0x00, 0x12, 0x11, 0x10)   # off; on + mode 2 / 1 / 0 (the two tables disagree)
DSI_MODE_BYPASS, DSI_MODE_GRAM = 0x03, 0x02
TABLE_LOAD, DPHY_TIMING = 0x0666, 0x3712   # f_0666; f_3712 when 0x01:B1 bit 6 (stock 0x2078)
TEST_RECORD = 0xAC                # wake-table record: the requested commands, then the reads
TEST_AFTER = (GEN_HDR, 0x48 << 8 | 0x15 | DSI_MODE_BYPASS << 16)   # right after the wake's own 48 03
SCALER_READS = ((0x43, 1), (0x49, 1), (0x0A, 1), (0x0B, 1), (0x0C, 1), (0x0D, 1), (0x0E, 1), (0x0F, 1),
                (0x05, 1), (0x54, 1), (0x56, 2), (0x52, 2), (0x45, 3), (0x04, 3))
SCALER_SENT = 0x1370              # 48 parameter, 42 parameter, window (0 none, 1 720, 2 1080),
                                  # CMD_PKT_STATUS after them, wakes with commands, size switches
# E14 on the Deck: 0x1340-0x137F hold nothing (writes lost, reads 0) - only the DPCD
# blocks a zone maps (0x3180 + 8n = block >> 5) are RAM. E14 kept the wake's table
# pointer there and lost the rest of the wake. E15: nothing the code depends on lives
# there; zones 4-5 map 0x340 and 0x360 (Galileo maps 0x360 with zone 4), only for
# the results, and RAM_MARK shows whether that worked.
SCALER_ZONES = ((0x31A0, 0x340 >> 5), (0x31A4, 0), (0x31A8, 0x360 >> 5), (0x31AC, 0))
RAM_MARK, RAM_MARK_VALUE = 0x137F, 0x5A
FULL_SIZE = (1080, 1920)          # the EC's table on this Deck; the only size switched from/to
SCALER_CLEAR_BYTES = 0x3F         # 0x1340-0x137E, then RAM_MARK
SMALL_SIZE = (720, 1280)
WINDOWS = {720: (719, 1279), 1080: (1079, 1919)}   # 2A/2B end column/page
# --panel-dsc (E16): the bridge's DSC encoder (brief: "3:1 DSC (VESA) on its MIPI
# output"; register names from Analogix's Chicago driver), with the panel told as
# Chipone's own 120 Hz DSC bench script does (page 1: C6, then the PPS in C7-C9).
# E12 only flipped the table's DSC flag (no PPS, DSC_EN, H_BLANK or compressed
# table, panel not told); this is the whole set.
REQ_ONE_SLICE = 0x04              # E16: one slice 1080 wide (AYN's layout), not two 540 wide (Chipone's)
REQ_BARS = 0x08                   # E21: the bridge's own colour bars (Analogix VIDEO_BIST_MODE), with or
                                  # without DSC: video timed by the bridge itself, the eDP input ignored
# E22: request bits 4-5 = the DSI timing while DSC runs (DSC_TIMINGS). The EC's table has 0x01:9F =
# 0x7B: f_3387 then runs the lanes 1.23x the data rate in every mode; with 9F = 0 it uses 1.2 in
# burst (the same 1.2 f_38F0 stretches the line by) and exactly 1x otherwise. E19 (events, 7B: line
# 19% short of the input's) and E20 (burst, 7B: 2.4% short) both mismatched; on the Deck E21's eDP
# test read 0F = 00 (the panel's "timing met" bit clear) where the bridge-timed bars read 40.
REQ_TIMING_SHIFT, REQ_TIMING = 4, 0x30
LANE_FACTOR, EC_LANE_FACTOR = 0x019F, 0x7B
DSC_TIMINGS = ((TRANS_BURST, EC_LANE_FACTOR),     # 0: E20 (burst, lanes 1.23x, line 1.2x)
               (TRANS_BURST, 0),                  # 1: burst, lanes and line both 1.2x
               (TRANS_EVENTS, 0),                 # 2: the EC's events mode, lanes exactly 2x the data: exact
               (TRANS_EVENTS, EC_LANE_FACTOR))    # 3: E19 (events, lanes 1.23x)
DSC_BITS = REQ_DSC | REQ_ONE_SLICE | REQ_BARS | REQ_TIMING
# E21: 0xB1 bit 5 (VIDEO_BIST_MODE): f_0666 then sets IRAM 0x5D = 0x20, timing_recalc and f_3387
# skip their 1.2/1.23 line and lane stretches, and the stock video start (0x208F) calls f_32F7
# instead of the input FIFO set-up: the DSI PLL from the table alone (not the DP M/N),
# TEST_PATTERN_CTRL (0x01:ED) = DISPLAY_BIST_EN, the threshold; then a short delay and a host
# reset. Emulated: same packet size/line time as without bars, lanes 1/3 with DSC.
VIDEO_BIST = 0x20
BIST_START = 0x32F7               # f_32F7, as the stock firmware at 0x2094
TEST_PATTERN_CTRL, DISPLAY_BIST_EN = 0x01ED, 0x08
DELAY_BUSY = 0x3DAB               # R7 x 9 x 256 djnz; stock waits R7 = 10 after f_32F7
DSC_PLAIN = (1080, 136, 1, 24)    # the EC's table on this Deck: H active, HFP, HSYNC, HBP (0x01:A0-A7)
DSC_TABLE = (360, 47, 1, 8)       # 3:1: the GPU sends 1080 + 3 x 56 = 1248 per line (E18; E16/E17
                                  # used 45: 1242 = 3 x 414, a DSI line of 310.5 byte clocks)
DSC_CTRL, DSC_EN = 0x0140, 0x01   # R_DSC_CTRL_0 bit 0 (bit 7 is the flash code's READ_STATUS_EN)
H_BLANK = 0x01EF                  # H_BLANK_L/H: Analogix's DSC_setting writes (blank x 3) x 1.2 + 1 (202 for E18)
DSC_H_BLANK = sum(DSC_TABLE[1:]) * 3 * 12 // 10 + 1
PPS_XDATA, PPS_BRIDGE_BYTES = 0x0280, 112   # PPS_REG_0-111 (page 0x02 0x80-0xEF)
PPS_PANEL_PARTS = ((0xC7, 0, 32), (0xC8, 32, 32), (0xC9, 64, 24))   # Chipone: PPS bytes 0-87
DSC_C6 = {540: (0x11, 0x8A), 1080: (0x11, 0x88)}   # Chipone 2 decoders x 540 / AYN 1 x 1080
DSI_PLL = 0x13C0                  # the PLL from the DP M/N (and IRAM 0x61), as at every video start
# 0x2DC5 (input FIFO set-up) must NOT run while the link is up: it ends by writing DPCD
# 0x100/0x101 = 06 82, the receiver's pre-training default (1.62 Gbps). E16 called it and
# the eDP link dropped (2 x 1.62G, lanes not trained, black). E17 sets only what it computes
# for our two tables (emulated; checked by the tests): IRAM 0x61 and the threshold.
INPUT_FIFO = 0x2DC5
LANE_DSC_IRAM = 0x61              # 1 = DSC_EN: dsi_pll_setup makes the lane rate x2 instead of x6
INPUT_THRESHOLD = (0x20E8, 0x20EC)   # low, high
THRESHOLDS = {False: 0x01A4, True: 0x0226}   # what 0x2DC5 computes for the EC's table / the 3:1 table
DSC_EVENTS_THRESHOLD = 0x01A8                # E22: the 3:1 table in events mode (either lane factor; emulated)
                                             # in burst (E20; E18/E19 non-burst 0x1A8, E17 0x1A5)
COMPRESSION_ON = (GEN_HDR, 0x01 << 8 | 0x07)  # DSI compression mode packet, enable
PPS_PACKET, PPS_PACKET_BYTES = 0x0A, 128      # E19: the standard DSI PPS long packet (Chipone's bench
                                              # script: mipi.write 0x0A <PPS>, then 0x07 0x01)
PAGE_1 = (GEN_HDR, 0x01 << 16 | 0x9F << 8 | 0x15)   # the wake's 9F 01 (after FD 5A 5A)
# E21: only commands the ICNA3512 datasheet lists (it has no 03h, 0Ch, 0Dh: E16-E20's "03 = 00" meant
# nothing), read on page 0 (9F 00 first, 9F 01 back after): E16-E20 read with page 1 selected.
# 0A power mode, 0E bit 0 = error on DSI, 0F self-diagnostic (D7 OTP loaded, D6 booster/timing
# met, D0 checksum), 05 DSI error count, 8F error flags, 49 DSI mode, 54, 0B, A2 RDPPS: the
# first 8 bytes of the panel's PPS (ours: 11 00 00 89 30 80 07 80; its OTP's: 12 00 00 A0 ...)
DSC_READS = ((0x0A, 1), (0x0E, 1), (0x0F, 1), (0x05, 1), (0x8F, 1), (0x49, 1), (0x54, 1), (0x0B, 1),
             (0xA2, 8))
PAGE_0 = (GEN_HDR, 0x00 << 16 | 0x9F << 8 | 0x15)
UNLOCK = (GEN_PLD_DATA, 0x5A5AFD)            # FD 5A 5A, sent (with header 0x0339) by every wake before 9F
# E19: + C5 (still on page 1 at the reads): Chipone's script has "9F 01, C5 01 // DSC off". Read only.
DSC_SENT = 0x1370                 # CMD_PKT_STATUS after the commands, OR of it after each payload word
                                  # (bit 3: payload FIFO full), wakes with DSC, switches, refusals
DSC_ERRORS = 0x1375               # E18-E20: the panel's 05 after each DSC packet (0x1375-0x137A). E21: not
                                  # read any more (it was read on page 1, so not the documented 05h)
DSC_DEBUG = 0x027C                # DSC_DEBUG_2: bits 7-4 FIFO overflow, 3-0 underflow (BUF00-11)
DSC_DEBUG_AT = 0x137B             # E18: DSC_DEBUG_2 before a switch, after it, after the wake's DSC
                                  # commands, after the wake's reads (E19: 0x137B-0x137E)
# --panel-reads (E24): reads only, meant to stay in the release. On request, while the panel
# is asleep and before the wake (E13's A1 hook): FD 5A 5A, 9F 00, the host's list, 9F 01.
# E23 read inside the wake (E21's place) and the Deck showed cross-feed + a rolling picture.
# No DSC, scaler or size code. Results in the zone 4-5 RAM, as E15.
READS_DATA, READS_DATA_END = 0x1340, 0x1360   # replies, packed in list order (32 bytes)
READS_LIST, READS_MAX = 0x1360, 8             # host list: up to 8 (command, length); length 0 ends it
READS_COUNTS = 0x1370                         # FIFO words the status bit showed, per command
READS_BASELINE = 0x1378                       # 0xC070-0xC073 before the first read
READS_DONE = 0x137C                           # commands read in the last run
# Set at power-up, so a bare request works: IDs, power mode, signal mode, self-diagnostic,
# DSI error count, control display, A0 chip ID (first 8 of its 27 bytes)
DEFAULT_READS = ((0xDA, 1), (0xDB, 1), (0xDC, 1), (0x0A, 1), (0x0E, 1), (0x0F, 1), (0x05, 1), (0x54, 1))
DISPLAY_OFF_TICKS = 20            # display off -> sleep in (r04 waits 64 ms; fix4 20)
FOLLOW_MS = 1000                  # state A5: panel enabled this long (1130 ms) with no new "video
                                  # stable". On the Deck it came up to about 635 ms after enable
BL_RECORD = 0xAB                  # restart-table record: send the current level
STREAM_STABLE = 0x66              # IRAM: 1 while a stable stream is seen
# "Floating DPCD zones": 32-byte blocks (DPCD address >> 5) the host can use.
# Stock sets zones 0-1 (0x29, 0x08) just before INIT_CALL. Galileo also sets
# zones 2-7; these are its zones 2 and 3, which cover 0x300-0x33F.
DPCD_ZONES = ((0x3190, 0x300 >> 5), (0x3194, 0), (0x3198, 0x320 >> 5), (0x319C, 0))
# --name (E28 on): the firmware's name in ASCII, NUL-padded, at DPCD 0x380-0x39F (zone 6,
# unused by stock and by our other builds), so the tools can show "DeckSight Fix v3.3"
# instead of a build byte. Copied at power-up from a db block, which also lets the tools
# find the name in an image file (NAME_MARK).
NAME_ZONE = ((0x31B0, 0x380 >> 5), (0x31B4, 0))
NAME_TEXT, NAME_SIZE = 0x1380, 32
NAME_MARK = b"DeckSight "         # every name starts with this
# --panel-writes (E29): manufacturer register writes inside every wake, right after the
# wake's own 9F 01 + B4 (unlocked, page 1, before video mode), then 9F 01 again. For the
# touch band at ~89.6-91 Hz: AYN's Odin 2 Portal (same ICNA3512 family) re-sends group 1
# B3 ("Timing Control1") and group 7 B2/D3/CB ("PWM Control", "PWM HMD") for each refresh
# rate; r04 never sends them, so the panel runs its OTP defaults at every rate. The values
# scale with the frame (60 Hz: 24 PWM cycles per frame, 90 Hz: 16 = 1440 Hz either way).
# What to send is chosen at run time: DPCD 0x3A0 (zone 7, AUX-writable, 0 at power-up, so
# a sleep or Game/Desktop switch always comes back to plain Fix v3.3).
WRITES_ZONE = ((0x31B8, 0x3A0 >> 5), (0x31BC, 0))
WRITES_SELECT = 0x13A0            # DPCD 0x3A0: 0 = nothing, 1-n = WRITE_PRESETS[n-1], 0xFF = the host's list
WRITES_LIST, WRITES_LIST_MAX = 0x13A1, 29   # DPCD 0x3A1-0x3BD: entries n, group, command, parameters
                                            # (n = bytes after it, >= 2); n = 0 ends the list
WRITES_SENT = 0x13BE              # DPCD 0x3BE: wakes that sent writes (8-bit)
WRITES_RECORD = 0xAD              # wake-table record: the selected writes
READS_PAGE = 0x137D               # with --panel-writes: the reads' group (9F n) instead of 9F 00
# --panel-diag (E34), on --panel-writes: two run-time switches for later tests, both 0 at
# power-up, so with nothing chosen every wake and read is E33's.
# WRITES_WHEN (DPCD 0x3BF, cleared with zone 7): which slot of the wake sends the selected
# writes. 0 = E29's (after 9F 01 + B4, before video), 1 = asleep, just before sleep out (11h:
# the panel's oscillator and DC/DC start at sleep out, datasheet p.121/123), 2 = just after
# display on (29h; video running, as the brightness write). Slots 1 and 2 send FD 5A 5A first.
# READS_SKIP (DPCD 0x37E): the reader asks for skip + length bytes and keeps the last length,
# to read past 32 bytes (A2 RDPPS: 128) with the same 32-byte data area. Applies to every
# command but the first (a first read returns only 4 good bytes: the presets start with 0A).
WRITES_WHEN = 0x13BF
# --panel-tests (Fix v3.6): E22's DSC test and E15's scaler test built in beside the reads and
# writes, dormant. TEST_MODE (DPCD 0x3BD: every other zone byte is taken, so it is the writes
# list's last byte, and the list stops one short, TESTS_LIST_MAX; zone 7 is cleared at
# power-up, so the mode starts at 0) picks what the asleep-A1 hook runs: 0 = the reads (Fix v3.3),
# 1 = E22's DSC switch (request bits as E22), 2 = E15's size switch (request bits as E15). Each
# test's wake record does nothing unless its mode is chosen. 0 at power-up. The tests keep their
# results where E15/E22 did (0x1340-0x137E), over the reads' list, page and skip: write those again
# (the tools do) after going back to mode 0. A sleep powers the bridge off: everything back to 0.
TESTS_LIST_MAX = WRITES_LIST_MAX - 1
TEST_MODE = WRITES_LIST + TESTS_LIST_MAX     # 0x13BD
MODE_READS, MODE_DSC, MODE_SCALER = 0, 1, 2
DSC_RECORD = 0xAE                 # --panel-tests: the DSC test's wake record (TEST_RECORD = the scaler's)
IRC_RECORD = 0xAF                 # --irc-abl: write full flat Group 12 IRC-GC tables (C2, C3, C6-CE, C0=01)
SOFT_WAKE_MS = 100                # --irc-abl: wait after 29h Display On before stepping DBV above 0x0900
SOFT_WAKE_CAP_HI = 0x09           # --irc-abl: cap pre-29h DBV at 0x0900 to avoid wake-to-white bars
# Derived from one DeckSight panel's factory OTP (F3 C0 C0 1B 1B 00 00); clears DT_RM_EN bit 0.
# Check per-panel B7 OTP before using on other DeckSight units.
IRC_REMAP_OFF_B7 = bytes([0xB7, 0xF2, 0xC0, 0xC0, 0x1B, 0x1B, 0x00, 0x00])
IRC_ABL_REMAP_OFF = {"hdr-band1"}
IRC_ABL_PRESETS = {
    # Pin DBV2 (CC..CE) at all brightness levels so flat unity (0x400) vs ABL dimming (0x300/0x200)
    # can be checked at 25% brightness without raising DBV.
    "test-dim": (
        (0x0000, 0x0000, 0x0000),
        (0x20, 0x40, 0x80),
        (0x400, 0x400, 0x400, 0x400, 0x400, 0x400, 0x400, 0x300, 0x200),
    ),
    # B7 Data Remap OFF + 8B ELVSS (~9.5% dimmer than pre-8B curve): uncalibrated estimates ~704 nits
    # peak at 0x0C38 (~778 nits pre-8B), ~4.3% under the 60 Hz 0%->100% bar edge (~727-735 nits w/ 8B);
    # shifted APL (19% / 41% / 69%); full white ~405 -> 410 -> 423 nits w/ 8B (~447 -> 453 -> 467 pre-8B,
    # assuming gamma 2.2 — ICC gamma 2.36 introduces a slight dip at DBV1). Sub-60 Hz (40-50 Hz) cuts
    # hold the 1-frame delay for 20-25 ms and remain to be HW-verified.
    "hdr-band1": (
        (0x09A0, 0x0AF0, 0x0C38),
        (0x30, 0x68, 0xB0),
        (0x400, 0x400, 0x400, 0x400, 0x3AC, 0x36A, 0x400, 0x374, 0x32C),
    ),
    # Zero ABL in SDR (<= 0x0A00), tapering smoothly at high DBV (0x0C80 / 0x0F80) so small
    # highlights stay 1.0x while full white caps safely near ~460-500 nits.
    "hdr": (
        (0x0A00, 0x0C80, 0x0F80),
        (0x20, 0x58, 0xA0),
        (0x400, 0x400, 0x400, 0x400, 0x390, 0x330, 0x400, 0x350, 0x2D0),
    ),
}


def parse_irc_abl(spec):
    """Parse --irc-abl preset name or 'd0,d1,d2:a0,a1,a2:g0..g8' into (dbv_sets, apl_sets, gains)."""
    if spec in IRC_ABL_PRESETS:
        return IRC_ABL_PRESETS[spec]
    parts = spec.split(":")
    if len(parts) != 3:
        raise PatchError(f"--irc-abl must be a preset ({', '.join(IRC_ABL_PRESETS)}) or "
                         "dbv0,dbv1,dbv2:apl0,apl1,apl2:g0,g1,g2,g3,g4,g5,g6,g7,g8")
    try:
        dbv_sets = tuple(int(x.strip(), 0) for x in parts[0].split(","))
        apl_sets = tuple(int(x.strip(), 0) for x in parts[1].split(","))
        gains = tuple(int(x.strip(), 0) for x in parts[2].split(","))
    except ValueError as error:
        raise PatchError(f"bad integer in --irc-abl {spec!r}: {error}") from error
    if len(dbv_sets) != 3 or not all(0 <= d <= 0x1FFF for d in dbv_sets):
        raise PatchError(f"--irc-abl DBV thresholds must be 3 values in 0..0x1FFF, got {dbv_sets}")
    if not (dbv_sets[0] <= dbv_sets[1] <= dbv_sets[2]):
        raise PatchError(f"--irc-abl DBV thresholds must be non-decreasing, got {dbv_sets}")
    if len(apl_sets) != 3 or not all(0 <= a <= 0xFF for a in apl_sets):
        raise PatchError(f"--irc-abl APL thresholds must be 3 values in 0..0xFF, got {apl_sets}")
    if not (apl_sets[0] <= apl_sets[1] <= apl_sets[2]):
        raise PatchError(f"--irc-abl APL thresholds must be non-decreasing, got {apl_sets}")
    if len(gains) != 9 or not all(1 <= g <= 0x400 for g in gains):
        raise PatchError(f"--irc-abl gains must be 9 values in 1..0x400 (no black screen or >1.0x boost), got {gains}")
    return dbv_sets, apl_sets, gains


def _irc_abl_asm(spec):
    """--irc-abl: IRC_RECORD handler. Writes group 12 C2, C3, all nine full
    54-byte flat gain tables C6-CE (36 identical 11-bit taps each), enables
    IRC-GC (C0 = 0x01), and restores page 1 (9F 01). Aborts cleanly to 9F 01
    without enabling C0 = 0x01 if any FIFO wait times out. Preserves R4/R5."""
    dbv_sets, apl_sets, gains = parse_irc_abl(spec)
    c2_bytes = bytes(b for d in dbv_sets for b in (((d >> 2) >> 8) & 0x07, (d >> 2) & 0xFF))
    c3_bytes = bytes(apl_sets)
    c2_padded = (bytes([0xC2]) + c2_bytes + b"\0")
    c3_padded = (bytes([0xC3]) + c3_bytes)
    pairs = bytes(b for g in gains for b in (((g & 0x700) >> 4) | ((g & 0x700) >> 8), g & 0xFF))
    ok_seq = [0]

    def _abort_on_carry():
        ok_seq[0] += 1
        lbl = f"irc_ok_{ok_seq[0]}"
        return (f"                jnc   {lbl}\n"
                f"                ljmp  irc_abort\n"
                f"    {lbl}:")

    def _emit_fixed_pkt(data, pkt_len):
        assert len(data) % 4 == 0
        lines = [f"                mov   r0, #{GEN_PLD_DATA:#04x}"]
        for idx, b in enumerate(data):
            lines.append("                clr   a" if b == 0 else f"                mov   a, #{b:#04x}")
            lines.append("                lcall irc_put")
            if idx % 4 == 0:
                lines.append(_abort_on_carry())
        lines.append(_header_asm(0x39, pkt_len, 0, 0))
        lines.append("                lcall irc_wait")
        lines.append(_abort_on_carry())
        return "\n".join(lines)

    remap_pkt = (_emit_fixed_pkt(IRC_REMAP_OFF_B7, 8) + "\n") if spec in IRC_ABL_REMAP_OFF else ""
    return f"""
    ; --irc-abl ({spec}): 9F 0C, [B7 off], C2, C3, C6-CE (flat 54B each), C0=01, 9F 01
    rs_irc:
{_header_asm(0x15, 0x9F, 0x0C, 0)}
                lcall irc_wait
{_abort_on_carry()}
{remap_pkt}{_emit_fixed_pkt(c2_padded, 7)}
{_emit_fixed_pkt(c3_padded, 4)}
                mov   r2, #0
    irc_tbl:    mov   a, r2
                rl    a
                mov   dptr, #irc_tables
                movc  a, @a+dptr
                mov   r6, a
                mov   a, r2
                rl    a
                inc   a
                movc  a, @a+dptr
                mov   r7, a
                mov   r0, #{GEN_PLD_DATA:#04x}
                mov   a, r2
                add   a, #0xc6
                lcall irc_put
{_abort_on_carry()}
                mov   r3, #18
    irc_pair:   mov   a, r6
                lcall irc_put
{_abort_on_carry()}
                mov   a, r7
                lcall irc_put
{_abort_on_carry()}
                mov   a, r7
                lcall irc_put
{_abort_on_carry()}
                djnz  r3, irc_pair
                clr   a
                lcall irc_put
{_abort_on_carry()}
{_header_asm(0x39, 55, 0, 0)}
                lcall irc_wait
{_abort_on_carry()}
                inc   r2
                cjne  r2, #9, irc_tbl
{_header_asm(0x15, 0xC0, 0x01, 0)}
                lcall irc_wait
    irc_abort:
{_header_asm(0x15, 0x9F, 0x01, 0)}
                lcall irc_wait
                ljmp  rs_next

    ; write one payload byte A to DSI_PAGE:R0 (R0 cycles 0x70..0x73).
    ; Before lane 0x70, wait (bounded) while payload FIFO is full (bit 3).
    ; Returns C=0 if written, C=1 on timeout (nothing written).
    ; Preserves R2-R7; uses A, B, R0, R1, DPTR, C.
    irc_put:    cjne  r0, #{GEN_PLD_DATA:#04x}, ip_lane
                push  acc
                mov   b, #16
                mov   r1, #0
    ip_full:    mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                jnb   acc.3, ip_room
                djnz  r1, ip_full
                djnz  b, ip_full
                pop   acc
                setb  c
                ret
    ip_room:    pop   acc
    ip_lane:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r0
                movx  @dptr, a
                inc   r0
                cjne  r0, #{GEN_PLD_DATA + 4:#04x}, ip_done
                mov   r0, #{GEN_PLD_DATA:#04x}
    ip_done:    clr   c
                ret

    ; wait (bounded) for both generic FIFOs empty + 1 tick pacing.
    ; Inlined (no lcall ps_fifo) to keep peak SP <= 0xF7 from loop_hook.
    ; Returns C=0 if empty, C=1 on timeout. Preserves R2-R5; clobbers A, B, R0, R1, R6, R7, DPTR, C.
    irc_wait:   mov   r0, #{FIFO_TICKS}
    iw_chk:     mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0x05
                xrl   a, #0x05
                jz    iw_ok
                lcall wait_tick
                djnz  r0, iw_chk
                setb  c
                ret
    iw_ok:      lcall wait_tick
                clr   c
                ret

    irc_tables:
    db {", ".join(f"{b:#04x}" for b in pairs)}
"""
WHEN_INIT, WHEN_BEFORE_SLEEP_OUT, WHEN_AFTER_DISPLAY_ON = 0, 1, 2
READS_SKIP = 0x137E
SLEEP_OUT = (GEN_HDR, 0x1105)
DISPLAY_ON = (GEN_HDR, 0x2905)
PRESET_SIZE = 64                  # each preset: entries, then 0, padded
# --panel-osc CE (E31): group F CE (the panel's oscillator trims, one digit each:
# OSC2 high, OSC1 low; undocumented, every vendor sends 22) in every wake, at E29's
# place, then 9F 01 again. This panel reads CE 00 (r04 never sends it). Measured
# 2026-12-13 (TOUCH-TIMING-RESULTS.md): 90 Hz touch spikes per 1000 reports
# 44.9 at 00, 15-30 at 22, 0.8-2.8 at 05-07 (89 Hz: 0.4-0.8); 08 is a cliff.
OSC_FIX = 0x06


def osc_records(value):
    if not 0 <= value <= 0xFF:
        raise PatchError("--panel-osc takes one byte")
    return [(GEN_HDR, 0x0F << 16 | 0x9F << 8 | 0x15), (GEN_HDR, value << 16 | 0xCE << 8 | 0x15), PAGE_1]


def _odin(rate):
    """The Odin 2 Portal's per-rate writes for this panel family (AYN's
    dsi-panel-icna3512-1080p-dsc-cmd.dtsi, timing@3 = 90 Hz, timing@4 = 60 Hz:
    the timing-switch and on commands), as (group, command, parameters)."""
    return {
        90: ((1, 0xB3, (0x00, 0xE0, 0x40, 0x10, 0xA8, 0x00)),
             (7, 0xB2, (0x04, 0x10, 0x08, 0x0C, 0x04, 0x00, 0xC4)),
             (7, 0xD3, (0x55, 0x80, 0x80, 0x55, 0x80, 0xB0, 0x00, 0x9C) + (0,) * 7),
             (7, 0xCB, (0x01, 0x01, 0x01, 0x01, 0x04, 0x06, 0x1C))),
        60: ((1, 0xB3, (0x00, 0xE0, 0xA0, 0x10, 0xC8, 0x00)),
             (7, 0xB2, (0x04, 0x18, 0x08, 0x0C, 0x02, 0x00, 0xC4)),
             (7, 0xD3, (0x88, 0x4A, 0x4A, 0x88, 0x4A, 0x4A, 0x00, 0xEB) + (0,) * 7),
             (7, 0xCB, (0x01, 0x01, 0x01, 0x01, 0x04, 0x09, 0x2C))),
    }[rate]


# (name, writes). Only AYN's exact values; the host's list (0xFF) is for anything else.
WRITE_PRESETS = (
    ("odin-90", _odin(90)),                                   # 1: everything AYN sends for 90 Hz
    ("odin-60", _odin(60)),                                   # 2: the same registers, 60 Hz values
    ("odin-90-pwm", tuple(w for w in _odin(90) if w[0] == 7)),     # 3: group 7 (PWM) only
    ("odin-90-timing", tuple(w for w in _odin(90) if w[0] == 1)),  # 4: group 1 B3 only
)


def encode_writes(writes, size):
    """Entries n, group, command, parameters (n = 2 + parameters), then 0; padded to size."""
    out = bytearray()
    for group, command, parameters in writes:
        if not 0 <= group <= 0x0F or not 0 <= command <= 0xFF or not all(0 <= p <= 0xFF for p in parameters):
            raise PatchError(f"bad write {group}, {command}, {parameters}")
        out += bytes([2 + len(parameters), group, command, *parameters])
    if len(out) + 1 > size:
        raise PatchError(f"writes take {len(out) + 1} bytes; at most {size}")
    return bytes(out).ljust(size, b"\0")


def name_bytes(name):
    """The 32 bytes the firmware serves: the name, NUL-padded (at least one NUL)."""
    if not name.startswith(NAME_MARK.decode()):
        raise PatchError(f"--name must start with {NAME_MARK.decode()!r}")
    if len(name) >= NAME_SIZE or not all(0x20 <= ord(c) < 0x7F for c in name):
        raise PatchError(f"--name must be printable ASCII, at most {NAME_SIZE - 1} characters")
    return name.encode().ljust(NAME_SIZE, b"\0")


def image_name(data):
    """The name stamped in an image (or None): the first NAME_MARK followed by
    printable text and NUL padding to NAME_SIZE bytes."""
    at = data.find(NAME_MARK)
    while at >= 0:
        block = bytes(data[at:at + NAME_SIZE])
        text = block.split(b"\0")[0]
        if len(block) == NAME_SIZE and b"\0" in block and block[len(text):] == bytes(NAME_SIZE - len(text)) \
                and all(0x20 <= c < 0x7F for c in text):
            return text.decode()
        at = data.find(NAME_MARK, at + 1)
    return None
INIT_CALL, INIT_TARGET = 0x200A, 0x3C99   # video_init, before it waits for the EC (HPD still low)
# --own-edid: video_init's table load. Before it, video_init has waited for the EC's
# panel table to finish (0x019E bit 7, written last); the EC wrote the EDID before
# the table and releases HPD (EC state 09) only after a delay, so the driver can't
# have read the EDID yet. Galileo copies its EDID to page 0x03 the same way (0x2BDC).
EDID_CALL = 0x2078                # lcall TABLE_LOAD
EDID_BUFFER = 0x0300              # page 0x03, SLAVEID_EDIT_BUF: the EDID the bridge serves (256 bytes)
EDID_NAME_MAX = 13
# r04's EDID, byte for byte as the r04 BIOS has it (F7A0133_DeckSight_signed_r04.fd, 0xF0A3F and 0x130A3F)
# and as the driver reads it: DSO 0x5001 "DeckSight", 1080x1920 at 60 Hz (V 8/2/26, 1956
# lines), CTA block with HDR static metadata (SDR + ST2084, 496.7 nits).
R04_EDID = bytes.fromhex(
    "00ffffffffffff00126f01500100000001230104a509107817b974ae503db7230b4f5100000001010101010101010101"
    "010101010101ee37388c40802470200882005aa00000001e000000fc004465636b53696768740a202020000000000000"
    "00000000000000000000000000000000000000000000000000000000000001e402030b00e60605016a6a000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000002a")


def edid_checksum_fix(edid):
    """Each 128-byte block's last byte makes the block sum to 0 (mod 256)."""
    out = bytearray(edid)
    for block in range(0, len(out), 128):
        out[block + 127] = (-sum(out[block:block + 127])) & 0xFF
    return bytes(out)


def check_edid(edid):
    """Problems with a 256-byte EDID (empty = fine)."""
    problems = []
    if len(edid) != 256:
        return [f"EDID is {len(edid)} bytes, expected 256"]
    if edid[:8] != bytes.fromhex("00ffffffffffff00"):
        problems.append("no EDID header")
    for block in (0, 128):
        if sum(edid[block:block + 128]) & 0xFF:
            problems.append(f"block at {block} has a bad checksum")
    if edid[8:12] != R04_EDID[8:12]:
        problems.append("maker/product isn't DSO 0x5001 (the Gamescope script matches it)")
    return problems


# --edid-modes: the timings Gamescope/DeckSight-85hz.lua makes for each rate, so KDE and
# Game Mode run identical modes. 1080x1920, H 48/32/80 (81-85 Hz: a shorter back porch,
# the lua's deckSight_h_back_porch), V 3/14/19 = 1956 lines (the panel's PWM frame).
GAMESCOPE_H_BACK_PORCH = {81: 73, 82: 58, 83: 43, 84: 29, 85: 15}
EDID_MIN_HZ, EDID_MAX_HZ = 40, 85              # the lua's range (above 85: touch, TOUCH-TIMING-RESULTS.md)
EDID_MAX_CLOCK_KHZ = 200_000                   # pixel clock rule: under ~200 MHz
EDID_MAX_LINE_KHZ = 174                        # touch rule: line rate well under ~176 kHz
EDID_HDR_SLOW_LINK_HZ = 80                     # 81-85 Hz need the 5.4 Gbps link (--advertise-hbr2)
EDID_MODES_E37 = (60, 85, 75, 72, 50, 48)      # first = preferred (60, as r04: start-up unchanged)
# Chromaticity (x, y) for R, G, B, white: the "measured" set in Gamescope/DeckSight-85hz.lua
# (ShadeTechnik, ce54e90), which Game Mode uses. r04's EDID has its own, unmeasured values.
EDID_COLOUR_MEASURED = ((0.6854, 0.3158), (0.2451, 0.7140), (0.1376, 0.0526), (0.3117, 0.3197))


def gamescope_timing(refresh):
    """(h front porch, sync, back porch, v front porch, sync, back porch) as the lua makes them."""
    return (48, 32, GAMESCOPE_H_BACK_PORCH.get(refresh, 80), 3, 14, 19)


def edid_clock_khz(refresh):
    """Pixel clock for `refresh`, rounded UP to the EDID's 10 kHz step (the lua rounds the same
    way, so both make the same mode; up, because Gamescope floors the rate from the clock)."""
    hfp, hs, hbp, vfp, vs, vbp = gamescope_timing(refresh)
    pixels = (1080 + hfp + hs + hbp) * (1920 + vfp + vs + vbp) * refresh
    return -(-pixels // 10_000) * 10


def edid_dtd(refresh, size=bytes.fromhex("5aa000"), flags=0x1E):
    """An 18-byte detailed timing descriptor for `refresh` with Gamescope's timings."""
    if not isinstance(refresh, int) or not EDID_MIN_HZ <= refresh <= EDID_MAX_HZ:
        raise PatchError(f"EDID mode {refresh!r}: must be a whole {EDID_MIN_HZ}-{EDID_MAX_HZ} Hz")
    hfp, hs, hbp, vfp, vs, vbp = gamescope_timing(refresh)
    ha, va, hb, vb = 1080, 1920, hfp + hs + hbp, vfp + vs + vbp
    clock = edid_clock_khz(refresh)
    if clock >= EDID_MAX_CLOCK_KHZ or clock / (ha + hb) >= EDID_MAX_LINE_KHZ:
        raise PatchError(f"EDID mode {refresh} Hz: pixel clock or line rate too high")
    return bytes([
        (clock // 10) & 0xFF, (clock // 10) >> 8,
        ha & 0xFF, hb & 0xFF, (ha >> 8) << 4 | hb >> 8,
        va & 0xFF, vb & 0xFF, (va >> 8) << 4 | vb >> 8,
        hfp & 0xFF, hs & 0xFF, (vfp & 0xF) << 4 | vs & 0xF,
        (hfp >> 8) << 6 | (hs >> 8) << 4 | (vfp >> 4) << 2 | vs >> 4,
    ]) + size + b"\0\0" + bytes([flags])


def edid_chromaticity(colour):
    """EDID bytes 25-34 for ((rx, ry), (gx, gy), (bx, by), (wx, wy)): 10-bit fractions of 1024."""
    values = [round(v * 1024) for xy in colour for v in xy]
    if len(values) != 8 or not all(0 <= v <= 1023 for v in values):
        raise PatchError("EDID colour: four (x, y) pairs between 0 and 1")
    low = [v & 3 for v in values]
    return bytes([low[0] << 6 | low[1] << 4 | low[2] << 2 | low[3],
                  low[4] << 6 | low[5] << 4 | low[6] << 2 | low[7]] + [v >> 2 for v in values])


# --edid-peak: the CTA HDR static metadata block's luminance bytes code nits as 50 * 2 ** (code / 32).
# amdgpu takes its brightness maximum from max FALL with a table of 50 * 2 ** (r / 32), rounded
# (amdgpu_dm.c, pre_computed_values): r04's 106 -> 8 * 62 = 496 nits = max_brightness 496000.
EDID_HDR_BLOCK = 132              # r04: CTA block's first data block, e6 06 (HDR static metadata)
AMDGPU_LUMINANCE = (50, 51, 52, 53, 55, 56, 57, 58, 59, 61, 62, 63, 65, 66, 68, 69,
                    71, 72, 74, 75, 77, 79, 81, 82, 84, 86, 88, 90, 92, 94, 96, 98)
EDID_PEAK_E38 = 520               # E38 (53 E0, top 0x0B80, about 600 nits): the most the table can index
                                  # (1024 entries of 512 millinits = 524); the driver's range is stretched
EDID_PEAK_E39 = 488               # E39 (top 0x0A6A, about 484 nits): the nearest maximum amdgpu can have


def edid_peak_code(nits):
    """The HDR block's luminance byte nearest to `nits` (50-2000)."""
    if not 50 <= nits <= 2000:
        raise PatchError("--edid-peak must be 50-2000 nits")
    return round(32 * math.log2(nits / 50))


def driver_max_nits(code):
    """The brightness maximum amdgpu computes from max FALL = code (its sysfs max is this x 1000)."""
    return (1 << (code >> 5)) * AMDGPU_LUMINANCE[code % 32]


def make_edid(name=None, modes=None, colour=None, peak=None):
    """R04_EDID with another monitor name (descriptor 0xFC), Gamescope-timed modes and/or other
    colour data, checksums fixed. With modes: the first is preferred, the DTDs come first (EDID 1.4:
    base block slots 1-3, the name moves to slot 4, then the CTA block's DTD area) and the
    "continuous frequencies" flag is cleared (there's no range descriptor: only these modes).
    With colour: the "default is sRGB" flag is cleared, as the spec asks when it isn't sRGB.
    With peak (nits): max CLL and max FALL in the HDR block. Both, because the driver takes
    its brightness maximum from max FALL (full white is dimmer, but that would cap the slider)."""
    edid = bytearray(R04_EDID)
    if peak is not None:
        hdr = EDID_HDR_BLOCK
        if edid[hdr] != 0xE6 or edid[hdr + 1] != 0x06:
            raise PatchError("R04_EDID's HDR static metadata block isn't where expected")
        edid[hdr + 4] = edid[hdr + 5] = edid_peak_code(peak)    # max CLL, max FALL (min stays 0)
    if name is not None:
        if not 1 <= len(name) <= EDID_NAME_MAX or not all(0x20 <= ord(c) < 0x7F for c in name):
            raise PatchError(f"--edid-name must be 1-{EDID_NAME_MAX} printable ASCII characters")
        for off in (54, 72, 90, 108):
            if edid[off:off + 3] == b"\0\0\0" and edid[off + 3] == 0xFC:
                text = name.encode() + (b"\n" + b" " * (EDID_NAME_MAX - len(name) - 1) if len(name) < EDID_NAME_MAX else b"")
                edid[off + 5:off + 18] = text
                break
        else:
            raise PatchError("R04_EDID has no monitor name descriptor")
    if colour is not None:
        edid[25:35] = edid_chromaticity(colour)
        edid[24] &= ~0x04 & 0xFF                        # feature byte: default colour space isn't sRGB
    if modes is not None:
        modes = list(modes)
        if not modes or len(set(modes)) != len(modes):
            raise PatchError("--edid-modes: one or more rates, each once")
        dtds = [edid_dtd(hz) for hz in modes]
        name_descriptor = bytes(edid[72:90])            # r04: slot 2
        cta = 128 + edid[130]                           # CTA block: where its DTDs start (after the HDR block)
        slots = [54, 72, 90] + list(range(cta, 255 - 17, 18))
        if len(dtds) > len(slots):
            raise PatchError(f"--edid-modes: at most {len(slots)} modes fit")
        edid[54:126] = bytes(72)
        for off, dtd in zip(slots, dtds):
            edid[off:off + 18] = dtd
        if len(dtds) < 3:                               # no gaps between DTDs and descriptors
            edid[54 + 18 * len(dtds):126] = name_descriptor + bytes(18 * (3 - len(dtds)))
        else:
            edid[108:126] = name_descriptor
        edid[24] &= ~0x01 & 0xFF                        # feature byte: not continuous (no range limits)
    edid = edid_checksum_fix(edid)
    problems = check_edid(edid)
    if problems:
        raise PatchError("EDID: " + "; ".join(problems))
    return edid


def patch_own_edid(image, edid, caps=None):
    """Copy `edid` into the EDID buffer at video_init's table load, then load the table.
    caps (--hardening, E41): also write the link caps there, after the EC's DPCD table
    and before HPD, so the driver can't read the EC's 2 x 2.7 before the main loop puts
    2 x 5.4 back (it still does, and still counts)."""
    problems = check_edid(edid)
    if problems:
        raise PatchError("EDID: " + "; ".join(problems))
    data = image.place("edid_data: db " + ", ".join(f"{b:#04x}" for b in edid),
                       "own EDID: the 256 bytes the bridge serves (page-aligned)", align=256)
    page = data["edid_data"] >> 8
    caps_asm = f"""mov   dptr, #{LINK_CAPS:#06x}       ; E41: 2 x 5.4 Gbps before HPD
                mov   a, #{caps[0]:#04x}
                movx  @dptr, a
                inc   dptr
                mov   a, #{caps[1]:#04x}
                movx  @dptr, a
                """ if caps else ""
    labels = image.place(f"""
    edid_hook:  {caps_asm}mov   dptr, #{EDID_BUFFER:#06x}     ; DPL = index, A and DPTR only (the table load sets both)
    edid_loop:  mov   dph, #{page:#04x}
                clr   a
                movc  a, @a+dptr                    ; edid_data[DPL]
                mov   dph, #{EDID_BUFFER >> 8:#04x}
                movx  @dptr, a                      ; page 0x03 [DPL]
                inc   dptr
                mov   a, dpl
                jnz   edid_loop
                ljmp  {TABLE_LOAD:#06x}
""", "own EDID: copy it over the EC's, then the stock table load")
    _redirect(image, EDID_CALL, TABLE_LOAD, labels["edid_hook"], 0x12,
              "video_init table load -> serve our own EDID first (after the EC's push, before HPD)")
    return {**data, **labels}

DBV_MIN, DBV_MAX = 0x280, 0x900   # decksight-brightnessctrl's range: the default top level
# --brightness-max (Fix v3.6): a higher top level. E32-E34 measured the panel flat from 0x0A00 up
# (the module's calibrated HBM3 band), so 0x0A00 is the most that does anything. About 360 nits full
# white, up to 480 in a small window, measured with the Nits Meter app on an iPhone 17 Pro: not truly
# calibrated values. The default stays 0x900 so older builds rebuild byte for byte.
DBV_PANEL_CAP = 0x0A00
# --brightness-min (Fix v3.6): a lower bottom level. E35's pulse test (2026-12-17) found the panel no
# dimmer below 0x0005 (levels 1-5 look the same, 6 is brighter) and no bars, flicker or colour cast down
# to 0x0001; the default stays DBV_MIN so older builds rebuild byte for byte.
DBV_PANEL_FLOOR = 0x0001          # 0 turns the panel off
# --brightness-raw (E35, test only): a DPCD 0x320 value whose top byte is RAW_MARK is a panel level,
# not millinits: 0x5A00hhll sends 51 hh ll (13 bits, hh & 0x1F) without the table. The driver never
# writes such values (its maximum is 496000 = 0x00079180), so everyday brightness is unchanged.
RAW_MARK = 0x5A
MAX_NITS = 496                    # what the driver computes from the r04 EDID (max FALL 106)
KWIN_ZERO_LIGHT = 0.04            # KWin 6.7.3: light at slider 0, relative to full
# --brightness-measured (E38): the panel's light (nits, small white square) at Fix v3.6's levels,
# measured 2026-12-18 with `decksight.py light-meter` (iPhone RAW photos against a Pixel Tablet taken
# as 500 nits: about +-10% absolute, the ratios between levels better). The panel stops getting dimmer
# at about 0.9 nits (0x0005-0x002A); 0x000A's reading (0.81) is left out so the curve only rises.
MEASURED = "measured"             # brightness_table's gamma for this table
MEASURED_LIGHT = ((0x0005, 0.86), (0x0015, 0.96), (0x002A, 0.98), (0x0051, 1.38), (0x00A0, 1.87),
                  (0x013F, 3.97), (0x027C, 16.81), (0x04F6, 64.70), (0x09E8, 419.37),
                  # E38 (53 E0) above the old cap: PROVISIONAL, from the phone app's 10% box readings
                  # (2026-12-18: 0x0A00 370, 0x0B00 500, 0x0C00 580), scaled by 419/370 to match the camera
                  # at the old top (the phone and the camera agree on the shape, not the level). Below 0x0A00
                  # E0 follows the same curve as 61. To be replaced by a camera run on E38.
                  (0x0B00, 566.0), (0x0C00, 656.0))
# Extended Band-1 peak point for --irc-abl (PROVISIONAL / UNCALIBRATED, pre-8B ELVSS and B7 ON;
# 8B dims output by ~9.5%, and values above 0x09E8 are extrapolated from 2026-12-18 phone readings
# until photometer-measured).
MEASURED_LIGHT_BAND1 = MEASURED_LIGHT + ((DBV_BAND1_MAX, 800.0),)


def measured_light(level, light=MEASURED_LIGHT):
    """The measured light (nits) at a panel level: the inverse of measured_level."""
    if level <= light[0][0]:
        return light[0][1]
    for (l0, n0), (l1, n1) in zip(light, light[1:]):
        if level <= l1:
            t = (math.log(level) - math.log(l0)) / (math.log(l1) - math.log(l0))
            return math.exp(math.log(n0) + t * (math.log(n1) - math.log(n0)))
    return light[-1][1]


def measured_level(nits, light=MEASURED_LIGHT):
    """The panel level that gives `nits`: straight lines between the measured points on log-log
    scales (the light follows a power of the level in between). The first level below the
    floor, the last above the top."""
    if nits <= light[0][1]:
        return light[0][0]
    for (l0, n0), (l1, n1) in zip(light, light[1:]):
        if nits <= n1:
            t = (math.log(nits) - math.log(n0)) / (math.log(n1) - math.log(n0))
            return round(math.exp(math.log(l0) + t * (math.log(l1) - math.log(l0))))
    return light[-1][0]
BL_TABLE_ENTRIES = 1024           # one per 512 millinits (covers 0-524 nits)
# --brightness-test-levels: the table entries above MAX_NITS (the driver never asks
# for them: its maximum is 496 nits) send these levels instead of DBV_MAX. Only a
# tool writing DPCD 0x320 directly reaches them. (first entry, level, label); an
# entry's level lasts until the next one. The panel's brightness is 13-bit, 0-1FFFh
# (ICNA3512 datasheet, 51h); the top three bits of the high byte are ignored.
# 0x0DBB is the vendor's normal maximum ("LV=800 of 1000"); r01/r02 sent 51 0F FF.
# R03_LEVEL is r03's own bytes 99 19 (= 0x1919 once the ignored bits go).
DBV_VENDOR_MAX, DBV_PANEL_MAX = 0x0DBB, 0x1FFF
R03_LEVEL = 0x9919                # r03 BIOS: 51 99 19 99 19 C4
TEST_LEVELS = tuple((970 + 3 * i, level, label) for i, (level, label) in enumerate((
    (0x0900, "r04 / Fix v3.3 maximum"),
    (0x0A00, "0x0A00"), (0x0B00, "0x0B00"), (0x0C00, "0x0C00"), (0x0D00, "0x0D00"),
    (DBV_VENDOR_MAX, "0x0DBB vendor maximum"), (0x0E00, "0x0E00"), (0x0F00, "0x0F00"),
    (0x0FFF, "0x0FFF r01/r02 maximum"),
    (0x1200, "0x1200"), (0x1400, "0x1400"), (0x1600, "0x1600"), (0x1800, "0x1800"), (0x1C00, "0x1C00"),
    (DBV_PANEL_MAX, "0x1FFF panel maximum"),
    (0x0919, "0x0919"),
    (R03_LEVEL, "r03 bytes 99 19 (= 0x1919)"),
    (0x0900, "back to 0x0900"))))


def test_level_millinits(entry):
    """The DPCD 0x320 value a tool writes to reach a test-level entry (its middle)."""
    return entry * 512 + 256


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


def _restart_steps():
    """The boot service's proven 'panel --host-reset' restart, as ('write',
    register, value) and ('wait', seconds) steps: display off and sleep in (EC
    table 0x71B9), command mode, DeckSight's init, then video mode with the DSI
    host held in reset around the switch (Linux's dw-mipi-dsi does the same)."""
    import decksight_panel as panel
    PWR_UP, MODE_CFG, VIDEO_MODE, COMMAND_MODE = 0x04, 0x34, 0, 1
    panel_off = ((panel.GEN_PLD_DATA, 0x28), (panel.GEN_HDR, 0x0139),     # display off
                 (panel.DELAY, 64),
                 (panel.GEN_PLD_DATA, 0x10), (panel.GEN_HDR, 0x0139))     # enter sleep

    def convert(records):
        for register, value in records:
            if register == panel.DELAY:
                yield "wait", value / 1000
            elif register != panel.END:
                yield "write", register, value

    return [*convert(panel_off), ("wait", 0.150),            # MIPI DCS: 120 ms before sleep-out
            ("write", MODE_CFG, COMMAND_MODE),
            *convert(panel.mipi_records(panel.default_dcs_sequence())),
            ("write", PWR_UP, 0), ("wait", 0.005), ("write", MODE_CFG, VIDEO_MODE), ("write", PWR_UP, 1)]


def proven_records():
    """The boot service's proven 'panel --host-reset' sequence, unchanged."""
    records = []
    for step in _restart_steps():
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


def restart_records(fast=False, brightness=False, dimming=True, elvss=None, soft_wake=False):
    """The proven sequence with one change, as Valve's Galileo firmware does it:
    display-on (DCS 0x29) is sent after video has started (plus ~2 frames),
    not at the end of the init while still in command mode. Sent in command
    mode, the lit panel shows its internal memory (static) until video
    arrives. DCS in video mode works on the Deck (brightness uses it)."""
    records = proven_records()
    if not dimming or dimming == HBM1:   # --no-panel-dimming: 53 61, brightness changes take effect at
        if records.count(WRCTRL_R04) != 1:   # once; --hbm1: 53 E0 (dimming off too, HBM1 area)
            raise PatchError("expected exactly one 53 69 in the proven sequence")
        records[records.index(WRCTRL_R04)] = WRCTRL_HBM1 if dimming == HBM1 else WRCTRL_NO_DIMMING
    if elvss is not None:         # --elvss-offset: the wake's 51 carries it as its fifth byte
        if elvss not in ELVSS_OFFSETS:
            raise PatchError(f"--elvss-offset must be 0x84-0x8C, not {elvss:#04x}")
        at = [i for i in range(len(records) - 2) if tuple(records[i:i + 3]) == WAKE_51]
        if len(at) != 1:
            raise PatchError("expected exactly one 51 09 00 00 00 00 in the proven sequence")
        records[at[0] + 1] = (GEN_PLD_DATA, elvss << 8)
    if records.count(DISPLAY_ON) != 1:
        raise PatchError("expected exactly one display-on in the proven sequence")
    records.remove(DISPLAY_ON)
    if fast:
        for old, new in FAST_WAITS.items():
            if records.count((DELAY_RECORD, old)) != 1:
                raise PatchError(f"expected exactly one {old} ms wait in the proven sequence")
            records[records.index((DELAY_RECORD, old))] = (DELAY_RECORD, new)
    # the current brightness goes out just before display-on, so the panel
    # never lights up at the init table's full brightness; with soft_wake
    # (--irc-abl), cap pre-29h DBV at <= 0x0900 and step to full after SOFT_WAKE_MS.
    if brightness and soft_wake:
        return records + [(DELAY_RECORD, DISPLAY_ON_DELAY_MS), (BL_RECORD, 1), DISPLAY_ON,
                          (DELAY_RECORD, SOFT_WAKE_MS), (BL_RECORD, 0)]
    level = [(BL_RECORD, 0)] if brightness else []
    return records + [(DELAY_RECORD, DISPLAY_ON_DELAY_MS), *level, DISPLAY_ON]


def _table_asm(records, label="restart_table"):
    lines = [f"{label}:"]
    for register, value in records:
        lines.append(f"    db {register:#04x}, " + ", ".join(f"{(value >> (8 * i)) & 0xFF:#04x}" for i in range(4)))
    lines.append(f"    db {END_RECORD:#04x}, 0, 0, 0, 0")
    return "\n".join(lines)


def _ticks(ms):
    value = ms * DELAY_SCALE
    if not 0 < value < 0x8000:
        raise PatchError("delay out of range")
    return value


def brightness_table(gamma=None, test_levels=False, top=DBV_MAX, bottom=DBV_MIN,
                     step=512, max_top=DBV_HBM1_SAFE):
    """Panel level (DCS 0x51) for each `step`-millinit step, bottom to top (DBV_MIN and
    DBV_MAX unless --brightness-min / --brightness-max).

    gamma None (Fix v2): a straight line over 1..MAX_NITS, the same feel as the
    old service.
    gamma G: assumes the panel's light follows level ** G (NOT measured) and
    makes it follow what KWin's EDR assumes, (0.04 + b) / 1.04 of full light at
    slider position b. Then KWin's dimming cancels the rise in panel light and
    normal white stays steady. Valve's bridge uses the same kind of curve (2.2).
    gamma MEASURED (E38): each entry sends the level whose measured light is the
    entry's millinits (its middle), so the driver's millinits are real ones;
    kept within bottom..top. gamma (MEASURED, N): the driver's maximum is N
    nits and its range is stretched to the light at `top`, still a straight
    line (for a top brighter than the table's 524 nits)."""
    if step not in (512, 1024):
        raise PatchError(f"brightness table step must be 512 or 1024, not {step}")
    if not DBV_MAX <= top <= max_top:
        raise PatchError(f"--brightness-max must be {DBV_MAX:#06x}-{DBV_PANEL_CAP:#06x} "
                         f"(up to {max_top:#06x} with --hbm1"
                         + (" and --irc-abl)" if max_top > DBV_HBM1_SAFE else ")"))
    if not DBV_PANEL_FLOOR <= bottom <= DBV_MIN:
        raise PatchError(f"--brightness-min must be {DBV_PANEL_FLOOR:#06x}-{DBV_MIN:#06x}")
    if test_levels and step != 512:
        raise PatchError("--brightness-test-levels needs the 512-millinit table (--edid-peak <= 524)")
    light_curve = MEASURED_LIGHT_BAND1 if top > DBV_HBM1_SAFE else MEASURED_LIGHT
    low, high = 1000, (BL_TABLE_ENTRIES * step - 1) if step == 1024 else MAX_NITS * 1000
    table = []
    for i in range(BL_TABLE_ENTRIES):
        # highest level this entry stands for, so full brightness reaches DBV_MAX
        level = min(max(i * step + step - 1, low), high)
        fraction = (level - low) / (high - low)
        if gamma == MEASURED or (isinstance(gamma, tuple) and gamma[0] == MEASURED):
            # (MEASURED, driver maximum in nits): the driver's range maps onto 0..the light at `top`, a
            # straight line (E38: the top gives more light than the table's 524 nits can name)
            scale = measured_light(top, light_curve) / gamma[1] if isinstance(gamma, tuple) else 1.0
            table.append(min(top, max(bottom, measured_level((i * step + step // 2) / 1000 * scale, light_curve))))
        elif gamma is None:
            table.append(bottom + round(fraction * (top - bottom)))
        else:
            light = (KWIN_ZERO_LIGHT + fraction) / (1 + KWIN_ZERO_LIGHT)
            table.append(max(bottom, round(top * light ** (1 / gamma))))
    if test_levels:
        for entry, level, _ in TEST_LEVELS:
            if not (DBV_MIN <= level <= DBV_PANEL_MAX or level == R03_LEVEL):
                raise PatchError(f"test level {level:#06x} is outside the allowed range")
            if entry * 512 <= MAX_NITS * 1000:
                raise PatchError("test levels must sit above the driver's range")
            table[entry:] = [level] * (BL_TABLE_ENTRIES - entry)
    return table


def _brightness_asm(gamma=None, test_levels=False, top=DBV_MAX, raw=False, bottom=DBV_MIN,
                    step=512, max_top=DBV_HBM1_SAFE, soft_wake=False):
    """(code after the state machine, routines). bl_send is a leaf: it calls
    nothing and leaves R0, R4 and R5 alone (also clobbers B when soft_wake=True),
    so it fits where wait_tick does."""
    if step == 512:
        lookup = """                mov   a, r2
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
                mov   dph, a"""
    elif step == 1024:
        lookup = """                mov   a, r2
                jnz   bl_clamp
                mov   a, r3
                anl   a, #0xf0
                jz    bl_lookup
    bl_clamp:   mov   r3, #0x0f                     ; above the table: last entry
                mov   r6, #0xff
    bl_lookup:  mov   a, r3                         ; table + 2 * (level >> 10)
                clr   c
                rrc   a
                mov   r3, a
                mov   a, r6
                rrc   a
                anl   a, #0xfe
                add   a, #low(bl_table)
                mov   dpl, a
                mov   a, r3
                addc  a, #high(bl_table)
                mov   dph, a"""
    else:
        raise PatchError(f"brightness table step must be 512 or 1024, not {step}")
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
    bl_head = """    bl_send_cap: mov  b, #1                         ; soft wake: cap pre-29h DBV at <= 0x0900
                sjmp  bl_go
    bl_send:    mov   b, #0
    bl_go:""" if soft_wake else "    bl_send:"
    bl_cap = f"""    bl_out:     mov   a, b
                jz    bl_emit
                mov   a, r6
                clr   c
                subb  a, #{SOFT_WAKE_CAP_HI:#04x}
                jc    bl_emit                       ; DBV < 0x0900: keep dim level (no bright flash)
                mov   r6, #{SOFT_WAKE_CAP_HI:#04x}  ; DBV >= 0x0900: cap at 0x0900 before 29h
                mov   r7, #0x00
    bl_emit:    mov   dptr, #{DSI_PAGE << 8 | 0x70:#06x}   ; 51 hi lo (the old service's format)""" if soft_wake else f"    bl_out:     mov   dptr, #{DSI_PAGE << 8 | 0x70:#06x}   ; 51 hi lo (the old service's format)"
    rs_bl_asm = f"""    rs_bl:      mov   a, r2
                jnz   rs_bl_cap
                lcall bl_send                       ; restart-table record: then wait like any packet
                sjmp  rs_bl_wait
    rs_bl_cap:  lcall bl_send_cap
    rs_bl_wait: mov   r0, #{FIFO_TICKS}
                ljmp  rs_fifo""" if soft_wake else f"""    rs_bl:      lcall bl_send                       ; restart-table record: then wait like any packet
                mov   r0, #{FIFO_TICKS}
                ljmp  rs_fifo"""
    routines = f"""
    ; send the current level. Clears the request bit BEFORE reading the level
    ; (as Galileo does), so a newer level always leaves the bit set again.
{bl_head}    mov   dptr, #{ENABLE:#06x}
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
                jz    bl_ret                        ; 0 = never set: keep the panel's own level{f"""
                mov   a, r2                         ; E35: 0x{RAW_MARK:02X}00hhll = panel level hhll, no table
                cjne  a, #{RAW_MARK:#04x}, bl_table_level
                mov   a, r6
                anl   a, #0x1f
                mov   r6, a
                sjmp  bl_out
    bl_table_level:""" if raw else ""}
{lookup}
                clr   a
                movc  a, @a+dptr
                mov   r6, a
                mov   a, #1
                movc  a, @a+dptr
                mov   r7, a
{bl_cap}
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

{rs_bl_asm}
    """
    table = "bl_table:\n" + "\n".join(
        "    db " + ", ".join(f"{v >> 8:#04x}, {v & 0xFF:#04x}" for v in brightness_table(gamma, test_levels, top, bottom, step, max_top)[i:i + 8])
        for i in range(0, BL_TABLE_ENTRIES, 8))
    return poll, routines + table


def patch_brightness_init(image: Image, advertise: bool, follow=False, sleep=False, wake=False,
                          wake_order="A", linux=False, valve=False, only=False, start=False, hbr2=False,
                          probe=False, scaler=False, reads=False, name=None, writes=False, diag=False,
                          tests=False):     # tests: TEST_MODE is cleared with zone 7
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
    if wake:                      # order A, not asleep, counters 0
        enable += "".join(f"""
                inc   dptr
                movx  @dptr, a""" for _ in range(WAKE_ORDER, (RELEASE_STATUS if start else EC_STARTS if only else LIGHT_RESETS if valve else
                                         RETRY_WAKES if linux else FULL_RESTARTS) + 1))
        if wake_order == "B":     # the bridge loses power on every Game/Desktop switch and suspend,
            enable += f"""
                mov   dptr, #{WAKE_ORDER:#06x}
                mov   a, #0x01
                movx  @dptr, a"""   # so a runtime setting doesn't last: build it in
        if hbr2:                  # caps put back since power-up: starts at 0
            enable += f"""
                mov   dptr, #{CAPS_FIXES:#06x}
                clr   a
                movx  @dptr, a"""
        if probe:                 # no request, nothing done, no results (0x133E-0x136F, E14 -0x137F)
            enable += f"""
                mov   dptr, #{PROBE_REQUEST:#06x}
                mov   r7, #{(SCALER_CLEAR_BYTES if scaler else PROBE_CLEAR_BYTES) + 2}
                clr   a
    pr_clear:   movx  @dptr, a
                inc   dptr
                djnz  r7, pr_clear"""
            if scaler:            # proof that the zones made 0x340-0x37F RAM
                enable += f"""
                mov   dptr, #{RAM_MARK:#06x}
                mov   a, #{RAM_MARK_VALUE:#04x}
                movx  @dptr, a"""
            if reads:             # the default list, until the host writes its own
                enable += "".join(f"""
                mov   dptr, #{READS_LIST + i:#06x}
                mov   a, #{b:#04x}
                movx  @dptr, a""" for i, b in enumerate(x for pair in DEFAULT_READS for x in pair))
        if start:                 # hold the host off at the first video start (the EC's)
            enable += f"""
                mov   dptr, #{HOLD:#06x}
                mov   a, #0x01
                movx  @dptr, a"""
    zones = "".join(f"""
                mov   dptr, #{address:#06x}
                mov   a, #{value:#04x}
                movx  @dptr, a""" for address, value in DPCD_ZONES + (SCALER_ZONES if scaler else ())
                                         + (NAME_ZONE if name else ()) + (WRITES_ZONE if writes else ()))
    if writes:                    # E29: nothing selected, empty list, count 0 (0x3A0-0x3BF)
        enable += f"""
                mov   dptr, #{WRITES_SELECT:#06x}
                mov   r7, #32
                clr   a
    pw_clear:   movx  @dptr, a
                inc   dptr
                djnz  r7, pw_clear"""
    if diag:                      # E34: no skip until the host asks (0x3BF is cleared with zone 7)
        enable += f"""
                mov   dptr, #{READS_SKIP:#06x}
                clr   a
                movx  @dptr, a"""
    if name:                      # the name into zone 6 (0x380), from the db block below
        text = ", ".join(f"{b:#04x}" for b in name_bytes(name))
        enable += f"""
                mov   dptr, #{NAME_TEXT:#06x}
                mov   r7, #0
    nm_copy:    mov   a, r7
                add   a, #nm_text - nm_pc
                movc  a, @a+pc
    nm_pc:      movx  @dptr, a
                inc   dptr
                inc   r7
                cjne  r7, #{NAME_SIZE}, nm_copy
                sjmp  nm_done
    nm_text:    db    {text}
    nm_done:"""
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
        + (" and report OLED + AUX backlight (DPCD 0x317)" if advertise else "")
        + (f" and serve the name {name!r} at DPCD 0x380" if name else ""))
    _redirect(image, INIT_CALL, INIT_TARGET, labels["bl_init"], 0x12,
              "video_init: call the backlight set-up first")
    return labels


def _follow_asm(sleep=False, wake=False, linux=False, valve=False):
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
    asleep_mark = f"""
                mov   dptr, #{ASLEEP:#06x}           ; the next restart only needs to wake it
                mov   a, #0x01
                movx  @dptr, a""" if wake else ""
    valve_tail = f"""
                mov   r0, #{VALVE_SLEEP_WAIT_TICKS}        ; Galileo: 120 ms, then command mode,
    ps_in_wait: lcall wait_tick                     ; so no video reaches the sleeping panel
                djnz  r0, ps_in_wait
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                mov   a, #0x01
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a""" if valve else ""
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
    if linux:                     # the safety net: never stay asleep while wanted on
        retry = _ticks(RETRY_MS)
        idle = f"""cjne  a, #0xa6, sm_idle0
                ljmp  sm_a6
    sm_idle0:   """ + idle.replace("jb    acc.0, sm_a5_done             ; panel still wanted on",
                                   "jb    acc.0, sm_idle_on             ; panel wanted on") + f"""
    sm_idle_on: mov   dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jz    sm_a5_done                    ; awake: nothing to do
                mov   r7, #0xa6                     ; asleep but wanted on: wake it if no video
                mov   r6, #{retry >> 8:#04x}           ; event does it first
                mov   r5, #{retry & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a6:      {gate("sm_a6_on")}lcall expired
                jb    acc.7, sm_a5_done
                mov   dptr, #{RETRY_WAKES:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                mov   r7, #0x04                     ; reason 4: safety net (a wake was skipped)
                ljmp  sm_restart"""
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
                mov   r0, #{LINUX_DISPLAY_OFF_TICKS if linux else DISPLAY_OFF_TICKS}
    ps_off_wait: lcall wait_tick
                djnz  r0, ps_off_wait
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}   ; 05 10: sleep in
                mov   a, #0x05
                lcall ps_send2
                lcall ps_fifo{valve_tail}
                mov   dptr, #{SLEEP_COUNT:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a{asleep_mark}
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


def _write32(address, low):
    return f"""
                mov   dptr, #{address:#06x}
                mov   a, #{low:#04x}
                movx  @dptr, a
                clr   a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a"""


def _bridge_start(source, settle, ec_timeout):
    """--bridge-start: hold the DSI host off while the EC sends its start-up,
    then start the panel once ourselves (see HOLD)."""
    mode, power = DSI_PAGE << 8 | MODE_CFG, DSI_PAGE << 8 | PWR_UP
    hold = _ticks(HOLD_MS)

    def rep(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise PatchError(f"bridge start: patch point not found: {old.strip().splitlines()[0]}")
        source = source.replace(old, new)

    # video_event_handler's reset: the first one after power-up holds the host off
    rep(f"""light_reset: mov  dptr, #{ENABLE:#06x}""", f"""light_reset: mov  dptr, #{HOLD:#06x}
                movx  a, @dptr
                jz    lr_light
                cjne  a, #0x01, lr_keep             ; already holding (a recalculation): keep it off
                mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    lr_unarm
                mov   dptr, #{HOLD:#06x}
                mov   a, #0x02
                movx  @dptr, a{_write32(power, 0)}
    lr_keep:    ret
    lr_unarm:   mov   dptr, #{HOLD:#06x}            ; fix-off: stock, as before
                clr   a
                movx  @dptr, a
                ljmp  {DSI_HOST_RESET:#06x}
    lr_light:   mov   dptr, #{ENABLE:#06x}""")

    # restart while holding: command mode, release, then the proven start
    rep(f"""restart:    mov   dptr, #{ASLEEP:#06x}""", f"""restart:    mov   dptr, #{HOLD:#06x}
                movx  a, @dptr
                cjne  a, #0x02, rs_unheld
                clr   a
                movx  @dptr, a
                mov   dptr, #{power:#06x}           ; bit 7: something released the host early
                movx  a, @dptr
                anl   a, #0x01
                rr    a
                mov   r3, a{_write32(mode, 1)}{_write32(power, 1)}
                mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}   ; anything of the EC's left queued?
                movx  a, @dptr
                anl   a, #0x7f
                orl   a, r3
                mov   dptr, #{RELEASE_STATUS:#06x}
                movx  @dptr, a
                mov   dptr, #{BRIDGE_STARTS:#06x}
                lcall rs_count
                mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)
                ljmp  rs_next
    rs_unheld:  mov   dptr, #{ASLEEP:#06x}""")

    # while holding, give the EC up to EC_TIMEOUT_MS to start (normally ~30 ms)
    block = lambda t: f"""
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, #{t & 0xFF:#04x}
                mov   dptr, #{DEADLINE:#06x}
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER + 1:#06x}
                movx  a, @dptr
                addc  a, #{t >> 8:#04x}
                mov   dptr, #{DEADLINE + 1:#06x}
                movx  @dptr, a"""
    rep(f"""                mov   a, #0xa1
                movx  @dptr, a{block(settle)}
    vs_done:    ret""", f"""                mov   a, #0xa1
                movx  @dptr, a
                mov   dptr, #{HOLD:#06x}
                movx  a, @dptr
                xrl   a, #0x02
                jz    vs_long{block(settle)}
    vs_done:    ret
    vs_long:{block(ec_timeout)}
                ret""")

    # the EC never finished: start anyway (reason 5), never leave the host held
    rep(f"""    sm_a2_wait: lcall expired
                jb    acc.7, sm_done_s2
""", f"""    sm_a2_wait: lcall expired
                jb    acc.7, sm_done_s2
                mov   dptr, #{HOLD:#06x}
                movx  a, @dptr
                cjne  a, #0x02, sm_a2_leave
                mov   r7, #0x05                     ; reason 5: held, and the EC never finished
                ljmp  sm_restart
    sm_a2_leave:
""")

    # idle while holding (no "video stable" yet): A7, start anyway after HOLD_MS
    rep("""sm_idle0:   jnz   sm_a5_done                    ; another state""", f"""sm_idle0:   cjne  a, #0xa7, sm_idle1
                ljmp  sm_a7
    sm_idle1:   jnz   sm_a5_done                    ; another state
                mov   dptr, #{HOLD:#06x}
                movx  a, @dptr
                cjne  a, #0x02, sm_idle2
                mov   r7, #0xa7                     ; holding: wait for "video stable" (vs_hook
                mov   r6, #{hold >> 8:#04x}           ; moves A7 to A1), but not for ever
                mov   r5, #{hold & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a7:      lcall expired
                jb    acc.7, sm_a5_done
                mov   r7, #0x05                     ; reason 5: held, and no "video stable" came
                ljmp  sm_restart
    sm_idle2:""")
    return source


def _dsc_record_at(records):
    """Where E16's record goes in a wake: after the packet that follows the
    last 9F 01 (the B4 write), before video mode. FD 5A 5A must come first."""
    if records.count(PAGE_1) != 1:
        raise PatchError("the wake's 9F 01 not found")
    page = records.index(PAGE_1)
    unlock = (GEN_PLD_DATA, 0x5A5AFD)
    if unlock not in records[:page]:
        raise PatchError("no FD 5A 5A before the wake's 9F 01")
    after = next(i for i in range(page + 1, len(records)) if records[i][0] == GEN_HDR) + 1
    if records[after] not in ((MODE_CFG, 0), (PWR_UP, 0)):
        raise PatchError("expected video mode (or the link reset) after the wake's B4 write")
    if any(r[0] == GEN_HDR and r[1] & 0xFFFF == 0x9F15 for r in records[page + 1:after]):
        raise PatchError("another page select after 9F 01")
    return after


def wake_records(fast=False, brightness=False, link_reset=True, linux=False, dimming=True, elvss=None,
                 soft_wake=False):
    """The restart without its first part (display off, sleep in, wait): it
    starts at the switch to command mode. Order B keeps the link reset as
    video starts (PWR_UP 0, 5 ms, video mode, PWR_UP 1); order A drops the
    PWR_UP writes and that wait. Nothing else changes."""
    records = restart_records(fast, brightness, dimming, elvss, soft_wake=soft_wake)
    start = records.index((MODE_CFG, 1))
    wake = records[start:]
    if linux:                     # Linux's wait after sleep out
        out = wake.index((GEN_HDR, 0x1105))
        if wake[out + 1][0] != DELAY_RECORD:
            raise PatchError("no wait after sleep out")
        wake[out + 1] = (DELAY_RECORD, LINUX_SLEEP_OUT_MS)
    if link_reset:
        return wake
    reset = wake.index((PWR_UP, 0))
    if wake[reset:reset + 4] != [(PWR_UP, 0), (DELAY_RECORD, 5), (MODE_CFG, 0), (PWR_UP, 1)]:
        raise PatchError("unexpected link reset in the restart sequence")
    return wake[:reset] + [(MODE_CFG, 0)] + wake[reset + 4:]


def _dsi_write32(register, value):
    lines = [f"                mov   dptr, #{DSI_PAGE << 8 | register:#06x}"]
    for i in range(4):
        byte = value >> (8 * i) & 0xFF
        if i:
            lines.append("                inc   dptr")
        lines.append("                clr   a" if byte == 0 else f"                mov   a, #{byte:#04x}")
        lines.append("                movx  @dptr, a")
    return "\n".join(lines)


def _panel_probe(source, scaler=False, dsc=False, reads=False, writes=False, diag=False, tests=False):
    """--panel-probe (E12): runs from the main loop while the panel is asleep,
    the video is back (state A1) and the wake has not been sent. Jumped to, not
    called, so the reads stay at the restart's stack depth (loop hook + 4).
    --panel-reads (E24): the same hook and place, the host's list instead of
    a fixed table, no DSC switch (_reads_asm). E23 read inside the wake and
    brought the fault back on the Deck."""
    helper_text = _panel_probe("    sm_state:   mov   dptr, #{STATE:#06x}".format(STATE=STATE)) if reads else None
    old = f"""    sm_state:   mov   dptr, #{STATE:#06x}"""
    if source.count(old) != 1:
        raise PatchError("state machine start not found")
    source = source.replace(old, f"""    sm_state:   mov   dptr, #{ASLEEP:#06x}       ; E12: asleep, video back, wake not sent yet
                movx  a, @dptr
                jz    sm_go
                mov   dptr, #{STATE:#06x}
                movx  a, @dptr
                cjne  a, #0xa1, sm_go
                mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    sm_go
                ljmp  probe
    sm_go:      mov   dptr, #{STATE:#06x}""")
    if reads:
        text = _reads_asm(helper_text, writes, diag)
        return source + (_merged_tests(text) if tests else text)
    status = f"{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}"
    reads = DSC_READS if dsc else SCALER_READS if scaler else PROBE_READS
    table = "\n".join(f"    db {cmd:#04x}, {n}" for cmd, n in reads)
    text = f"""
    ; DSC output switch: the EC table's flag, the two IRAM copies f_0666 makes of
    ; it, then the stock DSI set-up, timing and host reset, as at a video start
    probe:      mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                mov   r2, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                xrl   a, r2
                jnb   acc.1, pb_reads
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                anl   a, #{~DSC_FLAG & 0xFF:#04x}
                mov   r3, #0x01
                xch   a, r2
                jnb   acc.1, pb_dsc
                mov   a, r2
                orl   a, #{DSC_FLAG:#04x}
                mov   r2, a
                mov   r3, #0x02
    pb_dsc:     mov   a, r2
                movx  @dptr, a
                mov   a, r3                     ; upper IRAM: indirect only (direct = SFRs)
                mov   r0, #{DSC_IRAM[0]:#04x}
                mov   @r0, a
                mov   r0, #{DSC_IRAM[1]:#04x}
                mov   @r0, a
{_dsi_write32(DSI_DSC, 0)}
                lcall {DSI_SETUP:#06x}
                lcall {TIMING_RECALC:#06x}
                lcall {DSI_HOST_RESET:#06x}
{_dsi_write32(MODE_CFG, 1)}
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                anl   a, #{DSC_FLAG:#04x}
                mov   r2, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{~DSC_FLAG & 0xFF:#04x}
                orl   a, r2
                movx  @dptr, a
    pb_reads:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.0, pb_read
                ljmp  sm_go
    pb_read:
{_dsi_write32(MODE_CFG, 1)}
                lcall wait_tick
                mov   r7, #{GEN_PLD_DATA:#04x}          ; the data register before any read
                mov   r5, #{PROBE_BASELINE & 0xFF:#04x}
    pb_base:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r7
                movx  a, @dptr
                mov   dph, #{PROBE_BASELINE >> 8:#04x}
                mov   dpl, r5
                movx  @dptr, a
                inc   r5
                inc   r7
                cjne  r7, #{GEN_PLD_DATA + 4:#04x}, pb_base
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{DSC_FLAG:#04x}
                movx  @dptr, a
                mov   r4, #0
                mov   r5, #{PROBE_DATA & 0xFF:#04x}
    pb_next:    lcall pr_read
                inc   r4
                cjne  r4, #{len(PROBE_READS)}, pb_next
                lcall pr_drain
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0xf0
                jz    pb_done
{_dsi_write32(PWR_UP, 0)}
{_dsi_write32(PWR_UP, 1)}
    pb_done:    mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                anl   a, #0xfe
                movx  @dptr, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                orl   a, #0x01
                movx  @dptr, a
                ljmp  sm_go

    ; DCS read of command PROBE_READS[R4] into 0x13:R5 (R5 advances by its
    ; size), as Galileo 0x41B3: maximum return size, the read, then one FIFO
    ; word (4 bytes, 0xC070-0xC073) per pop. Keeps R0 R2 R3 R4 R5 across waits.
    pr_read:    lcall pr_drain
                mov   a, r4
                rl    a
                mov   r2, a
                mov   dptr, #probe_reads
                movc  a, @a+dptr
                mov   r6, a
                mov   a, r2
                inc   a
                movc  a, @a+dptr
                mov   r3, a
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}
                mov   a, #0x37
                movx  @dptr, a
                inc   dptr
                mov   a, r3
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}
                mov   a, #0x06
                movx  @dptr, a
                inc   dptr
                mov   a, r6
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   r2, #0
                lcall pr_cnt_ptr                    ; words the status bit showed: none yet
                clr   a
                movx  @dptr, a
    pr_wait:    mov   r0, #{READ_TICKS}
    pr_poll:    mov   dptr, #{status}
                movx  a, @dptr
                jnb   acc.{PLD_R_EMPTY}, pr_seen
                lcall wait_tick
                djnz  r0, pr_poll
                sjmp  pr_word                       ; Galileo: read the word anyway
    pr_seen:    lcall pr_cnt_ptr
                movx  a, @dptr
                inc   a
                movx  @dptr, a
    pr_word:    mov   r7, #{GEN_PLD_DATA:#04x}
    pr_byte:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r7
                movx  a, @dptr
                mov   r6, a
                mov   a, r2
                clr   c
                subb  a, r3
                jnc   pr_skip
                mov   dph, #{PROBE_DATA >> 8:#04x}
                mov   dpl, r5
                mov   a, r6
                movx  @dptr, a
                inc   r5
                inc   r2
    pr_skip:    inc   r7
                cjne  r7, #{GEN_PLD_DATA + 4:#04x}, pr_byte
                mov   a, r2
                clr   c
                subb  a, r3
                jc    pr_wait
                lcall pr_cnt_ptr
                movx  a, @dptr
                jnz   pr_full
                mov   dptr, #{PROBE_STATUS:#06x}        ; the status bit never showed data
                movx  a, @dptr
                add   a, #0x10
                jc    pr_full
                movx  @dptr, a
    pr_full:    ret
    pr_cnt_ptr: mov   a, #{PROBE_COUNTS & 0xFF:#04x}
                add   a, r4
                mov   dpl, a
                mov   dph, #{PROBE_COUNTS >> 8:#04x}
                ret

    ; throw away anything left in the read FIFO (at most 8 words)
    pr_drain:   mov   r1, #8
    pd_loop:    mov   dptr, #{status}
                movx  a, @dptr
                jb    acc.{PLD_R_EMPTY}, pd_done
                mov   dptr, #{DSI_PAGE << 8 | GEN_PLD_DATA:#06x}
                movx  a, @dptr
                inc   dptr
                movx  a, @dptr
                inc   dptr
                movx  a, @dptr
                inc   dptr
                movx  a, @dptr
                djnz  r1, pd_loop
    pd_done:    ret

probe_reads:
{table}
"""
    if not (scaler or dsc):
        return source + text
    first, last = "    pb_reads:   mov", "    ; DCS read of command PROBE_READS[R4]"
    if text.count(first) != 1 or text.count(last) != 1:
        raise PatchError("probe reads not found")
    if dsc:                       # E16: its own switch instead of E12's flag-only one
        return source + _dsc_asm() + text[text.index(last):]
    return source + text[:text.index(first)] + _scaler_asm() + text[text.index(last):]


def _prefix_labels(text, prefix):
    """Every label defined in text, and every use of it there, renamed prefix + label,
    so a test's code can sit beside the others' (labels it only uses stay as they are)."""
    import re
    defined = set(re.findall(r"^[ \t]*([A-Za-z_]\w*):", text, re.M))
    if not defined:
        raise PatchError("no labels to rename")
    pattern = r"\b(" + "|".join(sorted(defined, key=len, reverse=True)) + r")\b"
    return re.sub(pattern, lambda m: prefix + m.group(1), text)


def _test_chunk(prefix, **kind):
    """A test's own hook code and helpers (E22's DSC or E15's scaler), labels prefixed."""
    hook_start = f"    sm_state:   mov   dptr, #{STATE:#06x}"
    hook_end = f"    sm_go:      mov   dptr, #{STATE:#06x}"
    text = _panel_probe(hook_start, **kind)
    if text.count(hook_end) != 1:
        raise PatchError("the asleep hook's end not found")
    return _prefix_labels(text.split(hook_end, 1)[1], prefix)


def _merged_tests(reads_text):
    """--panel-tests: E22's DSC test and E15's scaler test beside the reads. The hook
    runs one of the three, as TEST_MODE says; each test's wake record (DSC_RECORD,
    TEST_RECORD) does nothing unless its mode is chosen."""
    entry = "    probe:      mov"
    if reads_text.count(entry) != 1:
        raise PatchError("the reads' entry not found")
    reads_text = reads_text.replace(entry, "    rd_probe:   mov", 1)
    return f"""
    ; --panel-tests: TEST_MODE (DPCD 0x331, 0 at power-up) picks what the hook runs
    probe:      mov   dptr, #{TEST_MODE:#06x}
                movx  a, @dptr
                jnz   pt_test
                ljmp  rd_probe
    pt_test:    cjne  a, #{MODE_DSC}, pt_scaler
                ljmp  td_probe
    pt_scaler:  cjne  a, #{MODE_SCALER}, pt_none
                ljmp  ts_probe
    pt_none:    ljmp  sm_go

    ; the tests' wake records: nothing unless their mode is chosen
    rs_dsc:     mov   dptr, #{TEST_MODE:#06x}
                movx  a, @dptr
                cjne  a, #{MODE_DSC}, pt_skip
                ljmp  td_rs_test
    rs_scaler:  mov   dptr, #{TEST_MODE:#06x}
                movx  a, @dptr
                cjne  a, #{MODE_SCALER}, pt_skip
                ljmp  ts_rs_test
    pt_skip:    ljmp  rs_next
""" + reads_text + _test_chunk("td_", dsc=True) + _test_chunk("ts_", scaler=True)


def _reads_asm(probe_text, page=False, skip=False):
    """--panel-reads (E24): in E13's asleep-A1 hook, reads the host's list
    (READS_LIST) on page 0, and nothing else. pr_read and pr_drain
    are E13's, fetching the command and length from the list instead of a table
    in code and counting into READS_COUNTS."""
    first, last = "    ; DCS read of command PROBE_READS[R4]", "probe_reads:"
    if probe_text.count(first) != 1 or probe_text.count(last) != 1:
        raise PatchError("probe reads not found")
    helpers = probe_text[probe_text.index(first):probe_text.index(last)]
    fetch = """                mov   a, r4
                rl    a
                mov   r2, a
                mov   dptr, #probe_reads
                movc  a, @a+dptr
                mov   r6, a
                mov   a, r2
                inc   a
                movc  a, @a+dptr
                mov   r3, a"""
    count = f"mov   a, #{PROBE_COUNTS & 0xFF:#04x}"
    if helpers.count(fetch) != 1 or helpers.count(count) != 1:
        raise PatchError("pr_read's table fetch not found")
    helpers = helpers.replace(fetch, f"""                mov   a, r4
                rl    a
                add   a, #{READS_LIST & 0xFF:#04x}
                mov   dpl, a
                mov   dph, #{READS_LIST >> 8:#04x}
                movx  a, @dptr
                mov   r6, a
                inc   dptr
                movx  a, @dptr
                mov   r3, a""" + (f"""
                mov   a, r4                         ; E34: not the first (it absorbs a bad first read)
                jz    pr_noskip
                mov   dptr, #{READS_SKIP:#06x}       ; ask for skip + length bytes
                movx  a, @dptr
                add   a, r3
                mov   r3, a
    pr_noskip:""" if skip else "")).replace(count, f"mov   a, #{READS_COUNTS & 0xFF:#04x}")
    store = f"""                jnc   pr_skip
                mov   dph, #{PROBE_DATA >> 8:#04x}
                mov   dpl, r5
                mov   a, r6
                movx  @dptr, a
                inc   r5
                inc   r2
    pr_skip:"""
    if helpers.count(store) != 1:
        raise PatchError("pr_read's store not found")
    if skip:                      # E34: count the first READS_SKIP bytes, keep the rest
        helpers = helpers.replace(store, f"""                jnc   pr_skip
                mov   r1, #0
                mov   a, r4
                jz    pr_have
                mov   dptr, #{READS_SKIP:#06x}
                movx  a, @dptr
                mov   r1, a
    pr_have:    mov   a, r2
                clr   c
                subb  a, r1
                jc    pr_count
                mov   dph, #{PROBE_DATA >> 8:#04x}
                mov   dpl, r5
                mov   a, r6
                movx  @dptr, a
                inc   r5
    pr_count:   inc   r2
    pr_skip:""")
    page_select = (f"""                mov   dptr, #{READS_PAGE:#06x}       ; E29: 9F n, n from DPCD 0x37D (0 at power-up)
                movx  a, @dptr
                mov   r2, a
{_header_asm(0x15, 0x9F, "r2", 0)}""" if page else _dsi_write32(GEN_HDR, PAGE_0[1]))
    clear = lambda address, n, label: f"""
                mov   dptr, #{address:#06x}
                mov   r7, #{n}
                clr   a
    {label}:  movx  @dptr, a
                inc   dptr
                djnz  r7, {label}"""
    return f"""
    ; E24: asleep, video back, wake not sent (E13's place): the host's list on
    ; page 0, then 9F 01 as the last wake left it. The wake itself is untouched.
    probe:      mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.0, rt_read
                ljmp  sm_go
    rt_read:
{_dsi_write32(MODE_CFG, 1)}
                lcall wait_tick
                mov   r7, #{GEN_PLD_DATA:#04x}          ; the data register before any read
                mov   r5, #{READS_BASELINE & 0xFF:#04x}
    rt_base:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r7
                movx  a, @dptr
                mov   dph, #{READS_BASELINE >> 8:#04x}
                mov   dpl, r5
                movx  @dptr, a
                inc   r5
                inc   r7
                cjne  r7, #{GEN_PLD_DATA + 4:#04x}, rt_base
                mov   dptr, #{PROBE_STATUS:#06x}
                clr   a
                movx  @dptr, a{clear(READS_DATA, READS_DATA_END - READS_DATA, "rt_clr1")}{clear(READS_COUNTS, READS_MAX, "rt_clr2")}
{_dsi_write32(GEN_PLD_DATA, UNLOCK[1])}
{_dsi_write32(GEN_HDR, 0x0339)}
                lcall rt_wait                       ; FD 5A 5A, as every wake sends first
{page_select}
                lcall rt_wait                       ; 9F 00: the user command set for the reads
                mov   r4, #0
                mov   r5, #{READS_DATA & 0xFF:#04x}
    rt_next:    mov   a, r4                         ; length 0 ends the list
                rl    a
                add   a, #{(READS_LIST & 0xFF) + 1:#04x}
                mov   dpl, a
                mov   dph, #{READS_LIST >> 8:#04x}
                movx  a, @dptr
                jz    rt_end
                add   a, r5                         ; and so does a reply past the data area
                jc    rt_end
                clr   c
                subb  a, #{(READS_DATA_END & 0xFF) + 1:#04x}
                jnc   rt_end
                lcall pr_read
                inc   r4
                cjne  r4, #{READS_MAX}, rt_next
    rt_end:     mov   dptr, #{READS_DONE:#06x}
                mov   a, r4
                movx  @dptr, a
                lcall pr_drain
{_dsi_write32(GEN_HDR, PAGE_1[1])}
                lcall rt_wait                       ; 9F 01 again, as the last wake left it
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0xf0
                jz    rt_flags
{_dsi_write32(PWR_UP, 0)}
{_dsi_write32(PWR_UP, 1)}
    rt_flags:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                anl   a, #{~REQ_READ & 0xFF:#04x}
                movx  @dptr, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                orl   a, #{REQ_READ:#04x}
                movx  @dptr, a
                ljmp  sm_go
    rt_wait:    lcall ps_fifo
                ljmp  wait_tick
{helpers}
"""


def _header_asm(*data):
    """GEN_HDR from four values (immediates, or "r0"-"r7"), low byte first like rs_write."""
    lines = [f"                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}"]
    for i, value in enumerate(data):
        if i:
            lines.append("                inc   dptr")
        lines.append(f"                mov   a, {value}" if isinstance(value, str) else
                     "                clr   a" if value == 0 else f"                mov   a, #{value:#04x}")
        lines.append("                movx  @dptr, a")
    return "\n".join(lines)


def _writes_asm(when=False, list_max=WRITES_LIST_MAX):
    """--panel-writes (E29): the WRITES_RECORD handler. R4/R5 (the table pointer)
    are kept; R2 (list offset) and R3 (selection) survive rt_wait, which uses
    A, B, R0, R1, R6, R7 and DPTR. Every entry is a 9F group then a DCS long
    write; after the last, 9F 01 as the wake had it."""
    presets = "\n".join(f"    db    " + ", ".join(f"{b:#04x}" for b in encode_writes(writes, PRESET_SIZE)[i:i + 16])
                        for _, writes in WRITE_PRESETS for i in range(0, PRESET_SIZE, 16))
    if len(WRITE_PRESETS) * PRESET_SIZE > 0x100:
        raise PatchError("presets must fit movc's 8-bit offset")
    # E34: R2 = the record's slot; only the slot DPCD 0x3BF names sends. Slots 1 and 2
    # (away from the wake's own FD 5A 5A) send it first.
    when_check = f"""mov   dptr, #{WRITES_WHEN:#06x}
                movx  a, @dptr
                xrl   a, r2
                jz    pw_when
                ljmp  rs_next
    pw_when:    """ if when else ""
    when_unlock = f"""mov   dptr, #{WRITES_WHEN:#06x}
                movx  a, @dptr
                jz    pw_unlocked
{_dsi_write32(GEN_PLD_DATA, UNLOCK[1])}
{_dsi_write32(GEN_HDR, 0x0339)}
                lcall rt_wait                       ; FD 5A 5A
    pw_unlocked: """ if when else ""
    return f"""
    ; E29: the selected writes (DPCD 0x3A0), in the wake after its 9F 01 + B4
    rs_pw:      {when_check}mov   dptr, #{WRITES_SELECT:#06x}
                movx  a, @dptr
                mov   r3, a
                jz    pw_skip
                cjne  a, #0xff, pw_chk
                sjmp  pw_ok
    pw_chk:     clr   c
                subb  a, #{len(WRITE_PRESETS) + 1}
                jc    pw_ok                         ; no such preset: nothing
    pw_skip:    ljmp  rs_next
    pw_done:    mov   a, r2
                jz    pw_skip                       ; nothing sent: no 9F 01 either
{_header_asm(0x15, 0x9F, 0x01, 0)}
                lcall rt_wait                       ; 9F 01 as the wake left it
                mov   dptr, #{WRITES_SENT:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                sjmp  pw_skip
    pw_ok:      {when_unlock}mov   r2, #0
    pw_entry:   mov   r7, #{list_max}
                cjne  r3, #0xff, pw_lim_rom
                sjmp  pw_lim
    pw_lim_rom: mov   r7, #{PRESET_SIZE - 1}
    pw_lim:     mov   a, r2                         ; past the end: done
                clr   c
                subb  a, r7
                jnc   pw_done
                mov   a, r2
                lcall pw_get                        ; n (0 ends the list)
                mov   r6, a
                clr   c
                subb  a, #2
                jc    pw_done
                mov   a, r6                         ; the entry must fit: offset + 1 + n <= the end
                add   a, r2
                jc    pw_done
                inc   a
                jz    pw_done
                setb  c
                subb  a, r7
                jnc   pw_done
                mov   a, r2
                inc   a
                lcall pw_get                        ; group
                mov   r0, a
{_header_asm(0x15, 0x9F, "r0", 0)}
                lcall rt_wait                       ; 9F group
                mov   a, r2
                lcall pw_get
                dec   a
                mov   r7, a                         ; bytes left: command + parameters
                mov   r1, a                         ; and the packet's length
                mov   a, r2
                add   a, #2
                mov   r0, a                         ; next byte to send
    pw_word:    mov   r6, #{GEN_PLD_DATA:#04x}
    pw_byte:    mov   a, r7
                jz    pw_pad
                mov   a, r0
                lcall pw_get
                inc   r0
                dec   r7
                sjmp  pw_put
    pw_pad:     clr   a
    pw_put:     mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r6
                movx  @dptr, a
                inc   r6
                cjne  r6, #{GEN_PLD_DATA + 4:#04x}, pw_byte
                mov   a, r7
                jnz   pw_word
{_header_asm(0x39, "r1", 0, 0)}
                mov   a, r0
                mov   r2, a                         ; the next entry starts after this one
                lcall rt_wait                       ; DCS long write
                ljmp  pw_entry

    ; A = byte A of the selection: the host's list (R3 = 0xFF) or preset R3 (uses B, DPTR)
    pw_get:     mov   b, a
                cjne  r3, #0xff, pw_get_rom
                add   a, #{WRITES_LIST & 0xFF:#04x}
                mov   dpl, a
                mov   dph, #{WRITES_LIST >> 8:#04x}
                movx  a, @dptr
                ret
    pw_get_rom: mov   a, r3
                dec   a
                rr    a
                rr    a                             ; (R3 - 1) x 64
                add   a, b
                mov   dptr, #pw_presets
                movc  a, @a+dptr
                ret
    pw_presets:
{presets}
"""


def _window_asm(width):
    """DCS long writes 2A (column) and 2B (page): start 0, end WINDOWS[width]."""
    lines = []
    for cmd, end in zip((0x2A, 0x2B), WINDOWS[width]):
        lines += [_dsi_write32(GEN_PLD_DATA, cmd | (end >> 8) << 24), _dsi_write32(GEN_PLD_DATA, end & 0xFF),
                  _dsi_write32(GEN_HDR, 0x39 | 5 << 8), "                lcall tc_wait"]
    return "\n".join(lines)


def _scaler_asm():
    """--panel-scaler (E14). In the asleep-A1 hook (after E12's DSC switch):
    switch the bridge's output between the EC's size and 720x1280 the stock
    way (the EC table, then what the stock firmware runs when the EC writes
    it, at 0x2078: f_0666, f_3712, timing, DSI set-up; then a host reset). In the
    wake (TEST_RECORD, right after its 48 03, 120 ms after sleep out, still
    command mode): the requested 48/42 (and 2A/2B), then the reads. Only these
    four datasheet user commands are ever sent; the reads are standard ones
    plus 43h/49h (read back 42h/48h)."""
    def size_bytes(w, h):
        return ((0x01A0, w & 0xFF), (0x01A1, w >> 8), (0x01A8, h & 0xFF), (0x01A9, h >> 8))
    # only from exactly the full size (so going back can write constants: nothing saved)
    check = "".join(f"""
                mov   dptr, #{address:#06x}
                movx  a, @dptr
                cjne  a, #{value:#04x}, pb_refuse""" for address, value in size_bytes(*FULL_SIZE))
    write = lambda size: "".join(f"""
                mov   dptr, #{address:#06x}
                mov   a, #{value:#04x}
                movx  @dptr, a""" for address, value in size_bytes(*size))
    save, restore = check + write(SMALL_SIZE), write(FULL_SIZE)
    status = f"{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}"
    params = ", ".join(f"{p:#04x}" for p in UPSCALE_PARAMS)
    return f"""
    ; E14: the output size, when the request differs from what is running
    pb_reads:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                mov   r2, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                xrl   a, r2
                jb    acc.3, pb_size
                ljmp  sm_go
    pb_size:    mov   a, r2
                jb    acc.3, pb_small
                ljmp  pb_ec
    pb_small:{save}
                sjmp  pb_apply
    pb_refuse:  mov   dptr, #{PROBE_REQUEST:#06x}       ; not the full size: drop the request
                movx  a, @dptr
                anl   a, #{~REQ_720 & 0xFF:#04x}
                movx  @dptr, a
                ljmp  sm_go
    pb_ec:{restore}
    pb_apply:   lcall {TABLE_LOAD:#06x}                 ; as the stock firmware at 0x2078
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                jnb   acc.6, pb_dphy
                lcall {DPHY_TIMING:#06x}
    pb_dphy:    lcall {TIMING_RECALC:#06x}
                lcall {DSI_SETUP:#06x}
                lcall {DSI_HOST_RESET:#06x}
{_dsi_write32(MODE_CFG, 1)}
                mov   dptr, #{SCALER_SENT + 5:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                anl   a, #{REQ_720:#04x}
                mov   r2, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{~REQ_720 & 0xFF:#04x}
                orl   a, r2
                movx  @dptr, a
                ljmp  sm_go

    ; the wake's TEST_RECORD: R4/R5 point at the next record
    rs_test:    mov   a, r4                         ; the table pointer, on the stack (E14
                push  0xe0                          ; kept it at 0x137E, which isn't RAM)
                mov   a, r5
                push  0xe0
                mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.2, tr_cmds
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{~REQ_COMMANDS & 0xFF:#04x}
                movx  @dptr, a
                ljmp  tr_reads
    tr_cmds:    mov   r3, #{DSI_MODE_BYPASS:#04x}
                jnb   acc.6, tr_48
                mov   r3, #{DSI_MODE_GRAM:#04x}
    tr_48:      mov   dptr, #{SCALER_SENT:#06x}
                mov   a, r3
                movx  @dptr, a
                mov   r2, #0x48
                lcall tc_short
                mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                swap  a
                anl   a, #0x03
                mov   dptr, #upscale_params
                movc  a, @a+dptr
                mov   r3, a
                mov   dptr, #{SCALER_SENT + 1:#06x}
                movx  @dptr, a
                mov   r2, #0x42
                lcall tc_short
                mov   r3, #0                        ; window: none
                mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jnb   acc.7, tr_win
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                jnb   acc.3, tr_w_ec
                ljmp  tr_w_small
    tr_w_ec:    ljmp  tr_w_full
    tr_win:     mov   dptr, #{SCALER_SENT + 2:#06x}
                mov   a, r3
                movx  @dptr, a
                mov   dptr, #{status}
                movx  a, @dptr
                mov   dptr, #{SCALER_SENT + 3:#06x}
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                orl   a, #{REQ_COMMANDS:#04x}
                movx  @dptr, a
    tr_reads:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.0, tr_read
                ljmp  tr_done
    tr_read:    mov   r7, #{GEN_PLD_DATA:#04x}          ; the data register before any read
                mov   r5, #{PROBE_BASELINE & 0xFF:#04x}
    tr_base:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r7
                movx  a, @dptr
                mov   dph, #{PROBE_BASELINE >> 8:#04x}
                mov   dpl, r5
                movx  @dptr, a
                inc   r5
                inc   r7
                cjne  r7, #{GEN_PLD_DATA + 4:#04x}, tr_base
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{REQ_DSC | REQ_COMMANDS | REQ_720:#04x}
                movx  @dptr, a
                mov   r4, #0
                mov   r5, #{PROBE_DATA & 0xFF:#04x}
    tr_next:    lcall pr_read
                inc   r4
                cjne  r4, #{len(SCALER_READS)}, tr_next
                lcall pr_drain
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0xf0
                jz    tr_flags
{_dsi_write32(PWR_UP, 0)}
{_dsi_write32(PWR_UP, 1)}
    tr_flags:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                anl   a, #{~REQ_READ & 0xFF:#04x}
                movx  @dptr, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                orl   a, #{REQ_READ:#04x}
                movx  @dptr, a
    tr_done:    pop   0xe0
                mov   r5, a
                pop   0xe0
                mov   r4, a
                ljmp  rs_next

    tr_w_full:
{_window_asm(1080)}
                mov   r3, #2
                ljmp  tr_win
    tr_w_small:
{_window_asm(SMALL_SIZE[0])}
                mov   r3, #1
                ljmp  tr_win

    ; DCS short write R2 = command, R3 = parameter; then the FIFO wait and a
    ; tick, like the wake's own records. Keeps R2-R5.
    tc_short:   mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}
                mov   a, #0x15
                movx  @dptr, a
                inc   dptr
                mov   a, r2
                movx  @dptr, a
                inc   dptr
                mov   a, r3
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
    tc_wait:    lcall ps_fifo
                ljmp  wait_tick

upscale_params:
    db {params}

"""


def dsc_tables():
    """{slice width: C6's two bytes + the 112 PPS bytes the bridge takes}. The
    panel gets bytes 0-87 of the same PPS in C7-C9 (Chipone's split)."""
    import dsc_pps
    tables = {}
    for width, c6 in DSC_C6.items():
        pps = dsc_pps.pack(dsc_pps.config_8bpp(width))
        if any(pps[PPS_BRIDGE_BYTES:]):
            raise PatchError("PPS bytes past the bridge's 112 are not zero")
        tables[width] = bytes(c6) + pps[:PPS_BRIDGE_BYTES]
    return tables


def _table_bytes(values):
    """((address, byte), ...) for the four 16-bit H values at 0x01:A0-A7."""
    return tuple((0x01A0 + 2 * i + k, v >> (8 * k) & 0xFF) for i, v in enumerate(values) for k in (0, 1))


def _dsc_asm():
    """--panel-dsc (E16, fixed in E17). Replaces E12's flag-only DSC switch and E15's scaler
    test. In the asleep-A1 hook: when the wanted DSC state (DPCD 0x33E bits
    1-2, bit 2 only with bit 1) differs from what runs (0x33F), write the 3:1
    table, H_BLANK, the DSC flag, DSC_EN and the PPS (or the EC's table and both
    flags off), then what the stock firmware runs for a new table (0x2078:
    f_0666, f_3712, timing, DSI set-up), plus what the input FIFO set-up
    (0x2DC5) computes (IRAM 0x61: lane rate /3; the threshold) but NOT its
    DPCD 0x100/0x101 write, which dropped the eDP link in E16, then the DSI PLL
    (0x13C0, as at every video start) and a host reset. Only from exactly the EC's table (so off can write
    constants). In the wake (TEST_RECORD after its 9F 01 + B4, so page 1 is
    selected and unlocked): C6, C7, C8, C9, then the compression mode packet;
    then the reads, if asked."""
    check = "".join(f"""
                mov   dptr, #{address:#06x}
                movx  a, @dptr
                cjne  a, #{value:#04x}, ds_refuse_j""" for address, value in _table_bytes(DSC_PLAIN)) + f"""
                mov   dptr, #{EC_INFO1:#06x}            ; E20: and the EC's transmit mode
                movx  a, @dptr
                anl   a, #{TRANS_MASK:#04x}
                cjne  a, #{TRANS_EVENTS:#04x}, ds_refuse_j
                mov   dptr, #{LANE_FACTOR:#06x}          ; E22: and the EC's lane factor
                movx  a, @dptr
                cjne  a, #{EC_LANE_FACTOR:#04x}, ds_refuse_j"""
    write = lambda values: "".join(f"""
                mov   dptr, #{address:#06x}
                mov   a, #{value:#04x}
                movx  @dptr, a""" for address, value in _table_bytes(values))
    status = f"{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}"
    tables = dsc_tables()
    db = lambda data: "\n".join("    db " + ", ".join(f"{b:#04x}" for b in data[i:i + 16])
                                for i in range(0, len(data), 16))
    errors = lambda k: ""          # E21: no reads on page 1
    parts = "".join(f"""
                mov   r2, #{cmd:#04x}
                mov   r3, #{2 + first}
                mov   r4, #{count}
                lcall dl_write{errors(1 + i)}""" for i, (cmd, first, count) in enumerate(PPS_PANEL_PARTS))
    count = lambda address: f"""
                mov   dptr, #{address:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a"""
    debug = lambda k: f"""
                mov   dptr, #{DSC_DEBUG:#06x}
                movx  a, @dptr
                mov   dptr, #{DSC_DEBUG_AT + k:#06x}
                movx  @dptr, a"""
    return f"""
    ; E16: the bridge's DSC encoder, when what is wanted differs from what runs
    probe:      lcall ds_want
                mov   r3, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{DSC_BITS:#04x}
                xrl   a, r3
                jnz   ds_change
                ljmp  sm_go
    ds_change:{debug(0)}
                mov   a, r3
                jb    acc.1, ds_on
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                jb    acc.1, ds_off_j
                ljmp  ds_bars                       ; E21: DSC stays off, only the bars change
    ds_off_j:   ljmp  ds_off
    ds_refuse_j: ljmp ds_refuse
    ds_on:      mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                jnb   acc.1, ds_check
                ljmp  ds_mode                       ; on already: only the slices or the timing change
    ds_check:{check}{write(DSC_TABLE)}
                mov   dptr, #{H_BLANK:#06x}
                mov   a, #{DSC_H_BLANK & 0xFF:#04x}
                movx  @dptr, a
                inc   dptr
                mov   a, #{DSC_H_BLANK >> 8:#04x}
                movx  @dptr, a
                mov   dptr, #{DSC_CTRL:#06x}
                movx  a, @dptr
                orl   a, #{DSC_EN:#04x}
                movx  @dptr, a
    ds_mode:    mov   a, r3                         ; E22: the DSI timing asked for (DSC_TIMINGS)
                swap  a
                anl   a, #0x03
                mov   r2, a
                mov   dptr, #dsc_timings
                rl    a
                movc  a, @a+dptr
                mov   r4, a                         ; transmit mode bits
                mov   a, r2
                rl    a
                inc   a
                movc  a, @a+dptr
                mov   dptr, #{LANE_FACTOR:#06x}
                movx  @dptr, a
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                anl   a, #{~TRANS_MASK & 0xFF:#04x}
                orl   a, #{DSC_FLAG:#04x}
                orl   a, r4
                movx  @dptr, a
    ds_pps:     mov   r6, #high(dsc_two)
                mov   r7, #low(dsc_two)
                mov   a, r3
                jnb   acc.2, ds_copy
                mov   r6, #high(dsc_one)
                mov   r7, #low(dsc_one)
    ds_copy:    mov   r2, #0                        ; the PPS into PPS_REG_0-111
    ds_byte:    mov   dph, r6
                mov   dpl, r7
                mov   a, r2
                add   a, #2                         ; past C6's two bytes
                movc  a, @a+dptr
                mov   r4, a
                mov   a, r2
                add   a, #{PPS_XDATA & 0xFF:#04x}
                mov   dpl, a
                mov   dph, #{PPS_XDATA >> 8:#04x}
                mov   a, r4
                movx  @dptr, a
                inc   r2
                cjne  r2, #{PPS_BRIDGE_BYTES}, ds_byte
                sjmp  ds_bars
    ds_off:{write(DSC_PLAIN)}
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                anl   a, #{~(DSC_FLAG | TRANS_MASK) & 0xFF:#04x}
                orl   a, #{TRANS_EVENTS:#04x}               ; the EC's transmit mode again
                movx  @dptr, a
                mov   dptr, #{LANE_FACTOR:#06x}          ; E22: and its lane factor
                mov   a, #{EC_LANE_FACTOR:#04x}
                movx  @dptr, a
                mov   dptr, #{DSC_CTRL:#06x}
                movx  a, @dptr
                anl   a, #{~DSC_EN & 0xFF:#04x}
                movx  @dptr, a
    ds_bars:    mov   dptr, #{EC_INFO1:#06x}            ; E21: VIDEO_BIST_MODE as asked
                movx  a, @dptr
                anl   a, #{~VIDEO_BIST & 0xFF:#04x}
                mov   r2, a
                mov   a, r3
                anl   a, #{REQ_BARS:#04x}
                jz    ds_bist
                mov   a, #{VIDEO_BIST:#04x}
    ds_bist:    orl   a, r2
                movx  @dptr, a
    ds_apply:
{_dsi_write32(DSI_DSC, 0)}
                lcall {TABLE_LOAD:#06x}                 ; as the stock firmware at 0x2078
                mov   dptr, #{EC_INFO1:#06x}
                movx  a, @dptr
                jnb   acc.6, ds_dphy
                lcall {DPHY_TIMING:#06x}
    ds_dphy:    lcall {TIMING_RECALC:#06x}
                lcall {DSI_SETUP:#06x}
                lcall ds_want
                jnb   acc.3, ds_input
                jnb   acc.1, ds_bars_lane           ; E21: bars, as the stock video start
                mov   {LANE_DSC_IRAM:#04x}, #0x01
                sjmp  ds_bars_pll
    ds_bars_lane: mov {LANE_DSC_IRAM:#04x}, #0x00
    ds_bars_pll: lcall {BIST_START:#06x}             ; PLL from the table, DISPLAY_BIST_EN, threshold
                mov   r7, #10
                lcall {DELAY_BUSY:#06x}
                sjmp  ds_reset
    ds_input:   mov   dptr, #{TEST_PATTERN_CTRL:#06x}   ; E21: the eDP input again
                movx  a, @dptr
                anl   a, #{~DISPLAY_BIST_EN & 0xFF:#04x}
                movx  @dptr, a
                lcall ds_want                       ; 0x2DC5's results, not its DPCD 0x100 write
                jnb   acc.1, ds_fifo_off
                mov   {LANE_DSC_IRAM:#04x}, #0x01
                mov   r2, #{THRESHOLDS[True] & 0xFF:#04x}
                mov   r3, #{THRESHOLDS[True] >> 8:#04x}
                jnb   acc.5, ds_fifo                ; E22: burst (timings 0-1)
                mov   r2, #{DSC_EVENTS_THRESHOLD & 0xFF:#04x}
                mov   r3, #{DSC_EVENTS_THRESHOLD >> 8:#04x}
                sjmp  ds_fifo
    ds_fifo_off: mov  {LANE_DSC_IRAM:#04x}, #0x00
                mov   r2, #{THRESHOLDS[False] & 0xFF:#04x}
                mov   r3, #{THRESHOLDS[False] >> 8:#04x}
    ds_fifo:    mov   dptr, #{INPUT_THRESHOLD[0]:#06x}
                mov   a, r2
                movx  @dptr, a
                mov   dptr, #{INPUT_THRESHOLD[1]:#06x}
                mov   a, r3
                movx  @dptr, a
                lcall {DSI_PLL:#06x}                 ; the PLL again, as at a video start
    ds_reset:   lcall {DSI_HOST_RESET:#06x}
{_dsi_write32(MODE_CFG, 1)}{count(DSC_SENT + 3)}
                lcall ds_want
                mov   r3, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{~DSC_BITS & 0xFF:#04x}
                orl   a, r3
                movx  @dptr, a{debug(1)}
                ljmp  sm_go
    ds_refuse:  mov   dptr, #{PROBE_REQUEST:#06x}       ; not the EC's table: drop the request
                movx  a, @dptr
                anl   a, #{~DSC_BITS & 0xFF:#04x}
                movx  @dptr, a{count(DSC_SENT + 4)}
                ljmp  sm_go

    ; A = the bits wanted: request bits 1-2 (none without bit 1), E21: bit 3 (bars)
    ds_want:    mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.1, dw_on
                anl   a, #{REQ_BARS:#04x}
                ret
    dw_on:      anl   a, #{DSC_BITS:#04x}
                ret

    ; the wake's TEST_RECORD: R4/R5 point at the next record
    rs_test:    mov   a, r4                         ; the table pointer, on the stack
                push  0xe0
                mov   a, r5
                push  0xe0
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                jb    acc.1, dt_dsc
                ljmp  tr_reads
    dt_dsc:     mov   dptr, #{DSC_SENT + 1:#06x}
                clr   a
                movx  @dptr, a
                mov   r2, #0xc6
                mov   r3, #0
                mov   r4, #2
                lcall dl_write{errors(0)}{parts}
                mov   r2, #{PPS_PACKET:#04x}             ; E19: the standard PPS packet, 128 bytes
                mov   r3, #2
                mov   r4, #{PPS_PACKET_BYTES}
                lcall dl_raw{errors(4)}
{_dsi_write32(GEN_HDR, COMPRESSION_ON[1])}
                lcall dc_wait{errors(5)}
                mov   dptr, #{status}
                movx  a, @dptr
                mov   dptr, #{DSC_SENT:#06x}
                movx  @dptr, a{count(DSC_SENT + 2)}{debug(2)}
    tr_reads:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                jb    acc.0, tr_read
                ljmp  tr_done
    tr_read:    mov   r7, #{GEN_PLD_DATA:#04x}          ; the data register before any read
                mov   r5, #{PROBE_BASELINE & 0xFF:#04x}
    tr_base:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r7
                movx  a, @dptr
                mov   dph, #{PROBE_BASELINE >> 8:#04x}
                mov   dpl, r5
                movx  @dptr, a
                inc   r5
                inc   r7
                cjne  r7, #{GEN_PLD_DATA + 4:#04x}, tr_base
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #{DSC_BITS:#04x}
                movx  @dptr, a
{_dsi_write32(GEN_HDR, PAGE_0[1])}
                lcall dc_wait                       ; E21: 9F 00, the user command set for the reads
                mov   r4, #0
                mov   r5, #{PROBE_DATA & 0xFF:#04x}
    tr_next:    lcall pr_read
                inc   r4
                cjne  r4, #{len(DSC_READS)}, tr_next
                lcall pr_drain
{_dsi_write32(GEN_HDR, PAGE_1[1])}
                lcall dc_wait                       ; 9F 01 again, as the wake left it
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0xf0
                jz    tr_flags
{_dsi_write32(PWR_UP, 0)}
{_dsi_write32(PWR_UP, 1)}
    tr_flags:   mov   dptr, #{PROBE_REQUEST:#06x}
                movx  a, @dptr
                anl   a, #{~REQ_READ & 0xFF:#04x}
                movx  @dptr, a
                mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                orl   a, #{REQ_READ:#04x}
                movx  @dptr, a
    tr_done:    mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                jnb   acc.1, tr_pop{debug(3)}
    tr_pop:     pop   0xe0
                mov   r5, a
                pop   0xe0
                mov   r4, a
                ljmp  rs_next

    ; DCS long write: command R2, then R4 bytes of the running slice layout's
    ; table (dt_base) from byte R3. Payload words low byte first, like the
    ; wake's records, then the header, the FIFO wait and a tick.
    dl_write:   mov   a, r4
                inc   a
                mov   r5, a                         ; packet length
                mov   r0, #{GEN_PLD_DATA:#04x}
                mov   a, r2
                lcall dl_put
                mov   r2, #0x39                     ; R2 = the header's data type from here on
                sjmp  dl_next
    ; E19: a long packet of data type R2 with R4 bytes of the table from byte R3,
    ; no command byte (no tick inside the packet, so R2 is safe until the header)
    dl_raw:     mov   a, r4
                mov   r5, a
                mov   r0, #{GEN_PLD_DATA:#04x}
    dl_next:    lcall dt_base
                mov   a, r3
                movc  a, @a+dptr
                lcall dl_put
                inc   r3
                djnz  r4, dl_next
    dl_pad:     cjne  r0, #{GEN_PLD_DATA:#04x}, dl_zero   ; fill the last word
                mov   dptr, #{DSI_PAGE << 8 | GEN_HDR:#06x}
                mov   a, r2
                movx  @dptr, a
                inc   dptr
                mov   a, r5
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                ljmp  dc_wait
    dl_zero:    clr   a
                lcall dl_put
                sjmp  dl_pad

    ; DPTR = the table for the slices running (status bit 2). The tick wait
    ; (fold) uses R6/R7, so nothing is kept in them across a packet.
    dt_base:    mov   dptr, #{PROBE_STATUS:#06x}
                movx  a, @dptr
                mov   dptr, #dsc_two
                jnb   acc.2, db_done
                mov   dptr, #dsc_one
    db_done:    ret

    ; one payload byte to lane R0 (0x70-0x73); a word goes in with 0x73. Before
    ; a word: wait (bounded, no tick) while the payload FIFO is full (bit 3).
    ; After it: OR the status into the record, so a full FIFO shows.
    dl_put:     cjne  r0, #{GEN_PLD_DATA:#04x}, dl_lane
                mov   b, a
                mov   r1, #0
                mov   r7, #16                       ; E19: 16 x 256 polls (R7 is free inside a packet)
    dl_full:    mov   dptr, #{status}
                movx  a, @dptr
                jnb   acc.3, dl_room
                djnz  r1, dl_full
                djnz  r7, dl_full
    dl_room:    mov   a, b
    dl_lane:    mov   dph, #{DSI_PAGE:#04x}
                mov   dpl, r0
                movx  @dptr, a
                inc   r0
                cjne  r0, #{GEN_PLD_DATA + 4:#04x}, dl_done
                mov   r0, #{GEN_PLD_DATA:#04x}
                mov   dptr, #{status}
                movx  a, @dptr
                mov   b, a
                mov   dptr, #{DSC_SENT + 1:#06x}
                movx  a, @dptr
                orl   a, b
                movx  @dptr, a
    dl_done:    ret

    ; the FIFO wait and a tick, like the wake's own records
    dc_wait:    lcall ps_fifo
                ljmp  wait_tick

dsc_timings:
{db(bytes(b for pair in DSC_TIMINGS for b in pair))}
dsc_two:
{db(tables[540] + bytes(PPS_PACKET_BYTES - PPS_BRIDGE_BYTES))}
dsc_one:
{db(tables[1080] + bytes(PPS_PACKET_BYTES - PPS_BRIDGE_BYTES))}
"""


def _replace_once(source, old, new, what):
    if source.count(old) != 1:
        raise PatchError(f"--hardening: {what} not found")
    return source.replace(old, new)


def _harden(source, list_max):
    """--hardening (E41): fixes from the 2026-12-22 code review, none of which
    changes when or how the panel wakes.
    - writes: the entry's length is read again after the 9F group's wait; check
      that copy too, so a host rewriting DPCD 0x3A1+ mid-wake can't send an
      over-long packet. A bad entry ends the list (9F 01 is still sent).
    - reads: never store a reply byte past the reply area (0x1340-0x135F), even
      if the host grows a length between the check and the read.
    - brightness: raw 0x5A000000 sends the table's bottom, not 51 00 00 (off);
      a level of 0 from the driver sends the bottom instead of being ignored.
      At a wake, 0 still means "never set" and the wake's own level stays."""
    source = _replace_once(source, """                lcall rt_wait                       ; 9F group
                mov   a, r2
                lcall pw_get
                dec   a""", f"""                lcall rt_wait                       ; 9F group
                mov   r7, #{list_max}                ; E41: the length again, checked again
                cjne  r3, #0xff, pw_lim2_rom
                sjmp  pw_lim2
    pw_lim2_rom: mov  r7, #{PRESET_SIZE - 1}
    pw_lim2:    mov   a, r2
                lcall pw_get
                mov   r6, a
                clr   c
                subb  a, #2
                jc    pw_bad
                mov   a, r6
                add   a, r2
                jc    pw_bad
                inc   a
                jz    pw_bad
                setb  c
                subb  a, r7
                jnc   pw_bad
                mov   a, r6
                dec   a""", "the writes' length re-read")
    source = _replace_once(source, """                lcall rt_wait                       ; DCS long write
                ljmp  pw_entry""", """                lcall rt_wait                       ; DCS long write
                ljmp  pw_entry
    pw_bad:     mov   r2, #1                        ; E41: a group was selected: 9F 01 back
                ljmp  pw_done""", "the writes' entry loop")
    source = _replace_once(source, f"""                jc    pr_count
                mov   dph, #{PROBE_DATA >> 8:#04x}""", f"""                jc    pr_count
                cjne  r5, #{READS_DATA_END & 0xFF:#04x}, pr_room   ; E41: C = room left
    pr_room:    jnc   pr_count
                mov   dph, #{PROBE_DATA >> 8:#04x}""", "the reads' store")
    source = _replace_once(source, """                mov   r6, a
                sjmp  bl_out
    bl_table_level:""", """                mov   r6, a
                orl   a, r7
                jnz   bl_out
                mov   r3, a                         ; E41: raw 0 would switch the panel off: the bottom
                sjmp  bl_lookup
    bl_table_level:""", "raw brightness")
    source = _replace_once(source, """                jz    bl_ret                        ; 0 = never set: keep the panel's own level""",
                           """                jnz   bl_have
                mov   a, r1                         ; E41: 0 from the driver = the bottom (R1 = 1);
                jz    bl_ret                        ; at a wake (R1 = 0), 0 = never set: keep the wake's level
    bl_have:""", "the brightness zero check")
    source = _replace_once(source, """                lcall bl_send
    bl_exit:""", """                mov   r1, #1                        ; E41: a level the driver sent
                lcall bl_send
    bl_exit:""", "the brightness poll")
    if "    rs_bl:      lcall bl_send" in source:
        source = _replace_once(source, """    rs_bl:      lcall bl_send""", """    rs_bl:      mov   r1, #0                        ; E41: at a wake
                lcall bl_send""", "the wake's brightness record")
    else:
        source = _replace_once(source, """    rs_bl:      mov   a, r2""", """    rs_bl:      mov   r1, #0                        ; E41: at a wake
                mov   a, r2""", "the wake's brightness record")
    return source


def _wake_fixes(source):
    """--wake-fixes (E42): the 2026-12-22 review's sleep/wake fixes.
    - A screen-off during A1 (the settle after "video stable") with the panel
      awake sleeps it, as idle and cooldown do. Before, A1 went to A5 without
      sleeping, so the next video start reset the DSI host under an awake panel.
      panel_sleep still checks video mode, host running (so never while the
      start-up hold keeps it in reset), stable video and empty FIFOs. In A3
      (the pause after the EC's own init) the pause is waited out first.
    - A5 (waiting while off) retries panel_sleep on every pass while the panel
      is still awake: a sleep that A1, A4 or idle had to skip (results 0x81-0x84)
      is sent as soon as the checks pass, while the video still runs.
    - The A5 fallback (reason 3) and the A6 safety net wake a panel WE put to
      sleep only once video is stable: a wake without video lit the panel, and
      the real video start then reset the host under it. The video event's own
      restart wakes it as before. Awake (or start-up hold) restarts: unchanged."""
    def rep(old, new, what):
        nonlocal source
        if source.count(old) != 1:
            raise PatchError(f"--wake-fixes: {what} not found")
        source = source.replace(old, new)
    rep("ljmp  sm_off\n    sm_a1_on:", "ljmp  sm_off_try\n    sm_a1_on:", "A1's off gate")
    rep("ljmp  sm_off\n    sm_a3_on:", "ljmp  sm_a3_off\n    sm_a3_on:", "A3's off gate")
    rep("ljmp  sm_off\n    sm_a5_on:", "ljmp  sm_off_try\n    sm_a5_on:", "A5's off gate")
    rep("""sm_a5_on:    lcall expired   ; on: count down (restarted while off)
                jb    acc.7, sm_a5_done
""", f"""sm_a5_on:    lcall expired   ; on: count down (restarted while off)
                jb    acc.7, sm_a5_done
                mov   dptr, #{ASLEEP:#06x}           ; E42: our sleep: wake only with video
                movx  a, @dptr
                jz    sm_a5_go
                mov   a, {STREAM_STABLE:#04x}
                cjne  a, #0x01, sm_a5_done
    sm_a5_go:
""", "A5's fallback")
    rep("""sm_a6_on:    lcall expired
                jb    acc.7, sm_a5_done
""", f"""sm_a6_on:    lcall expired
                jb    acc.7, sm_a5_done
                mov   a, {STREAM_STABLE:#04x}         ; E42: wake only with video
                cjne  a, #0x01, sm_a5_done
""", "A6's safety net")
    return source + f"""
    ; E42: off in A1 or A5: sleep the panel if it is still awake, then A5
    sm_off_try: mov   dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jz    sm_off_wake
                ljmp  sm_off
    sm_off_wake: ljmp sm_off_sleep
    sm_a3_off:  lcall expired                     ; E42: off after the EC's init: its pause first
                jb    acc.7, sm_a3_wait
                ljmp  sm_off_try
    sm_a3_wait: ljmp  sm_done
"""


def patch_panel_restart(image: Image, fast=False, brightness=False, follow=False, gamma=None, sleep=False,
                        wake=False, linux=False, valve=False, only=False, start=False, hbr2=False,
                        probe=False, scaler=False, dsc=False, reads=False, dimming=True, writes=False,
                        osc=None, test_levels=False, diag=False, top=DBV_MAX, raw=False, tests=False,
                        bottom=DBV_MIN, elvss=None, harden=False, wake_fixes=False,
                        irc_abl=None, bl_step=512, max_top=DBV_HBM1_SAFE):
    if irc_abl is not None:
        parse_irc_abl(irc_abl)
        if not (start and sleep):
            raise PatchError("--irc-abl needs --bridge-start (so every cold boot and wake sends the tables)")
    if wake_fixes and not (follow and sleep and wake and linux and valve and only):
        raise PatchError("--wake-fixes is built on the --valve-only design with sleep and the safety net (Fix v3.7)")
    if harden and not (brightness and raw and writes and reads and diag):
        raise PatchError("--hardening is built on Fix v3.7's options (native brightness, raw, writes, reads, diag)")
    if tests and not writes:
        raise PatchError("--panel-tests is built on --panel-writes (its mode byte is the writes list's last)")
    if tests and (scaler or dsc):
        raise PatchError("--panel-tests already has the scaler and DSC tests")
    if diag and not writes:
        raise PatchError("--panel-diag is built on --panel-writes (E29)")
    if osc is not None and not writes:
        raise PatchError("--panel-osc is built on --panel-writes (E29)")
    if writes and not reads:
        raise PatchError("--panel-writes is built on --panel-reads (Fix v3.3)")
    if (scaler or dsc or reads) and not probe:
        raise PatchError("--panel-scaler and --panel-dsc are built on --panel-probe (E13)")
    if scaler and dsc:
        raise PatchError("--panel-dsc replaces --panel-scaler's test: use one")
    gate, follow_rest = _follow_asm(sleep, wake, linux, valve) if follow else ((lambda label, off=None: ""), "")
    rs_go = f"""rs_go:      mov   dptr, #{ASLEEP:#06x}       ; asleep since the driver's "off": just wake it
                movx  a, @dptr
                jz    rs_full
                clr   a
                movx  @dptr, a
                mov   dptr, #{WAKE_ORDER:#06x}
                movx  a, @dptr
                jnz   rs_wake_b
                mov   dptr, #{WAKES_A:#06x}
                lcall rs_count
                mov   r4, #high(wake_a_table)
                mov   r5, #low(wake_a_table)
                ljmp  rs_next
    rs_wake_b:  mov   dptr, #{WAKES_B:#06x}
                lcall rs_count
                mov   r4, #high(wake_b_table)
                mov   r5, #low(wake_b_table)
                ljmp  rs_next
    rs_count:   movx  a, @dptr
                inc   a
                movx  @dptr, a
                ret
    rs_full:    mov   dptr, #{FULL_RESTARTS:#06x}  ; awake (boot, wake, no "off" first): full restart
                lcall rs_count
                mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)
""" if wake else """rs_go:      mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)
"""
    a4_else = "sm_a5_jump" if follow else "sm_done"
    a5_jump = "sm_a5_jump: ljmp  sm_a5" if follow else ""
    soft_wake = irc_abl is not None and brightness
    after, routines = _brightness_asm(gamma, test_levels, top, raw, bottom, bl_step, max_top, soft_wake=soft_wake) if brightness else (f"ljmp  {MAIN_LOOP_TARGET:#06x}", "")
    bl_dispatch = f"""cjne  r1, #{BL_RECORD:#04x}, rs_notbl
                ljmp  rs_bl
    rs_notbl:   """ if brightness else ""
    if irc_abl is not None:
        bl_dispatch += f"""cjne  r1, #{IRC_RECORD:#04x}, rs_notirc
                ljmp  rs_irc
    rs_notirc:  """
    if writes:
        bl_dispatch += f"""cjne  r1, #{WRITES_RECORD:#04x}, rs_notpw
                ljmp  rs_pw
    rs_notpw:   """
    if scaler or dsc:
        bl_dispatch += f"""cjne  r1, #{TEST_RECORD:#04x}, rs_nottest
                ljmp  rs_test
    rs_nottest: """
    if tests:
        bl_dispatch += f"""cjne  r1, #{TEST_RECORD:#04x}, rs_notscl
                ljmp  rs_scaler
    rs_notscl:  cjne  r1, #{DSC_RECORD:#04x}, rs_notdsc
                ljmp  rs_dsc
    rs_notdsc:  """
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
    {rs_go}    rs_next:    mov   dph, r4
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
    def wake_table(link_reset, label):
        records = wake_records(fast, brightness, link_reset, linux, dimming, elvss, soft_wake=soft_wake)
        if scaler or tests:       # the test commands and reads, right after the wake's own 48 03
            if records.count(TEST_AFTER) != 1:
                raise PatchError("the wake's 48 03 not found")
            records.insert(records.index(TEST_AFTER) + 1, (TEST_RECORD, 0))
        if dsc:                   # E16: after the wake's 9F 01 (page 1, unlocked) and its B4 write
            records.insert(_dsc_record_at(records), (TEST_RECORD, 0))
        records = with_writes(records)
        if tests:                 # E22's place: after 9F 01 + B4 (and after the writes, which end on 9F 01)
            at = records.index((WRITES_RECORD, WHEN_INIT)) + 1 if writes else _dsc_record_at(records)
            records.insert(at, (DSC_RECORD, 0))
        return "\n" + _table_asm(records, label)
    def with_writes(records):     # E29: the same place as E16's record; E30's CE 22 just before it
        if writes or irc_abl is not None:
            records = list(records)
            at = _dsc_record_at(records)
            extra = [(IRC_RECORD, 0)] if irc_abl is not None else []
            if writes:
                extra += (osc_records(osc) if osc is not None else []) + [(WRITES_RECORD, WHEN_INIT)]
            records[at:at] = extra
            if writes and diag:   # E34: the other two slots
                if records.count(SLEEP_OUT) != 1 or records.count(DISPLAY_ON) != 1:
                    raise PatchError("expected one sleep out and one display on")
                records.insert(records.index(DISPLAY_ON) + 1, (WRITES_RECORD, WHEN_AFTER_DISPLAY_ON))
                records.insert(records.index(SLEEP_OUT), (WRITES_RECORD, WHEN_BEFORE_SLEEP_OUT))
        return records
    source = _counters_asm(state_machine) + "\n" + follow_rest + routines + "\n" + _table_asm(with_writes(restart_records(fast, brightness, dimming, elvss, soft_wake=soft_wake))) + (
        wake_table(False, "wake_a_table") + wake_table(True, "wake_b_table") if wake else "")
    if wake:          # the EC's own init (A2) wakes the panel itself
        source = source.replace("mov   r7, #0xa2", f"""mov   dptr, #{ASLEEP:#06x}
                clr   a
                movx  @dptr, a
                mov   r7, #0xa2""")
    if only:          # no v2 restarts: count, send nothing; count the EC's start-ups
        old = f"""rs_full:    mov   dptr, #{FULL_RESTARTS:#06x}  ; awake (boot, wake, no "off" first): full restart
                lcall rs_count
                mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)"""
        if source.count(old) != 1:
            raise PatchError("full restart path not found")
        source = source.replace(old, f"""rs_full:    mov   dptr, #{FULL_RESTARTS:#06x}  ; awake: no v2 restart, only count it
                lcall rs_count
                ret""")
        source = source.replace("mov   r7, #0xa2", f"""mov   dptr, #{EC_STARTS:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                mov   r7, #0xa2""")
    if valve:
        mode = f"{DSI_PAGE << 8 | MODE_CFG:#06x}"
        # command mode while asleep is ours, not the EC starting its init (the EC
        # only inits after the bridge powers up, which clears ASLEEP)
        for marker, video in (("; A1: is the EC starting its own init?", "sm_a1_wait"),
                              ("; the EC may start its own init here too", "sm_a5_video")):
            old = f"mov   dptr, #{mode}   {marker}"
            if source.count(old) != 1:
                raise PatchError("EC check not found")
            source = source.replace(old, f"""mov   dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jnz   {video}
                {old}""")
        old = f"""restart:    mov   dptr, #{mode}
                movx  a, @dptr
                jb    acc.0, rs_skip                ; not in video mode: send nothing
                mov   dptr, #"""
        if source.count(old) != 1:
            raise PatchError("restart check not found")
        source = source.replace(old, f"""restart:    mov   dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jnz   rs_power                      ; asleep: command mode is ours
                mov   dptr, #{mode}
                movx  a, @dptr
                jb    acc.0, rs_skip                ; not in video mode: send nothing
    rs_power:   mov   dptr, #""")
        source += f"""
    ; video_event_handler's DSI reset: while we have the panel asleep, only
    ; pulse PWR_UP, as Galileo does; otherwise stock dsi_host_reset
    light_reset: mov  dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jz    lr_stock
                mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    lr_stock
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                mov   a, #0x01
                movx  @dptr, a
                inc   dptr
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{LIGHT_RESETS:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                ret
    lr_stock:   ljmp  {DSI_HOST_RESET:#06x}
"""
    if only:          # Galileo: the light reset at every video start, not only while asleep
        old = f"""light_reset: mov  dptr, #{ASLEEP:#06x}
                movx  a, @dptr
                jz    lr_stock
                mov   dptr, #{ENABLE:#06x}"""
        if source.count(old) != 1:
            raise PatchError("light reset not found")
        source = source.replace(old, f"""light_reset: mov  dptr, #{ENABLE:#06x}""")
    if hbr2:          # every main-loop pass, before the state machine
        old = f"""    sm:         mov   dptr, #{STATE:#06x}"""
        if source.count(old) != 1:
            raise PatchError("state machine start not found")
        source = source.replace(old, f"""    sm:         mov   dptr, #{LINK_CAPS:#06x}       ; advertise 2 x 5.4 Gbps (the EC writes 2.7)
                movx  a, @dptr
                xrl   a, #{HBR2_CAPS[0]:#04x}
                jz    sm_caps2
                mov   a, #{HBR2_CAPS[0]:#04x}
                movx  @dptr, a
                lcall sm_caps_n
    sm_caps2:   mov   dptr, #{LINK_CAPS + 1:#06x}
                movx  a, @dptr
                xrl   a, #{HBR2_CAPS[1]:#04x}
                jz    sm_state
                mov   a, #{HBR2_CAPS[1]:#04x}
                movx  @dptr, a
                lcall sm_caps_n
                sjmp  sm_state
    sm_caps_n:  mov   dptr, #{CAPS_FIXES:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                ret
    sm_state:   mov   dptr, #{STATE:#06x}""")
    if probe:
        # E25 (Fix v3.2) = E24 + --bridge-start: the probe only runs asleep after our own
        # sleep (ASLEEP = 1), the hold only at the first start after power-up (ASLEEP = 0),
        # and their DPCD bytes don't overlap (0x33A-0x33C vs 0x33E-0x37F).
        if not hbr2:
            raise PatchError("--panel-probe is built on --advertise-hbr2 (E11)")
        source = _panel_probe(source, scaler, dsc, reads, writes, diag, tests)
    if writes:
        source += _writes_asm(diag, TESTS_LIST_MAX if tests else WRITES_LIST_MAX)
    if irc_abl is not None:
        source += _irc_abl_asm(irc_abl)
    if start:
        if not (valve and only and linux):
            raise PatchError("--bridge-start needs the --valve-only design")
        source = _bridge_start(source, settle, ec_timeout)
    if harden:
        source = _harden(source, TESTS_LIST_MAX if tests else WRITES_LIST_MAX)
    if wake_fixes:
        source = _wake_fixes(source)
    labels = image.place(source, "panel restart: counters, state machine, restart routine and table")
    if valve:
        for site in VIDEO_EVENT_RESETS:
            _redirect(image, site, DSI_HOST_RESET, labels["light_reset"], 0x12,
                      "video_event_handler: light DSI reset while the panel is asleep (Galileo)")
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
          follow_panel_enable=False, brightness_gamma=None, sleep_on_panel_off=False,
          wake_after_sleep=False, wake_order="A", proper_wake=False, valve_wake=False,
          valve_only=False, bridge_start=False, advertise_hbr2=False, panel_probe=False,
          panel_scaler=False, panel_dsc=False, panel_reads=False, panel_dimming=True, name=None,
          panel_writes=False, panel_osc=None, brightness_test_levels=False, panel_diag=False,
          brightness_max=None, brightness_raw=False, panel_tests=False, brightness_min=None,
          own_edid=False, edid_name=None, edid_modes=None, edid_colour=None,
          brightness_measured=False, edid_peak=None, hbm1=False, elvss_offset=None,
          hardening=False, wake_fixes=False, irc_abl=None) -> Image:
    irc_parsed = None
    if irc_abl is not None:
        irc_parsed = parse_irc_abl(irc_abl)
        if not bridge_start:
            raise PatchError("--irc-abl needs --bridge-start (so every cold boot and wake sends the tables)")
    if panel_scaler and panel_dsc:
        raise PatchError("--panel-dsc replaces --panel-scaler's test: use one")
    if panel_reads and (panel_scaler or panel_dsc):
        raise PatchError("--panel-reads is the reads alone: not with --panel-scaler or --panel-dsc")
    if panel_scaler or panel_dsc or panel_reads:
        panel_probe = True        # E14 = E13 + the scaler test; E16 = E13 + DSC, with E15's wake reads
    if panel_probe and not advertise_hbr2:
        raise PatchError("--panel-probe is built on --advertise-hbr2 (E11)")
    if advertise_hbr2 and not (valve_only or bridge_start):
        raise PatchError("--advertise-hbr2 is built on --valve-only (E9)")
    if bridge_start:
        if valve_only or valve_wake:
            raise PatchError("--bridge-start already includes --valve-only")
        valve_only = True
    if valve_only:
        if valve_wake:
            raise PatchError("--valve-only already includes --valve-wake")
        valve_wake = True
    if valve_wake and proper_wake:
        raise PatchError("--valve-wake already includes --proper-wake's sleep, waits and safety net")
    linux = proper_wake or valve_wake
    if valve_wake:                # the OLED Deck's design: wake with no extra reset (order A)
        if sleep_on_panel_off or wake_after_sleep or wake_order != "A":
            raise PatchError("--valve-wake already includes the sleep, wake and order options")
        sleep_on_panel_off = wake_after_sleep = True
    if proper_wake:               # one sequence per switch, in the Linux/Valve order
        if sleep_on_panel_off or wake_after_sleep or wake_order != "A":
            raise PatchError("--proper-wake already includes the sleep, wake and order options")
        sleep_on_panel_off = wake_after_sleep = True
        wake_order = "B"
    if wake_order not in ("A", "B"):
        raise PatchError("--wake-order must be A or B")
    if wake_order == "B" and not wake_after_sleep:
        raise PatchError("--wake-order needs --wake-after-sleep")
    if wake_after_sleep and not sleep_on_panel_off:
        raise PatchError("--wake-after-sleep needs --sleep-on-panel-off")
    if sleep_on_panel_off and not follow_panel_enable:
        raise PatchError("--sleep-on-panel-off needs --follow-panel-enable")
    if brightness_gamma is not None and not native_brightness:
        raise PatchError("--brightness-gamma needs --native-brightness")
    if brightness_test_levels and not native_brightness:
        raise PatchError("--brightness-test-levels needs --native-brightness")
    if brightness_max is not None and not native_brightness:
        raise PatchError("--brightness-max needs --native-brightness")
    if brightness_raw and not native_brightness:
        raise PatchError("--brightness-raw needs --native-brightness")
    if brightness_min is not None and not native_brightness:
        raise PatchError("--brightness-min needs --native-brightness")
    if hbm1:
        if panel_dimming:
            raise PatchError("--hbm1 replaces the wake's 53 69/61: it needs --no-panel-dimming (53 E0 has dimming off)")
        if not native_brightness:
            raise PatchError("--hbm1 needs --native-brightness")
    if elvss_offset is not None:
        if not hbm1:
            raise PatchError("--elvss-offset needs --hbm1 (tested only with 53 E0)")
        if elvss_offset not in ELVSS_OFFSETS:
            raise PatchError(f"--elvss-offset must be 0x84-0x8C, not {elvss_offset:#04x}")
    if irc_abl == "hdr-band1" and not (hbm1 and elvss_offset is not None):
        raise PatchError("--irc-abl hdr-band1 needs --hbm1 and --elvss-offset (e.g. 0x8B)")
    max_top = (DBV_BAND1_MAX
               if (hbm1 and irc_parsed is not None and elvss_offset is not None
                   and irc_abl != "test-dim" and irc_parsed[2][8] < 0x400)
               else DBV_HBM1_SAFE)
    if brightness_max is not None and brightness_max > DBV_PANEL_CAP and not hbm1:
        raise PatchError(f"--brightness-max above {DBV_PANEL_CAP:#06x} needs --hbm1 (53 61 caps the panel there)")
    if brightness_max is not None and brightness_max > DBV_HBM1_SAFE and max_top == DBV_HBM1_SAFE:
        raise PatchError(f"--brightness-max above {DBV_HBM1_SAFE:#06x} (up to {DBV_BAND1_MAX:#06x}) needs "
                         "--hbm1, --elvss-offset, and an attenuating --irc-abl preset/spec")
    if brightness_max is not None or brightness_min is not None:
        brightness_table(top=DBV_MAX if brightness_max is None else brightness_max,
                         bottom=DBV_MIN if brightness_min is None else brightness_min,
                         max_top=max_top)   # checks the ranges
    if brightness_gamma is not None and not 1.0 <= brightness_gamma <= 3.0:
        raise PatchError("--brightness-gamma must be 1.0-3.0")
    bl_step = 512
    if brightness_measured:
        if not native_brightness:
            raise PatchError("--brightness-measured needs --native-brightness")
        if brightness_gamma is not None:
            raise PatchError("--brightness-measured replaces --brightness-gamma: use one")
        brightness_gamma = MEASURED
        if edid_peak is not None:     # the driver's maximum follows the EDID's peak
            peak = driver_max_nits(edid_peak_code(edid_peak))
            if peak * 1000 < BL_TABLE_ENTRIES * 512:
                bl_step = 512
            elif irc_abl is not None and peak * 1000 < BL_TABLE_ENTRIES * 1024:
                bl_step = 1024
            else:
                cap_nits = (BL_TABLE_ENTRIES * (1024 if irc_abl is not None else 512)) // 1000
                raise PatchError(f"--edid-peak {edid_peak:g} gives the driver {peak} nits: the table covers "
                                 f"{cap_nits}")
            brightness_gamma = (MEASURED, peak)
    if brightness_test_levels and bl_step != 512:
        raise PatchError("--brightness-test-levels needs the 512-millinit table (--edid-peak <= 524)")
    if follow_panel_enable and not advertise_oled:
        raise PatchError("--follow-panel-enable needs --advertise-oled (the driver must send the signal)")
    if native_brightness and not panel_restart:
        raise PatchError("--native-brightness needs --panel-restart")
    if advertise_oled and not native_brightness:
        raise PatchError("--advertise-oled needs --native-brightness")
    if fast_restart and not panel_restart:
        raise PatchError("--fast-restart needs --panel-restart")
    if not panel_dimming and not bridge_start:
        raise PatchError("--no-panel-dimming is built on --bridge-start (otherwise the EC's start-up "
                         "still sends 53 69 at every power-up)")
    if panel_writes and not (panel_reads and native_brightness):
        raise PatchError("--panel-writes is built on Fix v3.3 (--panel-reads, --native-brightness)")
    if panel_diag and not panel_writes:
        raise PatchError("--panel-diag is built on --panel-writes (E29)")
    if panel_tests and not panel_writes:
        raise PatchError("--panel-tests is built on --panel-writes (its mode byte is the writes list's last)")
    if name is not None:
        name_bytes(name)          # checked before anything is built
        if not native_brightness:
            raise PatchError("--name is served from the brightness start-up: needs --native-brightness")
    if edid_name is not None and not own_edid:
        raise PatchError("--edid-name needs --own-edid")
    if (edid_modes is not None or edid_colour is not None or edid_peak is not None) and not own_edid:
        raise PatchError("--edid-modes, --edid-colour and --edid-peak need --own-edid")
    if edid_modes is not None and max(edid_modes, default=0) > EDID_HDR_SLOW_LINK_HZ and not advertise_hbr2:
        raise PatchError(f"--edid-modes above {EDID_HDR_SLOW_LINK_HZ} Hz need the 5.4 Gbps link (--advertise-hbr2)")
    if edid_colour not in (None, "measured"):
        raise PatchError("--edid-colour must be 'measured'")
    edid = (make_edid(edid_name, edid_modes, EDID_COLOUR_MEASURED if edid_colour else None, edid_peak)
            if own_edid else None)                          # checked before anything is built
    check_base(base, allow_other_base)
    image = Image(base)
    if version_build is not None:
        patch_version_build(image, version_build)
    restart_labels = None
    if panel_restart:
        restart_labels = patch_panel_restart(image, fast_restart, native_brightness,
                                             follow_panel_enable, brightness_gamma, sleep_on_panel_off,
                                             wake_after_sleep, linux, valve_wake, valve_only,
                                             bridge_start, advertise_hbr2, panel_probe,
                                             panel_scaler, panel_dsc, panel_reads,
                                             dimming=HBM1 if hbm1 else panel_dimming, writes=panel_writes,
                                             osc=panel_osc,
                                             test_levels=brightness_test_levels,
                                             diag=panel_diag,
                                             top=DBV_MAX if brightness_max is None else brightness_max,
                                             raw=brightness_raw, tests=panel_tests,
                                             bottom=DBV_MIN if brightness_min is None else brightness_min,
                                             elvss=elvss_offset, harden=hardening,
                                             wake_fixes=wake_fixes,
                                             irc_abl=irc_abl, bl_step=bl_step, max_top=max_top)   # + counters
    elif probe_counters:
        patch_probe_counters(image)
    if native_brightness:
        patch_brightness_init(image, advertise_oled, follow_panel_enable, sleep_on_panel_off,
                              wake_after_sleep, wake_order, linux, valve_wake, valve_only,
                              bridge_start, advertise_hbr2, panel_probe, panel_scaler or panel_dsc or panel_reads,
                              panel_reads, name, panel_writes, panel_diag, panel_tests)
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
    if edid is not None:
        patch_own_edid(image, edid, caps=HBR2_CAPS if hardening and advertise_hbr2 else None)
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
    parser.add_argument("--advertise-hbr2", action="store_true",
                        help="with --valve-only: advertise 2 x 5.4 Gbps on the eDP link instead of the "
                             "EC's 2 x 2.7 (DPCD 0x001/0x002, put back in the main loop; count at 0x33D)")
    parser.add_argument("--panel-probe", action="store_true",
                        help="with --advertise-hbr2 (E12): on request in DPCD 0x33E, at the next wake read "
                             "the panel's standard DCS registers and/or switch the bridge's DSC output")
    parser.add_argument("--panel-scaler", action="store_true",
                        help="--panel-probe (E14): reads move into the wake (after sleep out); on request the "
                             "bridge outputs 720x1280 and the wake sends 48 (03/02), 42 (scaler) and 2A/2B")
    parser.add_argument("--panel-dsc", action="store_true",
                        help="--panel-probe (E16): on request the bridge's DSC encoder (3:1) from the next "
                             "video start, and the panel told in every wake (C6, PPS in C7-C9, 07 01); "
                             "replaces --panel-scaler's test")
    parser.add_argument("--panel-reads", action="store_true",
                        help="--panel-probe reads only (E23): on request in DPCD 0x33E, the next wake reads "
                             "the panel commands listed at 0x360 (page 0); no DSC, scaler or A1 hook")
    parser.add_argument("--name",
                        help="with --native-brightness: the firmware's name (\"DeckSight Fix v3.3\"), served at "
                             "DPCD 0x380-0x39F so the tools can show it; starts with \"DeckSight \", max 31 characters")
    parser.add_argument("--panel-writes", action="store_true",
                        help="E29, on Fix v3.3's options: manufacturer writes in every wake, chosen at run time "
                             "(DPCD 0x3A0: a preset of AYN's per-rate values, or the host's list); reads on any group")
    parser.add_argument("--panel-osc", type=lambda t: int(t, 16), metavar="CE",
                        help="E31, with --panel-writes: every wake sends 9F 0F, CE <hex> (the panel's oscillator "
                             f"trims; this panel reads 00; {OSC_FIX:02X} fixes 90 Hz touch)")
    parser.add_argument("--panel-diag", action="store_true",
                        help="E34, with --panel-writes: when the writes go (DPCD 0x3BF: 0 after the wake's B4, "
                             "1 before sleep out, 2 after display on) and a reader skip (DPCD 0x37E) to read "
                             "past 32 bytes; both 0 at power-up")
    parser.add_argument("--panel-tests", action="store_true",
                        help="with --panel-writes: E22's DSC test and E15's scaler test built in, dormant; DPCD "
                             "0x3BD picks one (0 reads, 1 DSC, 2 scaler; 0 at power-up)")
    parser.add_argument("--no-panel-dimming", action="store_true",
                        help="with --bridge-start: every start-up sends 53 61 instead of r04's 53 69, so "
                             "the panel's brightness dimming (fade) is off and changes take effect at once")
    parser.add_argument("--bridge-start", action="store_true",
                        help="--valve-only, and the bridge owns the panel start-up (Galileo): the DSI host "
                             "is held off while the EC sends its start-up, then the bridge starts the panel once")
    parser.add_argument("--valve-only", action="store_true",
                        help="--valve-wake with the light reset at every video start and none of v2's "
                             "restarts (boot: the EC's start-up only, as r04)")
    parser.add_argument("--valve-wake", action="store_true",
                        help="the OLED Deck's design: --proper-wake's sleep, waits and safety net, plus "
                             "command mode while asleep, a PWR_UP-only reset at video start while asleep, "
                             "and a wake with no extra reset")
    parser.add_argument("--proper-wake", action="store_true",
                        help="one sequence per switch in the Linux/Valve order (sleep on off, wake with "
                             "the link reset, Linux waits, safety net); boot and wake as v2")
    parser.add_argument("--wake-order", choices=("A", "B"), default="A",
                        help="with --wake-after-sleep: the order at start-up (default A)")
    parser.add_argument("--wake-after-sleep", action="store_true",
                        help="experiment: one sequence - after an early sleep, only wake the panel (order in DPCD 0x332)")
    parser.add_argument("--brightness-gamma", type=float, metavar="G",
                        help="experiment: brightness curve for a panel whose light follows level^G")
    parser.add_argument("--brightness-max", type=lambda t: int(t, 0), metavar="DBV",
                        help=f"top panel level instead of {DBV_MAX:#06x} (at most {DBV_PANEL_CAP:#06x}, the "
                             "measured cap; Fix v3.6 uses 0x09E8)")
    parser.add_argument("--brightness-min", type=lambda t: int(t, 0), metavar="DBV",
                        help=f"bottom panel level instead of {DBV_MIN:#06x} (at least {DBV_PANEL_FLOOR:#06x}; "
                             "Fix v3.6 uses 0x0005, where the panel stops getting dimmer)")
    parser.add_argument("--hbm1", action="store_true",
                        help=f"E38: every start-up and wake sends 53 E0 (HBM1 area, as AYN/Linux) instead of 53 61, "
                             f"so the panel gets brighter above 0x0A00; --brightness-max up to {DBV_HBM1_SAFE:#06x} "
                             f"({DBV_BAND1_MAX:#06x} with --irc-abl)")
    parser.add_argument("--brightness-measured", action="store_true",
                        help="E38: the table sends the level that gives the asked-for light (camera-measured), "
                             "so the driver's millinits are real")
    parser.add_argument("--brightness-raw", action="store_true",
                        help=f"test (E35): DPCD 0x320 = 0x{RAW_MARK:02X}00hhll sends panel level hhll as-is "
                             "(test brightness-search)")
    parser.add_argument("--brightness-test-levels", action="store_true",
                        help="test: levels above 0x0900 for DPCD 0x320 values over 496 nits (test brightness-power)")
    parser.add_argument("--own-edid", action="store_true",
                        help="the bridge serves its own EDID (r04's, see --edid-name) instead of the one the "
                             "EC pushes from the BIOS")
    parser.add_argument("--irc-abl", metavar="SPEC",
                        help="experimental (hardware-ABL prototype): with --bridge-start, write full 54-byte flat "
                             f"Group 12 IRC-GC tables ([B7 off for hdr-band1], C2, C3, C6-CE, C0=01) + 2-step soft wake "
                             f"on every cold boot and wake. Preset ({', '.join(IRC_ABL_PRESETS)}) or custom "
                             "dbv0,dbv1,dbv2:apl0,apl1,apl2:g0..g8")
    parser.add_argument("--edid-name", metavar="TEXT",
                        help=f"with --own-edid: the EDID's monitor name (max {EDID_NAME_MAX} characters)")
    parser.add_argument("--edid-modes", metavar="HZ,HZ,...",
                        type=lambda t: [int(hz) for hz in t.split(",")],
                        help="with --own-edid: the EDID's modes, with Gamescope's timings (first = preferred; "
                             "E37: " + ",".join(map(str, EDID_MODES_E37)) + ")")
    parser.add_argument("--edid-colour", choices=("measured",),
                        help="with --own-edid: the EDID's colour data from the Gamescope script's measured set")
    parser.add_argument("--edid-peak", type=float, metavar="NITS",
                        help=f"with --own-edid: the EDID's peak brightness (r04: 496.7; E38: {EDID_PEAK_E38}; "
                             "up to 1048 with --irc-abl 1024-mN table); the driver's brightness maximum follows it")
    parser.add_argument("--elvss-offset", type=lambda t: int(t, 16), metavar="HEX",
                        help="with --hbm1: every wake's 51 carries this ELVSS offset (84-8C; E40: 8B)")
    parser.add_argument("--wake-fixes", action="store_true",
                        help="E42: sleep in A1, retry skipped sleeps in A5, backup wakes only with video")
    parser.add_argument("--hardening", action="store_true",
                        help="E41: the 2026-12-22 code review's fixes (writes/reads lengths, brightness 0, caps before HPD)")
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
                      sleep_on_panel_off=args.sleep_on_panel_off,
                      wake_after_sleep=args.wake_after_sleep, wake_order=args.wake_order,
                      proper_wake=args.proper_wake, valve_wake=args.valve_wake,
                      valve_only=args.valve_only, bridge_start=args.bridge_start,
                      advertise_hbr2=args.advertise_hbr2, panel_probe=args.panel_probe,
                      panel_scaler=args.panel_scaler, panel_dsc=args.panel_dsc,
                      panel_reads=args.panel_reads, panel_dimming=not args.no_panel_dimming,
                      name=args.name, panel_writes=args.panel_writes,
                      brightness_test_levels=args.brightness_test_levels,
                      panel_osc=args.panel_osc, panel_diag=args.panel_diag,
                      brightness_max=args.brightness_max, brightness_raw=args.brightness_raw,
                      panel_tests=args.panel_tests, brightness_min=args.brightness_min,
                      own_edid=args.own_edid, edid_name=args.edid_name,
                      edid_modes=args.edid_modes, edid_colour=args.edid_colour,
                      brightness_measured=args.brightness_measured, edid_peak=args.edid_peak,
                      hbm1=args.hbm1, elvss_offset=args.elvss_offset,
                      hardening=args.hardening, wake_fixes=args.wake_fixes,
                      irc_abl=args.irc_abl)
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
