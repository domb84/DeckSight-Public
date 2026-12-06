"""Our names and notes for the stock ANX OCM firmware v1.06.04.

Used by ocm_source.py to label the generated source. This file is our own
reverse-engineering work; the firmware itself is not in the repository.
Each entry: address -> (label, comment). Labels must be unique identifiers.
"Inferred" means the purpose is deduced from callers/behaviour, not proven.
"""

FUNCTIONS = {
    0x0000: ("reset_vector", "ljmp to the Keil C start-up"),
    0x3414: ("startup", "Keil C start-up: SP = 0xEF (stack 0xF0-0xFF), memory init, then main"),
    0x37D7: ("main", "enables interrupts, publishes the version (regs 0x01:0x98/99 from code "
                     "0x100-0x102), runs the video init, then the main loop"),
    0x382A: ("main_loop", "lcall scheduler; lcall main_task; sjmp main_loop"),
    0x3057: ("scheduler", "timers and video events; calls the video-event handler and, after "
                          "VIDEO_STABLE_DELAY, video_stable_notify (inferred from callers)"),
    0x3779: ("main_task", "second main-loop task; takes no register arguments (each branch sets "
                          "R6/R7 before use)"),
    0x29F9: ("timer0_isr", "reloads TH0:TL0 = 0xE5A2 (1.13 ms measured) and counts down 16-bit soft "
                           "timers in IRAM 0x10:11, 0x12:13, 0x14:15, 0x18:19, ..."),
    0x3DAB: ("delay_busy", "busy loop: R7 x 9 x 256 djnz (uncalibrated)"),
    0x3DB6: ("wait_flash_idle", "wait for bridge reg 0x01:0x05 bit 7 (flash controller idle)"),
    0x0FDC: ("video_event_handler", "video interrupts: 0x60C0 bit 0 (stream stable) -> DSI reset; "
                                    "0x22F0 bit 1 (recalculate) -> DSI reset + notify EC "
                                    "VIDEO_RE_CACULATE; 0x22F0 bit 0 -> notify 0x10"),
    0x2AF3: ("dsi_host_reset", "DSI host reset: PWR_UP 0 -> 1, PHY reset, LPCLK_CTRL = 1 (immediate "
                               "at 0x2BB9)"),
    0x0103: ("dsi_setup", "DSI/D-PHY set-up from the panel table: video timing, PHY timers "
                          "(0x9C, 0x98), PHY_IF_CFG = lanes with stop-wait 0 (written at 0x03E8), "
                          "LPCLK_CTRL = 1 (immediate at 0x0651). Runs at start-up (video_init) "
                          "and, only if 0x01:0x92 bit 2 is set, from porch_recalc"),
    0x3832: ("reg_write32_v36", "32-bit register write: offset in IRAM 0x41, value in 0x36..0x39 "
                                "(most significant first)"),
    0x3844: ("reg_write32_v42", "32-bit register write: offset in IRAM 0x41, value in 0x42..0x45 "
                                "(most significant first)"),
    0x3C1F: ("video_stable_notify", "if a stable stream was seen (IRAM 0x66 == 1): notify the EC "
                                    "VIDEO_STABLE (0x0190 |= 0x02) and raise its interrupt "
                                    "(0xA044 |= 1); otherwise mark it pending (0x50 = 1)"),
    0x1EAF: ("video_init", "start-up video set-up; ends with dsi_setup, dsi_host_reset and "
                           "video_stable_notify (inferred)"),
    0x289C: ("porch_recalc", "only when bridge reg 0x01:0x92 bit 2 is set: recompute the porches "
                             "(timing_recalc) and rerun dsi_setup; called from video_stable_notify "
                             "before the EC is notified"),
    0x213F: ("timing_recalc", "recomputes the DSI timing before dsi_setup; also writes 0x01:49 "
                              "(bits 1-0 DSI ports 1/2/4, bits 3-2 B0 mode code, bit 4 panel order), "
                              "PLL 0x7010 (bit 6 = no DSC, bit 7 = BIST) and 0x01:48 from ports/DSC/mode "
                              "(0 for 1 port without DSC; 0x15 1 port + DSC). Ports > 1 are for the "
                              "dual-port ANX753x parts: the ANX7580 has one MIPI port"),
    0x13C0: ("dsi_pll_setup", "DSI PLL: lane rate = pixel clock x 24 bpp / (4 lanes x ports), x 1/3 "
                              "with DSC_EN (IRAM 0x61); divider 0x7014 from the rate "
                              "(>= 600/300/150/75); M/N at 0x20A0-0x20B4. No pixel-clock limit check"),
    0x2DC5: ("input_fifo_setup", "from the panel-side line (0x0219/0x021A): if DSC_EN (0x01:40 bit 0, "
                                 "R_DSC_CTRL_0 in Analogix's header; prints 'DSC.') x3, because the GPU "
                                 "sends 3x the panel table's width and the bridge's encoder compresses "
                                 "3:1; sets IRAM 0x61 = 1 (lane rate x2). Threshold to 0x20E8/0x20EC (max 0x700)"),
    0x1BB5: ("debug_printf", "printf-style debug output; format string pointer in R3:R2:R1 "
                             "(Keil generic pointer)"),
    0x1A98: ("keil_icase", "Keil ?C?ICASE: switch on a 16-bit value; inline table after the lcall "
                           "of [target16, value16] entries, then 0x0000 and the default target"),
    0x1B2D: ("keil_ccase", "Keil ?C?CCASE: switch on an 8-bit value; inline table after the lcall "
                           "of [target16, value8] entries, then 0x0000 and the default target"),
    0x1865: ("keil_copy", "Keil ?C?COPY: copy between memory types (generic pointers); dispatches "
                          "through a table of 16 sjmp at 0x17E5 indexed by (dst type << 2 | src type) << 1"),
    0x23D3: ("isp_dispatch", "in-system-programming state machine driven by DPCD 0x52D (XDATA "
                             "0x152D): the bridge can reprogram its own flash over AUX"),
    0x34A0: ("power_down", "host set DPCD SET_POWER to D3 (2 or 5): power-down handling"),
}

