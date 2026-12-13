#!/usr/bin/env python3
"""Read the DeckSight ANX MIPI transmitter state through the EC mailbox.

The firmware exposes the ANX register mailbox at physical address
0xFE700B00. This client reads documented MIPI transmitter and DesignWare DSI
registers. It does not send DCS commands or change bridge/panel configuration
unless --panel-dcs-read is explicitly supplied. The optional error-latch read
acknowledges the bridge's latched DSI errors, so use it once per bad-state
reproduction and record its output. --phy-config only reads D-PHY lane count,
PHY timing, clock divider and chunking registers.
"""

import argparse
import mmap
import os
import random
import subprocess
import sys
import time

EC_PAGE = 0xFE700000
XECB_OFFSET = 0xB00
PAGE_SIZE = 0x1000
ANXC = XECB_OFFSET + 0xA4
ANXD = XECB_OFFSET + 0xA5
ANXO = XECB_OFFSET + 0xA6
ANWD = XECB_OFFSET + 0xA7
ANRD = XECB_OFFSET + 0xAB
READ8_COMMAND = 0x81
READ32_COMMAND = 0x83
WRITE32_COMMAND = 0x84
MIPI_CONTROL_SLAVE = 0x08
MIPI_PORT0_SLAVE = 0xC0
MIPI_TX_SELECT = 0x19
MIPI_TX_STATE = 0x22
MIPI_TX_INTERRUPT = 0x23
DSI_CMD_PKT_STATUS = 0x74
DSI_PHY_STATUS = 0xB0
DSI_INT_STATUS0 = 0xBC
DSI_INT_STATUS1 = 0xC0
DSI_CLKMGR_CFG = 0x08
DSI_DPI_COLOR_CODING = 0x10
DSI_DPI_CFG_POL = 0x14
DSI_DPI_LP_CMD_TIM = 0x18
DSI_PCKHDL_CFG = 0x2C
DSI_MODE_CFG = 0x34
DSI_VID_MODE_CFG = 0x38
DSI_VID_PKT_SIZE = 0x3C
DSI_VID_NUM_CHUNKS = 0x40
DSI_VID_NULL_SIZE = 0x44
DSI_VID_HSA_TIME = 0x48
DSI_VID_HBP_TIME = 0x4C
DSI_VID_HLINE_TIME = 0x50
DSI_VID_VSA_LINES = 0x54
DSI_VID_VBP_LINES = 0x58
DSI_VID_VFP_LINES = 0x5C
DSI_VID_VACTIVE_LINES = 0x60
DSI_CMD_MODE_CFG = 0x68
DSI_GEN_HDR = 0x6C
DSI_GEN_PLD_DATA = 0x70
DSI_TO_CNT_CFG = 0x78
DSI_BTA_TO_CNT = 0x8C
DSI_LPCLK_CTRL = 0x94
DSI_PHY_TMR_LPCLK_CFG = 0x98
DSI_PHY_TMR_CFG = 0x9C
DSI_PHY_RSTZ = 0xA0
DSI_PHY_IF_CFG = 0xA4
DCS_MAXIMUM_RETURN_PACKET_HEADER = 0x00000137
DCS_SHORT_READ_NO_PARAMETER = 0x06
DCS_READ_COMMANDS = {0x06, 0x07, 0x08, 0x0A, 0x0C, 0x0D, 0x0F}
PHY_CONFIG_REGISTERS = (
    ("CLKMGR_CFG", DSI_CLKMGR_CFG),
    ("VID_NUM_CHUNKS", DSI_VID_NUM_CHUNKS),
    ("VID_NULL_SIZE", DSI_VID_NULL_SIZE),
    ("PHY_TMR_LPCLK_CFG", DSI_PHY_TMR_LPCLK_CFG),
    ("PHY_TMR_CFG", DSI_PHY_TMR_CFG),
    ("PHY_RSTZ", DSI_PHY_RSTZ),
    ("PHY_IF_CFG", DSI_PHY_IF_CFG),
)
# Bridge-side MIPI TX D-PHY timers (SLAVEID_MIPI_CTRL 0x08, chicago_registers.h).
# Never captured before 2026-11-28; the last unread per-lane timing block.
DPHY_TIMER_REGISTERS = (
    ("MIPI_TX_PORT_PD", 0x00),
    *((f"PHY_TIMER_{index}", 0x01 + index) for index in range(14)),
    ("TLPX_COUNTER", 0x18),
    *((f"PHY_TIMER_{14 + index}", 0x2A + index) for index in range(8)),
    ("MIPI_PHY", 0x3A),
)
# Bridge blocks that follow the incoming eDP video: (name, 16-bit address).
# The high byte selects the I2C slave, so 0x2284 is slave 0x22, offset 0x84.
# Interrupt, error-latch, AEC and HDCP registers are left out on purpose, as
# reading them may clear state. CONFIG should be stable between captures;
# LIVE values can legitimately move with the host mode or between frames.
VIDEO_PATH_CONFIG = (
    ("DP_TOP RST_SEL_0", 0xA010), ("DP_TOP RST_SEL_1", 0xA014),
    ("DP_TOP RST_CTRL_0", 0xA018), ("DP_TOP RST_CTRL_1", 0xA01C),
    ("DP_TOP RST_CTRL_2", 0xA020), ("DP_TOP MISC_CTRL", 0xA030),
    ("MAIN_LINK_CTRL", 0x209C), ("VIDEO_ACTIVE_MASK", 0x20C4),
    ("VIDEO_FIFO_PRE_FILLER_L", 0x20E8), ("VIDEO_FIFO_PRE_FILLER_H", 0x20EC),
    ("DP_IP SYSTEM_CTRL_0", 0x3028), ("DP_IP SYSTEM_CTRL_1", 0x302C),
    ("VPLL_ANALOG_4", 0x7010), ("VPLL_CTRL_0", 0x7014),
    ("M_FORCE_VALUE_3", 0x20A0), ("M_FORCE_VALUE_2", 0x20A4), ("M_FORCE_VALUE_1", 0x20A8),
    ("N_FORCE_VALUE_3", 0x20AC), ("N_FORCE_VALUE_2", 0x20B0), ("N_FORCE_VALUE_1", 0x20B4),
)
LINK_LAYER_STATE_2 = 0x2284
VIDEO_PATH_LIVE = (
    ("DP_TOP POWER_STATUS", 0xA040),
    ("HTOTAL_DBG", 0x2058), ("VTOTAL_DBG", 0x2080),
    ("LINK_LAYER_STATE_2", 0x2284),
    ("VID_M_23_16", 0x2290), ("VID_M_15_8", 0x2294), ("VID_M_7_0", 0x2298),
    ("NVID_23_16", 0x229C), ("NVID_15_8", 0x22A0), ("NVID_7_0", 0x22A4),
    ("ACT_PIX_LOW", 0x6010), ("ACT_PIX_HIGH", 0x6014),
    ("ACT_LINE_LOW", 0x6018), ("ACT_LINE_HIGH", 0x601C),
    ("VID_STABLE_DET", 0x6040),
)
# Bridge interrupt and error flags: (name, 16-bit address, {bit: header name}).
# Read side effects are undocumented: a read may clear a flag, or hide it from
# the bridge firmware. The firmware may also clear a flag before we see it, so
# zero does not prove that no error happened. Nothing here is written.
FAULT_FLAGS = (
    ("MAIN_LINK_INTR0", 0x22C0, {}),
    ("MAIN_LINK_INTR1", 0x22C4, {6: "MSA_UPDATE", 3: "MAIN_LOST", 2: "VOTING_ERROR",
                                 1: "FIFO_OVERFLOW", 0: "FIFO_UNDERFLOW"}),
    ("MAIN_LINK_INTR2", 0x22C8, {3: "BE_LINE_ERR", 2: "BS_LINE_ERR",
                                 1: "BE_FRAME_ERR", 0: "BS_FRAME_ERR"}),
    ("MAIN_LINK_STATUS_0", 0x22F0, {1: "VIDEO_MN_READY", 0: "VIDEO_UNMUTE"}),
    ("DPIP_INTR", 0x3320, {3: "ALIGN_UNLOCK", 2: "TRAINING_FAIL", 1: "AUX_ERR",
                           0: "VID_FORMAT_CHANGE"}),
    ("VID_INT", 0x60C0, {5: "VSYNC_DET", 4: "V_RES_CHANGED", 3: "H_RES_CHANGED",
                         2: "SYNC_POL_CHANGED", 1: "VID_TYPE_CHANGED", 0: "STREAM_STABLE"}),
    ("PLL_INTR", 0x7090, {3: "VPLL_UNLOCK", 2: "APLL_UNLOCK", 1: "APLL_N_CHG", 0: "APLL_FS_CHG"}),
    ("DP_TOP INTR", 0xA048, {7: "VIDEO_ON", 6: "HDCP1", 5: "SERDES", 4: "VIDEO", 3: "AUDIO",
                             2: "DPCD", 1: "DP_IP", 0: "MAIN_LINK"}),
)
# --identity: facts from BRIDGE-REFERENCE.md that one read can prove.
# (name, 16-bit address, expected value or None, note). Only stable status and
# configuration registers: no interrupt or event bytes (0x0190/0x0191).
IDENTITY = (
    ("CHIP_ID_HIGH", 0x0196, 0x75, "ANX75xx: the family firmware picks the chip from OTP"),
    ("CHIP_ID_LOW", 0x0197, 0x80, "0x80 = ANX7580 (0x30 would be 7530, 0x33 7533)"),
    ("OCM_VERSION_MAJOR", 0x0198, None, "firmware version"),
    ("OCM_BUILD_NUM", 0x0199, 0xFC, "0xFC = Fix v3.3 (0xF9 = Fix v3.2, 0xF8 = Fix v3.1, 0xEB = Fix v3)"),
    ("SW_PANEL_FRAME_RATE", 0x019D, 0x50, "EC panel table: 80"),
    ("MISC_NOTIFY_OCM0", 0x019E, 0xC0, "EC: MCU_LOAD_DONE + PANEL_INFO_SET_DONE"),
    ("MISC_NOTIFY_OCM1", 0x019F, 0x7B, "EC: DSI lanes at 123 % of the pixel rate"),
    ("R_MIP_TX_STATE", 0x0822, None, "bit 0 MIPI_TX_STABLE_STATE"),
    ("SYSTEM_CTRL_0", 0x3028, 0x08, "HPD not forced (EC state 09 value)"),
    ("DP_TOP MISC_CTRL", 0xA030, None, "bits 1-0 = 3 if the 24 MHz crystal setting"),
    ("DP_TOP POWER_STATUS", 0xA040, 0x07, "AUX, main link and video all up"),
    ("HSTART_DBG", 0x2048, None, "measured input timing"),
    ("HSW_DBG", 0x2050, None, "measured input timing"),
    ("HTOTAL_DBG", 0x2058, None, "measured: high byte of htotal"),
    ("HWIDTH15_8_DBG", 0x2060, None, "measured width, high"),
    ("HWIDTH7_0_DBG", 0x2064, None, "measured width, low"),
    ("VHEIGHT15_8_DBG", 0x2068, None, "measured height, high"),
    ("VHEIGHT7_0_DBG", 0x206C, None, "measured height, low"),
    ("VSW_DBG", 0x2078, None, "measured input timing"),
    ("VTOTAL_DBG", 0x2080, None, "measured: high byte of vtotal"),
    ("ACT_PIX_LOW", 0x6010, None, "measured active pixels"),
    ("ACT_PIX_HIGH", 0x6014, None, ""),
    ("ACT_LINE_LOW", 0x6018, None, "measured active lines"),
    ("ACT_LINE_HIGH", 0x601C, None, ""),
    ("VID_STABLE_DET", 0x6040, None, "bit 2 VID_STRM_STABLE_STATUS"),
)
POLL_INTERVAL_SECONDS = 0.001
POLL_ATTEMPTS = 200


