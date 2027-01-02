"""Read the panel's registers through the bridge firmware's built-in reader
(Fix v3.1 and later). Nothing is flashed and the panel only gets reads, plus
FD 5A 5A and the page select 9F 00 before them and 9F 01 after (commands every
wake already sends). The reads run while the panel is asleep, before it wakes.

  sudo python3 firmware/tools/decksight.py panel-read request                 # the default list
  sudo python3 firmware/tools/decksight.py panel-read request --preset ids    # DA DB DC + A0 chip ID
  sudo python3 firmware/tools/decksight.py panel-read request 0A 0F A0:27     # your own list
  sudo python3 firmware/tools/decksight.py panel-read request --preset pwm     # E29: group 7 B2 D3 CB
  (change the refresh rate once, or turn the screen off and on)
  sudo python3 firmware/tools/decksight.py panel-read results

The reads happen at the next panel wake that doesn't power the bridge off (a
mode change or screen off/on; a system sleep powers it off and clears the
request). Up to 8 commands and 32 bytes of replies per run. Only the ICNA3512
datasheet's documented reads can be asked for (`allowed` lists them), and on
E29 (0xFD) also, with --group 1 or 7, the manufacturer registers AYN's Odin 2
Portal writes for each refresh rate (the reader then selects 9F n instead of
9F 00; whether this panel answers reads there is not known yet).

Don't request reads on consecutive wakes: a request before every wake (about
7 s apart) once broke the panel link, and the panel stayed black until a sleep
and wake. One request at a time has always been fine.
"""
import argparse
import datetime
import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = 0xF8
BUILDS = (0xF8, 0xF9, 0xFA, 0xFC, 0xFD, 0xFE, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE) # Fix v3.1 (E24); Fix v3.2 (E25), E26, Fix v3.3 and E29 have the same reader
GROUP_BUILDS = (0xFD, 0xFE, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)                # E29: the reads' group (9F n) is DPCD 0x37D
GROUP = 0x37D
DIAG_BUILDS = (0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)                   # E34: --skip (DPCD 0x37E): every read but the first asks for skip +
SKIP = 0x37E                            # length bytes and keeps the last length (past 32 bytes, e.g. A2's 128)
MAX_SKIP_TOTAL = 255                    # skip + length: one byte (the maximum return size the reader asks for)
REQUEST, STATUS = 0x33E, 0x33F          # DPCD (zone 3, AUX)
LIST = 0x360                            # DPCD 0x360-0x36F: (command, length) x 8, length 0 ends
PAGE = 0x13                             # the same RAM through the bridge mailbox: page 0x13
DATA, DATA_END, COUNTS, BASELINE, DONE = 0x40, 0x60, 0x70, 0x78, 0x7C
RAM_MARK, RAM_MARK_VALUE = 0x7F, 0x5A
MAX_COMMANDS, MAX_BYTES = 8, 32
READ_BIT = 0x01

