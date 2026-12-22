"""`test elvss`: does a smaller ELVSS (the pixels' negative supply) give the same light for less load?

51h's fifth byte is an ELVSS offset (datasheet p.169: bit 7 on, bit 6 sign, bits 5-0 size). Its scale and
direction aren't documented. From the logs of 2026-12-18: 84 and 88 (sign bit 0) let full white hold at a
higher level, C4 (sign bit 1, r03's value) failed earlier. So 84 and 88 are probably 0.4 V and 0.8 V less.
C4 and C8 are never sent here: they seem to add load.

It sets every level itself at 85 Hz. The screen blinks at each change, because the offset is sent when the
panel wakes. On firmware with 53 E0 (E38, E39, Fix v3.7).

  1. Light: full white at 0x0A00 with the offset off / 84 / off / 88 ... Read a light meter app each time.
     Keep the phone in one spot, with its exposure locked. Type the number, or use the D-pad; A saves it.
  2. Colours: white, greys and colours, bright and dim. A = looks normal, X = looks wrong.
  3. Edge: sudden full white, a little brighter each time. Press A when bars appear. Very bright, and it
     flashes black and white.
  --gain: the deciding one. No offset and 88, each just below its own bar edge, so about the same load, in
     turns, 21 readings. More light with 88 means a real saving; the same light means it only dims.
  --power: on battery, full white at the same light, off against 88, about 13 minutes. Nothing to press.
  --limit: one step at a time from 8B (8B, 8C ... 91) at fixed levels, until something looks wrong. A dim and
     a bright picture to judge, a light reading, and the battery power. Best on battery. About 10 minutes.
  --power-all: on battery, 8A, 8B and 8C against each other, about 22 minutes. Nothing to press.
  --manual: you drive. Up/down = brightness, Y = next offset (8A to 8E), X = white or colours, A = note this
     level as the last good one, B = end.
  --high: 8C, 8D and 8E: do dim pictures look normal, and how far up does full white hold? No light meter.
  --sizes: is a smaller (86) or bigger (8A) offset better than 88? About 15 minutes.
  --acl: one last look at ACL (55h) and MCL (5Dh), now with 8B. Full white at one level, 13 readings,
     about 13 minutes. Working ACL or MCL would make full white clearly dimmer. Also tries sending them
     just after display on (the E34 slot), which no test has done before.
  --acl-eye: the same by eye, about 3 minutes, no meter. Each setting comes right after 8B alone: A = looks
     the same, X = dimmer or different. Working ACL dims the white; working MCL merges the light grey boxes.
  --hdr: the panel's own HDR mode, you drive. Up/down = brightness, Y = HDR mode on or off, X = full white
     or a 25% white box at the same level, A = note, B = end. After A: A again = this level is the last clean
     one; or type a light reading (or D-pad it) and A saves it for this picture; X cancels. A limiter would keep full white
     clean higher up with HDR on, while the box still gets brighter. On E40, 8B comes from the firmware.
  --mcl-eye: checks the one hit of --acl-eye (MCL 1, 2026-12-20). The same, 8 turns: MCL 1 four times and
     4 dummies that change nothing, in a mixed order. About 3 minutes.

  sudo python3 firmware/tools/decksight.py test elvss            # parts 1 to 3, about 15 min
  sudo python3 firmware/tools/decksight.py test elvss --light    # only part 1 (also --colours, --edge)
  sudo python3 firmware/tools/decksight.py test elvss --gain     # after parts 1 to 3, about 6 min
  sudo python3 firmware/tools/decksight.py test elvss --power    # unplug the charger first

B stops and puts the offset back to off. A full shutdown always clears it.
"""

import argparse
import glob
import json
import os
import select
import statistics
import sys
import time

from . import auto_limit as al, auto_limit_check as ck, auto_limit_speed as sp, brightness, brightness_power as bp
from . import features, refresh as rs, version

OFF, SMALL, SIX, LARGE, TEN = 0x00, 0x84, 0x86, 0x88, 0x8A
# --limit goes on from 8A. The module's power chip is told its voltage as a count, 0.1 V each (SGM3838 datasheet,
# table 2): 21 = -4.0 V ... 53 = -0.8 V. From 54 a count sets another supply, to a value the chip allows. So an
# offset should stay at 53 minus the band's own count. Chipone's bench: 31 (level 0x0A05 up), 36 (0x0516 up, where
# every wake starts), 41 (below). That gives 12 for the dim picture and 17 for the rest.
LAST_COUNT = 53
DIM_STOP, STOP = 12, 17
LIMIT_VALUES = tuple(0x80 | size for size in range(11, STOP + 1))
LIMIT_LEVEL = 0x0B40                            # 8A's last clean level is 0x0BA0; bigger offsets hold more
LIMIT_DROP = 10.0                               # %: this much less light than the step before ends the test
POWER_WAIT, POWER_SAMPLE = 20.0, 12.0
# --limit, 2026-12-19: 8A to 8E fine on full white at that level, 8F gave bars and odd colours. --high: can 8C, 8D
# or 8E raise the top? Dim first for 8D and 8E (past DIM_STOP, so never shown before), then the edges.
TWELVE, THIRTEEN, FOURTEEN = 0x8C, 0x8D, 0x8E
HIGH_DIM_LEVELS = (0x0280, 0x00A0)
HIGH_EDGES = (TWELVE, THIRTEEN, FOURTEEN, FOURTEEN, THIRTEEN, TWELVE)
HIGH_FROM, HIGH_TO = 0x0B80, 0x0E00
# --power-all: 8A, 8B and 8C (8D and 8E looked wrong on dim pictures, 2026-12-19) at one level, about Fix v3.7's top light. A bigger offset hardly dims from here on (86 to 8A:
# about 1% by --sizes-light and the curve), so one level is nearly the same light. Every other round runs backwards.
ALL_VALUES = (TEN, 0x8B, TWELVE)
ALL_LEVEL, ALL_ROUNDS, ALL_HOLD, ALL_DROP = 0x0AC8, 12, 32.0, 14.0
# --manual: the person drives
MANUAL_VALUES, MANUAL_TOP, MANUAL_BOTTOM = (TEN, 0x8B, TWELVE, THIRTEEN, FOURTEEN), 0x0FFF, 0x0005
# --acl (2026-12-20): every row sends 8B with ACL and MCL, "off" included: the panel keeps 55h/5Dh between wakes
# (only a reset clears them), so a baseline must turn them off itself. 55h (datasheet p.177): P1 = ACL_CMD[9:8]
# in bits 7-6 + rate in bits 1-0, P2 = ACL_CMD[7:0]. 5Dh (p.189): MCL[9:8], MCL[7:0]. MCL 1 would be near black.
def acl(rate, value):
    return (0, 0x55, ((value >> 8) << 6 | rate, value & 0xFF))


def mcl(value):
    return (0, 0x5D, (value >> 8, value & 0xFF))