# Inline switch-table helpers: address -> bytes per table entry.
CASE_HELPERS = {0x1B2D: 3, 0x1A98: 4}

# Extra code entry points that static traversal cannot find (indirect jumps).
EXTRA_ENTRIES = {}

# XDATA register names for comments on "mov dptr, #addr".
DSI_REGS = {0x04: "PWR_UP", 0x08: "CLKMGR_CFG", 0x10: "DPI_COLOR_CODING", 0x14: "DPI_CFG_POL",
            0x18: "DPI_LP_CMD_TIM", 0x2C: "PCKHDL_CFG", 0x30: "GEN_VCID", 0x34: "MODE_CFG",
            0x38: "VID_MODE_CFG", 0x3C: "VID_PKT_SIZE", 0x40: "VID_NUM_CHUNKS", 0x44: "VID_NULL_SIZE",
            0x48: "VID_HSA_TIME", 0x4C: "VID_HBP_TIME", 0x50: "VID_HLINE_TIME", 0x54: "VID_VSA_LINES",
            0x58: "VID_VBP_LINES", 0x5C: "VID_VFP_LINES", 0x60: "VID_VACTIVE_LINES",
            0x68: "CMD_MODE_CFG", 0x6C: "GEN_HDR", 0x70: "GEN_PLD_DATA", 0x74: "CMD_PKT_STATUS",
            0x78: "TO_CNT_CFG", 0x8C: "BTA_TO_CNT", 0x94: "LPCLK_CTRL", 0x98: "PHY_TMR_LPCLK_CFG",
            0x9C: "PHY_TMR_CFG", 0xA0: "PHY_RSTZ", 0xA4: "PHY_IF_CFG", 0xB0: "PHY_STATUS",
            0xBC: "INT_ST0", 0xC0: "INT_ST1"}

PAGE1_REGS = {0x01: "ready/status block", 0x05: "flash controller status (bit 7 idle; EC ready byte)",
              0x0F: "flash addr mid", 0x10: "flash addr low", 0x31: "flash addr high",
              0x32: "flash length-1", 0x33: "flash command", 0x34: "flash status value",
              0x36: "SPI opcode", 0x37: "SPI erase opcode", 0x38: "SPI status read",
              0x40: "SPI status fetch", 0x4B: "status-write enable", 0x89: "MCU control",
              0x90: "INT_NOTIFY_MCU0 (to EC)", 0x91: "INT_NOTIFY_MCU1 (to EC)",
              0x92: "OCM config", 0x93: "VIDEO_STABLE_DELAY hi", 0x94: "VIDEO_STABLE_DELAY lo",
              0x98: "firmware version major.minor", 0x99: "firmware version build",
              0x9D: "panel table (from EC) start"}


def xdata_name(address):
    page, offset = address >> 8, address & 0xFF
    if page == 0xC0:
        base = offset & ~3
        name = DSI_REGS.get(base)
        return f"DSI {name}{'+' + str(offset - base) if name and offset != base else ''}" if name else f"DSI reg {offset:#04x}"
    if page == 0x01:
        return f"bridge reg 0x01:{offset:02X}" + (f" ({PAGE1_REGS[offset]})" if offset in PAGE1_REGS else "")
    if 0x10 <= page <= 0x17:
        return f"DPCD {(page - 0x10) << 8 | offset:#05x}"
    if page == 0x31:
        return f"bridge reg 0x31:{offset:02X}"
    return None
