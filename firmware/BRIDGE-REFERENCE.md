# ANX7580 bridge: hardware reference

What we know about the Analogix ANX7580 eDP-to-MIPI-DSI bridge in the Steam
Deck LCD model, as used with the DeckSight OLED. It collects facts from the
whole investigation (the E-build tests and their logs, kept in the
`research-archive` git tag as BRIDGE-FIRMWARE.md and GREEN-CAST-FINDINGS.md)
in one place, with how each one is known.

**How each fact is known.**

| Tag | Meaning |
|---|---|
| **HW** | Seen on the Deck: a register read, a test result or the picture |
| **FW** | In the stock bridge firmware (OCM v1.06.04), read statically or run in our emulator |
| **EC** | In the r04 EC firmware, read statically or emulated |
| **HDR** | Named in Analogix's register header for this chip family (`chicago_registers.h` in github.com/DeckHD/BiosMaker, from the "Chicago" driver in leapmotion/ProjectNorthStar) |
| **SRC** | Another public source (product brief, Valve's Galileo BIOS, Linux), named in the row |
| **INF** | Our inference. Not proven. |

## 1. The chip

| Fact | How known |
|---|---|
| eDP receiver, 2 lanes used. Trains at 2 x 2.7 and 2 x 5.4 Gbps (HBR2: 10 min, 0 symbol errors). The bridge's own default capability is 4 lanes x 5.4 (`14 c4`); r04's EC writes `0a 82` | HW |
| One MIPI DSI output port, 4 data lanes, DesignWare DSI host core. 1.33 Gbps per lane tested (90 Hz) | HW, FW |
| Input pixel clock limit between 199.6 and 210.6 MHz: 197 and 199.6 MHz work, 210.6 MHz gives a doubled picture, 223 MHz black. The DSI rate wasn't the limit | HW |
| A DSC encoder ("Line Buffer with DSC Encoder" in the product brief, `DSC_EN` = `0x01:40` bit 0). It switches on and compresses 3:1 (picture squeezed into a third of the screen). Our attempts to make a valid DSC picture all failed: see section 9 | SRC (AA-004748-PB-1), HDR, HW |
| An 8051 microcontroller (the OCM) runs 32 KB of firmware loaded from the bridge's SPI flash at power-up. The firmware runs from RAM: reading or rewriting the flash doesn't disturb it | HW, FW |
| The OCM firmware is the same family firmware as the ANX7530 ("Chicago", 4-port) and ANX7533. It reads a chip ID from one-time-programmable memory through the flash controller (`0x01:60`-`0x6F`) and picks `0x7530`, `0x7533` or `0x7580` (default), then publishes it in `0x01:96/97` (`CHIP_ID_HIGH/LOW`). Read on the Deck 2026-12-06: `75 80`, so the chip is an ANX7580 | FW, HDR, HW |
| SPI flash: OCM image at flash `0x1000`-`0x8FFF`, `0x0000`-`0x0FFF` empty. The header's comments refer to a GigaDevice GD25D10B/05B | HW, HDR |
| The bridge's mask ROM accepts an image whose CRC-32 is right (poly `0x04C11DB7`, reflected input, init `0xFFFFFFFF`, no final XOR, over `0x0000-0x7FFB`, stored big-endian at `0x7FFC`). No signature | HW (custom images boot), FW |
| Package: 100-ball BGA, 5 x 5 mm, 1.0 V and 1.8 V supplies. DP 1.4/eDP receiver (1, 2 or 4 lanes, up to 6.75 Gbps), HDCP 1.4/2.2, one 4-lane DSI 1.2 / D-PHY 1.1 output up to 1.5 Gbps per lane, 3:1 VESA DSC, I2S audio, I2C slave. Sister parts: ANX7530 (quad MIPI, no DSC), ANX7533 (dual MIPI, DSC) | SRC (product brief AA-004748-PB-1) |
| Crystal: 24 MHz. Analogix's driver writes `0xA0:30` = `0x03` "24MHz" (the Deck reads `0x13`: bits 1-0 = 3) and a reference board uses a 24 MHz crystal. It matches our measured tick: Timer 0 = 1.13 ms per 6750 counts = 24 MHz / 4 | SRC (Chicago driver, Leap Motion board), HW |
| The main loop runs about 1586 times a second (stock + our hook) | HW |
| A debug UART: the firmware prints short strings (section 6) through the 8051 serial port (SCON `0x40`, mode 1, Timer 1 auto-reload). `R_SYS_CTRL_1` (`0x01:81`) bits 7:6 select the "MSDA" pin as UART or I2C, `REG_BAUD_DIV_RATIO` is `0x01:87`. Which physical pin, and whether it's reachable on the Deck board, is unknown | FW, HDR |

## 2. Pins and wiring on the Deck

The ANX7580's own ballout is not public. Its sister part, the ANX7530, uses
the same package (100-ball BGA, 5 x 5 mm), and its full ballout is on
sheet 2 of Leap Motion's "0084 AR Display Board Rev2.1" schematic
(leapmotion/ProjectNorthStar). That the ANX7580 uses the same balls is our
inference: likely, since the firmware and register map are shared, but not
proven.

### ANX7530 ballout (SRC; assumed for the ANX7580)

Rows A-K (no I), columns 1-10. `MIPI_xy` = port x, half y; the ANX7580 has
one MIPI port, so which of these balls carry its lanes is unknown.

| Row | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|
| A | XTAL_OUT | XTAL_IN | DC_TP | DP_SOURCE_SENSE | DP_RX_L0_N | DP_RX_L1_N | DP_RX_L2_N | DP_RX_L3_N | I2C_ADDR_SEL | MSDA |
| B | MIPI_10_L3_N | MIPI_10_L3_P | CHIP_POWER_UP | INTP | DP_RX_L0_P | DP_RX_L1_P | DP_RX_L2_P | DP_RX_L3_P | AVSS | I2S_MCLK |
| C | MIPI_10_L0_N | MIPI_10_L0_P | AVSS | AVSS | AVDD18 | AVDD18 | AVDD18 | AVSS | I2C_SDA | RESETN |
| D | MIPI_10_CLK_N | MIPI_10_CLK_P | DP_RX_AUX_N | AVDD10 | AVSS | AVSS | AVSS | DVDD18 | DP_RX_HPD | I2C_SCL |
| E | MIPI_10_L1_N | MIPI_10_L1_P | DP_RX_AUX_P | AVDD10 | DVSS | DVSS | DVSS | DVDD18 | MSCL | I2S_SD |
| F | MIPI_10_L2_N | MIPI_10_L2_P | AVSS | AVSS | DVSS | DVSS | DVSS | DVDD10 | MIPI_01_L3_N | MIPI_01_L3_P |
| G | MIPI_11_L2_N | MIPI_11_L2_P | AVDD18 | AVDD18 | AVDD18 | AVDD10 | AVDD10 | DVDD10 | MIPI_01_L0_N | MIPI_01_L0_P |
| H | MIPI_11_L1_N | MIPI_11_L1_P | AVSS | AVSS | AVSS | TEST_EN | I2S_WS | I2S_SCK | MIPI_01_CLK_N | MIPI_01_CLK_P |
| J | MIPI_11_CLK_N | MIPI_11_CLK_P | MIPI_11_L3_N | MIPI_00_L3_N | MIPI_00_L0_N | MIPI_00_CLK_N | MIPI_00_L1_N | MIPI_00_L2_N | MIPI_01_L2_N | MIPI_01_L1_N |
| K | MIPI_11_L0_N | MIPI_11_L0_P | MIPI_11_L3_P | MIPI_00_L3_P | MIPI_00_L0_P | MIPI_00_CLK_P | MIPI_00_L1_P | MIPI_00_L2_P | MIPI_01_L2_P | MIPI_01_L1_P |

How the reference board wires the control pins (SRC):

| Ball | Pin | Function |
|---|---|---|
| B3 | CHIP_POWER_UP | Driven by the host MCU. Power-up order in Analogix's driver: 1.8 V on, >= 1 ms, 1.0 V on, >= 2 ms, CHIP_POWER_UP high, >= 20 ms (clock stable), RESETN high, >= 10 ms (OCM starts) |
| C10 | RESETN | Driven by the host MCU |
| B4 | INTP | Interrupt output, 10 k pull-up to 1.8 V, active low (the host treats it as a falling edge). Raised by `SOFT_INTR` |
| A9 | I2C_ADDR_SEL | Selects the I2C addresses: 0 = page select `0x2A` / data `0x29` (7-bit), 1 = `0x47` / `0x43`. Tied low on the reference board |
| C9, D10 | I2C_SDA, I2C_SCL | I2C slave |
| A10, E9 | MSDA, MSCL | Master I2C / debug UART (`R_SYS_CTRL_1` bits 7:6: `11` UART, `10` I2C) or a GPIO function through `GPIO_MAP_0` (`0x79` = VSYNC output) |
| D9 | DP_RX_HPD | Hot-plug detect to the source |
| A4 | DP_SOURCE_SENSE | To the source-side AUX_N, before the AC-coupling capacitor |
| H6, A3 | TEST_EN, DC_TP | Tied low / not connected |
| A1, A2 | XTAL_OUT, XTAL_IN | 24 MHz crystal |
| F8/G8, D8/E8, D4/E4/G6/G7, C5-7/G3-5 | DVDD10, DVDD18, AVDD10, AVDD18 | 1.0 V and 1.8 V supplies |

The reference board has no external SPI flash, though the chip has a full
flash controller, so the firmware flash is probably inside the package (INF).

**Register access over I2C** (SRC, Analogix driver): write the page
("slave ID") to register `0x00` of the page-select address, then read or write
the data address at the register offset. 32-bit DSI registers go as 4 bytes,
LSB first. The Deck's BIOS uses `0x47`/`0x43`, so I2C_ADDR_SEL is high on the
Deck (EC/BIOS static, matching SRC).

### Signals around the bridge on the Deck

| Signal | What we know | How known |
|---|---|---|
| eDP from the APU | 2 lanes + AUX. The bridge is DPCD rev 1.2 (`0x000` = `0x12`), eDP rev `0x01` | HW |
| HPD to the APU | Controlled through the bridge: `ADDR_SYSTEM_CTRL_0` (`0x30:28`) bit 3 `FORCE_HPD_VALUE`, bit 2 `FORCE_HPD_EN`. The EC writes `0x08` in its state `09` (HPD not forced, so the bridge drives it normally) and `0x04` in state `1D` (forced low) before it cuts the bridge's power | EC, HDR |
| Interrupt to the EC (INTP) | The OCM sets a bit in `INT_NOTIFY_MCU0/1` (`0x01:90/91`), then `ADDR_SW_INTR_CTRL` (`0xA044`) bit 0 `SOFT_INTR`, which pulls INTP low. `DPPLL_REG2` (`0x0A:22`) bit 2 `EXT_INTR_OUTPUT` enables the pin; `main` sets it. The host clears each event bit by writing it back, then `SOFT_INTR`. On the EC side GPF4 (`0x1606` bit 4) is the likely input: state `0A` waits for it to go **low**, which fits an active-low INTP | FW, HDR, SRC; GPF4 = INF |
| I2C from the EC | Addresses `0x47` (page select) / `0x43` (data), 7-bit. The EC reaches every register as "slave ID = page, offset = register" (section 3), in its init tables and in the mailbox (`0x0BA4`: READ8/WRITE8/READ32/WRITE32). Which EC SMBus channel it is on is unknown | EC/BIOS, SRC, HW |
| Bridge power and reset | EC state machine (`0x0FD2`): state `01` raises GPI5, state `02` GPI6 and GPA5, then waits for the OCM to report ready (`0x01:05` = `0xF0/0xF2`). Power-down (state `1D`) drops GPI6 (GPH2 on the `0x042C` board variant); state `1E` drops GPI6 and GPA5; the suspend and shutdown lists (`0xB2DC`) drop GPA5, GPI6 and GPI5, then GPH6. GPA5 is most likely the panel reset and GPH6 the panel's 3.3 V (names from Valve's OLED Deck EC). Analogix's order (1.8 V, 1.0 V, CHIP_POWER_UP, RESETN) suggests these are the two supplies and the chip-enable lines, but which GPIO drives which is unknown | EC; mapping INF |
| GPC6 | Raised by the EC at the end of the display init (state `15`) and on `_WAK`, lowered on `_PTS`/suspend. Its function (panel enable, eDP HPD, backlight) is unknown | EC |
| DSI to the panel | 4 data lanes + clock, through the Deck's 39-pin LCD connector (pinout in PANEL-REFERENCE.md). Continuous clock (`LPCLK_CTRL` = 1). Non-continuous (`3`) gave no picture on the OLED | HW |
| Panel reset (LCM_RST, connector pin 10) | Most likely EC pin GPA5, named `LCD_RST` in Valve's OLED Deck EC (pin table decoded; carried over to the LCD board, INF). No driver found in the OCM. The stock OCM never touches its two GPIOs (`GPIO_MAP_0/1` `0x01:41/42`, data and output-enable bits in `0x01:EE`) | FW, EC (searched, not found) |
| TE (connector pin 1) | Nothing in the OCM reads a TE input | FW (searched, not found) |
| Panel PWM (connector pin 11) | Not used: the OLED's brightness is DCS `0x51` over DSI | HW |
| Bridge I2C master ("CONFIG_X", `0x01:F6-FD`) | Exists in the header (DDC/I2C master on a pin). The stock OCM never uses it | HDR, FW |