ACL_OFFSET, ACL_LEVEL, ACL_DIMMER = 0x8B, 0x0B00, 10.0      # 8A/8B held full white to about 0x0BA0
NO_ACL, NO_MCL = acl(0, 0), mcl(0)
ACL_ORDER = (                                               # (label, ACL, MCL, when)
    ("8B only", NO_ACL, NO_MCL, "init"),
    ("ACL rate 1, 1023", acl(1, 1023), NO_MCL, "init"),
    ("ACL rate 3, 1023", acl(3, 1023), NO_MCL, "init"),
    ("ACL rate 3, 0", acl(3, 0), NO_MCL, "init"),
    ("MCL 64", NO_ACL, mcl(64), "init"),
    ("MCL 1", NO_ACL, mcl(1), "init"),
    ("ACL rate 3, 1023 + MCL 64", acl(3, 1023), mcl(64), "init"),
    ("8B only", NO_ACL, NO_MCL, "init"),
    ("8B only, after display on", NO_ACL, NO_MCL, "after-display-on"),
    ("ACL rate 3, 1023, after display on", acl(3, 1023), NO_MCL, "after-display-on"),
    ("MCL 1, after display on", NO_ACL, mcl(1), "after-display-on"),
    ("ACL rate 3, 1023 + MCL 64, after display on", acl(3, 1023), mcl(64), "after-display-on"),
    ("8B only", NO_ACL, NO_MCL, "init"))
# --acl-eye: each setting straight after 8B alone, judged by eye against it
EYE_SETTINGS = tuple(row for row in ACL_ORDER if not row[0].startswith("8B only") and row[0] != "ACL rate 3, 0"
                     and row[0] != "MCL 64")
# --mcl-eye (2026-12-20): --acl-eye marked MCL 1 at start-up as different, but MCL 1 after display on and the
# earlier meter runs (470 at 0x0BA0) as the same. Four MCL 1 turns and four dummies, mixed: a real effect is
# picked out every time, a mistake isn't.
MCL1 = next(row for row in ACL_ORDER if row[0] == "MCL 1")
DUMMY = ("dummy (8B only again)", NO_ACL, NO_MCL, "init")
MCL_EYE_ORDER = (MCL1, DUMMY, DUMMY, MCL1, DUMMY, MCL1, MCL1, DUMMY)
EYE_LOOK = 4.0
# --hdr (2026-12-21): the panel's HDR mode (57h bit 3), only tried at 0x0B00 (2026-12-18: about 15% dimmer at
# full white and on a 10% box). Is it a limiter near the supply's edge? On: round 6's lit set, Chipone's order
# (5:B3 with AYN's "BC Control 2" bytes, 14:B5 61, 14:B6 01, then 57 08). 57 08 alone blacked out the panel and
# the link, so it's never sent alone. Off: this panel's own B3 back, 57 00. No 51: E40 sends 8B itself (and
# the list holds 28 bytes). The panel keeps all of these until a reset, hence the explicit off.
HDR_ON = ((5, 0xB3, (0x82, 0x00, 0x00, 0x99, 0x99, 0x09, 0x99, 0x00, 0x3E, 0xFE)), (14, 0xB5, (0x61,)),
          (14, 0xB6, (0x01,)), (0, 0x57, (0x08,)))
HDR_OFF = ((5, 0xB3, (0x82, 0x00, 0x00, 0x00, 0x00, 0x09, 0x99, 0x00, 0x37, 0xF7)), (0, 0x57, (0x00,)))
HDR_START, HDR_BOX = 0x0B00, 0.5                # each picture starts here; the box is half wide, half high                                  # seconds of 8B alone before each setting
NAMES = {OFF: "off", SMALL: "84", SIX: "86", LARGE: "88", TEN: "8A", **{v: f"{v:02X}" for v in LIMIT_VALUES}}
LEVEL, DIM_LEVEL = 0x0A00, 0x0280               # below Fix v3.7's top (0x0A6A), so never bars by itself
LIGHT_ORDER = (OFF, SMALL, OFF, LARGE, OFF, SMALL, OFF, LARGE, OFF, SMALL, OFF, LARGE, OFF)
# The first run (2026-12-19) found the edge at 0x0AA0 with no offset and 0x0B60 with 88, twice each. These two
# levels are the same 3% of light below those edges, so about the same load: which gives more light?
GAIN_LEVELS = {OFF: 0x0A6A, LARGE: 0x0B26}
GAIN_ORDER = (OFF, LARGE) * 10 + (OFF,)
# --gain, 2026-12-19: 88 gave 9.3% more light (6.6 to 11.9). So 88 at this level matches no offset at 0x0A6A.
POWER_LEVELS = {OFF: 0x0A6A, LARGE: 0x0AC0}
# --sizes: is a smaller or bigger offset better? Against 88, each 3% of light below its own edge.
SIZE_EDGES = (SIX, LARGE, TEN, TEN, LARGE, SIX)
SIZE_LIGHT = (LARGE, SIX, LARGE, TEN) * 5 + (LARGE,)
SIZE_FROM, SIZE_TO, MARGIN = 0x0AA0, 0x0E00, 0.97
# Those edges came out evenly spaced (2026-12-19: 86 0x0B20, 88 0x0B60, 8A 0x0BA0, twice each), but the keyboard
# dropped out before the light readings. --sizes-light does only those, 86 against 8A: the widest gap.
SIZES_LIGHT = {SIX: 0x0AF5, TEN: 0x0B6B}
SIZES_LIGHT_ORDER = (SIX, TEN) * 10 + (SIX,)
COLOUR_ORDER = (OFF, SMALL, LARGE)
EDGE_ORDER = (OFF, SMALL, LARGE, LARGE, SMALL, OFF)     # there and back: the edge drops as the panel warms
EDGE_FROM, EDGE_TO, EDGE_STEP = 0x0A20, 0x0D00, 0x20
DARK_SECONDS, WHITE_SECONDS = 1.0, 3.0
POWER_ORDER = (OFF, LARGE) * 8 + (OFF,)
HOLD_SECONDS, DROP_SECONDS = 40.0, 20.0         # the battery gauge needs about 6 s to catch up, so drop half
SETTLE_SECONDS = 6.0
NUDGE = 5                                       # nits per D-pad press
SAME_LIGHT = 2.0                                # %: a smaller drop than this counts as the same light


class Offset(ck.Fading):
    """Sends the ELVSS offset at a panel start-up (the screen blinks)."""

    def __init__(self, writer, display, hz, levels, aux):
        super().__init__(writer, display, hz, levels, aux, None)

    when = "init"
    touched = False                             # ACL or MCL sent (--acl): restore turns them off explicitly
    offset_sent = False                         # a 51 went out: restore puts the offset back to off

    def set(self, value, extra=(), when="init"):
        """True if the panel start-up really sent it. The panel is left at a low level. extra: more writes after
        51h (--acl); when: the wake slot (panel_write.WHEN_NAMES)."""
        from . import panel_write
        if value not in NAMES:
            raise ValueError(f"{value:#04x} isn't one of this test's offsets")
        if when != self.when:
            panel_write.set_when(self.writer, when)
            self.when = when
        self.offset_sent = True
        before = panel_write.sent_count(self.writer)
        # like the wake's own 51 09 00 00 00 00; the bridge's 3-byte level writes leave the fifth byte alone
        panel_write.send_list(self.writer, [(0, 0x51, (0x09, 0x00, 0x00, 0x00, value)), *extra])
        self.blink()
        for _ in range(6):
            if sp.level_taken(self.aux, self.levels):
                break
            time.sleep(1)
        else:
            raise OSError(0, "the bridge stopped taking levels after the panel restart")
        return (panel_write.sent_count(self.writer) - before) % 256 > 0

    def restore(self):
        from . import panel_write
        if not self.offset_sent and not self.touched:    # --hdr: never sent a 51, so E40's own 8B stays
            panel_write.send_list(self.writer, [])
            return
        try:
            self.set(OFF, (NO_ACL, NO_MCL) if self.when != "init" or self.touched else ())
            if self.touched:                    # one more wake with nothing extra: back to how it started
                self.set(OFF)
        finally:
            panel_write.send_list(self.writer, [])


