"""`test brightness-steps`: step through the brightness by eye on a test pattern.

Needs Fix v3.6, E35 (raw panel levels) or E32-E34. Shows colour bars, a grey wedge and colour ramps, and
steps the panel brightness from the slider's bottom to the panel's maximum,
with no black screens in between:

  slider 5% ... slider 100% (= 0x0900, today's top; sent by the driver as usual)
  0x0A00 ... 0x0DBB ... 0x0FFF ... 0x1FFF (E33's test levels; the panel's brightness is 13-bit)
  r03's bytes 99 19 = 0x1919 (last: compare it with 0x0900 and the top)

The screen shows each step's panel level out of 8191, an estimated brightness
(the panel vendor's tuning, not measured on DeckSight) and, on battery, the
whole Deck's power.

  sudo python3 firmware/tools/decksight.py test brightness-steps
  sudo python3 firmware/tools/decksight.py test brightness-steps --auto 4   # step up every 4 s
  sudo python3 firmware/tools/decksight.py test brightness-steps --white     # full white, for a light meter
  sudo python3 firmware/tools/decksight.py test brightness-steps --window    # white box on 25% of the screen
  sudo python3 firmware/tools/decksight.py test brightness-steps --window 5  # a smaller box: 5% of the screen

--white fills the screen with white (255, 255, 255) and keeps the text small at
the top and bottom edges: hold the meter against the middle of the screen, in
the same place for every step, and note its reading at each step.

The colour is the panel's own white: this test draws straight to the screen, so
KDE's Night Light and colour temperature don't apply (turn Night Light off
anyway, so nothing is left over from the desktop).

Keys:
  D-pad up / right (or arrow keys, +): brighter      D-pad down / left (-): dimmer
  X: compare - switch between this step and today's top (0x0900); X again to go back
  Y (E33 only): next panel setting (53h brightness control, 55h current limit) - the
     screen blinks off and on so the panel wakes with it; the brightness step stays.
     Fix v3.3 / E32 always send 53 61.
  B / Esc / Q / power: stop (the driver's brightness is put back)
"""
import argparse
import datetime
import json
import math
import os
import select
import sys
import time

from . import brightness, brightness_power as bp, features, picture_test, refresh as rs  # noqa: F401

ocm_patch = bp.ocm_patch
SW, SH = features.SW, features.SH
SLIDER_PERCENTS = (5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)
LADDER = (0x0A00, 0x0B00, 0x0C00, 0x0D00, ocm_patch.DBV_VENDOR_MAX, 0x0E00, 0x0F00, 0x0FFF,
          0x1200, 0x1400, 0x1600, 0x1800, 0x1C00, ocm_patch.DBV_PANEL_MAX)
LADDER_FINE = (0x0B20, 0x0B40, 0x0B60, 0x0B80, 0x0BA0, 0x0BC0, 0x0BE0)   # raw firmware: where full white breaks up
DBV_FULL = ocm_patch.DBV_PANEL_MAX        # 13-bit brightness (ICNA3512 datasheet, 51h)
TODAY_MAX = 0x0900
# The panel vendor's tuning targets for this driver chip (PANEL-REFERENCE.md section 6): level -> nits
VENDOR_POINTS = ((0x0001, 2.3), (0x01DF, 11.5), (0x0516, 104), (0x0A05, 461), (0x0DBB, 923), (0x0FFF, 1153))
POWER_EVERY = 1.0               # seconds between power readings / screen refreshes
OFF_SECONDS, WAKE_SETTLE = 1.0, 2.5
# 53h WRCTRL (ICNA3512 datasheet): bits 7-6 HBMMODE (0 normal, 1 HBM3, 2 HBM2, 3 HBM1 area),
# 5 BCTL, 3 dimming, 2 DC mode, 0 HBMEN. 55h = ACL (automatic current limit; 00 = off, the
# MIPI DCS "off" value). Each entry: (writes sent after the wake's own 53 61, label). The first
# sends nothing extra: what every wake sends anyway.
B3_AYN = (5, 0xB3, (0x82, 0x00, 0x00, 0x99, 0x99, 0x09, 0x99, 0x00, 0x3E, 0xFE))   # AYN's BC Control 2
# Order (2026-12-18): the zones first, then AYN's registers (they last until a full shutdown, so every
# setting after them carries them), then the older tests.
# The test starts on the first setting (sent at the start; the screen blinks once).
E0 = (0, 0x53, (0xE0,))
ACL_OFF, MCL_OFF = (0, 0x55, (0x00, 0x00)), (0, 0x5D, (0x00, 0x00))   # power-up values: the panel keeps 55h/5Dh
                                                                      # until it powers off, so each setting sends both
def compact(params):
    """Bytes with runs of 3 or more shortened: FF FF FF FF 00 00 -> 'FFx4 00 00'."""
    out, i = [], 0
    while i < len(params):
        j = i
        while j < len(params) and params[j] == params[i]:
            j += 1
        out += [f"{params[i]:02X}x{j - i}"] if j - i >= 3 else [f"{params[i]:02X}"] * (j - i)
        i = j
    return " ".join(out)


def acl(mode, value):
    """55h WRACL (datasheet p.177): P1 = ACL_CMD[9:8] in bits 7-6 + mode in bits 1-0, P2 = ACL_CMD[7:0]."""
    return (0, 0x55, ((value >> 8) << 6 | mode, value & 0xFF))


def mcl(value):
    """5Dh WRMCL (p.189): P1 = MCL[9:8] in bits 1-0, P2 = MCL[7:0]."""
    return (0, 0x5D, (value >> 8, value & 0xFF))


TEMP_DEFAULT = (0, 0x71, (0x00,))   # 71h WRTEMP: power-up 00; the panel keeps it until power-off


# The ACL on-switch hunt (2026-12-18, the user's OK to write undocumented bits): every documented control
# does nothing, and group 5 (BC/ACL) matches Chipone's bench script, which leaves B8 (8 bytes) and BA
# (6 bytes) all zero (BA read 00 x 6 here). Each setting sends B8 and BA whole (zeros where not tested),
# then ACL rate 3, value 1023. No 53h (the list holds 28 bytes): the wake's own (E37 53 61, E38 53 E0).
# Working registers only: lost at the panel's power-off; restore() writes the zeros back.
B8_ZERO, BA_ZERO = (5, 0xB8, (0x00,) * 8), (5, 0xBA, (0x00,) * 6)
ACL_ON = acl(3, 0x3FF)


def bc_switch(b8=(0,) * 8, ba=(0,) * 6, acl_cmd=None):
    return ((5, 0xB8, tuple(b8)), (5, 0xBA, tuple(ba)), acl_cmd or ACL_ON)


def _byte(n, i, value=0xFF):
    return tuple(value if j == i else 0 for j in range(n))