# command: (default length, name). Documented reads only (no manufacturer registers).
ALLOWED = {
    0x05: (1, "DSI error count"), 0x0A: (1, "power mode"), 0x0B: (1, "address mode"),
    0x0E: (1, "signal mode"), 0x0F: (1, "self-diagnostic"), 0x43: (1, "upscaler (42h read back)"),
    0x49: (1, "DSI mode (48h read back)"), 0x54: (1, "control display"),
    # brightness (datasheet p.169-191, 219-220): DBV is 13-bit (0-1FFFh), two areas + ELVSS offset
    0x52: (5, "brightness: DBV1 hi, lo, DBV2 hi, lo, ELVSS offset (51h read back)"),
    0x56: (2, "ACL: ACL_CMD[9:8] + mode (00 off, 1-3 rate), ACL_CMD[7:0] (55h read back)"),
    0x5E: (2, "MCL, max current limit [9:8], [7:0] (5Dh read back)"),
    0x58: (1, "image enhancement (57h read back: CE, paper, HDR, sunlight, sharpness, contrast)"),
    0x5A: (1, "colour mode (59h read back)"),
    0x84: (1, "BR status, low byte"), 0x85: (1, "BR status, high byte"),
    0x0D: (1, "image mode"),
    # identity (p.250-256)
    0xA1: (24, "DDB: supplier ID and module model/revision (OTP)"),
    0xAA: (1, "first checksum of the user command registers"),
    0xAF: (1, "continue checksum of the user command registers"),
    0xB1: (19, "UDI: user defined information (module maker's block)"),
    0x8F: (1, "error flags"), 0xA0: (27, "chip ID (35 12 = ICNA3512, revision, lot)"),
    0xA2: (8, "PPS held by the panel (128 bytes: E34 --skip for the rest)"),
    0xA9: (8, "PPS, continued from where A2 stopped (p.253)"),
    0x72: (1, "temperature the host gave (71h read back; default 00)"), 0xDA: (1, "ID1"), 0xDB: (1, "ID2"), 0xDC: (1, "ID3"),
    **{c: (3, f"colour coordinates {c:02X}h") for c in range(0x73, 0x7D)},
}
# --group n: manufacturer registers, (group, command): (length, name). Only those AYN's
# Odin 2 Portal writes per refresh rate (and r04's own B4).
# Not group 4 (the panel's supplies): `test elvss --limit` asked for its CC and C9 on 2026-12-19, the panel gave no
# answer and stayed black.
MANUFACTURER = {
    (1, 0xB3): (6, "Timing Control1 (AYN: per rate)"), (1, 0xB4): (5, "r04 writes 10 00 00 03 10"),
    (7, 0xB2): (7, "PWM Control 1 (AYN: per rate)"), (7, 0xD3): (15, "PWM HMD WD1 MODE0 (AYN: per rate)"),
    (7, 0xCB): (7, "PWM HMD Control 1 (AYN: per rate)"),
    # the four per-mode sets (Chipone OTP script): normal B2/CB/D3, HF1 B3/CC/D5, HF2 B4/CD/D7, HF3 B5/CE/D9
    (7, 0xB3): (7, "PWM control, HF1 (Chipone OTP layout: B2 normal, B3 HF1, B4 HF2, B5 HF3)"),
    (7, 0xB4): (7, "PWM control, HF2"), (7, 0xB5): (7, "PWM control, HF3"),
    (7, 0xCC): (7, "HMD control, HF1"), (7, 0xCD): (7, "HMD control, HF2"), (7, 0xCE): (7, "HMD control, HF3"),
    (7, 0xD5): (15, "WD1, HF1"), (7, 0xD7): (15, "WD1, HF2"), (7, 0xD9): (15, "WD1, HF3"),
    (2, 0xEF): (5, "GPO map (Chipone: GPO1 error flag, GPO2 TE, GPO3 TP_VSYNC, GPO4 TP_HSYNC)"),
    (2, 0xD6): (6, "source output in blanking (OTP 2A 1F = Hiz S_AMP off)"),
    (2, 0xDD): (6, "SRC chop"), (2, 0xDE): (6, "GMA chop"),
    (2, 0xB7): (16, "step-up control 1"), (2, 0xB8): (13, "step-up control 2 (VGL)"),
    (15, 0xCE): (1, "oscillators (Chipone CE 22 = 126 MHz both; AYN CE 52)"),
    # the brightness cap (2026-12-18): AYN's Odin 2 Portal writes these before 53 E0; never read here
    (5, 0xB3): (10, "BC Control 2 (AYN writes 82 00 00 99 99 09 99 00 3E FE)"),
    # The content limit (2026-12-18): the rest of group 5 ("BC", brightness control) as Chipone's
    # GVO G1700 bench script for this chip writes it (csvke/panel-chipone-icna3512). Bench values in
    # the names, to compare with this panel's. ACL/MCL do nothing here: their switch or tables may be in these.
    (5, 0xB2): (6, "BC (bench 24 20 05 0F FF FF)"),
    (5, 0xB4): (11, "BC fingerprint area threshold (bench 00 00 00 00 00 85 16 05 16 05 16)"),
    (5, 0xB5): (20, "BC band DBV thresholds (bench 0F FF 0D BB 0A 05 05 16 01 DF 00 01 + 00 x 8)"),
    (5, 0xB6): (20, "BC (bench 0F FF + 00 x 18)"),
    (5, 0xB8): (8, "BC (bench all 00)"),
    (5, 0xB9): (16, "BC (bench 33 10 20 05, then 90 78 5A 3C x 3)"),
    (5, 0xBA): (6, "BC (bench all 00)"),
    (5, 0xBB): (18, "BC DBV compensation, first table (bench 1FFF 1FFF 1E00 1C00 1A00 1800 1600 1400 1200)"),
    (5, 0xBC): (18, "BC DBV compensation (bench script writes only BB of BB-C6)"),
    (5, 0xCD): (21, "BC (bench 00 EC 65 CC B6 32 00 42 00 00 77 6C B7 67 D6 6C 67 40 08 00 00)"),
    (5, 0xCE): (5, "BC (bench E8 00 00 F8 0E)"),
    (7, 0xE5): (17, "PWM HBM Area Control (AYN writes 01, then 85 17 x 8)"),
    # group 14, image enhancement (2026-12-18): AYN's dtsi writes these at every start, with these names;
    # Chipone's HDR script the same (B6 00) before 57 08 "HDR ON". 57h switches the functions on.
    (14, 0xB2): (3, "CE Control (AYN 70 76 04)"), (14, 0xB3): (5, "EDGE Control (AYN 41 A4 0A 17 14)"),
    (14, 0xB4): (1, "Contrast Control (AYN 31)"), (14, 0xB5): (1, "HDR Control (AYN 61)"),
    (14, 0xB6): (1, "HDR Dimming Control (AYN 01, Chipone 00)"),
    (14, 0xB7): (16, "SLR Control (AYN 61, then 20 x 15)"), (14, 0xD6): (3, "PAPERMODE (AYN 14 24 08)"),
    # DSC (Chipone bench script): C6 decoders/slices (11 8A = 2 x 540, 11 88 = 1 x 1080), C7-C9 = PPS bytes 0-87
    (1, 0xC6): (2, "DSC decoders and slice width"), (1, 0xC7): (31, "PPS copy, bytes 0-31 (31 fit after 0A)"),
    (1, 0xC8): (31, "PPS copy, bytes 32-63 (31 fit after 0A)"), (1, 0xC9): (24, "PPS copy, bytes 64-87"),
    # group 2 BE: Gamma3512.dll GC_RegUpload writes 5 bytes here before group 12,
    # while GVO G1700 puts a 16-byte timing/power setting here; read before ever touching group 12.
    (2, 0xBE): (16, "timing/power (GVO 16B; Gamma3512.dll writes 5B)"),
    # group 10 (SPR / MACL): B5 bit 0 is labelled MACL in Gamma3512.dll Form_General
    (10, 0xB2): (6, "SPR control (GVO 0F 00 01 20 15 46)"),
    (10, 0xB5): (6, "SPR table / MACL enable (bit 0 in Gamma3512.dll)"),
    # group 12 (IRC): hardware APL/OPR pixel scaling from Gamma3512.dll Form_IRC
    (12, 0xB7): (7, "IRC Data Remap (GVO F0 C0 C0 1B 1B 00 00)"),
    (12, 0xBF): (7, "IRC DE gate windows (Gamma3512.dll 00 00 09 00 14 00 17)"),
    (12, 0xC0): (1, "IRC enables (bit 7 dly, 2 APB, 1 RGBC, 0 GC)"),
    (12, 0xC1): (1, "IRC-GC control (bit 0 CLAMP_EN; default 01)"),
    (12, 0xC2): (6, "IRC-GC DBV_SET0..2 (3 x 11-bit, DBV >> 2)"),
    (12, 0xC3): (3, "IRC-GC APL_SET0..2 (3 x 8-bit)"),
    (12, 0xC4): (4, "IRC-GC R/G/B ratio (default 3F FF FF FF)"),
    (12, 0xC5): (2, "IRC-GC APL RGB weights (default 58 03)"),
    **{(12, 0xC6 + i): (18, f"IRC-GC GC{i} taps (first 12 of 36; reset 33 FF FF = 0x3FF, unity 0x400)") for i in range(9)},
    (12, 0xD0): (2, "IRC-FP OPR_cnt_period / OPR_step_th"),
    (12, 0xD1): (2, "IRC-FP FP_off_th"),
    (12, 0xD3): (5, "IRC-FP 12-bit R/G/B OPR weights"),
}
# The first read of a run only returns 4 good bytes, then repeats them (B2, B3, CB on the Deck,
# 2026-12-13; the same registers read fine in second place or later). So every group preset
# starts with a 1-byte read of 0A (power mode, a user command: not banked by 9F) to absorb it.
FIRST = (0x0A, 1)
GROUP_PRESETS = {name: (group, (FIRST, *reads)) for name, (group, reads) in {
    "pwm": (7, ((0xB2, 7), (0xD3, 15), (0xCB, 7))), "timing": (1, ((0xB3, 6), (0xB4, 5))),
    "modes": (7, ((0xCB, 7), (0xCC, 7), (0xCD, 7), (0xCE, 7))),
    "pwm-modes": (7, ((0xB2, 7), (0xB3, 7), (0xB4, 7), (0xB5, 7))),   # PWM control per mode (bands at low brightness)
    "wd": (7, ((0xD5, 15), (0xD9, 15))),
    "sync": (2, ((0xEF, 5), (0xD6, 6), (0xDD, 6), (0xDE, 6))),
    "power": (2, ((0xB7, 16), (0xB8, 13))),
    "osc": (15, ((0xCE, 1),)),
    "bc": (5, ((0xB3, 10),)),                               # brightness cap: AYN's BC Control 2
    "hbm-area": (7, ((0xE5, 17),)),                         # brightness cap: AYN's PWM HBM area
    # the content limit: group 5 against Chipone's bench values (one preset per wake, 32 bytes each)
    "bc-1": (5, ((0xB2, 6), (0xB4, 11), (0xB8, 8), (0xBA, 6))),
    "bc-2": (5, ((0xB5, 20),)),
    "bc-3": (5, ((0xB9, 16),)),
    "bc-4": (5, ((0xBB, 18),)),
    "bc-5": (5, ((0xBC, 18),)),
    "bc-6": (5, ((0xCD, 21), (0xCE, 5))),
    # 2026-12-18: only B5 answered in bc-1..6 (= the bench values). Retry one register a wake, with B3
    # (answers, = the bench) after it: B3 fine + the other silent = that register doesn't answer reads.
    **{f"bc-{c:02x}": (5, ((c, n), (0xB3, 10))) for c, n in ((0xB2, 6), (0xB8, 8), (0xB9, 16), (0xBA, 6), (0xBB, 18))},
    # image enhancement (group 14): does the panel hold AYN's / Chipone's HDR settings already?
    "hdr-1": (14, ((0xB2, 3), (0xB3, 5), (0xB4, 1), (0xB5, 1), (0xB6, 1), (0xD6, 3))),
    "hdr-2": (14, ((0xB7, 16), (0xB5, 1))),
    "dsc": (1, ((0xC6, 2), (0xC9, 24))),
    # group 12 (IRC), group 2 BE, and group 10 (SPR/MACL) read-only probes
    "irc-1": (12, ((0xB7, 7), (0xBF, 7), (0xC0, 1), (0xC1, 1), (0xC2, 6), (0xC3, 3), (0xC4, 4))),
    "irc-2": (12, ((0xC5, 2), (0xC6, 18), (0xD0, 2), (0xD1, 2), (0xD3, 5))),
    "irc-be": (2, ((0xBE, 16),)),
    "macl": (10, ((0xB2, 6), (0xB5, 6)))}.items()}
