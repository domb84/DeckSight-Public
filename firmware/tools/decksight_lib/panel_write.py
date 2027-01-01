"""Fix v3.6 and the test builds with panel writes (E29, E33, E34, E35): choose manufacturer
register writes that the bridge sends to the panel in every wake (after the wake's own
9F 01 + B4, before video starts). Started for the touchscreen band at ~89.6-91 Hz
(firmware/TOUCH-TIMING-RESULTS.md); also the oscillator trim (osc-* presets) and 53h tests.

  sudo python3 firmware/tools/decksight.py panel-write presets          # what each preset sends
  sudo python3 firmware/tools/decksight.py panel-write select odin-90   # AYN's 90 Hz values
  sudo python3 firmware/tools/decksight.py panel-write select off       # no extra writes (plain Fix v3.5)
  sudo python3 firmware/tools/decksight.py panel-write list 7:B2:04,10,08,0C,04,00,C4
  sudo python3 firmware/tools/decksight.py panel-write status
  sudo python3 firmware/tools/decksight.py panel-write try hf3            # named experiments (`experiments`)
  sudo python3 firmware/tools/decksight.py test picture                  # rate the 53h settings by eye (A/X)

A selection takes effect at the next panel wake (a refresh-rate change, or the
screen off and on) and at every wake after it, until a system sleep, a
Game/Desktop Mode switch or a shutdown powers the bridge off: then it is back
to "off". Nothing is stored in the panel: its registers return to the OTP
defaults at its next power-up.

The presets are AYN's exact per-rate values for this panel family (Odin 2
Portal). `list` sends your own values, but only to the registers the presets
use, with the same parameter counts.
"""
import argparse
import os
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bios"))
import ocm_patch  # noqa: E402

BUILDS = (0xFD, 0xFE, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)
SELECT, LIST, SENT = 0x3A0, 0x3A1, 0x3BE                # DPCD (zone 7, AUX)
DIAG_BUILDS = (0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)                                   # E34: when the writes go (DPCD 0x3BF)
WHEN = 0x3BF
WHEN_NAMES = {"init": (0, "after the wake's init (9F 01 + B4), before video starts (E29's place)"),
              "before-sleep-out": (1, "asleep, just before sleep out (11h), after FD 5A 5A"),
              "after-display-on": (2, "just after display on (29h), video running, after FD 5A 5A")}