def full(colour, *labels):
    text = (0, 0, 0) if sum(colour) > 380 else (110, 110, 110)
    return {"background": colour, "items": [("text", label, 3, text, 30, 20 + 40 * i)
                                            for i, label in enumerate(labels)]}


def colours(label):
    """White and greys on top, then red, green, blue, skin and dark greys."""
    w, h = features.SW // 6, features.SH // 2 - 40
    top = (255, 224, 192, 160, 128, 96)
    bottom = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (224, 172, 140), (48, 48, 48), (16, 16, 16))
    items = [("rect", i * w, 80, w, h, (g, g, g)) for i, g in enumerate(top)]
    items += [("rect", i * w, 80 + h, w, h, c) for i, c in enumerate(bottom)]
    return {"background": (0, 0, 0), "items": [*items, ("text", label, 3, (160, 160, 160), 30, 20)]}


def show(screen, scene, sleep):
    sleep(0.05)                                 # let the last flip finish before painting
    screen.show(screen.prepare(scene))


def wait(seconds, keys, clock, sleep):
    """True as soon as any button but B is pressed."""
    end = clock() + seconds
    while clock() < end:
        if keys():
            return True
        sleep(0.004)
    return False


def read_meter(screen, keys, place, last, sleep):
    """The number typed or set with the D-pad, once it's saved."""
    typed, guess, drawn = "", last, None
    while True:
        text = typed or str(guess)
        if text != drawn:
            show(screen, full((255, 255, 255), place, f"LIGHT METER READS: {text}",
                              "TYPE IT, OR D-PAD UP / DOWN.  A OR ENTER = SAVE.  B = STOP"), sleep)
            drawn = text
        for key in keys():
            if key[0] == "d" and key[1:].isdigit():
                typed = (typed + key[1:])[:4]
            elif key == "back":
                typed = typed[:-1]
            elif key in ("up", "down"):
                guess = max(0, int(typed or guess) + (NUDGE if key == "up" else -NUDGE))
                typed = ""
            elif key == "enter" and int(typed or guess) > 0:
                return int(typed or guess)
        sleep(0.01)


def looks_normal(screen, levels, keys, level, label, sleep):
    show(screen, colours(f"{label}.  A = LOOKS NORMAL   X = LOOKS WRONG   B = STOP"), sleep)
    ck.send(levels, level)
    while True:
        for key in keys():
            if key in ("enter", "compare"):
                return key == "enter"
        sleep(0.01)


def light(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, order=LIGHT_ORDER, at=None):
    last = round(al.light(LEVEL))
    for n, value in enumerate(order):
        level = at[value] if at else LEVEL
        place = f"LIGHT {n + 1} OF {len(order)}"             # the offset isn't shown, so it can't sway the reading
        show(screen, full((0, 0, 0), place, "SCREEN BLINKS. B = STOP"), sleep)
        row = {"offset": value, "sent": offset.set(value), "level": level, "reading": None}
        rows.append(row)
        show(screen, full((255, 255, 255), place, "WAIT ..."), sleep)
        ck.send(levels, level)
        wait(SETTLE_SECONDS, lambda: keys() and False, clock, sleep)
        row["reading"] = last = read_meter(screen, keys, place, last, sleep)
    ck.send(levels, ck.REST_LEVEL)


def acl_check(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, order=ACL_ORDER):
    """Full white at one level with 8B, with and without ACL/MCL. The setting isn't shown, so it can't sway the
    reading."""
    last = round(al.light(ACL_LEVEL))
    for n, (label, acl_write, mcl_write, when) in enumerate(order):
        place = f"LIGHT {n + 1} OF {len(order)}"
        show(screen, full((0, 0, 0), place, "SCREEN BLINKS. B = STOP"), sleep)
        offset.touched = getattr(offset, "touched", False) or acl_write != NO_ACL or mcl_write != NO_MCL
        row = {"label": label, "when": when, "acl": list(acl_write[2]), "mcl": list(mcl_write[2]),
               "offset": ACL_OFFSET, "sent": offset.set(ACL_OFFSET, (acl_write, mcl_write), when),
               "level": ACL_LEVEL, "reading": None}
        rows.append(row)
        show(screen, full((255, 255, 255), place, "WAIT ..."), sleep)
        ck.send(levels, ACL_LEVEL)
        wait(SETTLE_SECONDS, lambda: keys() and False, clock, sleep)
        row["reading"] = last = read_meter(screen, keys, place, last, sleep)
    ck.send(levels, ck.REST_LEVEL)


def white_greys(*labels):
    """Full white with light grey boxes along the bottom: ACL dims it all, MCL merges the boxes."""
    w = features.SW // 6
    boxes = [("rect", i * w, features.SH - 260, w, 220, (g, g, g)) for i, g in enumerate((255, 245, 235, 225, 215, 205))]
    return {"background": (255, 255, 255), "items": [*boxes, *[("text", label, 3, (0, 0, 0), 30, 20 + 40 * i)
                                                               for i, label in enumerate(labels)]]}


def acl_eye(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, order=EYE_SETTINGS):
    """Each setting right after 8B alone. A = the same, X = dimmer or different."""
    for n, (label, acl_write, mcl_write, when) in enumerate(order):
        place = f"TEST {n + 1} OF {len(order)}"
        show(screen, full((0, 0, 0), place, "SCREEN BLINKS. B = STOP"), sleep)
        before = offset.set(ACL_OFFSET, (NO_ACL, NO_MCL), "init")
        show(screen, white_greys(place, "LOOK: THIS IS 'BEFORE'"), sleep)
        ck.send(levels, ACL_LEVEL)
        wait(EYE_LOOK, lambda: keys() and False, clock, sleep)
        show(screen, full((0, 0, 0), place, "SCREEN BLINKS. B = STOP"), sleep)
        offset.touched = getattr(offset, "touched", False) or acl_write != NO_ACL or mcl_write != NO_MCL
        row = {"label": label, "when": when, "acl": list(acl_write[2]), "mcl": list(mcl_write[2]),
               "sent": before and offset.set(ACL_OFFSET, (acl_write, mcl_write), when), "same": None}
        rows.append(row)
        show(screen, white_greys(place, "NOW: A = LOOKS THE SAME   X = DIMMER OR DIFFERENT   B = STOP"), sleep)
        ck.send(levels, ACL_LEVEL)
        answer = None
        while answer is None:
            for key in keys():
                if key in ("enter", "compare"):
                    answer = key == "enter"
            sleep(0.01)
        row["same"] = answer
    ck.send(levels, ck.REST_LEVEL)