PRESETS = {
    "status": ((0xDA, 1), (0xDB, 1), (0xDC, 1), (0x0A, 1), (0x0E, 1), (0x0F, 1), (0x05, 1), (0x54, 1)),
    "ids": ((0xDA, 1), (0xDB, 1), (0xDC, 1), (0xA0, 27)),
    "colour-1": tuple((c, 3) for c in range(0x73, 0x78)),
    "colour-2": tuple((c, 3) for c in range(0x78, 0x7D)),
    # the brightness cap (2026-12-16): power mode first (absorbs a bad first read), then 51/53/55/5D/57 read
    # back and the BR status
    "brightness": ((0x0A, 1), (0x52, 5), (0x54, 1), (0x56, 2), (0x5E, 2), (0x58, 1), (0x84, 1), (0x85, 1)),
    # module identity: the DDB, then the UDI block and checksums (32 bytes a run, so two presets)
    "ddb": ((0x0A, 1), (0xA1, 24)),
    "udi": ((0x0A, 1), (0xB1, 19), (0xAA, 1), (0xAF, 1)),
    # 0E before 05: reading 05 clears 05 and 0E bit 0 (p.62)
    "errors": ((0x0A, 1), (0x0E, 1), (0x0F, 1), (0x05, 1), (0x8F, 1), (0x72, 1), (0x54, 1)),
    "scaler": ((0x0A, 1), (0x43, 1), (0x49, 1), (0x0E, 1), (0x05, 1)),
}