OFF, HOST_LIST = 0, 0xFF
# (group, command): parameters, as AYN sends them
REGISTERS = {(g, c): len(p) for _, writes in ocm_patch.WRITE_PRESETS for g, c, p in writes}
PWM_NORMAL = (0x04, 0x18, 0x08, 0x0C, 0x04, 0x00, 0xC4)   # group 7 B2 as read on this panel (2026-12-16)
PWM_HF = (0x04, 0x0A, 0x08, 0x0A, 0x04, 0x00, 0xC4)       # group 7 B4 and B5 as read on this panel
PWM_HF1 = (0x04, 0x18, 0x08, 0x0C, 0x04, 0x00, 0x52)      # group 7 B3 as read on this panel
# Named experiments, each a known value from a vendor source, sent as the host list.
# name: (writes, source, lasts)
EXPERIMENTS = {
    "hf3": (((0, 0x48, (0x33,)),),
            "Chipone bench, video mode: R48 33 //120Hz. HF3 = the panel's own per-mode set made for a "
            "1956-line frame (group 7 CE ..07 A4), our bridge's frame length",
            "until a wake without it: the wake itself sends 48 03 first"),
    # 48h bits 5-4 HFR_MODE (datasheet p.166: "Power, GOA and Source timing can be set in 60Hz and 90Hz
    # mode separately"); bits 1-0 kept at 11 (video, GRAM bypass). Never measured with CE 00.
    "hf1": (((0, 0x48, (0x13,)),), "ICNA3512 datasheet 48h WRDSIM: HF1 timing set, video bypass",
            "until a wake without it: the wake itself sends 48 03 first"),
    "hf2": (((0, 0x48, (0x23,)),), "ICNA3512 datasheet 48h WRDSIM: HF2 timing set, video bypass",
            "until a wake without it: the wake itself sends 48 03 first"),
    "osc-126": (((0x0F, 0xCE, (0x22,)),),
                "Chipone bench and Linux icna35xx driver: RCE 22 //OSC2 126M,OSC1 126M",
                "until a full shutdown"),
    "osc-ayn": (((0x0F, 0xCE, (0x52,)),), "AYN Odin 2 Portal, every rate: 9F 0F, CE 52", "until a full shutdown"),
    "src-keep": (((2, 0xD6, (0x10, 0x00, 0x20, 0x10, 0x00, 0x10)),),
                 "Chipone bench, the commented alternative: RD6 10 00 20 10 00 10 //KEEP LAST DATA "
                 "(OTP: 2A 1F, Hiz S_AMP off)", "until a full shutdown"),
    "src-default": (((2, 0xD6, (0x10, 0x00, 0x2A, 0x1F, 0x00, 0x10)),),
                    "this panel's own D6 (read 2026-12-13, = Chipone OTP): undoes src-keep without a shutdown",
                    "until a full shutdown (it is the power-up value anyway)"),
    # Low-brightness bands (2026-12-16): one band per PWM pulse. Read on this panel (group 7):
    # B2 normal 04 18 08 0C 04 00 C4 and B3 HF1 04 18 .. (24 pulses: HF1 showed 24 bands), B4 HF2 and
    # B5 HF3 04 0A 08 0A 04 00 C4 (10 pulses: 10 bands in normal use too, so the panel runs that set).
    # pwm24-*: the panel's own normal-mode B2 bytes in HF2 / HF3; pwm-hf-default puts its own back.
    "pwm24-hf2": (((7, 0xB4, PWM_NORMAL),), "this panel's B2 (normal, 24 pulses) in B4 (HF2, 10 pulses)",
                  "until a full shutdown, or pwm-hf-default"),
    "pwm24-hf3": (((7, 0xB5, PWM_NORMAL),), "this panel's B2 (normal, 24 pulses) in B5 (HF3, 10 pulses)",
                  "until a full shutdown, or pwm-hf-default"),
    "pwm24-hf": (((7, 0xB4, PWM_NORMAL), (7, 0xB5, PWM_NORMAL)), "this panel's B2 in both B4 and B5",
                 "until a full shutdown, or pwm-hf-default"),
    "hf3-pwm24": (((0, 0x48, (0x33,)), (7, 0xB5, PWM_NORMAL)),
                  "HF3 mode (48 33) with this panel's B2 in B5: does HF3's band count follow B5?",
                  "48 33: until a wake without it; B5: until a full shutdown, or pwm-hf-default"),
    "hf1-pwm10": (((0, 0x48, (0x13,)), (7, 0xB3, PWM_HF)),
                  "HF1 mode (48 13) with this panel's B4/B5 in B3: does HF1's band count follow B3?",
                  "48 13: until a wake without it; B3: until a full shutdown, or pwm-hf1-default"),
    "pwm-hf1-default": (((7, 0xB3, PWM_HF1),), "this panel's own B3 (read 2026-12-16)",
                        "until a full shutdown (it is the power-up value anyway)"),
    "pwm-hf-default": (((7, 0xB4, PWM_HF), (7, 0xB5, PWM_HF)), "this panel's own B4 and B5 (read 2026-12-16)",
                       "until a full shutdown (it is the power-up value anyway)"),
    "vgl-7v9": (((2, 0xB8, (0x00, 0x00, 0x00) + (0x92, 0x31) * 5),),
                "AYN Odin 2 Portal pvgl-7v9 command (OTP: 72 29 x 5, AYN's 7v0)", "until a full shutdown"),
    # CE: one digit per oscillator (datasheet: OSC1 ~128 MHz, OSC2 ~155 MHz; Chipone: CE 22 = both 126 MHz).
    # The splits only use digits the vendors use (2 Chipone, 5 AYN) to find which oscillator matters.
    "osc1-126": (((0x0F, 0xCE, (0x02,)),), "CE 22 split: OSC1 digit 2 (126 MHz) only, OSC2 left at 0",
                 "until a full shutdown"),
    "osc2-126": (((0x0F, 0xCE, (0x20,)),), "CE 22 split: OSC2 digit 2 (126 MHz) only, OSC1 left at 0",
                 "until a full shutdown"),
    "osc-default": (((0x0F, 0xCE, (0x00,)),), "the panel's own CE 00 (what Fix v3.3 leaves): undoes Fix v3.5's "
                    "CE 06 for this boot, so other experiments can be tried with low-brightness colour right",
                    "until a full shutdown"),
    "osc2-ayn": (((0x0F, 0xCE, (0x50,)),), "CE 52 split: OSC2 digit 5 (AYN) only, OSC1 left at 0",
                 "until a full shutdown"),
    "osc-cal": (((0, 0x80, (0x03,)),), "ICNA3512 datasheet, user command 80h OSCCALIB: UCSCALIB1EN + "
                "UCSCALIB2EN (OSC128 and OSC155 calibration on), target selection 0; default 00 (off)",
                "until a full shutdown"),
    "gpo-tp": (((2, 0xEF, (0x00, 0x9F, 0x85, 0x86, 0x88)),),
               "Chipone OTP script and bench: REF 00 9F 85 86 88 //GPO1=Error Flag,GPO2=TE,"
               "GPO3=TP_VSYNC,GPO4=TP_HSYNC (this panel reads 00 00 00 00 00: all GPO outputs off)",
               "until a full shutdown"),
}
# 53h WRCTRL (datasheet p.173): bits 7-6 HBMMODE (gamma threshold: 0 normal, 1 HBM3, 2 HBM2, 3 HBM1 area),
# 5 BCTL (brightness control on), 3 BCDIMEN (dimming), 2 BCDCEN (DC mode, "when HWENs is 1"), 0 HBMEN.
# Every wake sends 53 61 (HBM3 area, BCTL, HBM on; r04's 69 without dimming) BEFORE the host list,
# so these replace it at each wake while selected. For greys turning blue and banding at low brightness.
WRCTRL_LASTS = "while selected: every wake sends 53 61, then this"
WRCTRL_EXPERIMENTS = {
    "wr-dc": (0x65, "53 65: as now plus BCDCEN (DC dimming mode on)"),
    "wr-normal-area": (0x21, "53 21: as now, but HBMMODE 0 (gamma threshold in the normal area, not HBM3)"),
    "wr-hbm-off": (0x20, "53 20: brightness control only, HBM off (may lower full brightness)"),
    "wr-hbm-off-dc": (0x24, "53 24: brightness control, HBM off, DC dimming mode on"),
    "wr-vendor": (0xE0, "53 E0: what AYN's and the csvke Linux drivers send (\"same as given by vendor\"): "
                        "HBMMODE 3 (HBM1 area), brightness control, HBM off, no dimming"),
    "wr-r04": (0x69, "53 69: r04's own value, dimming on (what every build before Fix v3.3 / E26 sent)"),
}
for _name, (_value, _source) in WRCTRL_EXPERIMENTS.items():
    EXPERIMENTS[_name] = (((0, 0x53, (_value,)),), "ICNA3512 datasheet 53h WRCTRL. " + _source, WRCTRL_LASTS)