BC_SWITCH_SETTINGS = (
    (bc_switch(), "BASELINE: B8 00, BA 00 (Chipone's), ACL rate 3 1023"),
    (bc_switch(b8=(0xFF,) * 8), "B8 ALL FF, BA 00, ACL on"),
    (bc_switch(ba=(0xFF,) * 6), "BA ALL FF, B8 00, ACL on"),
    *((bc_switch(b8=_byte(8, i)), f"B8 byte {i + 1} FF, ACL on") for i in range(8)),
    *((bc_switch(ba=_byte(6, i)), f"BA byte {i + 1} FF, ACL on") for i in range(6)),
    (bc_switch(), "BASELINE again: B8 00, BA 00, ACL on"))


def _bytes(n, on, value=0xFF):
    return tuple(value if j in on else 0 for j in range(n))


# Round 2 (2026-12-18): no single B8/BA byte did anything, but BA all FF broke into bars even at 0x0900
# in E37's capped 53 61 zone. Halves, pairs and bit patterns of BA, at a low level (the bars should turn
# into a visible jump in light if BA really drives the panel harder).
BA_ROUND2 = (
    (bc_switch(), "BASELINE: B8 00, BA 00, ACL on"),
    (bc_switch(ba=(0xFF,) * 6), "BA ALL FF (bars at 0x0900 and 0x0B00)"),
    (bc_switch(ba=_bytes(6, (0, 1, 2))), "BA bytes 1-3 FF"),
    (bc_switch(ba=_bytes(6, (3, 4, 5))), "BA bytes 4-6 FF"),
    (bc_switch(ba=_bytes(6, (0, 1))), "BA bytes 1-2 FF"),
    (bc_switch(ba=_bytes(6, (2, 3))), "BA bytes 3-4 FF"),
    (bc_switch(ba=_bytes(6, (4, 5))), "BA bytes 5-6 FF"),
    *((bc_switch(ba=(v,) * 6), f"BA all {v:02X}") for v in (0x80, 0x01, 0xF0, 0x0F)),
    (bc_switch(), "BASELINE again"))


# Round 3 (2026-12-18, at 0x05BF ~59 nits): BA bytes 1-2 act only together. FF FF (all FF, bytes 1-3, 1-2) =
# rolling bars even at 59 nits (not the supply); all 01 and all 0F = blue cast; F0, 80, either byte alone =
# nothing. Does it depend on ACL (55h)? If ACL off removes it, BA 1-2 belong to the ACL engine.
BA12 = lambda b1, b2: (b1, b2, 0, 0, 0, 0)
ACL_OFF_CMD = acl(0, 0)
BA_ROUND3 = (
    (bc_switch(), "BASELINE: BA 00, ACL on (rate 3, 1023)"),
    (bc_switch(ba=BA12(0x01, 0x01)), "BA 01 01, ACL on"),
    (bc_switch(ba=BA12(0x01, 0x01), acl_cmd=ACL_OFF_CMD), "BA 01 01, ACL OFF"),
    (bc_switch(ba=BA12(0x0F, 0x0F)), "BA 0F 0F, ACL on"),
    (bc_switch(ba=BA12(0x0F, 0x0F), acl_cmd=ACL_OFF_CMD), "BA 0F 0F, ACL OFF"),
    (bc_switch(ba=BA12(0xFF, 0xFF), acl_cmd=ACL_OFF_CMD), "BA FF FF, ACL OFF (bars with ACL on)"),
    (bc_switch(ba=(0, 0, 1, 1, 1, 1)), "BA bytes 3-6 01, ACL on (is the blue from these?)"),
    (bc_switch(ba=BA12(0x01, 0x00)), "BA 01 00, ACL on"),
    (bc_switch(ba=BA12(0x00, 0x01)), "BA 00 01, ACL on"),
    (bc_switch(ba=BA12(0x01, 0x01), acl_cmd=acl(1, 0x3FF)), "BA 01 01, ACL rate 1 1023"),
    (bc_switch(ba=BA12(0x01, 0x01), acl_cmd=acl(3, 0)), "BA 01 01, ACL rate 3 value 0"),
    (bc_switch(), "BASELINE again"))


# Round 4 (2026-12-18): ACL on/off makes no difference. BA byte 1 bit 0 alone = blue cast, BA 1-2 FF FF =
# bars: a colour/processing function, not the limiter. B8 nothing. Round 5: ACL in the NORMAL area (53 20/21;
# ACL was only ever tried in HBM areas), and Chipone's bench B9 (header 33 10 20 05, then 90 78 5A 3C for
# each of three rates, like 55h's three ACL rates; 0x90 = 56% = BB's last step 0x1200). BA cleared first.
B9_BENCH = (5, 0xB9, (0x33, 0x10, 0x20, 0x05) + (0x90, 0x78, 0x5A, 0x3C) * 3)   # Chipone GVO G1700 bench script


def wr53(value):
    return (0, 0x53, (value,))


ROUND5 = (
    ((BA_ZERO, wr53(0x20), ACL_OFF_CMD), "53 20 NORMAL area, ACL off"),
    ((BA_ZERO, wr53(0x20), ACL_ON), "53 20 NORMAL area, ACL rate 3 1023"),
    ((BA_ZERO, wr53(0x20), acl(3, 0)), "53 20 NORMAL area, ACL rate 3 0"),
    ((BA_ZERO, wr53(0x21), ACL_OFF_CMD), "53 21 NORMAL area HBM on, ACL off"),
    ((BA_ZERO, wr53(0x21), ACL_ON), "53 21 NORMAL area HBM on, ACL rate 3 1023"),
    ((BA_ZERO, wr53(0xE0), ACL_OFF_CMD), "53 E0 HBM1 area, ACL off"),
    ((BA_ZERO, wr53(0xE0), ACL_ON), "53 E0 HBM1 area, ACL rate 3 1023"),
    # this panel's B9 reads exactly Chipone's (2026-12-18), so writing it would change nothing: the other
    # two ACL rates in the normal area instead
    ((BA_ZERO, wr53(0x20), acl(1, 0x3FF)), "53 20 NORMAL area, ACL rate 1 1023"),
    ((BA_ZERO, wr53(0x20), acl(2, 0x3FF)), "53 20 NORMAL area, ACL rate 2 1023"),
    ((BA_ZERO, wr53(0xE0), ACL_OFF_CMD), "53 E0 HBM1 area, ACL off again"))


# Round 5 (2026-12-18): ACL does nothing in any area at any rate (53 20: 65 nits off, 68-71 on; 53 21:
# 69/74; 53 E0: 410/410). Round 6: the panel's image-enhancement switch, 57h WRIE (datasheet p.181:
# bit 7 colour, 4 paper mode, 3 HDR, 2 sunlight readable, 1 sharpness, 0 contrast), never sent by r04
# or AYN. Group 14 holds its settings: AYN's dtsi writes and names them at every start (B5 "HDR
# Control" 61, B6 "HDR Dimming Control" 01, B7 "SLR Control"); Chipone's HDR script writes the same
# (B6 00), then 5:B3 with the bytes AYN calls BC Control 2, then 57 08 "HDR ON". HDR reaches into
# brightness control there (5:B3, and group 7 has an "HDR" PWM mode). Every test sends 53 E0.
def ie(value):
    return (0, 0x57, (value,))