class ReadError(Exception):
    pass


def allowed(group):
    if not group:
        return ALLOWED
    table = {c: v for (g, c), v in MANUFACTURER.items() if g == group}
    return {FIRST[0]: (1, "power mode (read first: absorbs the first read's repeat)"), **table} if table else {}


def parse_list(items, group=0):
    table = allowed(group)
    if not table:
        raise ReadError(f"group {group}: nothing readable there (groups 0, " +
                        ", ".join(str(g) for g in sorted({g for g, _ in MANUFACTURER})) + ")")
    reads = []
    for item in items:
        match = re.fullmatch(r"([0-9A-Fa-f]{2})(?::(\d+))?", item)
        if not match:
            raise ReadError(f"{item!r}: give a hex command, optionally :length (e.g. 0A or A0:27)")
        cmd = int(match.group(1), 16)
        if cmd not in table:
            raise ReadError(f"{cmd:02X}h isn't on group {group}'s allowed list: "
                            + " ".join(f"{c:02X}" for c in sorted(table)))
        length = int(match.group(2)) if match.group(2) else table[cmd][0]
        if not 1 <= length <= MAX_BYTES:
            raise ReadError(f"{cmd:02X}h: length must be 1-{MAX_BYTES}")
        reads.append((cmd, length))
    check_list(reads)
    return tuple(reads)


