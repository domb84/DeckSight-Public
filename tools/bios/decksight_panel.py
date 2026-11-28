"""DeckSight panel definition: the single source for every EC table in the BIOS.

Everything DeckSight changes in the stock Steam Deck EC firmware is generated
from the named values in this file:

  * EDID (base block + CTA-861 extension)          -> build_edid()
  * ANX DPCD capability table                      -> dpcd_table()
  * ANX OCM panel table (timing, lanes, DSI mode)  -> ocm_table()
  * Panel DCS power-on sequence                    -> mipi_records()

`PanelConfig()` with no arguments is the DeckSight r04 baseline. The builder
(decksight_bios.py) and its test (test_decksight_bios.py) check that this
baseline reproduces r04 byte-for-byte; firmware fixes are expressed as changes
to a PanelConfig, never as hand-edited bytes.

Panel identification (inferred, see GREEN-CAST-FINDINGS.md): Chipone ICNA3512
DDIC, probably a Tianma 7.2" 1080x1920 AMOLED (the AYN Odin 2 Portal panel).
Register names for the ANX7580 come from BiosMaker/chicago_registers.h.
"""

from dataclasses import dataclass, field, replace

# ---------------------------------------------------------------------------
# EDID
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DetailedTiming:
    pixel_clock_khz: int
    h_active: int
    h_front: int
    h_sync: int
    h_back: int
    v_active: int
    v_front: int
    v_sync: int
    v_back: int
    width_mm: int
    height_mm: int
    flags: int = 0x1E  # digital separate sync, +hsync, +vsync

    def encode(self) -> bytes:
        h_blank = self.h_front + self.h_sync + self.h_back
        v_blank = self.v_front + self.v_sync + self.v_back
        return bytes([
            (self.pixel_clock_khz // 10) & 0xFF, (self.pixel_clock_khz // 10) >> 8,
            self.h_active & 0xFF, h_blank & 0xFF,
            ((self.h_active >> 8) << 4) | (h_blank >> 8),
            self.v_active & 0xFF, v_blank & 0xFF,
            ((self.v_active >> 8) << 4) | (v_blank >> 8),
            self.h_front & 0xFF, self.h_sync & 0xFF,
            ((self.v_front & 0xF) << 4) | (self.v_sync & 0xF),
            ((self.h_front >> 8) << 6) | ((self.h_sync >> 8) << 4)
            | ((self.v_front >> 4) << 2) | (self.v_sync >> 4),
            self.width_mm & 0xFF, self.height_mm & 0xFF,
            ((self.width_mm >> 8) << 4) | (self.height_mm >> 8),
            0, 0, self.flags,
        ])


@dataclass(frozen=True)
class EdidConfig:
    manufacturer: str = "DSO"            # self-assigned, not a registered PnP ID
    product_code: int = 0x5001           # 20481
    serial: int = 1
    week: int = 1
    year: int = 2025
    # Video input 0xA5: digital, 8 bits per colour, DisplayPort interface.
    bits_per_colour_code: int = 0b010    # 8 bpc
    interface_code: int = 0b0101         # DisplayPort
    width_cm: int = 9
    height_cm: int = 16
    gamma: float = 2.20
    # Feature support 0x17: RGB 4:4:4 + YCrCb 4:2:2, sRGB default,
    # preferred timing in DTD 1, continuous frequency.
    colour_formats_code: int = 0b10
    srgb_default: bool = True
    preferred_timing_native: bool = True
    continuous_frequency: bool = True
    # 10-bit chromaticity codes (value / 1024). r04 values:
    # R 0.6816,0.3154  G 0.2402,0.7158  B 0.1376,0.0458  W 0.3095,0.3164
    chromaticity: tuple = (698, 323, 246, 733, 141, 47, 317, 324)
    timing: DetailedTiming = DetailedTiming(
        pixel_clock_khz=143180,              # 60.000335 Hz
        h_active=1080, h_front=32, h_sync=8, h_back=100,
        v_active=1920, v_front=8, v_sync=2, v_back=26,
        width_mm=90, height_mm=160,
    )
    product_name: str = "DeckSight"
    # CTA-861 HDR static metadata: SDR gamma + SMPTE ST2084, type 1,
    # max/max-frame-average luminance code 106 (~497 cd/m2), min 0.
    hdr_eotfs: int = 0b0101
    hdr_metadata_types: int = 0b01
    hdr_max_luminance: int = 106
    hdr_max_frame_average: int = 106
    hdr_min_luminance: int = 0
    # Optional CTA Colorimetry Data Block flags (byte 3), e.g. 0x80 = BT2020RGB.
    # r04 has none; KWin needs BT2020 here to offer HDR in Desktop mode.
    colorimetry: int | None = None


def _manufacturer_id(code: str) -> bytes:
    value = 0
    for character in code:
        value = (value << 5) | (ord(character) - ord("A") + 1)
    return value.to_bytes(2, "big")


def _checksum(block: bytearray) -> None:
    block[127] = (-sum(block[:127])) & 0xFF


def _descriptor_text(tag: int, text: str) -> bytes:
    body = text.encode("ascii")[:13]
    if len(body) < 13:
        body += b"\n" + b" " * (12 - len(body))
    return bytes([0, 0, 0, tag, 0]) + body


def build_edid(config: EdidConfig = EdidConfig()) -> bytes:
    base = bytearray(128)
    base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[8:10] = _manufacturer_id(config.manufacturer)
    base[10:12] = config.product_code.to_bytes(2, "little")
    base[12:16] = config.serial.to_bytes(4, "little")
    base[16] = config.week
    base[17] = config.year - 1990
    base[18:20] = b"\x01\x04"  # EDID 1.4
    base[20] = 0x80 | (config.bits_per_colour_code << 4) | config.interface_code
    base[21] = config.width_cm
    base[22] = config.height_cm
    base[23] = round(config.gamma * 100) - 100
    base[24] = ((config.colour_formats_code << 3) | (config.srgb_default << 2)
                | (config.preferred_timing_native << 1) | config.continuous_frequency)
    rx, ry, gx, gy, bx, by, wx, wy = config.chromaticity
    base[25] = ((rx & 3) << 6) | ((ry & 3) << 4) | ((gx & 3) << 2) | (gy & 3)
    base[26] = ((bx & 3) << 6) | ((by & 3) << 4) | ((wx & 3) << 2) | (wy & 3)
    base[27:35] = bytes(v >> 2 for v in config.chromaticity)
    base[35:38] = b"\x00\x00\x00"           # no established timings
    base[38:54] = b"\x01\x01" * 8           # no standard timings
    base[54:72] = config.timing.encode()
    base[72:90] = _descriptor_text(0xFC, config.product_name)
    # descriptors 3 and 4 left as 18 zero bytes, as in r04
    base[126] = 1                           # one extension block
    _checksum(base)

    data_blocks = bytearray()
    data_blocks += bytes([0xE0 | 6, 0x06, config.hdr_eotfs, config.hdr_metadata_types,
                          config.hdr_max_luminance, config.hdr_max_frame_average,
                          config.hdr_min_luminance])
    if config.colorimetry is not None:
        data_blocks += bytes([0xE0 | 3, 0x05, config.colorimetry, 0x00])
    cta = bytearray(128)
    cta[0:4] = bytes([0x02, 0x03, 4 + len(data_blocks), 0x00])
    cta[4:4 + len(data_blocks)] = data_blocks
    _checksum(cta)
    return bytes(base + cta)


# ---------------------------------------------------------------------------
# ANX7580 DPCD capability table (EC offset 0x6965)
# ---------------------------------------------------------------------------

SLAVEID_DPCD = 0x10  # DPCD 0x0xx; 0x11 addresses DPCD 0x1xx


@dataclass(frozen=True)
class DpcdConfig:
    # (DPCD address, value). The EC writes each to ANX slave 0x10 + (addr >> 8).
    entries: tuple = (
        (0x001, 0x0A),  # MAX_LINK_RATE: 2.7 Gbps (stock 0x06)
        (0x002, 0x82),  # MAX_LANE_COUNT: 2 lanes, enhanced framing
        (0x100, 0x14),  # LINK_BW_SET 0x14 (stock 0x06). Note: 0x14 is 5.4 Gbps,
                        # above MAX_LINK_RATE; kept as r04 has it.
        (0x101, 0x82),  # LANE_COUNT_SET: 2 lanes, enhanced framing
        (0x103, 0x01),  # TRAINING_LANE0_SET
        (0x104, 0x01),  # TRAINING_LANE1_SET
        (0x105, 0x01),  # TRAINING_LANE2_SET
        (0x106, 0x01),  # TRAINING_LANE3_SET
    )


def dpcd_table(config: DpcdConfig) -> bytes:
    out = bytearray()
    for address, value in config.entries:
        out += bytes([SLAVEID_DPCD + (address >> 8), address & 0xFF, value])
    return bytes(out) + b"\xff\xff\xff"


# ---------------------------------------------------------------------------
# ANX7580 OCM panel table (EC offset 0x69AE), SLAVEID_SPI registers
# ---------------------------------------------------------------------------

SW_H_ACTIVE, SW_HFP, SW_HSYNC, SW_HBP = 0xA0, 0xA2, 0xA4, 0xA6
SW_V_ACTIVE, SW_VFP, SW_VSYNC, SW_VBP = 0xA8, 0xAA, 0xAC, 0xAE
SW_PANEL_FRAME_RATE = 0x9D
MISC_NOTIFY_OCM0, MISC_NOTIFY_OCM1 = 0x9E, 0x9F
SW_PANEL_INFO_0, SW_PANEL_INFO_1 = 0xB0, 0xB1

# REG_PANEL_TRANS_MODE (SW_PANEL_INFO_1 bits 3:2), DesignWare DSI encoding
NON_BURST_SYNC_PULSES = 0
NON_BURST_SYNC_EVENTS = 1
BURST = 2

PANEL_ORDER = 0x01
PANEL_DSC_MODE = 0x02
VIDEO_BIST_MODE = 0x20
SET_DPHY_TIMING = 0x40


@dataclass(frozen=True)
class OcmConfig:
    """Timing the ANX generates on the DSI side (not the host eDP mode)."""
    h_active: int = 1080
    h_front: int = 136
    h_sync: int = 1
    h_back: int = 24
    v_active: int = 1920
    v_front: int = 20
    v_sync: int = 1
    v_back: int = 15
    frame_rate: int = 80
    # SW_PANEL_INFO_0 = 0x0C
    panel_count_code: int = 0
    mipi_port_code: int = 0
    lanes: int = 4
    panel_video_mode_code: int = 0
    # SW_PANEL_INFO_1 = 0x44 (stock Steam Deck LCD: 0x48, burst)
    trans_mode: int = NON_BURST_SYNC_EVENTS
    panel_order: bool = False
    dsc: bool = False
    video_bist: bool = False
    set_dphy_timing: bool = True
    notify_ocm1: int = 0x7B
    notify_ocm0: int = 0xC0

    def info0(self) -> int:
        return ((self.panel_count_code << 6) | (self.mipi_port_code << 4)
                | ((self.lanes - 1) << 2) | self.panel_video_mode_code)

    def info1(self) -> int:
        return ((self.trans_mode << 2) | (PANEL_ORDER if self.panel_order else 0)
                | (PANEL_DSC_MODE if self.dsc else 0)
                | (VIDEO_BIST_MODE if self.video_bist else 0)
                | (SET_DPHY_TIMING if self.set_dphy_timing else 0))


def ocm_table(config: OcmConfig) -> bytes:
    pairs = []
    for register, value in ((SW_H_ACTIVE, config.h_active), (SW_HFP, config.h_front),
                            (SW_HSYNC, config.h_sync), (SW_HBP, config.h_back),
                            (SW_V_ACTIVE, config.v_active), (SW_VFP, config.v_front),
                            (SW_VSYNC, config.v_sync), (SW_VBP, config.v_back)):
        pairs += [(register, value & 0xFF), (register + 1, value >> 8)]
    pairs += [
        (SW_PANEL_FRAME_RATE, config.frame_rate),
        (SW_PANEL_INFO_0, config.info0()),
        (SW_PANEL_INFO_1, config.info1()),
        (MISC_NOTIFY_OCM1, config.notify_ocm1),   # notify last: OCM applies the table
        (MISC_NOTIFY_OCM0, config.notify_ocm0),
    ]
    return b"".join(bytes(pair) for pair in pairs) + b"\xff\xff"


# ---------------------------------------------------------------------------
# Panel DCS power-on sequence (EC offset 0x6E55)
# ---------------------------------------------------------------------------
# The EC walks 5-byte records (register, 32-bit value, stored big-endian) and
# writes each value to DesignWare DSI host register `register` on ANX slave
# 0xC0. 0x6C = GEN_HDR, 0x70 = GEN_PLD_DATA, 0xAA = delay (ms), 0xFF = end.

GEN_HDR, GEN_PLD_DATA, DELAY, END = 0x6C, 0x70, 0xAA, 0xFF
DT_DCS_SHORT_WRITE_0 = 0x05
DT_DCS_SHORT_WRITE_1 = 0x15
DT_DCS_LONG_WRITE = 0x39
DT_COMPRESSION_MODE = 0x07


def dcs(command: int, *parameters: int, long: bool = False) -> tuple:
    return ("dcs", command, tuple(parameters), long)


def delay_ms(milliseconds: int) -> tuple:
    return ("delay", milliseconds)


def compression_mode(enable: int) -> tuple:
    return ("compression", enable)


def default_dcs_sequence(rate_select: int = 0x03) -> tuple:
    """r04 power-on sequence. ICNA35xx register meanings from the Linux
    panel-chipone-icna35xx driver where known, otherwise unknown."""
    return (
        dcs(0x9C, 0xA5, 0xA5),               # ICNA35xx vendor unlock
        dcs(0x11),                           # exit_sleep_mode
        delay_ms(60),
        dcs(0x48, rate_select),              # ICNA35xx refresh-rate select (Linux: 0x20 = 165 Hz on ICNA3512)
        dcs(0x53, 0x69),                     # write_control_display (Linux driver uses 0xE0)
        dcs(0x51, 0x09, 0x00, 0x00, 0x00, 0x00),  # set_display_brightness (6-byte form)
        dcs(0x34),                           # set_tear_off
        dcs(0x44, 0x00, 0x10),               # set_tear_scanline 16
        dcs(0x35),                           # set_tear_on
        compression_mode(1),
        compression_mode(0),                 # DSC off: uncompressed RGB888
        dcs(0xFD, 0x5A, 0x5A),               # ICNA35xx vendor unlock (second key)
        dcs(0x9F, 0x02),                     # page select 2
        dcs(0xED, 0x00, 0x30),               # page 2 register 0xED (unknown)
        dcs(0x9F, 0x01),                     # page select 1
        dcs(0xB4, 0x10, 0x00, 0x00, 0x03, 0x10),  # page 1 register 0xB4 (unknown)
        dcs(0x29),                           # set_display_on
    )


def mipi_records(sequence) -> list:
    records = []
    for item in sequence:
        kind = item[0]
        if kind == "delay":
            records.append((DELAY, item[1]))
        elif kind == "compression":
            records.append((GEN_HDR, (item[1] << 8) | DT_COMPRESSION_MODE))
        elif kind == "dcs":
            _, command, parameters, force_long = item
            if not parameters and not force_long:
                records.append((GEN_HDR, (command << 8) | DT_DCS_SHORT_WRITE_0))
            elif len(parameters) == 1 and not force_long:
                records.append((GEN_HDR, (parameters[0] << 16) | (command << 8)
                                | DT_DCS_SHORT_WRITE_1))
            else:
                payload = bytes([command, *parameters])
                for offset in range(0, len(payload), 4):
                    word = payload[offset:offset + 4].ljust(4, b"\0")
                    records.append((GEN_PLD_DATA, int.from_bytes(word, "little")))
                records.append((GEN_HDR, (len(payload) << 8) | DT_DCS_LONG_WRITE))
        else:
            raise ValueError(f"unknown DCS sequence item {item!r}")
    records.append((END, 0))
    return records


def encode_mipi(records, byteswap: bool = False) -> bytes:
    out = bytearray()
    for register, value in records:
        raw = value.to_bytes(4, "big")
        out += bytes([register]) + (raw[::-1] if byteswap else raw)
    return bytes(out)


# ---------------------------------------------------------------------------
# Whole-panel configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PanelConfig:
    edid: EdidConfig = EdidConfig()
    edid_override: bytes | None = None       # raw 256-byte EDID file instead of `edid`
    dpcd: DpcdConfig = DpcdConfig()
    ocm: OcmConfig = OcmConfig()
    dcs_sequence: tuple = field(default_factory=default_dcs_sequence)
    display_id: int = 1                      # selects the 0x6E55 DCS table in the EC

    def edid_bytes(self) -> bytes:
        data = self.edid_override if self.edid_override is not None else build_edid(self.edid)
        if len(data) != 256:
            raise ValueError("EDID must be 256 bytes (base block + one extension)")
        return data


BASELINE_R04 = PanelConfig()

__all__ = [name for name in dir() if not name.startswith("_")] + ["replace"]