IE_OFF = ie(0x00)                  # 57h power-up value; the panel keeps it until power-off
HDR_CONTROL = (14, 0xB5, (0x61,))
SLR_AYN = (14, 0xB7, (0x61,) + (0x20,) * 15)
BC2_AYN = (5, 0xB3, (0x82, 0x00, 0x00, 0x99, 0x99, 0x09, 0x99, 0x00, 0x3E, 0xFE))
BC2_BENCH = (5, 0xB3, (0x82, 0x00, 0x00, 0x00, 0x00, 0x09, 0x99, 0x00, 0x37, 0xF7))   # = this panel's


def hdr_dimming(value):
    return (14, 0xB6, (value,))


# Round 6, first try (2026-12-18): baseline 420; 57 08 alone (the panel's own group 14) = the OLED went
# dark and the mirrored external display with it (the link, not just the panel); B's restore (57 00)
# brought it back. So every HDR test below sends its own group 14 values, and HDR-off checkpoints
# sit between them, so the counter comes back. A dark test: type 0, Enter, then Y.
ROUND6 = (
    ((E0, IE_OFF), "53 E0, 57 00: enhancement off (baseline)"),
    ((E0, HDR_CONTROL, hdr_dimming(0x00), ie(0x08)), "57 08 HDR ON + 14:B5 61 B6 00 (Chipone)"),
    ((E0, HDR_CONTROL, hdr_dimming(0x01), IE_OFF), "14:B5 61 B6 01 (AYN), HDR OFF (checkpoint)"),
    ((E0, HDR_CONTROL, hdr_dimming(0x01), ie(0x08)), "57 08 HDR ON + 14:B5 61 B6 01 (AYN)"),
    ((E0, HDR_CONTROL, hdr_dimming(0x01), ie(0x08), ACL_ON), "HDR ON (AYN) + ACL rate 3 1023"),
    # 53 E0 + B5 + B6 + B3 + 57 is 29 bytes (28 fit): B6 stays as the panel has it
    ((E0, HDR_CONTROL, BC2_AYN, ie(0x08)), "57 08 HDR ON + B5 61 + 5:B3 BC CONTROL 2"),
    ((E0, BC2_BENCH, IE_OFF), "53 E0, 57 00, 5:B3 bench (checkpoint)"),
    ((E0, SLR_AYN, ie(0x04)), "57 04 SUNLIGHT READABLE + 14:B7 (AYN)"),
    ((E0, BC2_BENCH, IE_OFF), "53 E0, 57 00, 5:B3 bench: baseline again"))


# Round 6 (2026-12-18, full white 0x0B00): baseline 410-430. HDR ON (57 08) with 5:B3 bench = dark
# every time (with or without 14:B5/B6, with ACL). HDR ON + 14:B5 61 + 5:B3 BC Control 2 (82 00 00 99 99
# 09 99 00 3E FE) LIT: 340. So HDR mode needs B3's HDR bytes, as Chipone's script sends them. 14:B5/B6
# with HDR off: 420; sunlight readable (57 04 + 14:B7): 420. Round 7: is HDR's -20% the panel holding
# full white down (a content limit), or everything dimmer? BC Control 2 alone separates it, and the
# same round on a small window (--window 10) compares. B6 "HDR Dimming Control" 00 (Chipone) / 01 (AYN).
ROUND7 = (
    ((E0, BC2_BENCH, IE_OFF), "53 E0, 57 00, 5:B3 bench (baseline)"),
    ((E0, BC2_AYN, IE_OFF), "5:B3 BC CONTROL 2, HDR OFF"),
    ((E0, HDR_CONTROL, BC2_AYN, ie(0x08)), "HDR ON + B5 61 + BC CONTROL 2 (round 6: 340)"),
    ((E0, hdr_dimming(0x00), BC2_AYN, ie(0x08)), "HDR ON + B6 00 (Chipone) + BC CONTROL 2"),
    ((E0, hdr_dimming(0x01), BC2_AYN, ie(0x08)), "HDR ON + B6 01 (AYN) + BC CONTROL 2"),
    ((E0, BC2_BENCH, IE_OFF), "53 E0, 57 00, 5:B3 bench: baseline again"))


# Round 8 (2026-12-18): the read-back can't show 55h (asleep reads see power-up values: 52h read 0 with
# a brightness set, 2026-12-16), so the picture has to. ACL (rate 3, 1023) and MCL 64 in every test, plus
# one change to a group 5 register never touched before, any of which may hold the limiter's switch or
# table: B6 (bench 0F FF + 00 x 18, the shape of B5's band table, unfilled), CE (bench E8 00 00 F8 0E),
# B2 (bench 24 20 05 0F FF FF), B3's first byte (82; "FPS_EN" = fingerprint). Only the first 10 bytes of
# B6 (13 + 14 = 27 of 28). The last two tests put the bench values back. Any drop on full white = alive.
LIMITS_ON = (E0, ACL_ON, mcl(0x40))
B6_BENCH10 = (5, 0xB6, (0x0F, 0xFF) + (0,) * 8)
B2_BENCH = (5, 0xB2, (0x24, 0x20, 0x05, 0x0F, 0xFF, 0xFF))
CE_BENCH = (5, 0xCE, (0xE8, 0x00, 0x00, 0xF8, 0x0E))


def bc3(first):
    return (5, 0xB3, (first,) + BC2_BENCH[2][1:])