def skip_list(commands, group, skip):
    """--skip: one command, read second after the power-mode read that absorbs a bad first read."""
    if not 1 <= skip <= MAX_SKIP_TOTAL - 1:
        raise ReadError(f"--skip must be 1-{MAX_SKIP_TOTAL - 1}")
    if not commands or len(commands) != 1:
        raise ReadError("--skip takes exactly one command (e.g. A2:31 --skip 32); 0A is read first for you")
    (cmd, length), = parse_list(commands, group)
    if length > MAX_BYTES - FIRST[1]:
        raise ReadError(f"with --skip the command gets {MAX_BYTES - FIRST[1]} bytes at most (0A takes one)")
    if skip + length > MAX_SKIP_TOTAL:
        raise ReadError(f"skip + length must be at most {MAX_SKIP_TOTAL}")
    return (FIRST, (cmd, length))


def check_list(reads):
    if not reads:
        raise ReadError("no commands")
    if len(reads) > MAX_COMMANDS:
        raise ReadError(f"at most {MAX_COMMANDS} commands per run")
    if sum(n for _, n in reads) > MAX_BYTES:
        raise ReadError(f"replies add up to {sum(n for _, n in reads)} bytes; at most {MAX_BYTES} per run")


def encode(reads):
    return bytes(b for pair in reads for b in pair).ljust(2 * MAX_COMMANDS, b"\0")


