# DeckSight OLED panel: hardware reference

What we know about the DeckSight 7" OLED panel and its driver IC, the Chipone
ICNA3512, as used in the Steam Deck LCD model through the ANX7580 bridge
(BRIDGE-REFERENCE.md). It collects facts from the whole investigation in one
place, with how each one is known.

**How each fact is known.**

| Tag | Meaning |
|---|---|
| **HW** | Seen on the Deck: a DCS read, a test result or the picture |
| **EC** | In the r04 EC firmware (the panel init it sends) |
| **DS** | The ICNA3512 Preliminary Datasheet V0.00 (Chipone, marked confidential: summarised here, not copied. Copy in github.com/csvke/panel-chipone-icna3512, `reference/ICNA3512/`) |
| **MOD** | A module datasheet for a 7" 1080x1920 ICNA3512 module: DXQ7D0023 (csvke repo, `datasheet/`) or Hongguang HG070FH002 (hongguangdisplay.com). DeckSight's exact module part number is unknown |
| **REF** | Reference code for this panel: mainline Linux `panel-chipone-icna35xx.c` (AYN Odin 2 Portal, Ayaneo Pocket DS), AYN's Android tree, Chipone/Visionox "GVO G1700" bench scripts and an RK3288 device tree (csvke repo), Chipone's `OneSys-3512` tuning tool (`Gamma3512.dll` / `ICNA3512_TOOL` in `github.com/Darcy-Lee/THU_COB_test_macro`, inspected statically), Xiaomi `n16t` (`github.com/peridot-dev/android_kernel_xiaomi_sm8635-devicetrees`, `dsi-panel-n16t-36-0f-0b-dsc-vid.dtsi`) and Huawei `abr` (`github.com/0wnerDied/android_kernel_huawei_sm8350`, `abr_190_d01_6p46_qcom.dtsi`) |
| **INF** | Our inference. Not proven. |

## 1. Identity