# The brightness cap (2026-12-18): the panel stops getting brighter at about 51h 0x09E8. AYN's Odin 2
# Portal (Android dtsi, on-command) writes these two before its 53 E0; r04 never writes them. Both are
# working copies the panel reloads from its own memory at every power-up. Too long to send together
# (28 bytes a list), so each goes with 53 E0 on its own.
AYN_BC_CONTROL_2 = (5, 0xB3, (0x82, 0x00, 0x00, 0x99, 0x99, 0x09, 0x99, 0x00, 0x3E, 0xFE))
AYN_PWM_HBM_AREA = (7, 0xE5, (0x01,) + (0x85, 0x17) * 8)
AYN_WRCTRL = (0, 0x53, (0xE0,))
AYN_LASTS = "until a full shutdown (53h: until a wake without it)"
EXPERIMENTS.update({
    "ayn-bc": ((AYN_BC_CONTROL_2,), "AYN Odin 2 Portal: 9F 05, B3 \"BC Control 2\" (brightness control)", AYN_LASTS),
    "ayn-bc-e0": ((AYN_BC_CONTROL_2, AYN_WRCTRL), "AYN Odin 2 Portal: BC Control 2, then 53 E0, as AYN sends them",
                  AYN_LASTS),
    "ayn-hbm-area-e0": ((AYN_PWM_HBM_AREA, AYN_WRCTRL),
                        "AYN Odin 2 Portal: 9F 07, E5 \"PWM HBM Area Control\", then 53 E0, as AYN sends them",
                        AYN_LASTS),
    # Content limit (2026-12-18): ACL/MCL changed nothing on full white. Does the panel even keep them?
    # Select this, wake once, then panel-read --preset brightness: 56 should read 03 40 and 5E 00 40.
    "acl-mcl-check": ((AYN_WRCTRL, (0, 0x55, (0x03, 0x40)), (0, 0x5D, (0x00, 0x40))),
                      "ICNA3512 datasheet 55h WRACL (rate 3, value 64) and 5Dh WRMCL (64), after 53 E0: "
                      "to read back with panel-read --preset brightness",
                      "until the panel powers off (53h: until a wake without it)"),
    # Group 12 (9F 0C) IRC volatile-RAM proof-of-concept (Gamma3512.dll Form_IRC; DeckSight OTP read 2027-01-01):
    # B7 OTP is F3 C0 C0 1B 1B 00 00 (Data Remap already enabled at 0.9375x), C0=00, C2=00 00 02 81 06 DD, C3=20 40 80.
    "irc-remap-half": (((12, 0xB7, (0xA3, 0x00, 0x00, 0x1B, 0x1B, 0x00, 0x00)),),
                       "Group 12 B7 Data Remap: DT_RM_GAIN1/2=0x200 (0.50x code, ~22% light), DT_BOIS_SEL=1, DT_RM_EN=1",
                       "until a full shutdown or irc-remap-default"),
    "irc-remap-off": (((12, 0xB7, (0xF2, 0xC0, 0xC0, 0x1B, 0x1B, 0x00, 0x00)),),
                      "Group 12 B7 Data Remap: DT_RM_EN=0 (disables OTP L255->L239 remap)",
                      "until a full shutdown or irc-remap-default"),
    "irc-remap-default": (((12, 0xB7, (0xF3, 0xC0, 0xC0, 0x1B, 0x1B, 0x00, 0x00)),),
                          "DeckSight OTP Group 12 B7 read back 2027-01-01",
                          "until a full shutdown (it is the power-up value)"),
    "irc-9b-check-0": (((12, 0x9B, (0x00,)), (12, 0xC6, (0x33, 0xFF, 0xFF) * 5), (12, 0x9B, (0x00,))),
                       "Group 12 C6 (GC0) bytes 0-14 = 0x3FF (unity), then 9B reset to 0",
                       "until a full shutdown"),
    "irc-9b-check-1": (((12, 0x9B, (0x0F,)), (12, 0xC6, (0x22, 0x00, 0x00) * 5), (12, 0x9B, (0x00,))),
                       "Group 12 C6 (GC0) bytes 15-29 = 0x200 via 9B 0F offset, then 9B reset to 0",
                       "until a full shutdown"),
    "irc-gc-on": (((12, 0xC2, (0x07, 0xFF, 0x07, 0xFF, 0x07, 0xFF)), (12, 0xC3, (0x20, 0x50, 0x90)), (12, 0xC0, (0x01,))),
                  "Group 12 IRC-GC on: pin DBV0, APL_SET=0x20/0x50/0x90 (~12.5/31/56%), GC_EN=1 (load C6-C8 first!)",
                  "until a full shutdown or irc-gc-off"),
    "irc-gc-off": (((12, 0xC0, (0x00,)), (12, 0xC2, (0x00, 0x00, 0x02, 0x81, 0x06, 0xDD)), (12, 0xC3, (0x20, 0x40, 0x80))),
                   "Group 12 IRC-GC off + DeckSight OTP C2/C3 read back 2027-01-01",
                   "until a full shutdown (it is the power-up value)"),
    "irc-gc-only": (((12, 0xC0, (0x01,)),),
                    "Single-wake check: GC_EN=1 with OTP 0x7FF tables (set brightness slider ~25-30% first)",
                    "while selected (Sleep In reloads group 12 from OTP; select off + one wake restores normal)"),
    "irc-gc-poc": (((12, 0xC2, (0x07, 0xFF, 0x07, 0xFF, 0x07, 0xFF)), (12, 0xC8, (0x11, 0x00, 0x00) * 3), (12, 0xC0, (0x01,))),
                   "Single-wake proof-of-concept: pin DBV0, set GC2 (C8, APL>=50%) taps 0-5 to 0x100 (0.25x), GC_EN=1",
                   "while selected (Sleep In reloads group 12 from OTP; select off + one wake restores normal)"),
    "irc-gc-poc-dbv2": (((12, 0xC2, (0x00, 0x00, 0x00, 0x00, 0x00, 0x00)), (12, 0xCE, (0x11, 0x00, 0x00) * 3), (12, 0xC0, (0x01,))),
                        "Single-wake proof-of-concept: pin DBV2, set GC8 (CE, APL>=50%) taps 0-5 to 0x100 (0.25x), GC_EN=1",
                        "while selected (Sleep In reloads group 12 from OTP; select off + one wake restores normal)"),
})


