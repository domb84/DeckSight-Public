# DSC on the DeckSight: everything tried and researched

Display Stream Compression (DSC) was investigated from 2026-12-05 to
2026-12-16 as a way past the bridge's limits: 120 Hz and above, and lower
DSI bandwidth. **It does not work, and it is parked.** This document lists
every test, every source and every idea, so nobody has to repeat them.

Facts are tagged as in [BRIDGE-REFERENCE.md](BRIDGE-REFERENCE.md):
**HW** seen on the Deck, **FW** stock bridge firmware (read or emulated),
**EC** r04 EC firmware, **HDR** Analogix's register header, **SRC** another
public source, **INF** our inference.

## 1. The conclusion

- **The panel side is right (HW).** The ICNA3512 accepts our PPS (read
  back with `A2`), accepts `07 01`, and its own stored DSC set (group 1
  `C6` = `11 8A`, `C7`-`C9`) is byte-identical to the PPS we built:
  1080 x 1920, two 540 x 20 slices, 8 bpc / 8 bpp, DSC 1.1.
- **The bridge's encoder faults whenever video reaches it (HW).**
  `DSC_DEBUG_2` (`0x02:7C`) reads `0x88` (first buffer, overflow and
  underflow) as soon as eDP video flows with `DSC_EN` set, and it is a live
  status. It does not matter:
  - when DSC is switched on: mid-stream, while the panel sleeps, or at the
    bridge's own power-up in Analogix's order with the logic reset (§4, test 13)
  - the DSI transmit mode (events or burst), the lane factor (`0x9F` `0x7B` or `0`)
  - the line length (1242 or 1248), one slice or two, the sync width
  - the input-side timing written to page `0x02`
- **No shipped device uses DSC on this bridge (SRC).** Analogix's only
  published DSC code (the Chicago driver) is compiled out and has no PPS.
  Neither the stock OCM nor Valve's Galileo bridge firmware ever writes
  `DSC_EN` or the PPS.
- **Even if it worked, DSC can't lift the refresh limit (INF from FW/HW).**
  The ~200 MHz limit is on the bridge's eDP input pixel clock, before the
  encoder. DSC on the DSI side would cut the DSI bandwidth only, and DSI is
  not the bottleneck (1.33 Gbps/lane works at 90 Hz). The input side could
  only shrink with eDP DSC from the GPU, which amdgpu doesn't offer on this
  APU (§3).

What is left is beyond what we can see from outside the chip: either the
eDP-input-to-encoder path needs settings that no Analogix code we have
writes, or the encoder in this part doesn't work in this configuration.

## 2. The hardware chain

| Part | DSC facts |
|---|---|
| AMD Van Gogh APU, eDP out (2 x 5.4 Gbps with Fix v3) | DCN 3.0.1 has DSC encoders, but `dcn301_resource.c` never sets `edp_dsc_support`, so amdgpu won't send eDP DSC (SRC: Linux) |
| Analogix ANX7580 bridge (eDP in, one 4-lane DSI out, 8051 "OCM" firmware) | Product brief: "Line Buffer with DSC Encoder", 3:1 VESA DSC on the MIPI side (SRC: AA-004748-PB-1). Its eDP DSC capability registers (DPCD `0x061-0x06C`) are filled in, but `0x060` = 0 (HW) |
| Chipone ICNA3512 OLED driver (1080 x 1920) | DSC 1.2a, two decoders, 1-2 slices per line, video or command mode. Chipone's own bench script runs it at 120 Hz with 10-bit DSC in **video** mode (`48 33`) (SRC: datasheet, csvke/panel-chipone-icna3512) |

Key registers (bridge page `0x01` unless named):

| Register | Use |
|---|---|
| `0x40` bit 0 | `DSC_EN`, the encoder switch. Bit 7 is the flash code's `READ_STATUS_EN`: always read-modify-write |
| `0xA0-0xAF` | Panel table (H active, HFP, HSYNC, HBP, V ...). DSC wants the compressed horizontal timing (width / 3) |
| `0xB1` | bit 1 DSC, bits 3-2 DSI transmit mode (r04 EC: 1 = events), bit 5 colour bars, bit 6 D-PHY timers |
| `0x9D`, `0xB0`, `0x9F` | Rest of the EC's table; `0x9F` = lane factor (`0x7B` from the EC) |
| `0x9E` | Written last by the EC (`0xC0`): `PANEL_INFO_SET_DONE` + `MCU_LOAD_DONE`. The OCM's start-up waits for it |
| `0xEF/F0` | `H_BLANK` for DSC: (HFP + HSYNC + HBP) x 3 x 1.2 + 1 (202 for our table) |
| `0x02:80-EF` | `PPS_REG_0-111`, the encoder's PPS. The stock OCM never writes it |
| `0x02:7C` | `DSC_DEBUG_2`: bits 7-4 FIFO overflow, 3-0 underflow (buffers 00-11) |
| DSI `0xF0` | Written 1 by the stock `dsi_setup` with DSC (compression packets) |