def brightness_controller_active() -> bool:
    result = subprocess.run(
        ["systemctl", "is-active", "--quiet", "decksight-brightnessctrl.service"],
        check=False,
    )
    return result.returncode == 0


def read_anx_register(slave: int, register: int, width: int = 1) -> int:
    if width not in (1, 4):
        raise ValueError(f"unsupported register width: {width}")

    with open("/dev/mem", "r+b", buffering=0) as memory:
        mailbox = mmap.mmap(
            memory.fileno(),
            PAGE_SIZE,
            flags=mmap.MAP_SHARED,
            prot=mmap.PROT_READ | mmap.PROT_WRITE,
            offset=EC_PAGE,
        )
        try:
            # This is the ANR1 transaction from the firmware DSDT, with a
            # bounded wait unlike its ACPI method's unbounded polling loop.
            mailbox[ANRD:ANRD + 4] = b"\0\0\0\0"
            mailbox[ANXD] = slave
            mailbox[ANXO] = register
            mailbox[ANXC] = READ8_COMMAND if width == 1 else READ32_COMMAND

            for _ in range(POLL_ATTEMPTS):
                if not mailbox[ANXC] & 0x80:
                    return int.from_bytes(mailbox[ANRD:ANRD + width], "little")
                time.sleep(POLL_INTERVAL_SECONDS)
        finally:
            mailbox.close()

    raise TimeoutError(
        f"EC mailbox stayed busy for 200 ms reading slave 0x{slave:02x}, "
        f"register 0x{register:02x}"
    )