class WriteError(Exception):
    pass


def parse_entry(text):
    match = re.fullmatch(r"([0-9A-Fa-f]{1,2}):([0-9A-Fa-f]{2}):((?:[0-9A-Fa-f]{2},)*[0-9A-Fa-f]{2})", text)
    if not match:
        raise WriteError(f"{text!r}: give GROUP:COMMAND:P1,P2,... in hex (e.g. 7:B2:04,10,08,0C,04,00,C4)")
    group, command = int(match.group(1), 16), int(match.group(2), 16)
    parameters = tuple(int(b, 16) for b in match.group(3).split(","))
    if (group, command) not in REGISTERS:
        raise WriteError(f"group {group} {command:02X}h isn't one of the presets' registers: "
                         + ", ".join(f"{g}:{c:02X}" for g, c in sorted(REGISTERS)))
    if len(parameters) != REGISTERS[group, command]:
        raise WriteError(f"group {group} {command:02X}h takes {REGISTERS[group, command]} parameters "
                         f"(as AYN sends it), not {len(parameters)}")
    return group, command, parameters


def describe(writes):
    return "; ".join(f"9F {g:02X}, {c:02X} " + " ".join(f"{p:02X}" for p in params) for g, c, params in writes)


def decode_list(raw):
    writes, at = [], 0
    while at < len(raw) and raw[at] >= 2 and at + 1 + raw[at] <= len(raw):
        n = raw[at]
        writes.append((raw[at + 1], raw[at + 2], tuple(raw[at + 3:at + 1 + n])))
        at += 1 + n
    return writes