| Fact | How known |
|---|---|
| Driver IC: Chipone ICNA3512. The panel accepts its command set (unlock `9C A5A5`/`FD 5A5A`, group select `9F`), answers documented reads (`0A`, `0F`, `A2` …) and returned a PPS laid out as the datasheet describes | HW, EC, DS |
| 7", 1080 x 1920 portrait, 4-lane MIPI DSI, AMOLED. DeckSight's EDID says 90 x 160 mm | HW, EC |
| Native vertical timing in the r04 table, VFP 20 / VSA 1 / VBP 15 (vtotal 1956), is exactly Linux's ICNA3512 mode and the Chipone bench timing | EC, REF |
| The same panel family is used in the AYN Odin 2 Portal and as the Ayaneo Pocket DS top screen. Linux's Kconfig calls them Tianma panels; DeckSight's supplier is not public | REF |
| Module specs (HG070FH002): 800 nits typical (720-880), HBM 1000, gamma 2.2 +/- 0.2, white (0.310, 0.316), touch FocalTech FT3519 | MOD |
| Measured on one DeckSight panel (DeckSight's own ICC profile): picture gamma about 2.36, white (0.3117, 0.3197), 84.66 nits at an unrecorded brightness setting | SRC (ICC/DeckSight.icc) |

### Read on the Deck (2026-12-06, `decksight.py panel-read request --preset ids`, E23 and E24 agree on `A0`)

| Command | Reply | Meaning |
|---|---|---|
| `A0` (27 bytes) | `35 12 00 55 4a 4a 35 33 32 32 31 30 36 39 30 33` then zeros | **Controller confirmed: ICNA3512**, revision `00`, then ASCII `UJJ5322106903` (lot or serial number) |
| `DA` / `DB` / `DC` | `00` / `00` / `00` read during the wake (E23); `50` / `00` / `00` read while asleep (E24) | Probably not programmed. `DA` = `50` only while asleep: unexplained (`50` has turned up as an odd reply before, e.g. `43`) |
| `73`-`7C` (3 bytes each, asleep) | all `00 00 00`; the panel replied (the status bit showed data) | Colour coordinates not programmed, or only loaded after sleep-out (not checked: reading after sleep-out broke the wake in E23) |
| `05` `0E` `0F` `0A` `52` (asleep, 60 Hz baseline) | `00` `00` `00` `08` `00 00` | `0A` = `08`: asleep (sleep-out, booster and display off), confirming when Fix v3.1 reads. No DSI errors counted or flagged. `0F` and `52` read 0 while asleep, so they say nothing about the running panel |
| Same, 2026-12-07 after an hour of a game at 90 Hz (and whatever ran between: overnight, mode changes) | `01` `00` `40` `08` `00 00` | **One DSI error counted** since the baseline read; error flag `0E` clear. `0F` = `40` is the value seen in every working wake before (section 5.2); the baseline's `00` is the odd one. One error in about 324,000 frames at 1.33 Gbps per lane doesn't look like a marginal link, but when it happened (a wake, a mode change or the 90 Hz stream) isn't known. Not chased: the picture was fine throughout |
| `05` `0A` `0E` `0F` `8F` `54` at EVERY wake, about 7 s apart (2026-12-07, refresh suite) | desktop → 90 Hz: normal; covering 90 Hz: `0F` `00`, `8F` `00` (`04` before); covering 40 Hz: `05` = `80`, then nothing | **Back-to-back reads broke the panel link.** The picture corrupted at the 90 → 40 Hz switch, the DSI error count overflowed, the eDP side showed about 4,000 symbol errors per lane, and the panel answered no read at any later wake (the reader's PWR_UP pulses didn't help); black until a sleep and wake. The same switches without reads were clean twice. Single reads (all the rows above) were fine. Don't request reads on consecutive wakes until this is understood |

## 2. Connectors and pins

![Display wiring, mainboard to OLED](display-pinout.svg)

Green is known, orange dashed is a best guess, red dotted is unknown. Nothing in it was measured on this Deck.

### 2.1 The Deck's LCD connector (stock BOE TV070WXM-TV1 panel)

Hirose FH26W-39S-0.3SHW(60), 39 pins. Pins 1-25 from page 11 of the BOE
specification (photo `MIPI pinout.webp`, not in the repo); pins 26-39 were not
on that page.

| Pin | Name | Function | I/O |
|---|---|---|---|
| 1 | TE | Tearing effect | out |
| 2 | VPP | No connection (BOE VCOM OTP only) | - |
| 3 | TP_RST | Touch reset, 1.8 V | in |
| 4 | TP_INT | Touch interrupt, 1.8 V | out (the sheet says I; see below) |
| 5 | TP_I2C_SDA | Touch I2C data, 1.8 V | I/O |
| 6 | TP_I2C_SCL | Touch I2C clock, 1.8 V | I/O |
| 7 | GND | | P |
| 8 | TP_VDD | Touch IC power 3.3 V | P |
| 9 | TP_IOVCC | Touch IC logic 1.8 V | P |
| 10 | LCM_RST | Panel reset, 1.8 V | in |
| 11 | LCD_PWM | LED backlight PWM | out |
| 12, 13 | LCD-IOVCC | 1.8 V | P |
| 14 | GND | | P |
| 15, 16 | LCD-VDD | 3.3 V | P |
| 17 | GND | | P |
| 18, 19 | DSI_D3_N/P | MIPI data lane 3 | in |
| 20 | GND | | P |
| 21, 22 | DSI_D0_N/P | MIPI data lane 0 | in |
| 23 | GND | | P |
| 24, 25 | DSI_CLK_N/P | MIPI clock | in |
| 26 | GND | | P |
| 27, 28 | DSI_D1_N/P | MIPI data lane 1 | in |
| 29 | GND | | P |
| 30, 31 | DSI_D2_N/P | MIPI data lane 2 | in |
| 32 | GND | | P |
| 33, 37 | NC | | - |
| 34, 35, 36 | FB1-FB3 | backlight LED returns (current sinks: never connect) | - |
| 38, 39 | VLED | backlight supply, 8.7 V measured with it lit (never connect) | - |

(Direction is from the panel's side.) Pins 26-39 come from an open-source board that drives this panel (KiCad
nets, read pin by pin). Voltages measured on a stock Deck support the even ones; 29, 33, 35, 37 and 39 have one
source. Touch runs through this connector too. Each contact is rated 0.2 A, or 70% of that with all loaded.

Pin 4: BOE's sheet marks TP_INT as an input (I), but in the same column TE
and LCD_PWM are outputs and LCM_RST is an input, i.e. the panel's side, so
an input would mean the host drives the touch interrupt. On the Deck (checked
2026-12-11) the touch controller is a FocalTech FTS3528 (HID over I2C,
`i2c-1`, ACPI `\_SB_.I2CB.TPNL`, USB-style ID `2808:1015`), and its interrupt
arrives at the APU on AMD GPIO 68 (`/proc/interrupts`: `amd_gpio 68
FTS3528:00`, 2280 interrupts since boot). So the touch chip drives the line
and "out" is right; the sheet's "I" is most likely an error.

### 2.2 The OLED module's connector

39 pins, 0.3 mm (DXQ: Hirose FH26-39S-0.3SHW; HG: OK-F302-39115). Both module
datasheets give the same numbering. That the DeckSight panel uses this
connector is likely (same panel family, same size and resolution) but not
confirmed.

| Pin | Name | Function and level |
|---|---|---|
| 1-3 | GND | |
| 4-8 | VBAT | 3.8-4.8 V (HG: 4.0 / 4.2 / 4.8 min/typ/max). Feeds the module's own OLED power IC (AVDD, ELVDD, ELVSS). About 4.4 W normal, 5.8 W HBM (DXQ) |
| 9 | GND | |
| 10 | OTPV / NC | OTP programming voltage (INF); leave open |
| 11 | NC | |
| 12 | GND | |
| 13, 14 | D3P, D3N | MIPI data lane 3 |
| 15 | GND | |
| 16, 17 | D0P, D0N | MIPI data lane 0 (bidirectional: reads come back on it) |
| 18 | GND | |
| 19, 20 | CLKP, CLKN | MIPI clock |
| 21 | GND | |
| 22, 23 | D1P, D1N | MIPI data lane 1 |
| 24 | GND | |
| 25, 26 | D2P, D2N | MIPI data lane 2 |
| 27 | GND | |
| **28** | **RESX / RST** | Reset, 1.8 V, active low. No internal pull-up in the IC (DS) |
| 29 | VDDIO / VDDI | 1.65-1.95 V (1.8 V) |
| 30 | VCI | 2.65-3.6 V (3.0 V typ; DXQ 3.3 V) |
| 31 | TE | Tearing effect output, 1.8 V |
| 32 | GND | |
| 33 | TP_VDD | Touch 3.3 V (2.7-3.6 V) |
| 34 | TP_1V8 | Touch logic 1.7-3.6 V |
| 35, 36 | TP_SDA, TP_SCL | Touch I2C (FT3519 at address `0x38`) |
| 37 | TP_RESET | |
| 38 | TP_INT | |
| 39 | GND (DXQ) / NC (HG) | |

Logic levels: high >= 0.8 x VDDI, low <= 0.2 x VDDI (DS).

### 2.3 The DeckSight cable

Not documented publicly. Shade Technik describes the kit as the panel plus a
custom FPC cable "more like the stock FPC". The two pinouts above differ
completely, and the OLED needs VBAT (3.8-4.8 V, up to about 1.4 A at HBM),
which the LCD connector doesn't carry, so the cable must remap every signal.
Best guess: it feeds 3.3 V straight in, with no step-up converter. The likely
power chip (SGM3838) accepts 2.5-4.8 V and makes the higher pixel voltages itself,
and no converter is visible or mentioned anywhere. Not proven (INF). The DSI pairs are N/P
on the Deck and P/N on the module, so the cable crosses them or the bridge swaps them. VCI and VDDI match the Deck's
3.3 V and 1.8 V panel rails (INF).

What we can say about the control lines:

| Signal | What we know |
|---|---|
| Reset (Deck pin 10 → OLED pin 28?) | Unknown whether it's connected. Pin 10 is most likely driven by EC pin GPA5: Valve's OLED Deck EC names that pin `LCD_RST` (FW; function INF). The EC raises it about 57 ms after 3.3 V and drops it in suspend and shutdown. r04 doesn't pulse it at a normal start; every reference driver does (Linux: 20 ms high, 20 ms low, 20 ms high) |
| TE (OLED pin 31 → Deck pin 1?) | Unknown. Nothing on the Deck uses TE (the bridge firmware doesn't read one) |
| Backlight PWM (Deck pin 11) | Not used: brightness is DCS `51` |
| Touch | The six signals match one for one, and touch works, so a path exists (INF). Reset is probably APU GPIO 69 |
| 3.3 V supply (Deck pins 15-16) | Probably switched by EC pin GPH6 (`LCDVCC_ON` on the OLED Deck): on while only the screen is off, dropped in suspend and shutdown (FW; function INF) |

## 3. Supplies and power sequence

| Rail | Range | Where it comes from |
|---|---|---|
| VDDI | 1.65-1.95 V | module pin 29 |
| VCI | 2.65-3.6 V | module pin 30 |
| VBAT | 3.8-4.8 V | module pins 4-8, to the on-module OLED power IC |
| AVDD | 6-8 V (7.3 typ) | generated; the IC switches it on (SWIRE) after sleep out |
| ELVDD / ELVSS | 4.6-5.0 V / -0.8 to -6.4 V | generated (SWIRE2) after sleep out |
| VDD | 1.15 V | internal regulator |
| VPP | 6 V | OTP programming only |

(DS, MOD)

**Module power-on** (HG figure): VDDIO → >= 2 ms → VCI → >= 5 ms → VBAT →
>= 10 ms → RESX high → >= 10 ms → init code, sleep out → >= 90 ms → display
on. **Power-off:** display off → >= 2 frames → sleep in → >= 1 frame → RESX
low → >= 1 ms → VBAT off → VCI off → >= 2 ms → VDDIO off.

**IC timing** (DS): reset pulse >= 50 µs (pulses under 5 µs are ignored);
>= 15 ms after reset for the OTP reload; >= 80 ms from sleep out to the first
video packet; >= 100 ms from sleep in to reset low. A reset reloads OTP. If
reset floats during power-up, a hardware reset must follow.

**Sleep and wake** (DS): display off → 1 frame → sleep in → 100 ms. Wake:
sleep out → 120 ms → display on. `0F` bit 6 is valid 120 ms after sleep out.
Deep standby (`4F 01`) can only be left with a reset pulse (> 3 ms low): do
not send it, since the Deck may have no reset line to the panel.

## 4. The DSI link

| Fact | How known |
|---|---|
| D-PHY, 4 lanes, DSI 1.2, up to 1.3 Gbps per lane in the preliminary datasheet. **The Deck runs 1.19 Gbps per lane at 80 Hz and 1.33 at 90 Hz**, slightly over that figure, with no errors seen (140+ refresh changes, a 90 Hz frame-timing test) | DS, HW |
| Video mode (pulses, events or burst) and command mode; reads return on lane 0 | DS |
| DeckSight runs video mode, non-burst with sync events, continuous clock, uncompressed RGB888, 1080 x 1920 with the bridge's own timing (r04 table: HFP 136, HSA 1, HBP 24, VFP 20, VSA 1, VBP 15) whatever the host sends, at 40-90 Hz (Fix v3) | HW |
| Burst mode also works (`0x01:B1` = `0x48`, VID_MODE_CFG `0x3F02`) | HW |
| A non-continuous clock gave no picture | HW |
| The module datasheet asks for HSA + HBP = 24 or a multiple of 4, and VSA + VBP = 16 or a multiple of 4 | MOD |
| Uncompressed RGB888 needs about 3.55 / 4.7 / 5.3 Gbps in total at 60 / 80 / 90 Hz | arithmetic |
| Frame rates: the preliminary datasheet says up to 144 Hz; the bench code and the Odin 2 Portal run 165 Hz (command mode with DSC) | DS, REF |
| **The host's frame must be 1956 lines** (vertical total: 1920 + front porch + sync + back porch). With 1998 lines (3 / 14 / 61) about 10 faint horizontal bars show on white below about 40% brightness (around level `0x0518`, where the dimming switches between PWM and DC). With 3 / 14 / 19 or 8 / 2 / 26, both 1956 lines, there are no bars at 5% brightness, at 60, 80 and 85 Hz (`test picture --white --vtiming`, 2026-12-16) | HW |
| Why 1956: presumably the panel's low-brightness PWM is timed to its native 1956-line frame (row above, and section 1). Its stored mode settings don't settle it: the panel-read dumps show normal mode set up for 4696 lines and HF3 for 1956 (TOUCH-TIMING-RESULTS.md) | INF |
| The bridge sends its own timing table, yet the host's line count still matters: presumably the bridge follows the host's frame start, so a longer host frame reaches the panel as a longer frame | INF |

Frame lengths in use (2026-12-18):

| Source | Vertical front / sync / back porch | Lines | Bars |
|---|---|---|---|
| r04 BIOS EDID, 60 Hz (Desktop Mode / KDE) | 8 / 2 / 26 | 1956 | no |
| `Gamescope/DeckSight-85hz.lua`, all rates 40-85 Hz | 3 / 14 / 19 | 1956 | no |
| Console test tools (`drm.py`) | 3 / 14 / 19 | 1956 | no |
| `Gamescope/DeckSight.lua` (40-80 Hz, the installer default, stock firmware) | 3 / 14 / 61 | 1998 | yes. 3 / 14 / 19 would keep 80 Hz at about 194 MHz, but is untested on stock firmware |
| `edid/*.bin` spoof files (BIOS before r04 only) | 3 / 10 / 42 (60 Hz), 3 / 10 / 61 (80 Hz) | 1975, 1994 | not tested |

## 5. Commands

### 5.1 Command sets

| Command | Meaning | How known |
|---|---|---|
| `9C A5 A5` / `9C 5A 5A` | Unlock / lock the user command set | DS, EC, HW |
| `FD 5A 5A` / `FD A5 A5` | Unlock / lock the manufacturer command set | DS, EC, HW |
| `9F n` | Manufacturer group (page) select, `1`-`E`; `0` = none (user commands). Registers `B0`-`FF` are banked by it | DS, EC |
| `9B n` | Parameter offset (0-63) | DS |

**Reads must be sent with `9F 00`.** The r04 init ends on `9F 01`; reads
made there (E16-E20) returned nothing meaningful. The datasheet documents no
manufacturer register contents.

### 5.2 Commands used on the Deck

| Command | What it does | Status on the Deck |
|---|---|---|
| `11` sleep out | | HW: r04 waits 60 ms after it (datasheet and Linux: 120 ms); Valve-style wake uses 120 ms |
| `10` sleep in | | HW: our builds send `28`, 50 ms, `10`, 120 ms before the bridge resets its DSI side |
| `28` / `29` | display off / on | HW |
| `48 03` (WRDSIM) | DSI mode = video, bypassing the panel's frame memory (GRAM) | HW: required. Bits 1:0: `00` command via GRAM, `01` reserved, `10` video via GRAM, `11` video bypass. Bits 5:4: frame-rate (HFR) mode, normal / HF1 / HF2 / HF3. `48 00`/`02` made the picture go white, `01` gave lines; `48 02` was black in E15 (the datasheet mentions an undocumented "mode change sequence") |
| `49` | read back `48` | HW: reads `03` (or what was last sent) |
| `53 69` (WRCTRL) | brightness control. DS: bits 7:6 HBM threshold, bit 5 BCTL, bit 3 dimming, bit 2 DC mode, bit 0 HBM enable. `69` = BCTL on, dimming on, HBM on, threshold `01` (decode INF) | EC, HW (read back `69` with `54`). **HW 2026-12-07: bit 3 is dimming** (with `69` a brightness jump fades; `53 61` sent live made it instant). Bits 7:6 pick the brightness range: `20` normal, `61` HBM3 (Fix v3.6), `A1` HBM2, `E0` HBM1, the brightest (Fix v3.7; also Linux and the bench code). See [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) §2.1 |
| `51` (WRDISBV) | brightness level, up to 13 bits, sent MSB first as 2 bytes (`51 0D BB`) | HW: r04 sends `51 09 00 00 00 00`; Fix v3.6 uses `0x0005`-`0x09E8` (flat above that with `53 61`); Fix v3.7 uses `0x0005`-`0x0A6A` with `53 E0`, where the light rises to about `0x1000` |
| `34`, `44 00 10`, `35` | TE off, TE scanline 16, TE on | EC |
| `07 01` then `07 00` | Compression mode packet on, then off | EC (r04 sends both); the `A2` read shows the PPS selected by the last one |
| `9F 02`, `ED 00 30`, `9F 01`, `B4 10 00 00 03 10` | Manufacturer writes in the r04 init, meaning unknown | EC |
| `0A` (RDDPM) | power mode: bit 7 booster, 6 idle, 5 partial, 4 sleep out, 3 normal, 2 display on | HW: `9C` with the picture on (booster, sleep out, normal, display on); `98` right after the wake's commands, before display on. Some wakes read `50` (idle on, booster off) at the same point: unexplained |
| `0E` (RDDSM) | bit 0 = DSI error | HW: `00` in normal wakes; `01` in E15's failed test 6 |
| `0F` (RDDSDR) | bit 7 OTP/registers loaded OK, bit 6 boosters and timing OK, bit 0 checksum mismatch | HW: `40` in working wakes; `00` (timing NOT met) with DSC from the bridge. If the bit 6 check fails, TE is held low until `35` is sent again (DS) |
| `05` (RDNUMPE) | DSI error count, cleared by reading | HW: `00`; `01` in E15 test 6 |
| `8F` | error flags (bits undocumented) | HW: `00`; `04` with colour bars + DSC |
| `45` | current scanline | HW: about `0x250` |
| `54` | read back `53` | HW: `69` |
| `0B` | address mode | HW: `00` |
| `A2` (RDPPS, 128 bytes) | the PPS the panel holds | HW: after power-up `12 00 00 89 30 80 0A 50` (DSC 1.2, 8 bpc, 8 bpp, 2640 lines); after our DSC wake, exactly the PPS we sent |

### 5.3 Tried on the Deck and didn't work

| Command | Result |
|---|---|
| `42 12` / `42 11` (WRUPSCM, upscaler: bit 4 enable, bits 1:0 ratio `00` x1.33, `01` x2, `10` x1.5) | Ignored: `43` always reads `0x50`. The datasheet says the scaler only works in command mode |
| DSC from the bridge (PPS accepted, `07 01`) with video mode | Black, `0F` = `00` (E16-E22) |
| `48 02` (video through GRAM) | Black (E15) |
| Reads on manufacturer page 1 | Meaningless (E16-E20) |

### 5.4 Documented, not tried on the Deck

From the datasheet unless marked. Listed so nobody has to guess; none of
these is known to be safe on this panel.

| Command | Meaning |
|---|---|
| `01` | Software reset |
| `12` / `13` | Partial / normal mode |
| `20` / `21` | Inversion off / on |
| `22` / `23` | All pixels off / on (a quick panel-only test) |
| `2A`/`2B`, `2C`/`3C` | Column/page address, memory write (command mode) |
| `30`/`31` | Partial area |
| `32` | Request TE |
| `36` | Address mode (bit 1 = horizontal flip) |
| `38` / `39` | Idle off / on |
| `4F 01` | Deep standby: **don't**, it needs a reset pulse to leave |
| `55`, `5D` | ACL (automatic current limit), maximum current limit |
| `57` | Image enhancement: bit 7 colour, bit 4 paper mode, **bit 3 HDR**, bit 2 sunlight readable, bit 1 sharpness, bit 0 contrast (bench code sends `57 08` for HDR) |
| `59` | Colour mode |
| `63` | LTPO mode |
| `71`/`72` | Temperature |
| `73`-`7C` | Colour coordinates (read) |
| `80` | Oscillator calibration |
| `90` | Always-on display |
| `95` | OTP ECC write: **don't** |
| `A0` | Chip ID read: 27 bytes, `35 12`, revision, then lot data |
| `DA`-`DC` | IDs |
| Group 1 `D6 01 00 1F 01` | "auto BIST" in an RK3288 device tree for this module: the panel's own test picture (REF; untested, manufacturer register) |

### 5.5 Manufacturer registers seen in reference code (not documented)

| Group | Register | Vendor comment |
|---|---|---|
| 1 | `B2 5A 03 BF` | "1080x1920" |
| 1 | `B3` | Per frame-rate-mode timing |
| 1 | `C5 01` | "DSC off" |
| 1 | `C6 11 8A` | 2 decoders, slice 540 x 20 |
| 1 | `C7`-`C9` | Stored PPS |
| 2 | `EF` | GPO map: error flag / TE / touch sync outputs |
| 4 | `C5`/`C6`/`C8`/`C9` | SWIRE, rails, AVDD/ELVDD, brightness bands |
| 4 | `CC`-`CF` | Per-band ELVSS control (`15 1F 24 29 29` = −4.0 / −3.0 / −2.5 / −2.0 / −2.0 V in GVO G1700; Huawei `abr` writes them after sleep-out) |
| 5 | `BA`, `BB`-`C6` | Static per-DBV/per-channel compensation thresholds (`BA`) and tables (`BB`-`C6`), written by `Form_Gamma` (`Gamma3512.dll`) — not ACL |
| 6 | `F1`-`FF` | Gamma tables |
| 7 | `B2`-`E5` | PWM/EM pulse counts per mode, DC dimming |
| `A` | `B2`-`B5`, `BF` | SPR filter tables (GVO G1700); `B5` bit 0 is labelled `MACL` in `Gamma3512.dll` `Form_General` (right after SPR, no tuning form) |
| `C` | `B7` | Data Remap, 7 bytes (`DT_RM_GAIN1`/`2`, dither, `DT_BOIS_SEL`, `DT_RM_EN` bit 0, `DBV_INTER`, `DBV_THRE`; GVO G1700: `F0 C0 C0 1B 1B 00 00`, "Data Remapping L255 -> L239") |
| `C` | `BF` | IRC DE gate windows, 7 bytes (leading `00`, then `GC`/`RGBC`/`APB` start and end; `Gamma3512.dll` default `00 00 09 00 14 00 17`) |
| `C` | `C0` | IRC enables, 1 byte: bit 7 `IRC_EN_DLY`, bit 2 `APB_EN`, bit 1 `RGBC_EN`, bit 0 `GC_EN` |
| `C` | `C1`-`C5` | `IRC-GC` config: `C1` control (`AD_SET_MASK` bit 7, `SRC_DIR_MODE` bits 3:2, `APL_SET` bit 1, `CLAMP_EN` bit 0; default `01`), `C2` 3 × 11-bit `DBV_SET0..2` (`DBV >> 2`, 6 bytes), `C3` 3 × 8-bit `APL_SET0..2` (3 bytes), `C4` 3 × 10-bit `R/G/B_RATIO_GC` (4 bytes; unity `3F FF FF FF`), `C5` 3 × 4-bit APL weights (2 bytes; default `58 03` = 5/16 R, 8/16 G, 3/16 B) |
| `C` | `C6`-`CE` | `IRC-GC` gain meshes (`GC0`-`GC8`, 3 DBV × 3 APL = 9 tables × 54 bytes = 36 × 11-bit taps on a 9×4 spatial grid, packed as 18 three-byte pairs `((t0&0x700)>>4)|((t1&0x700)>>8), t0&0xFF, t1&0xFF`; unity `1024` / `0x400`, unity reset `0x3FF` = `33 FF FF`, range `0..2047`) |
| `C` | `D0`-`E8` | `IRC-FP` / `RGBC` loading-effect (OPR) compensation: `D0` 2 bytes (`OPR_cnt_period` / `OPR_step_th`), `D1` 2 bytes (`FP_off_th`), `D3` 5 bytes (12-bit R/G/B OPR weights), `D4`-`E8` `(gray/255)^exp` linear-light OPR tables and signed `(a * OPR + b)` per-gray curves across two DBV bands |
| `F` | `B3` | Per-group OTP reload disable (Xiaomi `n16t` writes `B3 02 00 00 00 00 00 00 FF EB` before sleep-out: "Group 2 and Group 4 Reload Disable") |
| `F` | `CE 22` | Both oscillators at 126 MHz; in every reference init, **not** in r04's |

`Gamma3512.dll` (`Form_General`) lays out the ICNA3512 pixel pipeline as: `MIPI -> DSC -> HW Decoder -> Conv -> R&N -> 3D LUT -> SPR -> MACL -> BOIS F -> BOIS I / Data Remap -> ECC -> BOIS A -> BOIS B -> IRC -> BOIS C / DBI -> BOIS DE / Demura -> BOIS H -> ODC -> CTB -> FPS -> TCON`. Its `Form_IRC::GC_RegUpload` also writes 5 bytes (`5F 1A 04 5F 7F`) to group 2 `BE` before writing group 12, whereas GVO G1700 puts a 16-byte timing/power setting at group 2 `BE`.

**HW (2027-01-01/02, `panel-read` asleep & `panel-write` at wake slot `init`, video bypass `48 03`):** DeckSight's OTP (one panel read) matches GVO G1700 / `Gamma3512.dll` defaults: group 2 `BE = 0C 00 10 10 00 03 02 07 A4 01 00 00 40 20 00 00` (16/16 match to GVO G1700 — do not overwrite it); group `A` `B2 = 0F 00 01 20 15 46`, `B5 = 00 00 00 00 00 00`; group `C` `B7 = F3 C0 C0 1B 1B 00 00` (Data Remap already enabled in OTP), `BF = 00 00 09 00 14 00 17`, `C0 = 00`, `C1 = 01`, `C2 = 00 00 02 81 06 DD`, `C3 = 20 40 80`, `C4 = 3F FF FF FF`, `C5 = 58 03`, `C6` bytes `0..48` all `77 FF FF` (`0x7FF` = max `2×`), and `D0 = 00 00`, `D1 = 00 00`, `D3 = 00 00 00 00 00`. `Sleep In` (`10h`) reloads group 12 from OTP. Live `B7` writes (`F2 C0 C0 1B 1B 00 00` turns Data Remap off, recovering ~13.3% linear light with clean colors) and `IRC-GC` (`C0 = 01`) APL switching both work in video bypass mode `48 03`. Because video bypass has no full-frame buffer, `IRC-GC` has a 1-frame APL pipeline delay (`16.7 ms` at 60 Hz; `20–25 ms` at 40–50 Hz): with `B7` off + `8B` ELVSS, fullscreen `0%->100%` snaps at 60 Hz were clean 5/5 at `0x0C7A` (~727 nits est. w/ `8B`, ~803 pre-`8B`) and barred 1/5 at `0x0C93` (~735 nits est. w/ `8B`, ~813 pre-`8B`); `0x0C38` (~704 nits est. w/ `8B`, ~778 pre-`8B`) adds ~4.3% margin with full white ~405 → 410 → 423 nits est. w/ `8B` (~447 → 453 → 467 pre-`8B` at gamma 2.2; ICC gamma 2.36 dips slightly at `DBV1`). All nit figures above `0x09E8` are uncalibrated phone-extrapolated estimates pending photometer calibration. Waking directly onto 100% white at high DBV bars even with `C3 = 00 00 00`, which a 2-step soft wake (`<= 0x0900` before `29h`, full DBV `~113 ms` after) eliminates. See [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) §10.1.

Never write manufacturer registers without a known-good source: some hold
gamma and OTP-backed settings for this one panel.

## 6. Brightness

| Fact | How known |
|---|---|
| `51` takes a level of up to 13 bits (max `0x1FFF`; the light is flat above about `0x1000`), MSB first, 2 bytes | DS (layout), REF, HW |
| r04 boots at `0x0900`; Fix v2 maps the driver's 1-496 nits linearly onto `0x0280`-`0x0900`; Fix v3.6 onto `0x0005`-`0x09E8`; Fix v3.7 follows a measured curve up to `0x0A6A`. On the DeckSight's power supply a sudden white screen gives rolling bars from about `0x0A88` up ([BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md)) | HW |
| Vendor tuning targets (GVO G1700 gamma script, white x/y 0.31/0.32, same for the 60/90/120/144 Hz modes): `0x0FFF` = 1153 nits, `0x0DBB` = 923, `0x0A05` = 461, `0x0516` = 104, `0x01DF` = 11.5, `0x0001` = 2.3. `0x0DBB` is the vendor's normal maximum ("LV=800 of 1000") | REF (verified in the script) |
| Measured on the DeckSight: about 324 nits at `0x0900` (interpolated), 419 at `0x09E8` (camera), 484 at `0x0A6A` (estimate). Close to that tuning | HW/INF |
| Odin 2 Portal: maximum setting 3515 (`0x0DBB`), listed peak 786 nits | REF |
| Dimming is "DC for the most part" (Shade Technik) | SRC |

## 7. DSC on the panel

| Fact | How known |
|---|---|
| DSC 1.2a, two decoders, 1-2 slices per line; 8 bpc → 8 bpp, 10 bpc → 8/10/12, 8 → 12, plus 4:2:2 | DS |
| Up to 4 stored PPS; a new PPS takes effect at the next vsync (video mode) or TE (command mode) | DS |
| Reference PPS: DSC 1.1, 8 bpc → 8 bpp, 2 x 540 x 20 slices (Linux, OTP code); DSC 1.2, 10 bpc → 10 bpp (120 Hz HDR bench) | REF |
| Chipone's own bench runs 120 Hz with 10-bit DSC in **video** mode (`48 33`) | REF |
| The DeckSight panel accepts our 8-bit PPS sent over DSI (read back with `A2`) with no DSI errors. With the bridge's encoder fed by the eDP picture it reports timing not met and shows black | HW |

## 8. Hazards

- Garbled DSI data (an input pixel clock over about 200 MHz) once left
  settings that only a full power-up cleared.
- `48` values other than `03` give a white screen, lines or black.
- A DCS read is an active operation: on r04 one made the picture roll. Read
  only inside a wake sequence, on `9F 00`.
- Don't send deep standby (`4F`), OTP writes (`95`) or blind manufacturer
  writes.
- Any new mode (EDID, Gamescope script or test tool) must be 1956 lines in
  total, or the low-brightness bars come back (section 4). Change the back porch
  to adjust, and keep the pixel clock under about 200 MHz.

## 9. Not known yet

- DeckSight's exact module part number, and whether its tuning matches the GVO
  G1700 numbers in section 6.
- The cable: whether reset and TE are connected, and where VBAT comes from.
- The "display mode change sequence" needed for `48` changes, so command mode
  and the upscaler stay out of reach.
- The exact setting-to-nits curve of this panel: the camera readings are good to
  about 10%, and the levels above `0x0A00` are scaled from a phone app.