def write_anx_register32(slave: int, register: int, value: int) -> None:
    with open("/dev/mem", "r+b", buffering=0) as memory:
        mailbox = mmap.mmap(
            memory.fileno(),
            PAGE_SIZE,
            flags=mmap.MAP_SHARED,
            prot=mmap.PROT_READ | mmap.PROT_WRITE,
            offset=EC_PAGE,
        )
        try:
            mailbox[ANXD] = slave
            mailbox[ANXO] = register
            mailbox[ANWD:ANWD + 4] = value.to_bytes(4, "little")
            mailbox[ANXC] = WRITE32_COMMAND

            for _ in range(POLL_ATTEMPTS):
                if not mailbox[ANXC] & 0x80:
                    return
                time.sleep(POLL_INTERVAL_SECONDS)
        finally:
            mailbox.close()

    raise TimeoutError(
        f"EC mailbox stayed busy for 200 ms writing slave 0x{slave:02x}, "
        f"register 0x{register:02x}"
    )


def dcs_read_command(value: str) -> int:
    try:
        command = int(value, 0)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer such as 0x0a") from error
    if command not in DCS_READ_COMMANDS:
        raise argparse.ArgumentTypeError("must be one of 0x06, 0x07, 0x08, 0x0a, 0x0c, 0x0d, 0x0f")
    return command