def selection_name(select):
    if select == OFF:
        return "off"
    if select == HOST_LIST:
        return "your list"
    if 1 <= select <= len(ocm_patch.WRITE_PRESETS):
        return ocm_patch.WRITE_PRESETS[select - 1][0]
    return f"{select:#04x} (not a preset: nothing is sent)"


class Bridge:
    def __init__(self):
        from . import panel_read
        self.reader = panel_read.Bridge.__new__(panel_read.Bridge)
        from . import bridge as flash, brightness
        self.reader.aux = brightness.Aux(brightness.find_aux())
        self.reader.mailbox = flash.Mailbox()
        try:
            flash.preflight(self.reader.mailbox)
            self.build = self.reader.build = self.reader.mailbox.read8(0x01, 0x99)
        except BaseException:
            self.close()
            raise
        if self.build not in BUILDS:
            self.close()
            raise WriteError(f"needs Fix v3.8 (build 0xce), E42 (0xcd), E41 (0xcc), E40 (0xcb), Fix v3.7 (0xca), Fix v3.6 (0xc4), E35 (0xc5), E36 (0xc6), E37 (0xc7), E38 (0xc8), E39 (0xc9), E34 (0xc3), E33 (0xc2), E29 (0xfd) or Fix v3.5 (0xfe); "
                             f"this one is {self.build:#04x}")

    def close(self):
        self.reader.close()

    def read(self, address, length):
        return self.reader.ram(address & 0xFF, length)

    def write(self, address, raw):
        return self.reader.write_ram(address, raw)


def send_list(bridge, writes):
    """Select writes (a list of (group, command, parameters)) for every wake; [] selects off."""
    if not writes:
        return bridge.write(SELECT, bytes([OFF]))
    raw = ocm_patch.encode_writes(writes, ocm_patch.TESTS_LIST_MAX)
    bridge.write(SELECT, bytes([OFF]))                  # never half a list at a wake
    how = bridge.write(LIST, raw)
    bridge.write(SELECT, bytes([HOST_LIST]))
    return how