The stock OCM's DSC handling (FW): `0x0666` reads the table (with `B1`
bit 1: IRAM DSC flag), `0x213F` timing_recalc (`0x01:48` = `0x15` with DSC,
horizontal values /3), `0x0103` dsi_setup, `0x13C0` DSI PLL (lane rate x2
instead of x6), `0x2DC5` input FIFO set-up (threshold x3, prints "DSC."; also
writes DPCD `0x100/0x101` = `06 82`, which drops a live eDP link).

## 3. Research

| Source | What it gave |
|---|---|
| Measurements on the Deck (2026-12-05, link-check tool) | eDP was the bottleneck (2 x 2.7 Gbps then), not DSI. Led to HBR2 (Fix v3) and 90 Hz without DSC |
| Analogix product brief (AA-004748-PB-1, Wayback copy) | The ANX7580 has a DSC encoder. Corrected our earlier reading that "3:1 DSC" meant pass-through |
| Analogix "Chicago" driver (leapmotion/ProjectNorthStar) and `chicago_registers.h` (DeckHD/BiosMaker) | Register names (`DSC_EN`, `PPS_REG`, `H_BLANK`, `DSC_DEBUG_2`), the `H_BLANK` formula, and the order: table, `PANEL_INFO_SET_DONE`, `H_BLANK`, `DSC_EN`, PPS, then `MCU_LOAD_DONE`, all before the eDP link exists. The routine is dead code there (no PPS, never called) |
| ANX7625 Linux patches | PPS first, then `DSC_EN` |
| Linux amdgpu (`dcn301_resource.c`) | No eDP DSC on Van Gogh without a custom kernel |
| AYN Odin 2 Portal kernel (dtsi) | Same panel, command mode with DSC, `C6 11 88` + PPS in `C7-C9`, 10 bpc / 10 bpp, one 1080 slice. `dsc_pps.py` reproduces its PPS byte for byte |
| Chipone bench scripts (csvke/panel-chipone-icna3512, `video_120HZ_DSC`) | Video-mode DSC at 120 Hz: `48 33`, `9F 01`, `C6 11 8A` (two 540 slices), PPS in `C7-C9`, standard DSI PPS packet `0x0A` then `07 01`. Our 8 bpp PPS matches theirs on all 88 bytes. Also `9F 01 / C5 01` = "DSC off" |
| ICNA3512 datasheet (Chipone, under NDA: never commit) | DSC 1.2a, decoders, slice limits; documented reads `0E`, `0F` (bit 6 timing met), `8F`, `A2` RDPPS. No `03h`/`0Ch`/`0Dh`, so early "03 = 00" reads meant nothing |
| Rockchip / other DSI drivers | DSI line time must equal the input line time; DSC video mode needs hsync >= 8 px |
| Valve Galileo (OLED Deck) bridge BIOS code | Never enables DSC; its panel start-up order was used for the colour fix instead |
| Stock OCM + r04 EC, disassembled and emulated (Rizin/REA, `tests/ec_machine.py`) | The start-up order (§2), the EC's table write order and timing, the EC pause trick (§4, test 13) |
| Research agents, 2026-12-08 and 2026-12-16 | No working Analogix-bridge DSC anywhere; the ~200 MHz input limit sits before the encoder; the stock start-up applies DSC with a logic reset (`0xA0:18`) before HPD, which E16-E27 never did; host restart routes (EC DPCY proven; `0x01:89` OCM reset: avoid) |

## 4. Every test

Builds are bridge firmware images (build byte in brackets). All tests were
black on the panel unless stated, and all recovered with a sleep/wake.