def decode_list(raw):
    reads = []
    for i in range(0, len(raw), 2):
        if raw[i + 1] == 0:
            break
        reads.append((raw[i], raw[i + 1]))
    return reads


def note(cmd, data):
    """Plain-language notes for the fields the datasheet defines."""
    if cmd == 0x0A:
        return ", ".join(f"{name} {'on' if data[0] & bit else 'off'}" for bit, name in
                         ((0x80, "booster"), (0x40, "idle"), (0x20, "partial"), (0x10, "sleep-out"),
                          (0x08, "normal mode"), (0x04, "display")))
    if cmd == 0x0E:
        return "DSI ERROR flagged" if data[0] & 1 else "no DSI error flagged"
    if cmd == 0x0F:
        v = data[0]
        return (f"OTP/registers {'same' if v & 0x80 else 'NOT same'}, booster/timing "
                f"{'met' if v & 0x40 else 'NOT met'}, checksum {'DIFFERS' if v & 1 else 'same'}")
    if cmd == 0x05:
        return f"{data[0] & 0x7F} errors" + (" (overflowed)" if data[0] & 0x80 else "")
    if cmd == 0x52:
        # 51h is sent high byte first on the Deck (that order changes the brightness as expected);
        # the datasheet table lists DBV[7:0] first, so both readings are shown for the first area
        if len(data) < 2:
            return f"{int.from_bytes(data, 'big'):#x}"
        hi_first = ((data[0] & 0x1F) << 8) | data[1]
        lo_first = ((data[1] & 0x1F) << 8) | data[0]
        out = f"DBV1 {hi_first:#06x} (high byte first; {lo_first:#06x} if low byte first)"
        if len(data) >= 4:
            out += f", DBV2 {((data[2] & 0x1F) << 8) | data[3]:#06x}"
        if len(data) >= 5:
            v = data[4]
            out += f", ELVSS offset {'on' if v & 0x80 else 'off'} {'-' if v & 0x40 else '+'}{v & 0x3F}"
        return out
    if cmd in (0x54,):
        v = data[0]
        area = ("normal", "HBM3", "HBM2", "HBM1")[v >> 6]
        return (f"max gamma threshold {area} area, brightness control {'on' if v & 0x20 else 'off'}, "
                f"dimming {'on' if v & 8 else 'off'}, DC {'on' if v & 4 else 'off'}, HBM {'on' if v & 1 else 'off'}")
    if cmd == 0x56 and len(data) >= 2:
        mode = ("off", "rate 1", "rate 2", "rate 3")[data[0] & 3]
        return f"ACL {mode}, ACL_CMD {((data[0] >> 6) << 8) | data[1]}"
    if cmd == 0x5E and len(data) >= 2:
        return f"MCL {((data[0] & 3) << 8) | data[1]}"
    if cmd == 0xA0 and len(data) >= 2:
        return "ICNA3512" if data[:2] == b"\x35\x12" else f"NOT 35 12: {data[:2].hex(' ')}"
    if cmd == 0x49:
        return {0: "command mode", 1: "reserved", 2: "video through GRAM", 3: "video bypassing GRAM"}[data[0] & 3]
    return ""