def when_name(value):
    return next((name for name, (v, _) in WHEN_NAMES.items() if v == value), f"{value:#04x} (no such slot: nothing is sent)")


def set_when(bridge, name):
    """E34: choose the wake slot for the writes; other builds only have "init"."""
    if bridge.build not in DIAG_BUILDS:
        if name != "init":
            raise WriteError(f"choosing when needs E34, Fix v3.6 or E35; this one is {bridge.build:#04x}")
        return None
    return bridge.write(WHEN, bytes([WHEN_NAMES[name][0]]))


def sent_count(bridge):
    """Wakes that sent the selected writes since power-up (8-bit, wraps)."""
    return bridge.read(SENT, 1)[0]


def cmd_status(bridge, args):
    select = bridge.read(SELECT, 1)[0]
    print(f"selected: {selection_name(select)}")
    if select == HOST_LIST:
        print("  " + describe(decode_list(bridge.read(LIST, ocm_patch.TESTS_LIST_MAX))))
    elif 1 <= select <= len(ocm_patch.WRITE_PRESETS):
        print("  " + describe(ocm_patch.WRITE_PRESETS[select - 1][1]))
    print(f"wakes that sent writes since power-up: {bridge.read(SENT, 1)[0]} (8-bit)")
    if bridge.build in DIAG_BUILDS:
        name = when_name(bridge.read(WHEN, 1)[0])
        print(f"sent: {name}" + (f" ({WHEN_NAMES[name][1]})" if name in WHEN_NAMES else ""))


def cmd_when(bridge, args):
    how = set_when(bridge, args.slot)
    print(f"writes go ({how}): {args.slot}: {WHEN_NAMES[args.slot][1]}")
    print("This stays until the bridge powers off (system sleep, Game/Desktop switch, shutdown); back to init then.")
    after_write()


def cmd_select(bridge, args):
    names = [name for name, _ in ocm_patch.WRITE_PRESETS]
    select = OFF if args.preset == "off" else names.index(args.preset) + 1
    how = bridge.write(SELECT, bytes([select]))
    print(f"selected ({how}): {selection_name(select)}")
    after_write()


def cmd_try(bridge, args):
    writes = [w for name in args.names for w in EXPERIMENTS[name][0]]
    how = send_list(bridge, writes)
    print(f"selected ({how}): {' + '.join(args.names)}: {describe(writes)}")
    for name in args.names:
        print(f"  {name}: lasts {EXPERIMENTS[name][2]}")
    after_write()


def cmd_list(bridge, args):
    writes = [parse_entry(e) for e in args.entries]
    how = send_list(bridge, writes)
    print(f"list written ({how}) and selected: {describe(writes)}")
    after_write()


def parse_osc(text):
    """One CE value (two hex digits: OSC2, OSC1). No vendor documents digits other than
    0, 2 and 5; anything is volatile (a full shutdown brings back 00)."""
    if not re.fullmatch(r"(0x)?[0-9A-Fa-f]{1,2}", text):
        raise WriteError(f"{text!r}: give CE as hex, e.g. 03 (OSC2 digit 0, OSC1 digit 3)")
    return int(text, 16)


def pack_flat_gc_table(tap):
    """Pack one 11-bit IRC-GC gain (0..0x7FF; 0x400 = 1.0x, 0x3FF = unity reset) into 54 bytes (36 taps)."""
    if not isinstance(tap, int) or isinstance(tap, bool) or not 0 <= tap <= 0x7FF:
        raise WriteError(f"{tap!r}: IRC-GC tap must be 0..0x7FF (0..2047)")
    b0 = ((tap & 0x700) >> 4) | ((tap & 0x700) >> 8)
    b1 = tap & 0xFF
    return bytes((b0, b1, b1)) * 18


def irc_table_chunks(reg, tap):
    """Split one 54-byte group 12 GC table (0xC6..0xCE) into <=26-byte wake lists using 9B parameter offsets.
    Each wake list ends with 9B 00 so the offset never leaks into the rest of the wake sequence."""
    if not 0xC6 <= reg <= 0xCE:
        raise WriteError(f"{reg:#04x}: expected GC table register 0xC6..0xCE")
    table = pack_flat_gc_table(tap)
    chunks = []
    for off in range(0, len(table), 15):
        part = tuple(table[off:off + 15])
        chunks.append(((12, 0x9B, (off,)), (12, reg, part), (12, 0x9B, (0x00,))))
    return tuple(chunks)