| # | Date | Build / tool | What was tried | Result |
|---|---|---|---|---|
| 1 | 12-05 | link-check (read only) | eDP DSC caps, page `0x02` | Caps filled but off; DSC block all zero |
| 2 | 12-06 | E12 | Only the table's DSC flag (no PPS, `DSC_EN`, `H_BLANK`, panel not told) | `DSC_DEBUG_2` `0x08` (underflow). Not a real DSC test |
| 3 | 12-06 | E16 (0xF0) | Full switch mid-stream: table 360+45/1/8, `H_BLANK` 195, `DSC_EN`, PPS, stock apply incl. `0x2DC5`; panel `C6`, `C7-C9`, `07 01`; GPU 1242-px lines | Link dropped: `0x2DC5` rewrote DPCD `0x100/0x101`. Image marked broken |
| 4 | 12-06 | E17 (0xF1) | E16 without `0x2DC5` (only its results: IRAM `0x61`, threshold) | Link OK, black, `0x88`, panel `05` = 01 |
| 5 | 12-06 | E18 (0xF2) | Table 360+47/1/8 (GPU 1248, HLINE exactly 312, `H_BLANK` 202) | Black. Panel took every packet; `0x88` from the moment of the switch |
| 6 | 12-06 | E19 (0xF3) | + standard DSI PPS packet (`0x0A`, 128 bytes) before `07 01` | Black, `0x88`. PPS packet accepted |
| 7 | 12-06 | E19 + `dsc-debug` | Write-clear `DSC_DEBUG_2`, watch it | It is a live status: `0x88` whenever DSC video flows |
| 8 | 12-06 | E19 + `dsc-sweep` | Live sweep of `H_BLANK` 56-260 and input threshold `0x150-0x200` | Nothing changed `0x88` |
| 9 | 12-06 | E20 (0xF4) | Burst transmit mode (DSI line stretched x1.2 to match the 1.23x lanes) | Black, `0x88` |
| 10 | 12-06 | E21 (0xF5) | Bridge's own colour bars (BIST) through the encoder; eDP + DSC with E20 timing | Bars + DSC: rolling corrupt picture, panel `0F` = `40` (timing met; invalid by design, the bar generator follows the 360-wide table). eDP + DSC: black, `0F` = `00`, `0x88` |
| 11 | 12-06 | E22 (0xF6) | Lane factor `0x9F` = 0: events-exact (HLINE 312) and burst-matched (375) | Both black, `0x88`. Events-exact also hung panel reads (no LP time) |
| 12 | 12-08 | E27 (0xFB) + `decksight-dsc-suite.py` | One-run suite on top of E26: control, "early" (switch while asleep, before the next video start), 8-px sync (360+40/8/8), page-2 input timing (3x table), all together, events, one slice | Every one black; `DSC_DEBUG_2` 00 before the switch, `0x88` straight after, even with "early". Panel `A2` = our PPS, `0F` = `00` |
| 13 | 12-16 | E34 (0xC3) + `dsc-reads.sh` | Read-only panel reads with the `--skip` reader: group 1 `C6-C9`, all 128 bytes of `A2`, `A9`, status | Panel's stored DSC set = ours byte for byte. Active `A2` = chip default (1200 x 2640, DSC 1.2), harmless while DSC is off. Status clean |
| 14 | 12-16 | E34 + `dsc-pause-test.py` (no new firmware) | EC power-cycles the bridge (DPCY); the host pauses the EC (`0x0FD2` = `0x19`) during its table copy (state `0x07`, about 23 ms), before `0x9E`; writes the DSC table, `B1` `4A`, `9F` 0, `H_BLANK` 202, `DSC_EN`, PPS; then `0x9E` = `0xC0` and resumes the EC (`0x08`). The stock start-up applies DSC itself, logic reset included, before HPD; the GPU then sets 1248 x 1998 at 60 Hz | **The pause worked on the real EC.** Everything was applied and kept. `DSC_DEBUG_2` = 00 before video, **`0x88` x10 once video ran.** A plain DPCY put it all back. Rules out the start-up order and the missing reset |

| 15 | 12-17 | E34 + `dsc-pause-test.py --rx-dsc --rx-dsc-live` | Test 14 plus the input side's DSC registers, which no firmware touches: DPCD `0x060` (DSC supported, bridge `0x10:60`) and `0x160` (DSC enable, `0x11:60`) = 1 before `0x9E`; then, with DSC running, `0x160` = 1 and 0 over AUX as a GPU would | Both writes kept (read back in the bridge and over AUX). `DSC_DEBUG_2` `0x88` throughout, before and after each AUX write. The input-side DSC registers don't feed the encoder. `0x061-0x06C` read `12 00 00 00 00 01 00 00 01 02 00 08` |