class Bridge:
    def __init__(self):
        from . import bridge as flash, brightness
        self.aux = brightness.Aux(brightness.find_aux())
        self.mailbox = flash.Mailbox()
        try:
            flash.preflight(self.mailbox)
            self.build = self.mailbox.read8(0x01, 0x99)
        except BaseException:
            self.close()
            raise
        if self.build not in BUILDS:
            self.close()
            raise ReadError(f"needs Fix v3.1 (E24) (build {BUILD:#04x}); this one is {self.build:#04x}")

    def close(self):
        self.mailbox.close()
        self.aux.close()

    def ram(self, register, length):
        return bytes(self.mailbox.read8(PAGE, register + i) for i in range(length))

    def write_ram(self, address, raw):
        """AUX first (the host's path); the mailbox if the zone doesn't take AUX writes."""
        self.aux.write(address, raw)
        if self.ram(address & 0xFF, len(raw)) == raw:
            return "AUX"
        for i, b in enumerate(raw):
            self.mailbox.write8(PAGE, (address & 0xFF) + i, b)
        if self.ram(address & 0xFF, len(raw)) == raw:
            return "mailbox"
        raise ReadError(f"DPCD {address:#x} didn't take the write (its zone isn't RAM?)")

    def write_list(self, raw):
        return self.write_ram(LIST, raw)


def cmd_request(bridge, args, out):
    if bridge.ram(RAM_MARK, 1)[0] != RAM_MARK_VALUE:
        raise ReadError("0x340-0x37F isn't RAM on this boot (the power-up mark is missing)")
    group = getattr(args, "group", 0)
    if args.preset in GROUP_PRESETS:
        group = GROUP_PRESETS[args.preset][0]
    if bridge.build in GROUP_BUILDS:
        bridge.write_ram(GROUP, bytes([group]))
        out(f"group: {group} (9F {group:02X} before the reads)")
    elif group:
        raise ReadError(f"--group needs E29 (build {GROUP_BUILDS[0]:#04x}); this one is {bridge.build:#04x}")
    reads = (GROUP_PRESETS[args.preset][1] if args.preset in GROUP_PRESETS else PRESETS[args.preset] if args.preset
             else parse_list(args.commands, group) if args.commands else None)
    skip = getattr(args, "skip", 0) or 0
    if bridge.build in DIAG_BUILDS:
        if skip:
            reads = skip_list(args.commands, group, skip)
        bridge.write_ram(SKIP, bytes([skip]))   # always: an old skip must not stay
        if skip:
            out(f"skip: {skip} (the second read keeps bytes {skip}-{skip + reads[1][1] - 1})")
    elif skip:
        raise ReadError(f"--skip needs E34, Fix v3.6 or E35; this one is {bridge.build:#04x}")
    if reads is not None:
        how = bridge.write_list(encode(reads))
        out(f"list written ({how}): " + " ".join(f"{c:02X}:{n}" for c, n in reads))
    else:
        reads = decode_list(bridge.ram(LIST & 0xFF, 2 * MAX_COMMANDS))
        out("list as it is: " + (" ".join(f"{c:02X}:{n}" for c, n in reads) or "EMPTY"))
    request = bridge.aux.read(REQUEST, 1)[0] | READ_BIT
    bridge.aux.write(REQUEST, bytes([request]))
    if bridge.ram(REQUEST & 0xFF, 1)[0] != request:
        raise ReadError("the request didn't stick")
    out("Requested. Now one panel sleep and wake without a system sleep, e.g.:")
    out("  change the refresh rate once, or turn the screen off and on")
    out("then: sudo python3 firmware/tools/decksight.py panel-read results")