def box(fraction, *labels):
    """A white box in the middle (fraction of the width and of the height) on black, labels top left."""
    w, h = round(features.SW * fraction), round(features.SH * fraction)
    return {"background": (0, 0, 0), "items": [("rect", (features.SW - w) // 2, (features.SH - h) // 2, w, h,
                                                (255, 255, 255)),
                                               *[("text", label, 3, (110, 110, 110), 30, 20 + 40 * i)
                                                 for i, label in enumerate(labels)]]}


def send_writes(offset, writes):
    """The panel-write list alone (no 51), then a panel restart. True if the restart sent it."""
    from . import panel_write
    before = panel_write.sent_count(offset.writer)
    panel_write.send_list(offset.writer, list(writes))
    offset.blink()
    for _ in range(6):
        if sp.level_taken(offset.aux, offset.levels):
            break
        time.sleep(1)
    else:
        raise OSError(0, "the bridge stopped taking levels after the panel restart")
    return (panel_write.sent_count(offset.writer) - before) % 256 > 0


def hdr(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, send=send_writes):
    """You drive: up/down brightness, Y HDR mode, X full white or the 25% box, A notes the level. Until B."""
    on, small, said = False, False, ""
    level = HDR_START                                # one level for both pictures (the person's choice)
    sent = {False: None, True: None}
    entry, last = None, 400                          # entry: a note being made (typed text, D-pad guess, changed)

    def draw():
        head = f"HDR MODE {'ON' if on else 'OFF'}   LEVEL {level:#06x}   {said}"
        if entry is None:
            more = "UP / DOWN = BRIGHTNESS   Y = HDR ON/OFF   X = WHITE OR 25% BOX   A = NOTE   B = END"
        else:
            more = (f"LIGHT READING: {entry['typed'] or entry['guess']}   TYPE IT OR D-PAD, A = SAVE IT.   "
                    "A WITHOUT ONE = LAST CLEAN LEVEL.   X = CANCEL")
        show(screen, box(HDR_BOX, head, more) if small else full((255, 255, 255), head, more), sleep)

    def row(**more):
        rows.append({"hdr": on, "picture": "box 25%" if small else "full white", "level": level,
                     "sent": bool(sent[on]), **more})

    def switch(value):
        show(screen, full((0, 0, 0), f"HDR MODE {'ON' if value else 'OFF'}", "SCREEN BLINKS"), sleep)
        sent[value] = send(offset, HDR_ON if value else HDR_OFF)

    try:
        switch(False)
        draw()
        ck.send(levels, level)
        while True:
            for key in keys():
                said = ""
                if entry is None and (key[0] == "d" and key[1:].isdigit()):
                    entry = {"typed": "", "guess": last, "changed": False}       # typing starts a reading
                if entry is not None:
                    if key[0] == "d" and key[1:].isdigit():
                        entry["typed"] = (entry["typed"] + key[1:])[:4]
                    elif key == "back":
                        entry["typed"] = entry["typed"][:-1]
                    elif key in ("up", "down"):
                        entry["guess"] = max(0, int(entry["typed"] or entry["guess"])
                                             + (NUDGE if key == "up" else -NUDGE))
                        entry["typed"], entry["changed"] = "", True
                    elif key == "compare":
                        entry, said = None, "CANCELLED"
                    elif key == "enter":
                        if entry["typed"] or entry["changed"]:
                            last = int(entry["typed"] or entry["guess"])
                            row(reading=last)
                            said = f"SAVED {last} NITS"
                        else:
                            row()
                            said = "NOTED LAST CLEAN"
                        entry = None
                    draw()
                    continue
                if key in ("up", "down"):
                    level = manual_step(level, key == "up")
                    ck.send(levels, level)
                elif key == "compare":                   # same level: the picture alone changes
                    small = not small
                elif key == "wrctrl":
                    on = not on
                    ck.send(levels, ck.REST_LEVEL)       # the restart starts low anyway
                    switch(on)
                    draw()
                    ck.send(levels, level)
                elif key == "enter":
                    entry = {"typed": "", "guess": last, "changed": False}
                draw()
            sleep(0.01)
    finally:
        ck.send(levels, ck.REST_LEVEL)
        if on:
            try:
                send(offset, HDR_OFF)
            except Exception as error:
                print(f"couldn't turn HDR mode off ({error}): shut the Deck down fully to clear it")


def hdr_lines(rows):
    clean = [r for r in rows if r.get("reading") is None]
    read = [r for r in rows if r.get("reading") is not None]
    lines = ["13. The panel's HDR mode"]
    if clean:
        lines.append("   Noted as the last clean level")
        lines += [f"   HDR {'on ' if r['hdr'] else 'off'}  {r['picture']:<11}{r['level']:#06x}"
                  + ("" if r["sent"] else "  (not sent)") for r in clean]
    if read:
        lines.append("   Light readings")
        lines += [f"   HDR {'on ' if r['hdr'] else 'off'}  {r['picture']:<11}{r['level']:#06x}  {r['reading']:>5} nits"
                  + ("" if r["sent"] else "  (not sent)") for r in read]
        for picture in ("full white", "box 25%"):
            for level in sorted({r["level"] for r in read if r["picture"] == picture}):
                off = [r["reading"] for r in read if r["picture"] == picture and r["level"] == level and not r["hdr"]]
                on = [r["reading"] for r in read if r["picture"] == picture and r["level"] == level and r["hdr"]]
                if off and on:
                    change = 100.0 * (statistics.mean(on) - statistics.mean(off)) / statistics.mean(off)
                    lines.append(f"   {picture} at {level:#06x}: HDR on {change:+.0f}% against off")
        lines.append("   A limiter dims full white clearly more than the box; a dimmer dims both by about the same share.")

    def best(on, picture):
        levels = [r["level"] for r in clean if r["hdr"] == on and r["picture"] == picture]
        return max(levels) if levels else None
    white_off, white_on = best(False, "full white"), best(True, "full white")
    if white_off and white_on:
        lines.append("   " + ("Full white holds higher with HDR on: it may be limiting. Check the box was still bright."
                              if white_on > white_off + 0x40 else
                              "Full white holds about as high either way: HDR mode isn't limiting."))
    return lines


def acl_eye_lines(rows):
    lines = [f"12. ACL and MCL with 8B by eye, full white at {ACL_LEVEL:#06x}, each against 8B alone just before"]
    lines += [f"   {r['label']:<44}{'same' if r['same'] else 'DIMMER OR DIFFERENT'}" + ("" if r["sent"] else "  (not sent)")
              for r in rows if r["same"] is not None]
    hits = [r["label"] for r in rows if r["same"] is False and r["sent"]]
    if any(r["label"] == DUMMY[0] for r in rows):
        def marked(label):
            judged = [r for r in rows if r["label"] == label and r["same"] is not None]
            return sum(not r["same"] for r in judged), len(judged)
        (real, n_real), (fake, n_fake) = marked(MCL1[0]), marked(DUMMY[0])
        lines.append(f"   MCL 1 marked different {real} of {n_real}; dummies {fake} of {n_fake}. " + (
            "MCL 1 does something: measure it with --acl." if n_real and real == n_real and fake == 0
            else "No real effect: the first mark was a mistake or a look-alike."))
        return lines
    lines.append("   " + (f"Changed: {'; '.join(hits)}. Worth measuring with --acl." if hits
                          else "Nothing changed: ACL and MCL still do nothing."))
    return lines