def parse_tap(text):
    """Parse an 11-bit IRC-GC tap in hex (0x3FF) or decimal (1023)."""
    try:
        val = int(text, 0)
    except ValueError as err:
        raise WriteError(f"{text!r}: give an integer tap 0..0x7FF (e.g. 0x3FF or 512)") from err
    if not 0 <= val <= 0x7FF:
        raise WriteError(f"{text!r}: IRC-GC tap must be 0..0x7FF (0..2047)")
    return val


def parse_apl(text):
    """Parse 3 comma-separated hex bytes for group 12 C3 (APL_SET0..2)."""
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 3 or not all(re.fullmatch(r"[0-9A-Fa-f]{1,2}", p) for p in parts):
        raise WriteError(f"{text!r}: give 3 comma-separated hex bytes, e.g. 20,50,90")
    return tuple(int(p, 16) for p in parts)


def build_irc_load_steps(gc0, gc1, gc2, apl, enable=False):
    """Build validated <=TESTS_LIST_MAX wake lists to load flat C6/C7/C8 (DBV0) and optionally enable IRC-GC."""
    steps = []
    for reg, tap in ((0xC6, gc0), (0xC7, gc1), (0xC8, gc2)):
        steps.extend(irc_table_chunks(reg, tap))
    if enable:
        steps.append(((12, 0xC2, (0x07, 0xFF, 0x07, 0xFF, 0x07, 0xFF)), (12, 0xC3, tuple(apl)), (12, 0xC0, (0x01,))))
    for step in steps:
        ocm_patch.encode_writes(step, ocm_patch.TESTS_LIST_MAX)
    return steps


def cmd_irc_load(bridge, args):
    gc0, gc1, gc2 = parse_tap(args.gc0), parse_tap(args.gc1), parse_tap(args.gc2)
    apl = parse_apl(args.apl)
    steps = build_irc_load_steps(gc0, gc1, gc2, apl, args.enable)
    total = len(steps)
    enabled_ok = False
    try:
        for i, step in enumerate(steps, 1):
            label = "enable IRC-GC" if args.enable and i == total else f"chunk {i}/{total}"
            before = sent_count(bridge)
            how = send_list(bridge, step)
            print(f"[{i}/{total}] armed ({how}) {label}: {describe(step)}", flush=True)
            if args.wake_cmd:
                res = subprocess.run(args.wake_cmd, shell=True)
                if res.returncode != 0:
                    print(f"  warning: --wake-cmd exited {res.returncode}", flush=True)
            else:
                print("  trigger one panel wake now (change refresh rate or screen off/on)...", flush=True)
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                if (sent_count(bridge) - before) % 256 > 0:
                    break
                time.sleep(0.25)
            else:
                raise WriteError(f"timed out after {args.timeout:.0f}s waiting for wake on step {i}/{total}")
            print(f"  sent ({label})", flush=True)
        enabled_ok = args.enable
    finally:
        if not enabled_ok:
            send_list(bridge, [])
            print("panel-write list cleared (off).")
        else:
            print("IRC-GC enabled (volatile RAM, cleared on power-off).")
            print("To turn off: sudo python3 firmware/tools/decksight.py panel-write try irc-gc-off")
            print("  (wake once), then: sudo python3 firmware/tools/decksight.py panel-write select off")


def cmd_osc(bridge, args):
    value = parse_osc(args.value)
    writes = [(0x0F, 0xCE, (value,))]
    how = send_list(bridge, writes)
    print(f"selected ({how}): oscillators CE {value:02X} (OSC2 digit {value >> 4:X}, OSC1 digit {value & 15:X}): "
          f"{describe(writes)}")
    print("  lasts until a full shutdown; check it landed with: panel-read request --preset osc, a wake, results")
    after_write()