ROUND8 = (
    ((E0, ACL_OFF, MCL_OFF), "53 E0, ACL + MCL off (baseline)"),
    (LIMITS_ON, "ACL rate 3 1023 + MCL 64 (control)"),
    ((*LIMITS_ON, (5, 0xB6, (0x0F, 0xFF, 0x0D, 0xBB, 0x0A, 0x05, 0x05, 0x16, 0x01, 0xDF))),
     "ACL+MCL + 5:B6 = B5's band table"),
    ((*LIMITS_ON, (5, 0xB6, (0x0F, 0xFF) * 5)), "ACL+MCL + 5:B6 = 0FFF x 5"),
    ((*LIMITS_ON, (5, 0xB6, (0x08, 0x00) * 5)), "ACL+MCL + 5:B6 = 0800 x 5"),
    ((*LIMITS_ON, (5, 0xCE, (0xE9, 0x00, 0x00, 0xF8, 0x0E))), "ACL+MCL + 5:CE E8 -> E9"),
    ((*LIMITS_ON, (5, 0xCE, (0xF8, 0x00, 0x00, 0xF8, 0x0E))), "ACL+MCL + 5:CE E8 -> F8"),
    ((*LIMITS_ON, (5, 0xCE, (0xE8, 0xFF, 0xFF, 0xF8, 0x0E))), "ACL+MCL + 5:CE bytes 2-3 FF"),
    ((*LIMITS_ON, (5, 0xB2, (0x25, 0x20, 0x05, 0x0F, 0xFF, 0xFF))), "ACL+MCL + 5:B2 24 -> 25"),
    ((*LIMITS_ON, (5, 0xB2, (0xA4, 0x20, 0x05, 0x0F, 0xFF, 0xFF))), "ACL+MCL + 5:B2 24 -> A4"),
    ((*LIMITS_ON, (5, 0xB2, (0x24, 0x20, 0x05, 0x08, 0x00, 0xFF))), "ACL+MCL + 5:B2 0FFF -> 0800"),
    ((*LIMITS_ON, bc3(0x83)), "ACL+MCL + 5:B3 82 -> 83"),
    ((*LIMITS_ON, bc3(0x8A)), "ACL+MCL + 5:B3 82 -> 8A"),
    # 53h combinations never tried with the limiter on (HBM_MODE bits 7-6, BCTL 5, BC_DIM_EN 3, DC 2, HBM_EN 0)
    ((wr53(0xA0), ACL_ON, mcl(0x40)), "53 A0 HBM2 area + ACL+MCL"),
    ((wr53(0xE1), ACL_ON, mcl(0x40)), "53 E1 HBM1 area, HBM_EN + ACL+MCL"),
    ((wr53(0xE8), ACL_ON, mcl(0x40)), "53 E8 HBM1 area, dimming on + ACL+MCL"),
    ((wr53(0xE9), ACL_ON, mcl(0x40)), "53 E9 HBM1, dimming, HBM_EN + ACL+MCL"),
    ((wr53(0xE4), ACL_ON, mcl(0x40)), "53 E4 HBM1 area, DC mode + ACL+MCL"),
    ((E0, B6_BENCH10, B2_BENCH), "bench B6 + B2 back (baseline again)"),
    ((E0, CE_BENCH, BC2_BENCH), "bench CE + B3 back (baseline again)"))


# Round 8 (2026-12-18, full white, levels moved during tests): everything 440-520 at 0x0BA0-0x0BC0
# (noise; untested combos 53 A0/E1/E8/E4 the same), EXCEPT 5:CE E9 00 00 F8 0E and 5:CE E8 FF FF F8 0E
# (both with ACL rate 3 1023 + MCL 64): full white at 0x1FFF read 250 / 260 with no bars, where every
# other setting bars above ~0x0BC0 (~470). Round 9: is that a content limit (a small window stays bright)
# or a global cap, and does it need ACL / MCL? Run once full white, once --window 10, at 0x0FFF.
CE_E9 = (5, 0xCE, (0xE9, 0x00, 0x00, 0xF8, 0x0E))
CE_FFFF = (5, 0xCE, (0xE8, 0xFF, 0xFF, 0xF8, 0x0E))
ROUND9 = (
    ((*LIMITS_ON, CE_E9), "CE E9 + ACL + MCL (round 8: 250 at 0x1FFF)"),
    ((*LIMITS_ON, CE_FFFF), "CE bytes 2-3 FF + ACL + MCL (260)"),
    ((E0, ACL_OFF, MCL_OFF, CE_E9), "CE E9 alone (ACL, MCL off)"),
    ((E0, ACL_OFF, MCL_OFF, CE_FFFF), "CE bytes 2-3 FF alone"),
    ((E0, ACL_ON, MCL_OFF, CE_E9), "CE E9 + ACL only"),
    ((E0, ACL_OFF, mcl(0x40), CE_E9), "CE E9 + MCL only"),
    ((E0, ACL_OFF, MCL_OFF, CE_BENCH), "baseline: CE bench, ACL MCL off (may bar)"))


# Round 9 (2026-12-18): CE E9 / bytes 2-3 FF froze brightness at ~250 (DBV ignored): not a limiter.
# Round 10 (the user's design): BCTL, BC_DIM_EN and HBM_EN all on (bits 5, 3, 0 = 0x29), HBM_MODE (bits
# 7-6) through its four areas: 29 normal, 69 HBM3 (r04's own value), A9 HBM2, E9 HBM1. ACL/MCL off, CE bench.
ROUND10 = tuple(((wr53(v), ACL_OFF, MCL_OFF, CE_BENCH), f"53 {v:02X}: BCTL+DIM+HBM_EN, {area} area")
                for v, area in ((0x29, "NORMAL"), (0x69, "HBM3"), (0xA9, "HBM2"), (0xE9, "HBM1")))


# Round 10 (2026-12-18): full white 63 / 310 / 490 (0x0BC0) / 480 (0x0BA0); 33% window 64 / 330 / 730 /
# 1000 at 0x1FFF, no bars. Each HBM_MODE = a ceiling, the same for any content. Round 11 (the user's
# design): HBM2 (A9) and HBM1 (E9), each with ACL rates 1, 2, 3 at ACL_CMD 1023. MCL off, CE bench.
ROUND11 = tuple(((wr53(v), acl(rate, 0x3FF), MCL_OFF, CE_BENCH), f"53 {v:02X} {area} + ACL RATE {rate}, 1023")
                for v, area in ((0xA9, "HBM2"), (0xE9, "HBM1")) for rate in (1, 2, 3))


# Round 11 (2026-12-18): ACL rates 1-3 changed nothing (HBM2 420/490/490, HBM1 460/470/490). Round 12
# (the user: "we're giving MCL values it can't understand"): 5Dh may be live but fed wrong. Two ideas:
# (a) the HDR precedent: 57 08 did nothing useful until 5:B3 held AYN's BC Control 2 bytes, so MCL may
# need them too (never tried); (b) other encodings: P1 bit 7 as an enable (like 51h's ELVSS byte), the
# value in bits 7-6 (like 55h), left-justified, all ones, one parameter. MCL squashes the top grays
# (datasheet p.189 curve), so a live MCL shows as dimmer FULL WHITE. Every test sends its own B3.
MCL_B = lambda *p: (0, 0x5D, tuple(p))
ROUND12 = (
    ((E0, BC2_BENCH, ACL_OFF, MCL_OFF), "B3 bench, MCL off (baseline)"),
    ((E0, BC2_AYN, ACL_OFF, MCL_OFF), "B3 BC CONTROL 2, MCL off"),
    ((E0, BC2_AYN, ACL_OFF, mcl(64)), "B3 BC CONTROL 2 + MCL 64 (5D 00 40)"),
    ((E0, BC2_AYN, ACL_OFF, mcl(512)), "B3 BC CONTROL 2 + MCL 512 (5D 02 00)"),
    ((E0, BC2_AYN, ACL_OFF, mcl(1023)), "B3 BC CONTROL 2 + MCL 1023 (5D 03 FF)"),
    ((E0, BC2_AYN, ACL_ON, mcl(64)), "B3 BC CONTROL 2 + MCL 64 + ACL 3 1023"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_B(0x80, 0x40)), "MCL 5D 80 40 (P1 bit 7 = enable?)"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_B(0xC0, 0x40)), "MCL 5D C0 40 (bits 7-6, like 55h)"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_B(0x10, 0x00)), "MCL 5D 10 00 (64 left-justified)"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_B(0xFF, 0xFF)), "MCL 5D FF FF (every bit)"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_B(0x40,)), "MCL 5D 40 (one parameter)"),
    ((E0, BC2_AYN, ACL_OFF, MCL_B(0x80, 0x40)), "B3 BC CONTROL 2 + MCL 5D 80 40"),
    ((E0, BC2_BENCH, ACL_OFF, MCL_OFF), "B3 bench, MCL off (baseline again)"))