def acl_lines(rows):
    """Each setting against the 8B-only readings: a clear drop would mean ACL or MCL does something."""
    base = [r["reading"] for r in rows if r["label"].startswith("8B only") and r["reading"]]
    lines = [f"11. ACL and MCL with 8B, full white at {ACL_LEVEL:#06x}"]
    if not base:
        return lines + ["   no 8B-only reading, so nothing to compare"]
    mean = statistics.mean(base)
    lines.append(f"   8B only: {', '.join(str(b) for b in base)} (mean {mean:.0f})")
    hits = []
    for r in rows:
        if r["label"].startswith("8B only") or not r["reading"]:
            continue
        change = 100.0 * (r["reading"] - mean) / mean
        lines.append(f"   {r['label']:<44}{r['reading']:>5}  {change:+.0f}%" + ("" if r["sent"] else "  (not sent)"))
        if change < -ACL_DIMMER and r["sent"]:
            hits.append(r["label"])
    spread = 100.0 * (max(base) - min(base)) / mean
    lines.append(f"   8B-only spread: {spread:.0f}%. " + (
        f"Clearly dimmer ({ACL_DIMMER:.0f}% or more): {'; '.join(hits)}. Worth a follow-up with a small window."
        if hits else f"Nothing {ACL_DIMMER:.0f}% or more dimmer: ACL and MCL still do nothing."))
    return lines


def gain(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep):
    light(screen, offset, levels, keys, rows, clock, sleep, GAIN_ORDER, GAIN_LEVELS)


def sizes_light(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep):
    light(screen, offset, levels, keys, rows, clock, sleep, SIZES_LIGHT_ORDER, SIZES_LIGHT)


def colour_check(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, order=COLOUR_ORDER):
    for value in order:
        sent = offset.set(value)
        for level in (LEVEL, DIM_LEVEL):
            name = "BRIGHT" if level == LEVEL else "DIM"
            row = {"offset": value, "sent": sent, "level": level, "normal": None}
            rows.append(row)
            row["normal"] = looks_normal(screen, levels, keys, level, f"OFFSET {NAMES[value].upper()}, {name}", sleep)
    ck.send(levels, ck.REST_LEVEL)


def edge(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep, order=EDGE_ORDER,
         first=EDGE_FROM, top=EDGE_TO):
    for n, value in enumerate(order):
        row = {"offset": value, "sent": offset.set(value), "good": None, "bars": None}
        rows.append(row)
        for level in range(first, top + 1, EDGE_STEP):
            label = f"EDGE {n + 1} OF {len(order)}, {level:#06x}.  PRESS A IF BARS OR ODD COLOURS APPEAR.  B = STOP"
            show(screen, full((0, 0, 0), label), sleep)
            ck.send(levels, level)
            # a press in the dark second belongs to the white before it
            if wait(DARK_SECONDS, keys, clock, sleep) and row["good"] is not None:
                row["bars"] = row["good"]
                row["good"] = level - 2 * EDGE_STEP if level - 2 * EDGE_STEP >= first else None
                break
            show(screen, full((255, 255, 255), label), sleep)
            if wait(WHITE_SECONDS, keys, clock, sleep):
                row["bars"] = level
                break
            row["good"] = level
        ck.send(levels, ck.REST_LEVEL)
        ck.got_it(screen, levels, keys, sleep=sleep, clock=clock)


def size_levels(edges):
    """Where to compare the light: 3% below each offset's lower edge. Offsets without a clean level are left out."""
    out = {}
    for value in (SIX, LARGE, TEN):
        good = [r["good"] for r in edges if r["offset"] == value]
        if good and None not in good:
            out[value] = al.level_for(al.light(min(good)) * MARGIN)
    return out


def sizes(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep):
    """Colours first (a tint ends the matter), then the edges, then the light at equal load."""
    parts = {"colours": [], "edge": [], "light": []}
    rows.append(parts)
    colour_check(screen, offset, levels, keys, parts["colours"], clock, sleep, (SIX, LARGE, TEN))
    edge(screen, offset, levels, keys, parts["edge"], clock, sleep, SIZE_EDGES, SIZE_FROM, SIZE_TO)
    at = size_levels(parts["edge"])
    if LARGE in at:
        light(screen, offset, levels, keys, parts["light"], clock, sleep, tuple(v for v in SIZE_LIGHT if v in at), at)


def apu_watts():
    """The APU's own power, to see when the Deck rather than the panel changed."""
    for path in glob.glob("/sys/class/hwmon/hwmon*/name"):
        try:
            with open(path) as f:
                if f.read().strip() != "amdgpu":
                    continue
            with open(os.path.join(os.path.dirname(path), "power1_average")) as f:
                return int(f.read()) / 1e6
        except (OSError, ValueError):
            pass
    return None


def hold(screen, offset, levels, keys, rows, value, level, label, clock, sleep, battery, apu, seconds, drop):
    """Full white for `seconds`; adds a row with the average power after the first `drop` seconds."""
    sent = offset.set(value)
    show(screen, full((255, 255, 255), f"{label}. NOTHING TO PRESS.  B = STOP"), sleep)
    ck.send(levels, level)
    start, deck, chip = clock(), [], []
    while clock() - start < seconds:
        keys()
        if clock() - start >= drop:
            w, c = battery(), apu()
            if w is None:
                raise OSError(0, "the battery isn't discharging: unplug the charger")
            deck.append(w)
            if c is not None:
                chip.append(c)
        sleep(0.5)
    rows.append({"offset": value, "sent": sent, "watts": statistics.mean(deck), "samples": deck,
                 "apu": statistics.mean(chip) if chip else None})


def power_all(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep,
              battery=bp.battery_watts, apu=apu_watts):
    for turn in range(ALL_ROUNDS):
        for value in ALL_VALUES if turn % 2 == 0 else ALL_VALUES[::-1]:
            hold(screen, offset, levels, keys, rows, value, ALL_LEVEL, f"POWER {len(rows) + 1} OF "
                 f"{ALL_ROUNDS * len(ALL_VALUES)}", clock, sleep, battery, apu, ALL_HOLD, ALL_DROP)
            rows[-1]["round"] = turn
    ck.send(levels, ck.REST_LEVEL)


def power(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep,
          battery=bp.battery_watts, apu=apu_watts):
    for n, value in enumerate(POWER_ORDER):
        hold(screen, offset, levels, keys, rows, value, POWER_LEVELS[value], f"POWER {n + 1} OF {len(POWER_ORDER)}",
             clock, sleep, battery, apu, HOLD_SECONDS, DROP_SECONDS)
    ck.send(levels, ck.REST_LEVEL)