def after_write():
    print("Takes effect at the next panel wake: change the refresh rate once, or turn the screen off and on.")
    print("Check with: sudo python3 firmware/tools/decksight.py panel-write status  (the wake count goes up)")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py panel-write", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("presets", help="list the presets (no sudo)")
    sub.add_parser("experiments", help="list the named experiments for `try` (no sudo)")
    tr = sub.add_parser("try", help="send named experiments (several can be combined)")
    tr.add_argument("names", nargs="+", choices=tuple(EXPERIMENTS))
    osc = sub.add_parser("osc", help="send one oscillator value (group F CE), e.g. 03; undocumented "
                                     "digits: volatile, a full shutdown restores 00")
    osc.add_argument("value", metavar="CE")
    sub.add_parser("status", help="what is selected, and how many wakes sent it")
    wh = sub.add_parser("when", help="E34: where in the wake the writes go (default init)")
    wh.add_argument("slot", choices=tuple(WHEN_NAMES))
    sel = sub.add_parser("select", help="choose a preset, or off")
    sel.add_argument("preset", choices=[name for name, _ in ocm_patch.WRITE_PRESETS] + ["off"])
    lst = sub.add_parser("list", help="send your own values to the presets' registers")
    lst.add_argument("entries", nargs="+", metavar="GROUP:CMD:P1,P2,...")
    irc = sub.add_parser("irc-load", help="load flat group 12 C6-C8 (GC0-GC2, DBV0) via 9B offsets")
    irc.add_argument("--gc0", default="0x3FF", help="APL0 tap 0..0x7FF (default 0x3FF = unity)")
    irc.add_argument("--gc1", default="0x300", help="APL1 tap 0..0x7FF (default 0x300 = 0.75x)")
    irc.add_argument("--gc2", default="0x200", help="APL2 tap 0..0x7FF (default 0x200 = 0.50x)")
    irc.add_argument("--apl", default="20,50,90", help="3 hex bytes for C3 APL_SET0..2 (default 20,50,90)")
    irc.add_argument("--enable", action="store_true", help="pin DBV0 and set C0=01 after loading C6-C8")
    irc.add_argument("--wake-cmd", default="", help="optional shell command run to trigger each wake")
    irc.add_argument("--timeout", type=float, default=60.0, help="seconds to wait per wake (default 60)")
    irc.add_argument("--dry-run", action="store_true", help="print all chunks and sizes without sudo")
    args = parser.parse_args(argv)
    if args.command == "presets":
        for number, (name, writes) in enumerate(ocm_patch.WRITE_PRESETS, 1):
            print(f"  {number} {name:15} {describe(writes)}")
        return 0
    if args.command == "experiments":
        for name, (writes, source, lasts) in EXPERIMENTS.items():
            print(f"  {name:9} {describe(writes)}\n            source: {source}\n            lasts: {lasts}")
        return 0
    try:
        if args.command == "try":
            ocm_patch.encode_writes([w for n in args.names for w in EXPERIMENTS[n][0]], ocm_patch.TESTS_LIST_MAX)
        if args.command == "osc":
            parse_osc(args.value)
        if args.command == "list":              # check before touching anything
            ocm_patch.encode_writes([parse_entry(e) for e in args.entries], ocm_patch.TESTS_LIST_MAX)
        if args.command == "irc-load":
            gc0, gc1, gc2 = parse_tap(args.gc0), parse_tap(args.gc1), parse_tap(args.gc2)
            apl = parse_apl(args.apl)
            steps = build_irc_load_steps(gc0, gc1, gc2, apl, args.enable)
            if args.dry_run:
                for i, step in enumerate(steps, 1):
                    raw = ocm_patch.encode_writes(step, ocm_patch.TESTS_LIST_MAX)
                    print(f"  [{i}/{len(steps)}] ({len(raw)}B) {describe(step)}")
                return 0
    except (WriteError, ocm_patch.PatchError) as error:
        sys.exit(f"error: {error}")
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    try:
        bridge = Bridge()
    except (WriteError, OSError) as error:
        sys.exit(f"error: {error}")
    try:
        {"status": cmd_status, "select": cmd_select, "list": cmd_list, "try": cmd_try,
         "osc": cmd_osc, "when": cmd_when, "irc-load": cmd_irc_load}[args.command](bridge, args)
    except (WriteError, OSError) as error:
        sys.exit(f"error: {error}")
    finally:
        bridge.close()
    return 0