CURRENT_ROUND = ROUND12            # the settings the on-screen counter counts ("TEST 3 OF 12")
WRCTRL_SETTINGS = (*ROUND12, *ROUND11, *ROUND10, *ROUND9, *ROUND8, *ROUND7, *ROUND6, *ROUND5, *BA_ROUND3, *BA_ROUND2, *BC_SWITCH_SETTINGS,
                   ((E0, ACL_OFF, MCL_OFF, TEMP_DEFAULT), "53 E0 HBM1 area, HBM off: AYN / Linux"),
                   # 2026-12-18: group 5 BB ("DBV compensation", bench 1FFF 1FFF 1E00 .. 1200, 100% -> 56%) is
                   # programmed on this panel, but ACL/MCL do nothing. Is BB a temperature derating? 71h WRTEMP
                   # (datasheet p.207) = "temperature data from host", one byte, units not given (default 00).
                   # Full white dimming in steps here = BB is temperature, not content.
                   *(((E0, ACL_OFF, MCL_OFF, (0, 0x71, (t,))), f"53 E0 + 71 {t:02X} temperature {t}" + (f" (or {t - 256} signed)" if t > 0x7F else ""))
                     for t in (0x19, 0x32, 0x46, 0x5A, 0x7F, 0x80, 0xD8, 0xFF)),
                   # 2026-12-18: ACL and MCL did nothing from 256 up (below). Their scales aren't documented
                   # (MCL = "max current limit", 0 at power-up = presumably off), so try the low end: if a
                   # value dims FULL WHITE at 0x0B80, check a 10% window at 0x0FFF with it. Bright small
                   # windows + dimmer full white = the panel limiting by content (what we want).
                   *(((E0, ACL_OFF, mcl(v)), f"53 E0 + 5D {v >> 8:02X} {v & 0xFF:02X} MCL {v}")
                     for v in (1, 16, 64, 128, 192)),
                   *(((E0, acl(m, v), MCL_OFF), f"53 E0 + 55 {acl(m, v)[2][0]:02X} {v & 0xFF:02X} ACL rate {m}, value {v}")
                     for m, v in ((1, 0), (2, 0), (3, 0), (3, 16), (3, 64), (3, 128))),
                   # 53h bit 0 (HBM_EN) on: in case ACL/MCL only act with it
                   ((((0, 0x53, (0xE1,)), acl(3, 0x3FF), MCL_OFF)), "53 E1 + 55 C3 FF ACL rate 3, value 1023"),
                   ((((0, 0x53, (0xE1,)), ACL_OFF, mcl(64))), "53 E1 + 5D 00 40 MCL 64"),
                   # AYN's pvgl-7v9 (group 2 B8: VGL -7.9 V instead of this panel's OTP -7.0 V), which AYN sends
                   # at every brightness level from 300 up. Lasts until a full shutdown: every later setting has it.
                   ((E0, (2, 0xB8, (0x00, 0x00, 0x00) + (0x92, 0x31) * 5)),
                    "53 E0 + AYN VGL 7.9 V (lasts until a full shutdown)"),
                   # Full white with 53 E0 breaks up into scrolling bars from 0x0BC0 (2026-12-18), with every
                   # ACL/MCL value below. 51h's 5th parameter is an ELVSS offset (datasheet p.169: bit 7 enable,
                   # bit 6 sign, bits 5-0 value); r03 sent 51 99 19 99 19 C4. The bridge's own brightness writes
                   # are 51 hi lo (3 bytes), so the offset should stay until the next wake, whose init sends
                   # 51 09 00 00 00 00 (offset off) before these writes. Does an offset move the edge?
                   *(((E0, (0, 0x51, (0x09, 0x00, 0x00, 0x00, v))),
                      f"53 E0 + 51 .. {v:02X} ELVSS offset {v & 0x3F}, sign bit {v >> 6 & 1}"
                      + ("  (r03)" if v == 0xC4 else ""))
                     for v in (0xC4, 0x84, 0xC8, 0x88)),
                   # Full white from 0x0C00 with 53 E0 shows scrolling bars (2026-12-18: too much current?).
                   # 55h ACL takes 2 parameters (datasheet p.177): P1 = ACL_CMD[9:8] in bits 7-6 + mode in
                   # bits 1-0 (0 off, 1-3 rates), P2 = ACL_CMD[7:0], a 10-bit value from the host. 5Dh MCL
                   # (max current limit, p.189): 10 bits, MCL[9:8] then MCL[7:0]; 0 at power-up. Scales not
                   # given: a few values each. (The first try sent 55 with only the mode byte: ACL_CMD stayed 0.)
                   *(((E0, (0, 0x55, (0x03 | (v >> 8) << 6, v & 0xFF)), MCL_OFF),
                      f"53 E0 + 55 {0x03 | (v >> 8) << 6:02X} {v & 0xFF:02X} ACL rate 3, value {v}")
                     for v in (0x3FF, 0x200, 0x100)),
                   *(((E0, ACL_OFF, (0, 0x5D, (v >> 8, v & 0xFF))),
                      f"53 E0 + 5D {v >> 8:02X} {v & 0xFF:02X} MCL {v}")
                     for v in (0x3FF, 0x200, 0x100)),
                   ((), "53 61 Fix v3.6: HBM3 area, HBM on"),
                   (((0, 0x53, (0xA1,)),), "53 A1 HBM2 area, HBM on"),
                   (((0, 0x53, (0xE1,)),), "53 E1 HBM1 area, HBM on"),
                   # AYN's Odin 2 Portal writes these before its 53 E0 (2026-12-18: the brightness cap)
                   ((B3_AYN,), "AYN BC Control 2 (53 61)"),
                   ((B3_AYN, (0, 0x53, (0xE0,))), "AYN BC Control 2 + 53 E0"),
                   (((7, 0xE5, (0x01,) + (0x85, 0x17) * 8), (0, 0x53, (0xE0,))), "AYN PWM HBM area + 53 E0"),
                   (((0, 0x53, (0x60,)),), "53 60 HBM3 area, HBM off"),
                   (((0, 0x53, (0x21,)),), "53 21 normal area, HBM on"),
                   (((0, 0x53, (0x20,)),), "53 20 normal area, HBM off"),
                   (((0, 0x53, (0x2C,)),), "53 2C r01 BIOS: dimming + DC, HBM off"),
                   (((0, 0x55, (0x00,)),), "55 00 ACL off (53 61)"),
                   (((0, 0x53, (0xE0,)), (0, 0x55, (0x00,))), "53 E0 + 55 00 ACL off"))