def cmd_results(bridge, args, out):
    request, status = bridge.aux.read(REQUEST, 1)[0], bridge.aux.read(STATUS, 1)[0]
    if request & READ_BIT:
        out("Still requested: no panel wake since the request (or the bridge lost power).")
    if not status & READ_BIT:
        out("No reads done since power-up.")
        return 1
    reads = decode_list(bridge.ram(LIST & 0xFF, 2 * MAX_COMMANDS))
    done = bridge.ram(DONE, 1)[0]
    data = bridge.ram(DATA, DATA_END - DATA)
    counts = bridge.ram(COUNTS, MAX_COMMANDS)
    silent = status >> 4
    skip = bridge.ram(SKIP & 0xFF, 1)[0] if bridge.build in DIAG_BUILDS else 0
    out(f"{done} of {len(reads)} commands read" + (f"; {silent} showed no reply (link reset after)" if silent else ""))
    at = 0
    for i, (cmd, length) in enumerate(reads[:done]):
        reply = data[at:at + length]
        at += length
        group = bridge.ram(GROUP & 0xFF, 1)[0] if bridge.build in GROUP_BUILDS else 0
        name = allowed(group).get(cmd, (0, "?"))[1]
        text = note(cmd, reply) if any(reply) else ""
        flag = "" if counts[i] else "  (status bit never showed a reply)"
        if skip and i:
            name, text = f"{name[:30]} (bytes {skip}-{skip + length - 1})", ""
        out(f"  {cmd:02X}h {name:42} {reply.hex(' ')}" + (f"  -> {text}" if text else "") + flag)
    out(f"read FIFO before the reads: {bridge.ram(BASELINE, 4).hex(' ')}")
    return 0


def save(lines, label):
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-panel")
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(folder, f"{stamp}-read" + (f"-{label}" if label else ""))
    for n in range(1, 100):
        path = base + (f"-{n}" if n > 1 else "") + ".txt"
        try:
            with open(path, "x") as f:
                f.write("\n".join(lines) + "\n")
            break
        except FileExistsError:
            continue
    else:
        raise ReadError(f"no free file name for {base}")
    if os.environ.get("SUDO_UID"):
        for p in (folder, path):
            os.chown(p, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py panel-read", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    req = sub.add_parser("request", help="set the list (optional) and ask for reads at the next wake")
    req.add_argument("commands", nargs="*", help="hex commands, optionally :length (e.g. 0A 0F A0:27)")
    req.add_argument("--preset", choices=tuple(PRESETS) + tuple(GROUP_PRESETS),
                     help="a ready-made list (E29 group presets: " + ", ".join(GROUP_PRESETS) + ")")
    req.add_argument("--group", type=int, default=0, help="E29: manufacturer group to read (1, 2, 5, 7, 10, 12, 14 or 15; default 0)")
    req.add_argument("--skip", type=int, default=0, help="E34: one command, its first SKIP bytes thrown away "
                                                         "(e.g. A2:31 --skip 31 for PPS bytes 31-61)")
    res = sub.add_parser("results", help="show the last reads")
    sub.add_parser("allowed", help="list the commands that can be read")
    for p in (req, res):
        p.add_argument("--label", default="", help="added to the saved file name")
    args = parser.parse_args(argv)
    if args.command == "allowed":
        for cmd, (length, name) in sorted(ALLOWED.items()):
            print(f"  {cmd:02X}h  {length:2} bytes  {name}")
        for (group, cmd), (length, name) in sorted(MANUFACTURER.items()):
            print(f"  --group {group} {cmd:02X}h  {length:2} bytes  {name}  (E29)")
        print("presets: " + "; ".join(f"{k}: " + " ".join(f"{c:02X}:{n}" for c, n in v) for k, v in PRESETS.items()))
        return 0
    if args.command == "request" and args.preset and args.commands:
        parser.error("give --preset or a list, not both")
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", args.label):
        parser.error("--label: letters, digits, - and _ only")
    try:
        if args.command == "request" and args.skip:
            skip_list(args.commands, args.group, args.skip)   # check before touching anything
        elif args.command == "request" and args.commands:
            parse_list(args.commands, args.group)   # check before touching anything
    except ReadError as error:
        sys.exit(f"error: {error}")
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    lines = []

    def out(text):
        print(text)
        lines.append(text)
    out(f"decksight-panel-read {args.command} {datetime.datetime.now().isoformat(timespec='seconds')}")
    try:
        bridge = Bridge()
    except (ReadError, OSError) as error:
        sys.exit(f"error: {error}")
    try:
        result = {"request": cmd_request, "results": cmd_results}[args.command](bridge, args, out)
    except ReadError as error:
        sys.exit(f"error: {error}")
    finally:
        bridge.close()
    print(f"saved to {save(lines, args.label)}")
    return result or 0