## 3. Register map

The OCM sees the chip's registers in its XDATA space as `page:offset`
(`0x0100` + offset = page `0x01`). The EC uses the same page number as its
"slave ID". Names are from the Analogix header unless marked.

| Page | Header name | What it is | Used by stock OCM |
|---|---|---|---|
| `0x01` | `SLAVEID_SPI` | System block: flash controller, OCM control, EC notifications, panel table, test pattern, version | yes |
| `0x02` | `SLAVEID_PPS` | Output (panel-side) video timing at `0x14-0x26`, DSC status `DSC_DEBUG_2` at `0x7C`, DSC PPS bytes `0x80-0xEF` | timing only |
| `0x03` | `SLAVEID_EDIT_BUF` | EDID buffer (`0x80`+ external EDID); the EC pushes DeckSight's EDID here (state `06`) | reads `0x36/37` |
| `0x08` | `SLAVEID_MIPI_CTRL` | D-PHY timers, MIPI TX power-down, MIPI TX state/interrupts | yes |
| `0x0A` | `SLAVEID_SERDES` | eDP receiver analog (SerDes), DP PLL, interrupt-output enable, power control | yes |
| `0x10`-`0x17` | `SLAVEID_DPCD` | The DPCD the APU reads and writes over AUX (`0x1000` + DPCD address). Only some blocks are real storage, see section 8 | yes |
| `0x20`-`0x22` | `SLAVEID_MAIN_LINK` | eDP main link: measured input timing, M/N, FIFO, link interrupts | yes |
| `0x30`-`0x33` | `SLAVEID_DP_IP` | eDP receiver control: HPD force, HDCP, floating DPCD zones, AUX, link-training interrupts | yes |
| `0x50`-`0x52` | `SLAVEID_AUDIO` | DP audio receive (unused on the Deck) | yes |
| `0x60` | `SLAVEID_VIDEO` | Input video: measured active size, stable detection, video interrupts | yes |
| `0x70` | `SLAVEID_PLL` | Video PLL, PLL interrupts | yes |
| `0xA0`-`0xA2` | `SLAVEID_DP_TOP` | Power-down, resets, interrupt control and masks | yes |
| `0xC0` | `SLAVEID_MIPI_PORT0` | DesignWare DSI host, port 0 (the only one on the ANX7580) | yes |
| `0xD0`-`0xF0` | `MIPI_PORT1-3` | Ports 1-3 exist only on the 4-port ANX7530 | no |