KEYS = {103: "up", 544: "up", 106: "up", 547: "up", 13: "up", 78: "up",          # up/right, = and keypad +
        108: "down", 545: "down", 105: "down", 546: "down", 12: "down", 74: "down",
        307: "compare", 45: "compare", 308: "wrctrl", 21: "wrctrl",
        305: "quit", 1: "quit", 16: "quit", 116: "quit",
        # a reading typed on a keyboard: digits (top row and keypad), Backspace, Enter saves it
        **{code: f"d{(i + 1) % 10}" for i, code in enumerate(range(2, 12))},
        **{code: f"d{n}" for code, n in ((82, 0), (79, 1), (80, 2), (81, 3), (75, 4), (76, 5), (77, 6),
                                         (71, 7), (72, 8), (73, 9))},
        14: "back", 28: "enter", 96: "enter", 304: "enter"}      # 304 = the gamepad's A
HAT = {(rs.ABS_HAT0Y, -1): "up", (rs.ABS_HAT0X, 1): "up", (rs.ABS_HAT0Y, 1): "down", (rs.ABS_HAT0X, -1): "down"}
STDIN_KEYS = {"+": "up", "": "up", "-": "down", "x": "compare", "y": "wrctrl", "q": "quit"}


def estimated_nits(level):
    """Log interpolation between the vendor's tuning points; None outside 1-4095."""
    for (a, na), (b, nb) in zip(VENDOR_POINTS, VENDOR_POINTS[1:]):
        if a <= level <= b:
            return math.exp(math.log(na) + (math.log(nb) - math.log(na)) * (level - a) / (b - a))
    return None


def test_entry(level):
    """The first table entry of a test level (to reach it through DPCD 0x320)."""
    for entry, value, _ in ocm_patch.TEST_LEVELS:
        if value == level:
            return entry
    raise KeyError(f"{level:#06x} isn't one of E32's test levels")


def make_steps(maximum):
    """[{label, kind, value, level}] bottom to top. kind 'slider': value = sysfs
    brightness (the driver sends it); kind 'test': value = DPCD 0x320 millinits."""
    table = ocm_patch.brightness_table()
    steps = []
    for percent in SLIDER_PERCENTS:
        value = max(1, round(percent / 100 * maximum))
        level = table[min(value, ocm_patch.MAX_NITS * 1000) >> 9]   # sysfs value = millinits (driver, measured)
        label = f"slider {percent}%" + ("  (today's top)" if percent == 100 else "")
        steps.append({"label": label, "kind": "slider", "value": value, "level": level})
    ladder = sorted(set(LADDER) | (set(LADDER_FINE) if bp.raw else set()))
    entries = {level: entry for entry, level, _ in ocm_patch.TEST_LEVELS}
    for level in ladder:
        name = {ocm_patch.DBV_VENDOR_MAX: "  (vendor normal maximum)", 0x0FFF: "  (r01/r02)",
                ocm_patch.DBV_PANEL_MAX: "  (panel maximum)"}.get(level, "")
        steps.append({"label": f"{level:#06x}{name}", "kind": "test",
                      "value": bp.level_value(entries.get(level, 0) if bp.raw else test_entry(level), level),
                      "level": level})
    steps.append({"label": "r03 bytes 99 19 (= 0x1919)", "kind": "test",
                  "value": bp.level_value(test_entry(ocm_patch.R03_LEVEL), ocm_patch.R03_LEVEL),
                  "level": ocm_patch.R03_LEVEL})
    return steps


def describe_level(level):
    if level > DBV_FULL:
        level &= DBV_FULL                      # the top three bits of the high byte are ignored
    nits = estimated_nits(level)
    return (f"PANEL LEVEL {level:#06x} = {level} OF {DBV_FULL} ({level / DBV_FULL * 100:.0f}%)"
            + (f"   ~{nits:.0f} NITS (ESTIMATE)" if nits else ""))


def pattern_items():
    items = []
    bars = ((255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
            (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0))
    w = SW // len(bars)
    for i, rgb in enumerate(bars):
        items.append(("rect", i * w, 150, w, 260, rgb))
    steps = 16
    w = SW // steps
    for i in range(steps):
        v = round(i * 255 / (steps - 1))
        items.append(("rect", i * w, 420, w, 120, (v, v, v)))
    for y, end in ((550, (255, 255, 255)), (650, (255, 0, 0)), (730, (0, 255, 0)), (810, (0, 0, 255))):
        h = 90 if y == 550 else 70
        items += [("rect", x, y, rw, h, rgb) for x, rw, rgb in picture_test.ramp_runs(SW, (0, 0, 0), end)]
    patches = (255, 192, 128, 64, 32, 16, 8, 4)
    w = SW // len(patches)
    for i, v in enumerate(patches):
        items.append(("rect", i * w, 890, w - 6, 110, (v, v, v)))
    return items


def scene(step, index, total, comparing, watts, pattern, white=False, wrctrl=None, window=False, entry=None,
          counter=None):
    """entry: the reading line (typing, or the one saved for this step). counter: 'TEST 3 OF 12',
    bottom left."""
    if comparing:
        top = f"COMPARING WITH TODAY'S TOP 0x0900   X = BACK TO STEP {index}"
        level = TODAY_MAX
    else:
        top = f"STEP {index} OF {total}: {step['label'].upper()}"
        level = step["level"]
    power = f"DECK {watts:.1f} W" if watts is not None else "NO POWER READING (CHARGER IN)"
    if window:                    # a centred white box over `window` % of the screen (same shape as the screen)
        grey = (110, 110, 110)
        side = math.sqrt(window / 100)
        w, h = round(SW * side), round(SH * side)
        return {"background": (0, 0, 0),
                "items": [("rect", (SW - w) // 2, (SH - h) // 2, w, h, (255, 255, 255)),
                          ("text", top, 3, grey, 30, 12),
                          ("text", f"{describe_level(level)}   {power}", 2, grey, 30, 50),
                          *([("text", wrctrl, 2, grey, 30, 75)] if wrctrl else []),
                          ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   Y 53H   B STOP",
                           2, grey, 30, SH - 30),
                          *([("text", counter, 4, (255, 210, 80), 30, SH - 80)] if counter else []),
                          *([("text", entry, 3, (255, 210, 80), 30, 110)] if entry else [])]}
    if white:
        grey = (110, 110, 110)
        return {"background": (255, 255, 255),
                "items": [("text", top, 3, grey, 30, 12),
                          ("text", f"{describe_level(level)}   {power}", 2, grey, 30, 50),
                          *([("text", wrctrl, 2, grey, 30, 75)] if wrctrl else []),
                          ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   Y 53H (E33)   B STOP",
                           2, grey, 30, SH - 30),
                          *([("text", counter, 4, (40, 40, 40), 30, SH - 80)] if counter else []),
                          *([("text", entry, 3, (40, 40, 40), 30, 110)] if entry else [])]}
    return {"background": (0, 0, 0),
            "items": [("text", top, 4, (255, 255, 255), 30, 18),
                      ("text", f"{describe_level(level)}   {power}", 3, (255, 210, 80), 30, 70),
                      *([("text", wrctrl, 3, (120, 220, 255), 30, 112)] if wrctrl else []),
                      *pattern,
                      ("text", "UP/RIGHT BRIGHTER   DOWN/LEFT DIMMER   X COMPARE WITH 0x0900   B STOP",
                       3, (255, 210, 80), 30, SH - 55),
                      *([("text", counter, 4, (120, 220, 255), 30, SH - 105)] if counter else []),
                      *([("text", entry, 3, (120, 220, 255), 30, 150)] if entry else [])]}