def limit(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep,
          battery=bp.battery_watts, apu=apu_watts):
    """One step of offset at a time from 8B, at fixed levels, until something looks wrong or the light drops.
    8A comes first and last for its light and power only: the phone and the battery need something to compare with."""
    last = round(al.light(LIMIT_LEVEL) * 0.9)

    def measure(value, row, last):
        name = f"OFFSET {NAMES[value]}"
        show(screen, full((255, 255, 255), name, "WAIT ..."), sleep)
        ck.send(levels, LIMIT_LEVEL)
        start = clock()
        wait(SETTLE_SECONDS, lambda: keys() and False, clock, sleep)
        row["reading"] = read_meter(screen, keys, name, last, sleep)
        deck, chip = [], []
        show(screen, full((255, 255, 255), name, "SAVED. MEASURING POWER, NOTHING TO PRESS.  B = STOP"), sleep)
        begin = max(clock(), start + POWER_WAIT)
        while battery() is not None and clock() < begin + POWER_SAMPLE:
            keys()
            if clock() >= begin:
                w, c = battery(), apu()
                deck += [w] if w is not None else []
                chip += [c] if c is not None else []
            sleep(0.5)
        row["watts"] = statistics.mean(deck) if deck else None
        row["apu"] = statistics.mean(chip) if chip else None

    def step(value, judge):
        show(screen, full((0, 0, 0), f"OFFSET {NAMES[value]}", "SCREEN BLINKS. B = STOP"), sleep)
        row = {"offset": value, "sent": offset.set(value), "dim": None, "bright": None, "reading": None,
               "watts": None, "apu": None}
        rows.append(row)
        if judge:
            if (value & 0x3F) <= DIM_STOP:
                row["dim"] = looks_normal(screen, levels, keys, DIM_LEVEL, f"OFFSET {NAMES[value]}, DIM", sleep)
            if row["dim"] is not False:
                row["bright"] = looks_normal(screen, levels, keys, LIMIT_LEVEL, f"OFFSET {NAMES[value]}, BRIGHT", sleep)
        return row

    row = step(TEN, False)
    measure(TEN, row, last)
    before = row["reading"]
    for value in LIMIT_VALUES:
        row = step(value, True)
        if False in (row["dim"], row["bright"]):
            break
        measure(value, row, before)
        if row["reading"] < before * (1 - LIMIT_DROP / 100):
            break
        before = row["reading"]
    measure(TEN, step(TEN, False), rows[0]["reading"])
    ck.send(levels, ck.REST_LEVEL)


def high(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep):
    """Dim pictures at 8D and 8E, then the edges of 8C and of those that passed."""
    parts = {"colours": [], "edge": []}
    rows.append(parts)
    good = [TWELVE]
    for value in (THIRTEEN, FOURTEEN):
        show(screen, full((0, 0, 0), f"OFFSET {NAMES[value]}", "SCREEN BLINKS. B = STOP"), sleep)
        sent = offset.set(value)
        for level in HIGH_DIM_LEVELS:
            row = {"offset": value, "sent": sent, "level": level, "normal": None}
            parts["colours"].append(row)
            row["normal"] = looks_normal(screen, levels, keys, level, f"OFFSET {NAMES[value]}, DIM", sleep)
            if not row["normal"]:
                break
        if not row["normal"]:
            break                               # a bigger offset won't be better
        good.append(value)
    edge(screen, offset, levels, keys, parts["edge"], clock, sleep, tuple(v for v in HIGH_EDGES if v in good),
         HIGH_FROM, HIGH_TO)


def manual_step(level, up):
    """The next level: 0x20 apart from 0x0200 up, 0x10 below, finer near the bottom."""
    size = 0x20 if level > 0x0200 or (up and level == 0x0200) else 0x10 if level > 0x40 or (up and level == 0x40) else 5
    return min(MANUAL_TOP, max(MANUAL_BOTTOM, level + (size if up else -size)))


def manual(screen, offset, levels, keys, rows, clock=time.monotonic, sleep=time.sleep):
    """Up/down the brightness, Y the next offset, X white or colours, A notes the level as the last good one.
    Each picture keeps its own level. Runs until B; every note is in `rows` at once."""
    value, dim = MANUAL_VALUES[0], False
    at = {False: LIMIT_LEVEL, True: DIM_LEVEL}
    said = ""

    def draw():
        level = at[dim]
        head = f"OFFSET {NAMES[value]}   LEVEL {level:#06x}   {said}"
        more = "UP / DOWN = BRIGHTNESS   Y = NEXT OFFSET   X = WHITE OR COLOURS   A = NOTE THIS LEVEL   B = END"
        show(screen, colours(f"{head}   (KEYS AS BEFORE)") if dim else full((255, 255, 255), head, more), sleep)

    sent = offset.set(value)
    draw()
    ck.send(levels, at[dim])
    while True:
        for key in keys():
            said = ""
            if key in ("up", "down"):
                at[dim] = manual_step(at[dim], key == "up")
                ck.send(levels, at[dim])
            elif key == "compare":
                ck.send(levels, ck.REST_LEVEL if not dim else DIM_LEVEL)      # no flash at the other's level
                dim = not dim
                draw()
                sleep(0.1)
                ck.send(levels, at[dim])
            elif key == "wrctrl":
                value = MANUAL_VALUES[(MANUAL_VALUES.index(value) + 1) % len(MANUAL_VALUES)]
                at, dim = {False: LIMIT_LEVEL, True: DIM_LEVEL}, False         # every offset starts where it's known to hold
                show(screen, full((0, 0, 0), f"OFFSET {NAMES[value]}", "SCREEN BLINKS"), sleep)
                sent = offset.set(value)
                draw()
                ck.send(levels, at[dim])
            elif key == "enter":
                rows.append({"offset": value, "sent": sent, "level": at[dim], "picture": "colours" if dim else "white"})
                said = "NOTED"
            draw()
        sleep(0.01)


def power_all_lines(rows):
    """Each offset against 8A in the same round, with a 95% range. Unfinished rounds don't count."""
    rounds = {}
    for r in rows:
        rounds.setdefault(r["round"], {})[r["offset"]] = r
    full_rounds = [r for r in rounds.values() if len(r) == len(ALL_VALUES)]
    out = [f"11. Whole-Deck battery power, full white at {ALL_LEVEL:#06x}, {len(full_rounds)} full rounds"]
    if not full_rounds:
        return out + ["   no round was finished"]
    for value in ALL_VALUES:
        text = f"   {NAMES[value]:<4}{statistics.mean(r[value]['watts'] for r in full_rounds):6.2f} W"
        change = [r[value]["watts"] - r[TEN]["watts"] for r in full_rounds]
        if value != TEN:
            mean, error = mean_and_error(change)
            text += f"   {mean:+.2f} W against 8A"
            if error is not None:
                half = error * T95[min(len(change), 10) - 2]
                text += (f", probably {mean - half:+.2f} to {mean + half:+.2f}: "
                         + ("less" if mean + half < 0 else "more" if mean - half > 0 else "no clear difference"))
            chip = [r[value]["apu"] - r[TEN]["apu"] for r in full_rounds if None not in (r[value]["apu"], r[TEN]["apu"])]
            if chip:
                text += f"   (APU {statistics.mean(chip):+.2f})"
        out.append(text)
    return out