Test 14's `--plain` rehearsal (DPCY, normal mode, no DSC) also worked: the
bridge restarts in about 2.3 s and the EC sits in state `0x0A` until the
host retrains eDP.

## 5. Ideas ruled out

| Idea | Ruled out by |
|---|---|
| Panel PPS or panel DSC set-up wrong | Tests 5, 6, 13 (accepted, stored set identical) |
| Line length not a whole number of DSI byte clocks | Test 5 (1248 / HLINE 312) |
| DSI line too short for the encoder (non-burst with 1.23x lanes) | Tests 9, 11 |
| `H_BLANK` or input FIFO threshold wrong | Test 8 (live sweep) |
| Sync too short (Rockchip's >= 8 px) | Test 12 |
| Input-side page-2 timing | Test 12 |
| One slice vs two | Tests 5, 12 |
| `DSC_DEBUG_2` only latched from the switch | Test 7 (live) |
| Switching mid-stream instead of at start-up; no logic/video reset | Tests 12 ("early") and 14 (true power-up order) |
| The input side's DSC registers (DPCD `0x060`/`0x160`) gating the encoder | Test 15 |
| DSC to beat the ~200 MHz limit | §1: the limit is on the input, before the encoder |

## 6. Not tried

None of these is expected to change the result, but they are what is left:

- **10 bpc / 10 bpp PPS** (the panel's OTP and AYN use 10-bit; Chipone's
  bench too). Needs the GPU to send 10 bpc, which the eDP link can carry at
  60 Hz.
- **`48 33`-style panel DSI mode** (Chipone's video-mode DSC value; we used
  `48 03`).
- **Reading the encoder's other registers** (page `0x02` around `0x7C`,
  other `DSC_DEBUG` bytes) for a clue to what the input path expects.
- **A firmware hook at `0x2078`** that applies DSC from a flag in the
  bridge's flash at every start-up. Test 14 already did the same thing by
  hand, so it would only make it permanent, not fix it.
- **eDP DSC from the GPU** (a custom amdgpu module with `edp_dsc_support`):
  the only route that could lift the ~200 MHz input limit, but it needs the
  bridge's DSC *decoder* side, which nothing shows exists or works.

## 7. Where the code is

| What | Where |
|---|---|
| **To pick DSC up again** | Fix v3.6 has E22's DSC test (and the bridge's colour bars) built in, idle: `decksight.py panel-test mode dsc`, then `panel-test dsc --on --timing N --read`; `panel-test status` shows the results and DSC_DEBUG_2. No test build needed |
| E16-E27 firmware patches, the DSC suite, `decksight-dsc-test.py`, `drm_modecycle.py --dsc`, `decksight-display-cycle.py` | branch `dsc-e27` (commit 89746b4) |
| Older logs and notes (BRIDGE-FIRMWARE.md, GREEN-CAST-FINDINGS.md) | tag `research-archive` |
| The 8 bpc / 10 bpc PPS builder | `firmware/tools/bios/dsc_pps.py` |
| Panel reads used in test 13 | `decksight.py panel-read` (group preset `dsc`, `--skip`), E34 |
| Test 14 script | `~/decksight-dsc/dsc-pause-test.py` on the test Deck (not in the repo) |
| EC emulator (DPCY timing, the pause) | `firmware/tools/tests/ec_machine.py` |

## 8. Hazards learned

- Never call stock start-up routines mid-stream without checking every
  register they write: `0x2DC5` rewrites DPCD `0x100/0x101` and drops a live
  link (test 3).
- `0x01:40` is shared with the flash code: read-modify-write only.
- Never send `07 01` without sending our PPS first: the panel's active PPS
  after power-up is the 1200 x 2640 default.
- Pausing the EC is safe only in its table state `0x07` (pausing in `0x06`
  or `0x1F` cuts the EDID or DPCD push short). A missed pause is just a
  normal start.
- Don't use the bridge's OCM reset (`0x01:89` bit 6): nothing is known to
  release it, and `0x80-0x8F` is on the never-write list.
- Every DSC failure here recovered with a sleep/wake or a plain DPCY; none
  needed a reflash.