def read_panel_dcs_status(command: int) -> int:
    # Match firmware RDDI exactly, except 0xC0 corrects its invalid 0x0C target.
    write_anx_register32(MIPI_PORT0_SLAVE, DSI_GEN_HDR, DCS_MAXIMUM_RETURN_PACKET_HEADER)
    write_anx_register32(
        MIPI_PORT0_SLAVE,
        DSI_GEN_HDR,
        (command << 8) | DCS_SHORT_READ_NO_PARAMETER,
    )
    time.sleep(0.020)
    return read_anx_register(MIPI_PORT0_SLAVE, DSI_GEN_PLD_DATA, width=4)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--error-latches",
        action="store_true",
        help="read and acknowledge DSI error latches once",
    )
    parser.add_argument(
        "--video-config",
        action="store_true",
        help="read DSI pixel-format and video-mode configuration",
    )
    parser.add_argument(
        "--phy-config",
        action="store_true",
        help="read DSI D-PHY lane count, PHY timing, clock divider and chunking (read-only)",
    )
    parser.add_argument(
        "--dphy-timers",
        action="store_true",
        help="read the bridge-side MIPI TX D-PHY timer bytes on slave 0x08 (read-only)",
    )
    parser.add_argument(
        "--video-path",
        action="store_true",
        help="read bridge video-path reset, FIFO and timing registers (no interrupt latches)",
    )
    parser.add_argument(
        "--identity",
        action="store_true",
        help="read the chip ID, firmware build, EC settings and measured input size (read-only)",
    )
    parser.add_argument(
        "--sample-link-state",
        type=int,
        default=0,
        metavar="N",
        help="read LINK_LAYER_STATE_2 (0x2284) N times and count each value",
    )
    parser.add_argument(
        "--fault-flags",
        type=int,
        default=0,
        metavar="N",
        help="read the bridge's interrupt/error flags N times and count each value "
             "(reads may clear flags)",
    )
    parser.add_argument(
        "--panel-dcs-read",
        type=dcs_read_command,
        metavar="COMMAND",
        help="send the firmware RDDI sequence (known to alter panel scan state) and read response",
    )
    arguments = parser.parse_args()

    if os.geteuid() != 0:
        print("Run as root: sudo python3 tools/decksight-anx-status.py", file=sys.stderr)
        return 1

    if brightness_controller_active():
        print(
            "Stop decksight-brightnessctrl.service before accessing the shared EC mailbox.",
            file=sys.stderr,
        )
        return 2

    if arguments.panel_dcs_read is not None:
        try:
            dcs_response = read_panel_dcs_status(arguments.panel_dcs_read)
        except (OSError, OverflowError, TimeoutError) as error:
            print(f"Could not read panel DCS status: {error}", file=sys.stderr)
            return 3
        print(
            f"Panel DCS response (0x{arguments.panel_dcs_read:02x}): "
            f"0x{dcs_response:08x}"
        )

    try:
        tx_select = read_anx_register(MIPI_CONTROL_SLAVE, MIPI_TX_SELECT)
        tx_state = read_anx_register(MIPI_CONTROL_SLAVE, MIPI_TX_STATE)
        tx_interrupt = read_anx_register(MIPI_CONTROL_SLAVE, MIPI_TX_INTERRUPT)
        command_status = read_anx_register(MIPI_PORT0_SLAVE, DSI_CMD_PKT_STATUS)
        phy_status = read_anx_register(MIPI_PORT0_SLAVE, DSI_PHY_STATUS)
        interrupt_status0 = (
            read_anx_register(MIPI_PORT0_SLAVE, DSI_INT_STATUS0, width=4)
            if arguments.error_latches
            else None
        )
        interrupt_status1 = (
            read_anx_register(MIPI_PORT0_SLAVE, DSI_INT_STATUS1, width=4)
            if arguments.error_latches
            else None
        )
        video_config = (
            {
                "dpi_color_coding": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_DPI_COLOR_CODING, width=4
                ),
                "dpi_cfg_pol": read_anx_register(MIPI_PORT0_SLAVE, DSI_DPI_CFG_POL, width=4),
                "dpi_lp_cmd_tim": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_DPI_LP_CMD_TIM, width=4
                ),
                "pckhdl_cfg": read_anx_register(MIPI_PORT0_SLAVE, DSI_PCKHDL_CFG, width=4),
                "mode_cfg": read_anx_register(MIPI_PORT0_SLAVE, DSI_MODE_CFG, width=4),
                "vid_mode_cfg": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_MODE_CFG, width=4
                ),
                "vid_pkt_size": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_PKT_SIZE, width=4
                ),
                "cmd_mode_cfg": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_CMD_MODE_CFG, width=4
                ),
                "to_cnt_cfg": read_anx_register(MIPI_PORT0_SLAVE, DSI_TO_CNT_CFG, width=4),
                "bta_to_cnt": read_anx_register(MIPI_PORT0_SLAVE, DSI_BTA_TO_CNT, width=4),
                "lpclk_ctrl": read_anx_register(MIPI_PORT0_SLAVE, DSI_LPCLK_CTRL, width=4),
                "vid_hsa_time": read_anx_register(MIPI_PORT0_SLAVE, DSI_VID_HSA_TIME, width=4),
                "vid_hbp_time": read_anx_register(MIPI_PORT0_SLAVE, DSI_VID_HBP_TIME, width=4),
                "vid_hline_time": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_HLINE_TIME, width=4
                ),
                "vid_vsa_lines": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_VSA_LINES, width=4
                ),
                "vid_vbp_lines": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_VBP_LINES, width=4
                ),
                "vid_vfp_lines": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_VFP_LINES, width=4
                ),
                "vid_vactive_lines": read_anx_register(
                    MIPI_PORT0_SLAVE, DSI_VID_VACTIVE_LINES, width=4
                ),
            }
            if arguments.video_config
            else None
        )
        phy_config = (
            {
                name: read_anx_register(MIPI_PORT0_SLAVE, register, width=4)
                for name, register in PHY_CONFIG_REGISTERS
            }
            if arguments.phy_config
            else None
        )
        dphy_timers = (
            {
                name: read_anx_register(MIPI_CONTROL_SLAVE, register)
                for name, register in DPHY_TIMER_REGISTERS
            }
            if arguments.dphy_timers
            else None
        )
        video_path = (
            {
                name: read_anx_register(address >> 8, address & 0xFF)
                for name, address in VIDEO_PATH_CONFIG + VIDEO_PATH_LIVE
            }
            if arguments.video_path
            else None
        )
        identity = (
            {name: read_anx_register(address >> 8, address & 0xFF)
             for name, address, _, _ in IDENTITY}
            if arguments.identity
            else None
        )
        link_samples = []
        for _ in range(arguments.sample_link_state):
            link_samples.append(
                read_anx_register(LINK_LAYER_STATE_2 >> 8, LINK_LAYER_STATE_2 & 0xFF)
            )
            # Uneven spacing, so samples do not lock to the frame rate.
            time.sleep(random.uniform(0.001, 0.02))
        # Keep every reading in order: if a read clears a flag, only the first
        # round will show it.
        flag_rounds = []
        for _ in range(arguments.fault_flags):
            flag_rounds.append([read_anx_register(address >> 8, address & 0xFF)
                                for _, address, _ in FAULT_FLAGS])
            time.sleep(random.uniform(0.001, 0.02))
    except (OSError, TimeoutError) as error:
        print(f"Could not read MIPI TX state: {error}", file=sys.stderr)
        return 3

    print(f"MIPI TX selected port (0x19): 0x{tx_select:02x}")
    print(f"MIPI TX state (0x22): 0x{tx_state:02x}")
    print(f"  stable: {'yes' if tx_state & 1 else 'no'}")
    print(f"MIPI TX interrupt status (0x23): 0x{tx_interrupt:02x}")
    print(f"  jitter: {'set' if tx_interrupt & 1 else 'clear'}")
    print(f"  stable-transition: {'set' if tx_interrupt & 2 else 'clear'}")
    print(f"  port interrupts: 0x{(tx_interrupt >> 2) & 0x0f:x}")
    print(f"DSI command packet status (0xc0:0x74): 0x{command_status:02x}")
    print(f"  command FIFO: {'empty' if command_status & 1 else 'not empty'}")
    print(f"  command FIFO full: {'yes' if command_status & 2 else 'no'}")
    print(f"  payload write FIFO full: {'yes' if command_status & 8 else 'no'}")
    print(f"  generic read busy: {'yes' if command_status & 0x40 else 'no'}")
    print(f"DSI PHY status (0xc0:0xb0): 0x{phy_status:02x}")
    print(f"  PLL locked: {'yes' if phy_status & 1 else 'no'}")
    print(f"  clock lane stop state: {'yes' if phy_status & 4 else 'no'}")
    print(f"  data lane 0 stop state: {'yes' if phy_status & 0x10 else 'no'}")
    print(f"  data lane 1 stop state: {'yes' if phy_status & 0x80 else 'no'}")
    if interrupt_status0 is not None and interrupt_status1 is not None:
        print(f"DSI interrupt status 0 (0xc0:0xbc): 0x{interrupt_status0:08x}")
        print(f"  ACK/PHY error bits: 0x{interrupt_status0:08x} (read acknowledges this latch)")
        print(f"DSI interrupt status 1 (0xc0:0xc0): 0x{interrupt_status1:08x}")
        print(f"  timeout/data error bits: 0x{interrupt_status1:08x} (read acknowledges this latch)")
    if video_config is not None:
        print("DSI video configuration:")
        print(f"  DPI color coding (0xc0:0x10): 0x{video_config['dpi_color_coding']:08x}")
        print(f"  DPI polarity (0xc0:0x14): 0x{video_config['dpi_cfg_pol']:08x}")
        print(f"  DPI LP command timing (0xc0:0x18): 0x{video_config['dpi_lp_cmd_tim']:08x}")
        print(f"  packet handling (0xc0:0x2c): 0x{video_config['pckhdl_cfg']:08x}")
        print(f"  mode (0xc0:0x34): 0x{video_config['mode_cfg']:08x}")
        print(f"  video mode (0xc0:0x38): 0x{video_config['vid_mode_cfg']:08x}")
        print(f"  video packet size (0xc0:0x3c): 0x{video_config['vid_pkt_size']:08x}")
        print(f"  command mode (0xc0:0x68): 0x{video_config['cmd_mode_cfg']:08x}")
        print(f"  timeout counters (0xc0:0x78): 0x{video_config['to_cnt_cfg']:08x}")
        print(f"  BTA timeout (0xc0:0x8c): 0x{video_config['bta_to_cnt']:08x}")
        print(f"  LP clock control (0xc0:0x94): 0x{video_config['lpclk_ctrl']:08x}")
        print(
            f"  horizontal timing hsa/hbp/hline (0xc0:0x48/0x4c/0x50): "
            f"{video_config['vid_hsa_time']}/{video_config['vid_hbp_time']}/"
            f"{video_config['vid_hline_time']}"
        )
        print(
            f"  vertical timing vsa/vbp/vfp/vactive (0xc0:0x54/0x58/0x5c/0x60): "
            f"{video_config['vid_vsa_lines']}/{video_config['vid_vbp_lines']}/"
            f"{video_config['vid_vfp_lines']}/{video_config['vid_vactive_lines']}"
        )
    if phy_config is not None:
        print("DSI D-PHY configuration (raw values; decode against the DesignWare databook):")
        for name, register in PHY_CONFIG_REGISTERS:
            print(f"  {name} (0xc0:0x{register:02x}): 0x{phy_config[name]:08x}")
        # PHY_IF_CFG[1:0] is the number of active data lanes minus one.
        print(f"  active data lanes (PHY_IF_CFG[1:0] + 1): {(phy_config['PHY_IF_CFG'] & 3) + 1}")
    if dphy_timers is not None:
        print("Bridge MIPI TX D-PHY timers (slave 0x08, raw bytes):")
        for name, register in DPHY_TIMER_REGISTERS:
            print(f"  {name:16} (0x08:0x{register:02x}): 0x{dphy_timers[name]:02x}")
        # One line for diffing good vs bad captures.
        print("  compact: " + " ".join(f"{dphy_timers[name]:02x}" for name, _ in DPHY_TIMER_REGISTERS))
    if video_path is not None:
        for title, registers in (("config", VIDEO_PATH_CONFIG), ("live", VIDEO_PATH_LIVE)):
            print(f"Bridge video path, {title}:")
            for name, address in registers:
                print(f"  {name:24} (0x{address:04x}): 0x{video_path[name]:02x}")
            print(f"  compact {title}: " + " ".join(f"{video_path[name]:02x}" for name, _ in registers))
    if identity is not None:
        print("Bridge identity and settings:")
        for name, address, expected, note in IDENTITY:
            value = identity[name]
            check = "" if expected is None else ("  ok" if value == expected else f"  EXPECTED 0x{expected:02x}")
            print(f"  {name:20} (0x{address:04x}): 0x{value:02x}{check}  {note}")
        chip = identity["CHIP_ID_HIGH"] << 8 | identity["CHIP_ID_LOW"]
        width = identity["HWIDTH15_8_DBG"] << 8 | identity["HWIDTH7_0_DBG"]
        height = identity["VHEIGHT15_8_DBG"] << 8 | identity["VHEIGHT7_0_DBG"]
        active = (identity["ACT_PIX_HIGH"] << 8 | identity["ACT_PIX_LOW"],
                  identity["ACT_LINE_HIGH"] << 8 | identity["ACT_LINE_LOW"])
        print(f"  chip 0x{chip:04x}; measured input {width}x{height} (DBG), "
              f"{active[0]}x{active[1]} (active); "
              f"crystal field {identity['DP_TOP MISC_CTRL'] & 3}; "
              f"MIPI TX stable {'yes' if identity['R_MIP_TX_STATE'] & 1 else 'no'}")
    if link_samples:
        counts = {value: link_samples.count(value) for value in sorted(set(link_samples))}
        print(f"LINK_LAYER_STATE_2 (0x2284), {len(link_samples)} samples: "
              + ", ".join(f"0x{value:02x} x{count}" for value, count in counts.items()))
    if flag_rounds:
        print(f"Bridge interrupt/error flags, {len(flag_rounds)} rounds (first read | all reads):")
        for index, (name, address, bits) in enumerate(FAULT_FLAGS):
            values = [row[index] for row in flag_rounds]
            counts = ", ".join(f"0x{value:02x} x{values.count(value)}" for value in sorted(set(values)))
            seen = 0
            for value in values:
                seen |= value
            names = [bits.get(bit, f"bit{bit}") for bit in range(7, -1, -1) if seen >> bit & 1]
            print(f"  {name:18} (0x{address:04x}): 0x{values[0]:02x} | {counts}"
                  + (f"  seen: {' '.join(names)}" if names else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())