def read_keys(mc, inputs, ready):
    out = []
    for fd in ready:
        if fd == sys.stdin.fileno():
            out.append(STDIN_KEYS.get(sys.stdin.readline().strip().lower()))
            continue
        if fd not in inputs.fds:
            continue
        data = mc.read_events(inputs.fds, fd)
        for off in range(0, len(data) - mc.EVENT.size + 1, mc.EVENT.size):
            _, _, typ, code, val = mc.EVENT.unpack_from(data, off)
            if typ == rs.EV_KEY and val == 1:
                out.append(KEYS.get(code))
            elif typ == rs.EV_ABS:
                out.append(HAT.get((code, val)))
    return [k for k in out if k]


class Stepper:
    def __init__(self, backlight, levels):
        self.backlight, self.levels = backlight, levels

    def apply(self, step):
        if step["kind"] == "slider":
            v = step["value"]               # the driver only writes on a change: nudge it first
            self.backlight.set(v - 1 if v > 1 else v + 1)
            time.sleep(0.05)
            self.backlight.set(v)
        else:
            self.levels.send(step["value"])

    def apply_today_max(self):
        self.levels.send(bp.level_value(test_entry(TODAY_MAX), TODAY_MAX))


class Wrctrl:
    """E33: the 53h value every wake sends after its own 53 61 (panel writes, host list)."""

    def __init__(self, writer, display, mc):
        self.writer, self.display, self.mc = writer, display, mc
        self.index, self.sent = 0, None

    def short(self):
        """What the wake sends, e.g. '53 61' or '53 E0 55 00' (the wake's own 53 61 comes first)."""
        writes = WRCTRL_SETTINGS[self.index][0]
        return f"#{self.index} " + (" ".join(f"{c:02X} " + " ".join(f"{b:02X}" for b in p) if g == 0
                                             else f"{g}:{c:02X} {compact(p)}" for g, c, p in writes)
                                    if writes else "53 61")

    def counter(self):
        """'TEST 3 OF 12' through the newest round (the top of the list), then the older tests."""
        if self.index < len(CURRENT_ROUND):
            return f"TEST {self.index + 1} OF {len(CURRENT_ROUND)}"
        return f"OLDER TEST {self.index + 1 - len(CURRENT_ROUND)} OF {len(WRCTRL_SETTINGS) - len(CURRENT_ROUND)}  (B STOPS)"

    def label(self):
        note = "" if self.sent is not False else "  NOT SENT"
        return WRCTRL_SETTINGS[self.index][1].upper() + note

    def select(self, index):
        from . import panel_write
        self.index = index % len(WRCTRL_SETTINGS)
        before = panel_write.sent_count(self.writer)
        panel_write.send_list(self.writer, list(WRCTRL_SETTINGS[self.index][0]))
        self.blink()
        self.sent = None if not WRCTRL_SETTINGS[self.index][0] else (panel_write.sent_count(self.writer) - before) % 256 > 0

    def restore(self):
        """Plain 53 61 again (nothing extra at later wakes)."""
        from . import panel_write
        panel_write.send_list(self.writer, [B8_ZERO, BA_ZERO, ACL_OFF])   # group 5 B8/BA back to Chipone's zeros
        self.blink()
        panel_write.send_list(self.writer, [ACL_OFF, MCL_OFF, TEMP_DEFAULT, IE_OFF])   # ACL, MCL, 71h, 57h back to 0
        self.blink()
        panel_write.send_list(self.writer, [BC2_BENCH])   # group 5 B3 back to this panel's own
        self.blink()
        panel_write.send_list(self.writer, [])

    def blink(self):
        """Screen off and on: the panel sleeps and wakes, sending the selection."""
        import ctypes
        d, mc = self.display, self.mc
        mc.drm.drmModeSetCrtc(d.fd, d.crtc, 0, 0, 0, None, 0, None)
        time.sleep(OFF_SECONDS)
        mode = mc.make_mode(60)
        if mc.drm.drmModeSetCrtc(d.fd, d.crtc, d.screen.bufs[d.screen.front]["fb"], 0, 0,
                                 ctypes.byref(ctypes.c_uint32(d.conn_id)), 1, ctypes.byref(mode)):
            raise OSError(ctypes.get_errno(), "the kernel refused 60 Hz")
        time.sleep(WAKE_SETTLE)


def run(a, mc, display, inputs, stepper, steps, log, writer=None):
    wr = Wrctrl(writer, display, mc) if writer else None
    try:
        if wr and WRCTRL_SETTINGS[0][0]:
            wr.select(getattr(a, "setting", 0) or 0)   # the first setting, or --setting N
        _run(a, mc, display, inputs, stepper, steps, log, wr)
    finally:
        if wr:
            try:
                wr.restore()                  # plain 53 61 again: nothing else selected at later wakes
            except OSError as error:
                print(f"couldn't put 53 61 back ({error}): turn the screen off and on")