### Page `0x01` (system)

| Reg | Name | Meaning and our use | How known |
|---|---|---|---|
| `00-05` | `R_RAM_*` | RAM loader; `0x05` `R_RAM_CTRL` bit 7 `FLASH_DONE` (flash controller idle; the EC's "ready" byte reads `0xF0/0xF2`), bit 5 `CRC_OK`, bit 4 `LOAD_DONE` | HDR, HW |
| `0F/10`, `31/32`, `33` | `R_FLASH_ADDR_H/L`, `R_FLASH_LEN_H/L`, `R_FLASH_RW_CTRL` | Flash address, length-1, command (bit 1 read, bit 0 write, bit 5 erase, bit 6 general instruction). Our flash tool uses them through the EC mailbox | HDR, HW |
| `11-30`, `60-7F` | `R_FLASH_ADDR_0`, `FLASH_READ_D0` | Write and read data windows (32 bytes) | HDR, HW |
| `34-38` | `R_FLASH_STATUS_0-4` | SPI status/opcode bytes (`0x38` = SPI status register) | HDR, HW |
| `3F` | `R_FLASH_CTRL_0` | bit 5 `AUX_DET`: the OCM debounces it and reports "cable out" (`INT_NOTIFY_MCU0` bit 0) or "cable in" (bit 3) | HDR, FW |
| `40` | `R_DSC_CTRL_0` | bit 0 `DSC_EN` (the encoder); bit 7 `READ_STATUS_EN` (flash status fetch, a different use of the same register) | HDR, FW, HW |
| `41/42` | `GPIO_MAP_0/1` | Bridge GPIO function map. Unused by the stock OCM | HDR |
| `48` | header: `GPIO_CTRL_1` | Written by `timing_recalc`: `0x15` with DSC on, `0` without. The header name doesn't match this use | FW, HW |
| `49` | header: `GPIO_CTRL_2` | Panel config written by `timing_recalc`: bits 1-0 port count, bits 3-2 mode, bit 4 `TRAN_ORDER` (panel order) | FW, HDR |
| `4B` | `GPIO_STATUS_1` | bit 0 `FLASH_WP`. Reads vary per boot (`0x18/0x10/0x08`); bit 3 is set by the hardware while DSC is on | HDR, HW |
| `80-8F` | system control | **Never write.** `0x89` `OCM_DEBUG_CTRL` bit 6 `OCM_RESET` halts the MCU; a write to `0x80` stopped the bridge answering until a power cycle | HDR, HW |
| `81`, `87` | `R_SYS_CTRL_1`, `REG_BAUD_DIV_RATIO` | Debug UART pin select and baud (section 1) | HDR, FW |
| `90` | `INT_NOTIFY_MCU0` | Event bits for the EC (section 5) | HDR, FW, HW |
| `91` | (not in header) | Second event byte for the EC (section 5) | FW |
| `92` | (not in header) | OCM option bits, only read by the stock firmware: bit 1 (start-up), bit 2 = recompute porches on every video stable (`porch_recalc`), bit 3 (PLL set-up), bit 4 (power-down path). r04's EC tables don't write it; who sets it, if anyone, is unknown | FW |
| `93/94` | `VIDEO_STABLE_DELAY_L/H` | Delay before `VIDEO_STABLE` is reported | HDR, FW |
| `96/97` | `CHIP_ID_HIGH/LOW` | Written by the OCM from OTP (section 1). Deck: `75 80`. `98` `OCM_VERSION_MAJOR` reads `0x16`, `99` `OCM_BUILD_NUM` the build (`0xEB` on Fix v3) | HDR, FW, HW |
| `98/99` | `OCM_VERSION_MAJOR`, `OCM_BUILD_NUM` | Firmware version from code `0x101/0x102`. Stock `06 04`; our builds put the build byte here (`0xEB` = Fix v3) | HDR, HW |
| `9C` | `HDCP_LOAD_STATUS` | bit 7 OCM CRC, bits 5-0 HDCP firmware/key load and CRC flags | HDR |
| `9D` | `SW_PANEL_FRAME_RATE` | Panel table frame rate (r04: 80) | HDR, EC |
| `9E` | `MISC_NOTIFY_OCM0` | From the EC: bit 7 `MCU_LOAD_DONE` (apply the table), bit 6 `PANEL_INFO_SET_DONE` (use `0x9F`), bit 5 `AUD_MCLK_ALWAYS_ON`, bits 4-1 options the firmware tests. r04 writes `0xC0` | HDR, FW, EC |
| `9F` | `MISC_NOTIFY_OCM1` | **DSI lane rate as a percentage of the pixel data rate** when `0x9E` bit 6 is set: r04's `0x7B` = 123 % = lanes 1.23x (read on the Deck: `0x7B`, with `9D` = `0x50`, `9E` = `0xC0`). With `0x9F` = 0: 1.2x in burst, 1.0x otherwise; with bit 6 clear: 1.2 x 1.02 | FW (f_3387), HW |
| `A0-AF` | `SW_H_ACTIVE` ... `SW_VBP` | Panel timing table (16-bit little-endian). r04: 1080 + 136/1/24, 1920 + 20/1/15 | HDR, EC, HW |
| `B0` | `SW_PANEL_INFO_0` | bits 7-6 panel count, 5-4 MIPI ports, 3-2 lanes-1, 1-0 video mode. r04 `0x0C` (4 lanes) | HDR, EC |
| `B1` | `SW_PANEL_INFO_1` | bit 0 panel order, bit 1 DSC, bits 3-2 transmit mode (0 sync pulses, 1 sync events, 2 burst), bit 5 `VIDEO_BIST_MODE` (colour bars), bit 6 `SET_DPHY_TIMING`. r04 `0x44` (events), stock LCD `0x48` (burst) | HDR, EC, HW |
| `B2-B7` | `SW_AUD_MAUD/NAUD_SVAL` | Audio M/N values (unused) | HDR |
| `B9-C2` | (free) | Used by Valve's Galileo firmware; our builds keep their state here | SRC (Galileo), HW |
| `ED` | `TEST_PATTERN_CTRL` | `0x80` `TEST_PATTERN_EN`, `0x08` `DISPLAY_BIST_EN`, `0x10-0x30` pattern modes. Colour bars confirmed on the panel (E21) | HDR, HW |
| `EF/F0` | `H_BLANK_L/H` | Horizontal blanking used with DSC | HDR |
| `F1`, `F2` | `REG_BYTE_CLK_EN`, `MIPI_CLK_EN` | Written by `timing_recalc` | HDR, FW |
| `F6-FD` | `CONFIG_X_*` | I2C master (unused) | HDR |
| `FF` | `R_VERSION` | Chip revision; read with the chip ID | HDR, FW |

### Other pages (registers the stock OCM uses)

| Reg | Name | Meaning | How known |
|---|---|---|---|
| `0x02:14-26` | `REG_ADDR_ACTIVE_LINE_CFG` ... `V_B_PORCH_CFG` | Output timing, written by `timing_recalc` from the panel table; with DSC the horizontal values are the compressed ones | HDR, FW |
| `0x02:7C` | `DSC_DEBUG_2` | Encoder FIFO errors: bits 7-4 overflow, 3-0 underflow (buffers 00/01/10/11). `0x88` = buffer 00 over- and underflow, seen in every DSC test | HDR, HW |
| `0x02:80-EF` | `PPS_REG_0-111` | DSC picture parameter set. The stock OCM never writes it; it stays zero unless we write it | HDR, HW |
| `0x08:00` | `R_MIPI_TX_PORT_PD` | MIPI TX power-down | HDR, FW |
| `0x08:01-0E`, `18`, `2A-31` | `R_MIP_TX_PHY_TIMER_0-21`, `R_MIP_TX_TLPX_COUNTER` | D-PHY timers, written by `f_3712` when `SET_DPHY_TIMING` is set. With DSC the firmware divides them by 3 | HDR, FW |
| `0x08:22` | `R_MIP_TX_STATE` | bit 0 `MIPI_TX_STABLE_STATE`. Reads `0x01` (stable) with a picture on Fix v3 | HDR, HW |
| `0x08:23-25` | `R_MIP_TX_INT` / `_MASK` / `_CLR` | MIPI stable/jitter interrupts | HDR |
| `0x08:3A-41` | `R_MIPI_PHY` ... | PHY set-up from `timing_recalc` | HDR, FW |
| `0x0A:22` | `DPPLL_REG2` | bit 2 `EXT_INTR_OUTPUT` | HDR, FW |
| `0x0A:3C` | `SERDES_POWER_CONTROL` | bit 4 `OCM_LOAD_DONE`; the Galileo firmware's start-up path keys on it | HDR, FW |
| `0x0A:02-4A` | `SERDES_*`, `RX_REG*` | eDP receiver analog set-up (`f_3623` at start-up) | HDR, FW |
| `0x20:48-80` | `ADDR_HSTART/HSW/HTOTAL/HWIDTH/VHEIGHT/VSW/VTOTAL_DBG` | **The incoming eDP timing as the bridge measures it.** The OCM reads only width and height (`f_3c4f`). Read on the Deck (green-cast log at 46 Hz, `--identity` on 2026-12-06): width/height `1080 x 1920` correct; `HTOTAL`/`VTOTAL` `0x04`/`0x07` = high bytes of the totals; `HSTART`/`HSW`/`VSW` `0` (probably high bytes as well). The first thing to check in any future DSC or scaler work | HDR, FW, HW |
| `0x20:9C`, `A0-B4` | `ADDR_MAIN_LINK_CTRL`, `M/N_FORCE_VALUE` | Video clock M/N (forced for the colour-bar generator); bits for FIFO error reset/refill/compensation | HDR, FW |
| `0x20:E8/EC` | `ADDR_VIDEO_FIFO_PRE_FILLER_L/H` | Input FIFO threshold (`input_fifo_setup`: x3 with DSC, max `0x700`) | HDR, FW |
| `0x22:90-A4` | `ADDR_VID_M_RPT`, `ADDR_NVID` | Received video M/N (24-bit), used by `dsi_pll_setup` for the lane clock | HDR, FW |
| `0x22:C0-D8` | `ADDR_MAIN_LINK_INTR0-2` / masks | Includes `MAIN_LOST_FLAG`, `MAIN_FIFO_OVFL/UNFL`, MSA update, BS/BE count errors | HDR |
| `0x22:F0` | `ADDR_MAIN_LINK_STATUS_0` | bit 1 `VIDEO_MN_READY_INT` ("re-ca": recalculate, DSI reset, EC bit 2), bit 0 `VIDEO_UNMUTE_INT` (EC bit 4) | HDR, FW |
| `0x30:28` | `ADDR_SYSTEM_CTRL_0` | HPD force (section 2) | HDR, EC |
| `0x31:40` | `ADDR_HDCP2_CTRL` | bit 5 `HDCP2_FW_EN`, bit 6 `HDCP_VERSION` (firmware prints "H1.4"/"H2.2") | HDR, FW |
| `0x31:80-BC` | `ADDR_FLOATING_DPCD_ZONE_n` | Maps 32-byte DPCD blocks into RAM: value = DPCD address >> 5. Stock sets zones 0-1; our builds also map `0x300`/`0x320` (brightness), `0x340`/`0x360` (probe results) and, from Fix v3.3, `0x380` (the firmware's name, zone 6) | HDR, HW |
| `0x33:20-40` | `ADDR_DPIP_INTR` / mask | bit 2 `LINK_TRAINING_FAIL_INTR` (firmware prints "LTF", EC bit `0x91` bit 4), bit 3 align unlock, bit 0 video format change | HDR, FW |
| `0x60:10-1C` | `ADDR_ACT_PIX`, `ADDR_ACT_LINE` | Measured input active pixels and lines. Read once (same log): 1080 x 1920, matching the mode | HDR, HW |
| `0x60:40` | `ADDR_VID_STABLE_DET` | bit 2 `VID_STRM_STABLE_STATUS` | HDR |
| `0x60:C0` | `ADDR_VID_INT` | bit 0 `VID_STRM_STABLE_INT` (stream stable: the stock firmware's full DSI reset at every video start), bits 1-5 type/sync/H/V resolution change, vsync | HDR, FW |
| `0x70:10` | `ADDR_VPLL_ANALOG_4` | Video PLL: bit 6 set without DSC, bit 7 for the colour-bar generator | HDR, FW, HW |
| `0x70:14` | `ADDR_VPLL_CTRL_0` | PLL divider from the lane rate | HDR, FW |
| `0x70:90/94` | `ADDR_PLL_INTR` / mask | `VPLL_UNLOCK_INT` bit 3 | HDR |
| `0xA0:00` | `ADDR_PWD_SEL` | Power-down select | HDR, FW |
| `0xA0:10/14` | `ADDR_RST_SEL_0/1` | Automatic resets: on main video change, align status, lane decode, PLLs | HDR, FW |
| `0xA0:18-20` | `ADDR_RST_CTRL_0-2` | Software resets: logic, AUX, RX top, main link, video, HDCP, SerDes, video PLL, audio | HDR, FW |
| `0xA0:40` | `ADDR_POWER_STATUS` | bits 2-0: AUX, main link, video status | HDR |
| `0xA0:44` | `ADDR_SW_INTR_CTRL` | bit 0 `SOFT_INTR` (interrupt to the EC), bit 6/7 PLL interrupt | HDR, FW |
| `0xA0:48/4C` | `ADDR_INTR` / mask | Top-level: main link, DP IP, DPCD, audio, video, SerDes, HDCP, video on | HDR |

### DSI host (page `0xC0`, DesignWare)

Values on the Deck in normal use (r04 table, Fix v3), 60-90 Hz:

| Reg | Name | Value | Note |
|---|---|---|---|
| `04` | `PWR_UP` | 1 | 0 then 1 = the "light" reset Valve's firmware uses |
| `10` | `DPI_COLOR_CODING` | 5 | RGB888 (6 bpc input is expanded) |
| `34` | `MODE_CFG` | 0 | 0 video, 1 command (the EC sends the panel init in command mode) |
| `38` | `VID_MODE_CFG` | `0x3F01` | sync events, low-power in all blanking; burst = `0x3F02` |
| `3C` | `VID_PKT_SIZE` | 1080 | 360 with DSC |
| `50` | `VID_HLINE_TIME` | 931 | in lane byte clocks; the same at every refresh rate |
| `54-60` | `VID_VSA/VBP/VFP/VACTIVE` | 1, 15, 20, 1920 | from the panel table |
| `68` | `CMD_MODE_CFG` | `0x010F7F00` | commands sent in low-power |
| `6C`, `70`, `74` | `GEN_HDR`, `GEN_PLD_DATA`, `CMD_PKT_STATUS` | | DCS writes and reads (section 7) |
| `94` | `LPCLK_CTRL` | 1 | continuous clock; 3 (non-continuous) = no picture |
| `A0` | `PHY_RSTZ` | | the stock full reset rewrites it at every video start |
| `BC`, `C0` | `INT_ST0/1` | | **Don't read**: reading clears error state and was never needed |
| `F0` | vendor | 0, 1 with DSC | DSC compression packets |

## 4. The OCM firmware (stock v1.06.04)

| Item | Detail | How known |
|---|---|---|
| Image | 32 KB at flash `0x1000`; code uses `0x0000-0x3E11`, `0x3E20-0x7FFB` free; version bytes at `0x100-0x102`; CRC at `0x7FFC` | FW, HW |
| Same in stock and r04 BIOS | The BIOS carries the image (FFS `9043a177-…`); r04 doesn't change it | FW |
| Start-up | `startup` (`0x3414`, Keil C, `SP = 0xEF`, stack only `0xF0-0xFF`) → `main` (`0x37D7`): interrupts on, version and chip ID published, `video_init`, then the main loop `scheduler` + `main_task` | FW |
| Interrupts used | Timer 0 (`0x000B` → `0x29F9`, soft timers), Timer 1 (UART baud), serial (`0x0023` → `0x3988`, debug output). External interrupt 0 has a handler (`0x3DEE`) but is never enabled. The firmware never touches the 8051 port pins (P0-P3) | FW |
| Free IRAM | `0x1E`, `0x1F` (one register bank only) | FW |
| RAM | XDATA is not RAM except where it maps chip registers or a floating DPCD zone. `0x1340-0x137F` is not storage (E14 lost data there) | HW |
| Clock and tick | Timer 0 reload `0xE5A2`, 1.13 ms per tick | HW |
| ISP over AUX | `isp_dispatch` (`0x23D3`): DPCD `0x52D` drives a state machine that can reprogram the bridge's flash over AUX | FW |

Named routines (full list in `tools/bios/ocm_annotations.py` in the `research-archive` tag):

| Address | Name | What it does |
|---|---|---|
| `0x0666` | (table load) | Reads the EC's panel table `0x01:9D-B1` into IRAM; `B1` bit 5 → BIST flag (IRAM `0x5D` = `0x20`) |
| `0x0103` | `dsi_setup` | DSI and D-PHY set-up from the table |
| `0x0FDC` | `video_event_handler` | All input events (section 5) |
| `0x13C0` | `dsi_pll_setup` | Lane rate from the received M/N, x 1/3 with DSC |
| `0x1EAF` | `video_init` | Start-up video set-up |
| `0x213F` | `timing_recalc` | Output timing, `0x01:48/49`, PLL `0x70:10` |
| `0x272A` | (chip ID) | OTP read → chip ID `0x7530/7533/7580` and a feature mask |
| `0x289C` | `porch_recalc` | Only if `0x01:92` bit 2: "NEW HFP=%d" |
| `0x2AF3` | `dsi_host_reset` | Full reset: `PWR_UP` 0→1, `PHY_RSTZ`, `LPCLK_CTRL` = 1. Called at every stream-stable and recalculate event: the cause of the original colour fault |
| `0x2DC5` | `input_fifo_setup` | FIFO threshold; x3 with `DSC_EN` ("DSC.") |
| `0x2CD6` | (HDCP) | "H1.4" / "H2.2" |
| `0x32F7` | (colour bars) | Generator PLL and `TEST_PATTERN_CTRL` = `DISPLAY_BIST_EN` |
| `0x3387` | (lane factor) | Applies `0x01:9F` (section 3) |
| `0x34A0` | `power_down` | DPCD `SET_POWER` D3: "SB"/"SY" |
| `0x3712` | (D-PHY timers) | Page `0x08` timers |
| `0x3C1F` | `video_stable_notify` | `VIDEO_STABLE` to the EC |
| `0x3DAB` | `delay_busy` | Uncalibrated busy wait |

## 5. Events: what the bridge tells the EC

The OCM sets a bit, then pulses `SOFT_INTR`. Names from the header where it
has them; the strings are the firmware's own debug output.

| Register bit | Header name | Raised when | Debug string |
|---|---|---|---|
| `0x90` bit 0 | `AUX_CABLE_OUT` | `AUX_DET` (`0x01:3F` bit 5) set after debounce | "cable out." |
| `0x90` bit 1 | `VIDEO_STABLE` | stable stream, after `VIDEO_STABLE_DELAY` | |
| `0x90` bit 2 | `VIDEO_RE_CACULATE` | M/N ready (`0x22:F0` bit 1): DSI reset + PLL recalculation | "re-ca" |
| `0x90` bit 3 | `AUX_CABLE_IN` | `AUX_DET` clear after debounce | "cable in." |
| `0x90` bit 4 | `VIDEO_INPUT_EMPTY` | video unmute event (`0x22:F0` bit 0), power-down, "re==0" | "VMH"/"VMD" |
| `0x90` bit 5 | `AUDIO_MN_RST` | audio FIFO underflow (`0x50:10` bit 5) | "AU" |
| `0x90` bit 6 | `VIDEO_NOT_MATCH` | not raised by the stock firmware | |
| `0x90` bit 7 | `AUDIO_PLL_RST` | audio mute/FIFO overflow (`0x50:10` bits 4/6) | "AI" |
| `0x91` bit 0 | — | power-down (DPCD `SET_POWER` D3) | "SB" |
| `0x91` bit 1 | — | `f_3A20` (normal power) | "NOR" |
| `0x91` bits 2/3 | — | DPCD `0x270` (`TEST_SINK`) bit 7 seen set / clear (debounced) | |
| `0x91` bit 4 | — | link training failed | "LTF" |

In the EC display code we searched, r04 uses only `VIDEO_STABLE` (state `0B`
polls it at start-up). Once
the panel is running it ignores the rest, which is why the bridge itself must
handle video restarts (Fix v1-v3).

## 6. What the EC writes to the bridge (r04)

Display power-on order (EC state `0x0FD2`): `01` rail GPI5 → `02` GPI6,
GPA5 → `03-05` SPI set-up, wait for `0x01:05` = `0xF0/0xF2` → `06` EDID to
page `0x03` → `1F` DPCD table (EC `0x6965`) → `07` panel table (EC `0x69AE`,
ends with `0x9F` = `0x7B`, `0x9E` = `0xC0`) → `08` delay → `09` HPD
(`0x30:28` = `0x08`) → `0A` wait for GPF4 → `0B` wait `VIDEO_STABLE` → `11`
command mode → `13` panel DCS init (EC `0x6E55`) → `15` video mode, raise
GPC6 → `16` idle. Mailbox `0x0BA4` works only in `16`/`19`.

| Table | Contents |
|---|---|
| DPCD (`0x6965`) | `0x001` = `0x0A` (2.7 Gbps), `0x002` = `0x82` (2 lanes, enhanced framing), `0x100-0x106`. Fix v3 puts back `14 c2` (5.4 Gbps) from the bridge |
| Panel (`0x69AE`) | Timing (section 3, `0xA0-AF`), `0x9D` = 80, `0xB0` = `0x0C`, `0xB1` = `0x44`, `0x9F` = `0x7B`, `0x9E` = `0xC0` |
| DCS init (`0x6E55`) | 5-byte records written to the DSI host (`GEN_HDR`/`GEN_PLD_DATA`), `0xAA` = delay. Contents in PANEL-REFERENCE.md |

## 7. Talking to the panel through the bridge

- **DCS write:** payload words to `GEN_PLD_DATA` (`0xC0:70`), then the header
  to `GEN_HDR` (`0xC0:6C`): `0x05` short, `0x15` short with parameter, `0x39`
  long. HW.
- **DCS read** (Valve's Galileo method, works since E15): `GEN_HDR` =
  `(N << 8) | 0x37` (max return size), then `(cmd << 8) | 0x06`, poll
  `CMD_PKT_STATUS` (`0xC0:74`) bit 4 for up to about 34 ms, then read
  `GEN_PLD_DATA` whatever the status says. Reads only answer after sleep out,
  and only in user command set (page select `9F 00`). In a DSI line with no
  low-power time (events timing with an exact line) the read never completes
  (`CMD_PKT_STATUS` `0x56`, read busy). HW.
- **A read is not harmless**: on r04 a read made the picture roll. Keep reads
  inside a wake sequence. HW.
- `0xC070-73` is read only as part of a DCS read.

## 8. DPCD on this bridge

| Address | Meaning | How known |
|---|---|---|
| `0x000-0x00E` | Capabilities. Rev 1.2, the bridge's defaults `14 c4` after a wake | HW |
| `0x060-0x06C` | eDP DSC capability (decoder side): filled in but `0x060` = 0 | HW |
| `0x100/0x101` | Link rate / lane count set by the APU | HW |
| `0x202-0x204` | Lane status (`77 00 01` = locked, aligned) | HW |
| `0x270` | `TEST_SINK`; bit 7 raises EC events | FW |
| `0x300-0x33F` | Our firmware's use: brightness `0x317` (`0x13` = OLED, AUX brightness), `0x320-0x325` level/transition, `0x32E` apply, `0x32F` panel enable (driver), `0x330-0x33F` our status counters and probe | HW (needs zones 2-3) |
| `0x340-0x37F` | Panel reads (zones 4-5): replies `0x340-0x35F`, list `0x360-0x36F`, counts, `0x37D` group, `0x37E` skip, `0x37F` RAM mark `0x5A`. In a test mode (below) the DSC/scaler results use `0x340-0x37E` instead | HW |
| `0x380-0x39F` | Fix v3.3 on: the firmware's name, ASCII, NUL-padded (`DeckSight Fix v3.7`), copied at power-up (zone 6). Read by `decksight.py status` | emulated |
| `0x3A0-0x3BF` | Fix v3.6 on (and E29-E34): panel writes (zone 7, cleared at power-up): `0x3A0` selection, `0x3A1-0x3BC` the host's list, `0x3BE` wakes that sent writes, `0x3BF` which slot sends them | HW |
| `0x3BD` | Fix v3.6 on: test mode (`--panel-tests`): 0 = panel reads (normal), 1 = DSC test (E22), 2 = scaler test (E15). `0x33E`/`0x33F` are then that test's request/status. `decksight.py panel-test` | emulated |
| `0x52D` | ISP (flash over AUX) control | FW |
| `0x600` | `SET_POWER`: 1 = D0, 2/5 = D3 (power-down) | FW, HW |
| `0x2200` | Extended capability `14 19 c4 c1` (ignored by the driver) | HW |

A DPCD block is real storage only if a floating zone maps it
(`0x31:80+`); unmapped writes are lost (AUX returns an error or reads 0).

## 9. Confirmed on the Deck: what works and what doesn't

| Works | Build / date |
|---|---|
| Reading and rewriting the bridge's SPI flash through the EC mailbox (77 s read, about 6 min write); custom images with our CRC boot | 2026-11-29 |
| Our code in the main loop and Timer 0 hooks; page `0x01:B9-C2` usable as our registers | D6/D8 |
| A light DSI reset (`PWR_UP` only) while the panel sleeps, then the panel's own wake order: 140/140 refresh changes good (the colour-fault fix) | E9, Fix v3 |
| AUX brightness (DPCD `0x317/0x320`) turned into DCS `0x51` | E1-E3, Fix v2 |
| eDP 2 x 5.4 Gbps, 40-90 Hz at 8 bpc with short host blanking | Fix v3 |
| DCS reads from the panel (after sleep out, page `9F 00`) | E15, E21 |
| Colour bars (`TEST_PATTERN_CTRL` `DISPLAY_BIST_EN`) after a mid-stream switch | E21 |
| `DSC_EN` switching the encoder on and off live; the panel accepts our PPS (read back with `A2`) | E12, E21 |

| Doesn't work | What we saw |
|---|---|
| Non-continuous DSI clock (`LPCLK_CTRL` 3) | no picture (DC) |
| Input pixel clock above about 200 MHz | doubled picture, then black; once left the panel needing a full power-up |
| DSC with the APU's picture, switched on mid-stream (E16-E22: slices, transmit mode, lane factor and line timing all varied) | black every time, `DSC_DEBUG_2` = `0x88`, panel `0F` "timing not met". With the colour bars through the encoder the panel showed a rolling corrupt picture with timing met. So the break is between the eDP input and the encoder |
| DSC set at the bridge's own start-up, in Analogix's order (EC paused before `0x9E`, 2026-12-16) | applied by the stock start-up as planned, still `0x88` once video ran. See [DSC-INVESTIGATION.md](DSC-INVESTIGATION.md) |
| Writing `0x01:80` | bridge stopped answering until a power cycle |

## 10. Hazards

- Never write page `0x01` `0x80-0x8F`.
- Never read DSI `0xBC`/`0xC0`; read `0xC070-73` only inside a DCS read.
- XDATA outside mapped registers and floating zones is not RAM.
- Keep the input pixel clock under 200 MHz (the refresh test refuses more).
- The EC's boot path is fine as it is: our builds leave it alone.

## 11. Analogix's own DSC order (SRC, Chicago driver)

The published driver never runs its DSC routine (it is compiled only for one
Sharp panel and its PPS table is missing), but its order is:

1. Power up, read the chip ID, check `0x01:9C` bit 7 (firmware CRC).
2. EDID into page `0x03`.
3. Panel table `0x01:A0-AF`, `0x9D`, `0xB0`, `0xB1` (with `PANEL_DSC_MODE`),
   then `0x9E |= PANEL_INFO_SET_DONE` ("should be set after parameters
   setting done").
4. DSC (in `DSC_setting`): `H_BLANK` = (HFP + HSYNC + HBP) x 3 x 12 / 10 + 1,
   then `DSC_EN`, then the PPS byte by byte to `0x02:80+`. The source's
   horizontal timing and EDID are 3x the panel's.
5. `0x9E |= MCU_LOAD_DONE`, `0xA0:00` = `0xFF`; panel power on.
6. Wait for `OCM_LOAD_DONE` (`0x0A:3C` bit 4), 200 ms, release HPD
   (`0x30:28`), wait for video stable (`0x60:40` bit 2), then the panel's DCS
   init, sleep out, display on.

So the encoder is set up before the bridge's own start-up and before the eDP
link exists. E16-E27 switched it on mid-stream; the 2026-12-16 test did it in this order at start-up, with the same fault.
(The newer ANX7625 Linux patches load the PPS first, then set `DSC_EN`.)

## 12. Not known yet

- Whether the ANX7580 really uses the ANX7530 balls, and which EC SMBus
  channel the bridge is on.
- Whether the bridge's GPIOs (`GPIO_MAP_0/1`) or the EC drive the panel's
  LCM_RST, and what GPC6 is.
- The low bytes of the measured totals, porches and sync widths: the
  header names only one byte each (`0x20:48`, `50`, `58`, `78`, `80`), and
  `HSTART`/`HSW`/`VSW` read `0`, so those are probably high bytes too. Width
  and height read correctly (`decksight-anx-status.py --identity`, in the `research-archive` tag).
- How to set the encoder up so it takes the eDP picture. Setting it before
  `MCU_LOAD_DONE` at the bridge's start-up was tried and did not help:
  see [DSC-INVESTIGATION.md](DSC-INVESTIGATION.md).