def limit_lines(rows):
    out = [f"8. Bigger offsets, full white at {LIMIT_LEVEL:#06x} and a dim picture at {DIM_LEVEL:#06x}"]
    out.append(f"   {'':<5}{'dim':>8}{'bright':>8}{'light':>7}{'Deck W':>8}{'APU W':>7}")
    look = {True: "normal", False: "WRONG", None: "-"}
    for r in rows:
        out.append(f"   {NAMES[r['offset']]:<5}{look[r['dim']]:>8}{look[r['bright']]:>8}{r['reading'] or '-':>7}"
                   + "".join(f"{'-' if r[k] is None else format(r[k], '.2f'):>{w}}" for k, w in (("watts", 8), ("apu", 7))))
    judged = [r for r in rows if r["offset"] != TEN]
    wrong = [r for r in judged if False in (r["dim"], r["bright"])]
    if wrong:
        out.append(f"   RESULT: {NAMES[wrong[0]['offset']]} looked wrong")
    elif judged and judged[-1]["reading"]:
        out.append(f"   RESULT: nothing looked wrong up to {NAMES[judged[-1]['offset']]}")
    out.append("   The light falls a little at every step, since the level stays the same; the first and last 8A show the drift.")
    return out


def against_off(rows, value, key, base=OFF):
    """[(reading, mean of the `base` readings just before and after it)], so slow drift cancels."""
    out = []
    for before, row, after in zip(rows, rows[1:], rows[2:]):
        if row["offset"] == value and before["offset"] == after["offset"] == base and None not in (
                before[key], row[key], after[key]):
            out.append((row[key], (before[key] + after[key]) / 2))
    return out


def mean_and_error(values):
    return statistics.mean(values), (statistics.stdev(values) / len(values) ** 0.5 if len(values) > 1 else None)


T95 = (12.71, 4.30, 3.18, 2.78, 2.57, 2.45, 2.36, 2.31, 2.26)      # 95% range from 2, 3, ... 10 values


def light_line(rows, value, base=OFF):
    """The change in light with its 95% range, and what that range allows us to say."""
    change = [(a / b - 1) * 100 for a, b in against_off(rows, value, "reading", base)]
    if not change:
        return None
    mean, error = mean_and_error(change)
    if error is None:
        return f"   {NAMES[value]}: {mean:+.1f}% from one comparison: too little to say"
    half = error * T95[min(len(change), 10) - 2]
    low, high = mean - half, mean + half
    verdict = ("the same light" if -SAME_LIGHT <= low and high <= SAME_LIGHT else "dimmer" if high < 0 else
               "brighter" if low > 0 else "too noisy to say")
    return (f"   {NAMES[value]}: {mean:+.1f}%, probably between {low:+.1f} and {high:+.1f} "
            f"({', '.join(f'{c:+.1f}' for c in change)}): {verdict}")


def colour_lines(rows):
    return [f"   {NAMES[r['offset']]:<4}{r['level']:#06x}  {'normal' if r['normal'] else 'WRONG'}"
            for r in rows if r["normal"] is not None]


def edge_lines(rows, top):
    out = []
    for r in rows:
        cells = ["-" if x is None else f"{x:#06x}" for x in (r["good"], r["bars"])]
        out.append(f"   {NAMES[r['offset']]:<4}{cells[0]:>8}{cells[1]:>8}"
                   + ("" if r["bars"] else f"   (no bars pressed; the test stops at {top:#06x})"))
    return out


def summarise(result):
    lines = []
    if result.get("light"):
        rows = result["light"]
        offs = [r["reading"] for r in rows if r["offset"] == OFF and r["reading"]]
        lines.append(f"1. Light at {LEVEL:#06x}, full white, against no offset before and after")
        for value in (SMALL, LARGE):
            line = light_line(rows, value)
            if line:
                lines.append(line)
        if len(offs) > 1:
            lines.append(f"   no offset read {min(offs)} to {max(offs)}: "
                         f"{(max(offs) - min(offs)) / statistics.mean(offs) * 100:.1f}% apart")
        lines.append("")
    if result.get("colours"):
        lines += ["2. Colours by eye", *colour_lines(result["colours"])]
        lines.append("")
    if result.get("edge"):
        lines += ["3. Sudden full white: last clean level, first level with bars", *edge_lines(result["edge"], EDGE_TO)]
        lines += ["   A higher edge is only a gain if part 1 says the light stayed the same.", ""]
    if result.get("gain"):
        lines.append(f"5. Light at equal load: 88 at {GAIN_LEVELS[LARGE]:#06x} against no offset at {GAIN_LEVELS[OFF]:#06x}")
        lines += [x for x in (light_line(result["gain"], LARGE),) if x]
        lines += ["   Brighter = a real saving. The same or dimmer = the offset only dims the panel.", ""]
    for parts in result.get("sizes", []):
        lines += ["6. Other sizes", *colour_lines(parts["colours"]),
                  "   Last clean level, first level with bars", *edge_lines(parts["edge"], SIZE_TO)]
        at = size_levels(parts["edge"])
        if parts["light"]:
            lines.append("   Light at equal load, against 88 (" + ", ".join(f"{NAMES[v]} at {x:#06x}" for v, x in at.items()) + ")")
            lines += [x for x in (light_line(parts["light"], v, LARGE) for v in (SIX, TEN)) if x]
        lines.append("")
    if result.get("sizes_light"):
        lines.append(f"7. Light at equal load: 8A at {SIZES_LIGHT[TEN]:#06x} against 86 at {SIZES_LIGHT[SIX]:#06x}")
        lines += [x for x in (light_line(result["sizes_light"], TEN, SIX),) if x]
        lines += ["   Brighter = a bigger offset is still better.", ""]
    if result.get("power_all"):
        lines += [*power_all_lines(result["power_all"]), ""]
    if result.get("manual"):
        lines.append("10. Noted by hand as the last good level")
        lines += [f"   {NAMES[r['offset']]:<4}{r['picture']:<9}{r['level']:#06x}" for r in result["manual"]]
        lines.append("")
    for parts in result.get("high", []):
        lines += ["9. The top with 8C, 8D and 8E", *colour_lines(parts["colours"]),
                  "   Last clean level, first level with bars or odd colours", *edge_lines(parts["edge"], HIGH_TO), ""]
    if result.get("limit"):
        lines += [*limit_lines(result["limit"]), ""]
    if result.get("acl"):
        lines += [*acl_lines(result["acl"]), ""]
    if result.get("hdr"):
        lines += [*hdr_lines(result["hdr"]), ""]
    for name in ("acl_eye", "mcl_eye"):
        if result.get(name):
            lines += [*acl_eye_lines(result[name]), ""]
    if result.get("power"):
        rows = result["power"]
        lines.append("4. Whole-Deck battery power at the same light, full white: "
                     f"88 at {POWER_LEVELS[LARGE]:#06x} against no offset at {POWER_LEVELS[OFF]:#06x}")
        for key, name in (("watts", "Deck"), ("apu", "APU only")):
            change = [a - b for a, b in against_off(rows, LARGE, key)]
            if change:
                mean, error = mean_and_error(change)
                lines.append(f"   {name}: {mean:+.2f} W" + (f" +/- {error:.2f}" if error is not None else "")
                             + f" ({', '.join(f'{c:+.2f}' for c in change)})")
                if key == "watts" and error is not None:
                    lines.append("   " + ("A real difference only if the APU line is near zero."
                                          if abs(mean) > 2 * error else "No clear difference: it is within the noise."))
        lines.append("")
    nested = ("sizes", "high")
    rows = [r for name, part in result.items() if name not in nested for r in part]
    rows += [r for name in nested for parts in result.get(name, []) for part in parts.values() for r in part]
    if any(not r["sent"] for r in rows):
        lines.append("WARNING: the offset wasn't sent at every restart, so some rows may not count")
    return lines or ["nothing was measured"]