def _run(a, mc, display, inputs, stepper, steps, log, wr):
    pattern = [] if a.white or a.window else pattern_items()
    readings = {}

    def label():
        return ("compare 0x0900" if comparing else steps[index]["label"]) + (
            f" @{wr.short()}" if wr else "")

    def entry_line():
        if typing is not None:
            return f"READING: {typing} NITS   ENTER SAVES   BACKSPACE   ESC CANCELS"
        if label() in readings:
            return f"READING SAVED: {readings[label()]} NITS   TYPE AGAIN TO CHANGE"
        return "TYPE THE METER READING, THEN ENTER"

    def show():
        display.show(scene(steps[index], index + 1, len(steps), comparing, watts, pattern, a.white and not a.window,
                           wr.label() if wr else None, a.window, entry_line(), wr.counter() if wr else None))
    index, comparing, typing = 0, False, None
    if a.start is not None:
        index = min(range(len(steps)), key=lambda i: abs(steps[i]["level"] - a.start))
    stepper.apply(steps[index])
    shown = last_auto = time.time()
    watts = bp.battery_watts()
    show()
    log.append({"t": time.time(), "step": label(), "level": steps[index]["level"], "watts": watts})
    inputs.flush()
    while True:
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        ready, _, _ = select.select(inputs.watch(), [], [], 0.1)
        keys = read_keys(mc, inputs, ready)
        if a.auto and not comparing and index < len(steps) - 1 and time.time() - last_auto >= a.auto:
            keys.append("up")
        changed = False
        for key in keys:
            if key.startswith("d") and len(key) == 2:                  # a digit: start or continue a reading
                typing = ((typing or "") + key[1])[:5]
                changed = True
                continue
            if typing is not None and key in ("back", "enter", "quit"):
                if key == "back":
                    typing = typing[:-1]
                elif key == "enter" and typing:
                    readings[label()] = int(typing)
                    log.append({"t": time.time(), "step": label(), "level": TODAY_MAX if comparing
                                else steps[index]["level"], "watts": watts, "reading": int(typing)})
                    print(f"  {label()}: reading {int(typing)} nits", flush=True)
                    typing = None
                else:
                    typing = None                                     # Esc / B: cancel the reading, don't stop
                changed = True
                continue
            if key in ("back", "enter"):
                continue
            if key == "quit":
                raise rs.Quit()
            if key == "wrctrl" and wr:
                display.show(scene(steps[index], index + 1, len(steps), comparing, watts, pattern, a.white and not a.window,
                                   "CHANGING 53...", a.window))
                wr.select(wr.index + 1)
                stepper.apply_today_max() if comparing else stepper.apply(steps[index])   # re-send the level
                changed = True
            elif key == "compare":
                comparing = not comparing
                stepper.apply_today_max() if comparing else stepper.apply(steps[index])
                changed = True
            elif key in ("up", "down") and not comparing:
                new = max(0, min(len(steps) - 1, index + (1 if key == "up" else -1)))
                if new != index:
                    index = new
                    stepper.apply(steps[index])
                    last_auto = time.time()
                    changed = True
        if changed or time.time() - shown >= POWER_EVERY:
            watts = bp.battery_watts()
            show()
            shown = time.time()
            log.append({"t": shown, "step": label(),
                        "level": TODAY_MAX if comparing else steps[index]["level"], "watts": watts})
            if changed:
                print(f"  {label()}" + ("  (53 NOT SENT)" if wr and wr.sent is False else ""), flush=True)


def summarise(log):
    """Per step: seconds shown and median power over its readings after the first 3 s."""
    rows, current = {}, None
    for i, entry in enumerate(log):
        if entry["step"] != (current or {}).get("step"):
            current = {"step": entry["step"], "level": entry["level"], "start": entry["t"]}
        end = log[i + 1]["t"] if i + 1 < len(log) else entry["t"]
        row = rows.setdefault(entry["step"], {"level": entry["level"], "seconds": 0.0, "watts": [], "reading": None})
        if "reading" in entry:
            row["reading"] = entry["reading"]                          # the last one typed for this step
        row["seconds"] += end - entry["t"]
        if entry["watts"] is not None and entry["t"] - current["start"] >= 3:
            row["watts"].append(entry["watts"])
    lines = [f"{'step':<46}{'level':>8}{'shown s':>9}{'Deck W (median)':>17}{'reading nits':>14}"]
    for name, row in rows.items():
        w = sorted(row["watts"])
        median = f"{w[len(w) // 2]:.2f}" if w else "-"
        reading = "-" if row["reading"] is None else str(row["reading"])
        lines.append(f"{name:<46}{row['level']:#08x}{row['seconds']:9.0f}{median:>17}{reading:>14}")
    return lines


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test brightness-steps", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--auto", type=float, metavar="S", help="step up by itself every S seconds (keys still work)")
    ap.add_argument("--white", action="store_true", help="full white screen instead of the pattern (light meter)")
    ap.add_argument("--window", type=int, nargs="?", const=25, default=0, metavar="PERCENT",
                    help="a white box over PERCENT%% of the screen (default 25), black around it (light meter "
                         "on the box): shows whether the panel limits full-screen white only")
    ap.add_argument("--start", type=lambda t: int(t, 0), metavar="LEVEL",
                    help="start at the step nearest this panel level (e.g. 0x0B00) instead of the bottom")
    ap.add_argument("--setting", type=int, default=0, metavar="N",
                    help="start on 53h setting N (the #N shown on screen) instead of the first")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if a.auto is not None and not 1 <= a.auto <= 60:
        ap.error("--auto must be 1-60 seconds")
    if a.window and not 1 <= a.window <= 100:
        ap.error("--window: 1-100 (% of the screen)")
    return a


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-brightness-steps",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    started, log, writer, firmware = time.time(), [], None, None
    try:
        firmware = bp.check_firmware(aux)
        if firmware in bp.WRCTRL_NAMES:
            from . import panel_write
            writer = panel_write.Bridge()
            panel_write.set_when(writer, "init")         # E34: 53 where E33 sends it
            panel_write.send_list(writer, [])            # start from the plain 53 61
        backlight = features.Backlight()
        steps = make_steps(backlight.maximum)
        print(f"firmware: {firmware}; {len(steps)} steps, starting at "
              + (f"{a.start:#06x}" if a.start is not None else "the bottom")
              + (f"; starts on {WRCTRL_SETTINGS[0][1]}, Y changes the 53h setting" if writer else ""))
        _, stopped = bp.console_phase(
            a, mc, aux, backlight, repro.Session(False),
            lambda display, inputs, levels: run(a, mc, display, inputs, Stepper(backlight, levels), steps, log,
                                                writer),
            title="DeckSight brightness steps (up/down on the Deck, X compare, Y 53h, B stop)")
    finally:
        aux.close()
        if writer:
            writer.close()
    meta = {"started": datetime.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "firmware": firmware, "stopped": stopped, "auto": a.auto, "white": a.white, "window": a.window}
    folder, log_path, summary_path = rs.output_paths("-brightness-steps")
    with open(log_path, "w") as f:
        f.write(json.dumps({"meta": meta, "log": log}) + "\n")
    lines = summarise(log) + ([f"stopped: {stopped}"] if stopped and stopped != "stopped by you" else [])
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