PARTS = (("light", light), ("colours", colour_check), ("edge", edge), ("power", power), ("gain", gain), ("sizes", sizes), ("sizes_light", sizes_light),
         ("limit", limit), ("high", high), ("manual", manual), ("power_all", power_all),
         ("acl", acl_check), ("acl_eye", acl_eye),
         ("mcl_eye", lambda *a, **k: acl_eye(*a, **k, order=MCL_EYE_ORDER)), ("hdr", hdr))


def chosen(a):
    picked = [name for name, _ in PARTS if getattr(a, name)]
    return picked or ["light", "colours", "edge"]


def fresh(key, last, clock=time.monotonic):
    """False for the second copy of a press: A can arrive from the pad and, through Steam, as Enter."""
    now, before = clock(), last.get(key)
    last[key] = now
    return key not in ("enter", "compare") or before is None or now - before > 0.3


def run(a, mc, display, inputs, aux, writer, result):
    from .brightness_steps import read_keys
    fast = features.Display(rs, mc, display.fd, display.crtc, display.conn_id, a.flip_text,
                            full((0, 0, 0), "STARTING.  B = STOP"), sp.HZ, None, True)
    flipper, offset, last = sp.Flipper(fast), None, {}

    def keys():
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        if flipper.error:
            raise flipper.error
        ready, _, _ = select.select(inputs.watch(), [], [], 0)
        got = read_keys(mc, inputs, ready) if ready else []
        if "quit" in got:
            raise rs.Quit()
        return [k for k in got if fresh(k, last)]

    try:
        levels = bp.Levels(aux)
        time.sleep(3)                           # the bridge restarts the panel after a mode change
        if not sp.level_taken(aux, levels):
            raise OSError(0, "the bridge isn't taking levels. Flashed since the last full shutdown? Shut down fully first")
        inputs.flush()
        flipper.start()
        screen = ck.Screen(fast, flipper)
        offset = Offset(writer, fast, sp.HZ, levels, aux)
        for name, part in PARTS:
            if name in chosen(a):
                part(screen, offset, levels, keys, result.setdefault(name, []))
    finally:
        if offset:
            try:
                offset.restore()
            except Exception as error:          # never in the way of the first error
                print(f"couldn't put the ELVSS offset back ({error}): shut the Deck down fully to clear it")
        flipper.done = True
        if flipper.is_alive():
            flipper.join(1)
        fast.destroy()


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test elvss", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--light", action="store_true", help="part 1: is the light the same? (needs a light meter)")
    ap.add_argument("--colours", action="store_true", help="part 2: do the colours look right?")
    ap.add_argument("--edge", action="store_true", help="part 3: where do the bars start?")
    ap.add_argument("--power", action="store_true", help="battery power, off against 88 (charger unplugged)")
    ap.add_argument("--gain", action="store_true", help="light at equal load, no offset against 88: is the saving real? "
                                                         "(needs a light meter, about 6 min)")
    ap.add_argument("--sizes", action="store_true", help="is 86 or 8A better than 88? colours, edges, then light at equal "
                                                          "load (needs a light meter, about 15 min)")
    ap.add_argument("--sizes-light", action="store_true", help="only the light of --sizes, 86 against 8A "
                                                                "(needs a light meter, about 6 min)")
    ap.add_argument("--limit", action="store_true", help="how big can the offset be? one step at a time from 8B until "
                                                          "something looks wrong (light meter, on battery, about 10 min)")
    ap.add_argument("--high", action="store_true", help="can 8C, 8D or 8E raise the top? dim pictures, then where bars or "
                                                         "odd colours start (about 6 min, no light meter)")
    ap.add_argument("--manual", action="store_true", help="you drive: brightness, offset (8A to 8E) and picture by hand")
    ap.add_argument("--power-all", action="store_true", help="battery power of 8A, 8B and 8C against each other (charger "
                                                              "unplugged, about 22 min, nothing to press)")
    ap.add_argument("--acl", action="store_true", help="ACL and MCL once more, with 8B, also sent just after display on "
                                                        "(light meter, about 13 min)")
    ap.add_argument("--acl-eye", action="store_true", help="ACL and MCL by eye, each against 8B alone "
                                                            "(about 3 min, no meter)")
    ap.add_argument("--hdr", action="store_true", help="the panel's HDR mode, you drive: brightness, HDR on/off, full "
                                                        "white or a 25%% box (E40)")
    ap.add_argument("--mcl-eye", action="store_true", help="checks MCL 1 by eye against dummies (about 3 min)")
    ap.add_argument("--flip-text", action="store_true", help="turn the picture 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-elvss",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc, panel_write, snapshot as repro
    if (a.power or a.power_all) and bp.battery_watts() is None:
        sys.exit("this needs the Deck on battery: unplug the charger")
    aux = brightness.Aux(brightness.find_aux())
    name = version.parse_name(aux.read(version.NAME_DPCD, version.NAME_SIZE))
    if name not in al.HBM1_NAMES:
        sys.exit(f"this needs E38, E39 or Fix v3.7 (the bridge runs {name or 'unnamed firmware'})")
    print(f"parts: {', '.join(chosen(a))}. B stops. It gets very bright.")
    mc.load_lua(mc.default_lua())
    writer, result = panel_write.Bridge(), {}
    try:
        panel_write.set_when(writer, "init")
        _, stopped = bp.console_phase(a, mc, aux, features.Backlight(), repro.Session(False),
                                      lambda display, inputs, levels: run(a, mc, display, inputs, aux, writer, result),
                                      title="DeckSight ELVSS test")
    finally:
        writer.close()
        aux.close()
    folder, log_path, summary_path = rs.output_paths("-elvss")
    lines = [f"firmware: {name}, {sp.HZ} Hz"] + summarise(result) + ([f"stopped: {stopped}"] if stopped else [])
    with open(log_path, "w") as f:
        f.write(json.dumps({"firmware": name, "stopped": stopped, **result}) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines) + f"\n\nsaved to {summary_path}")
    return 1 if stopped and stopped != "stopped by you" else 0
