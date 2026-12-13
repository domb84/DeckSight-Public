# DeckSight: firmware and panel findings

> **Desktop Mode colours:** KDE's colour profile source for the built-in screen
> controls whether colours look vivid or more natural. To change it, run this
> in Desktop Mode, without `sudo`:
>
> ```sh
> kscreen-doctor output.eDP-1.colorProfileSource.sRGB
> ```
>
> - **`sRGB`:** KDE treats the wide-colour OLED like a standard screen, so
>   colours look **more vivid and saturated**. This was the setting on the Deck
>   we tested.
> - **`EDID`:** KDE uses the panel colours listed in DeckSight's EDID. Colours
>   look **less vivid**, but should be closer to how they're meant to look.
>
> Change `sRGB` to `EDID` in the command to try the other setting. You can also
> change this in **System Settings → Display & Monitor**. It takes effect straight
> away and doesn't affect the bridge firmware fix. Night Light also makes colours
> look warmer while it's on.

What reverse engineering of the DeckSight r04 BIOS and the live hardware has
established so far. Statements are marked **confirmed** (checked against the
firmware image or the running Deck) or **inferred** (strong evidence, no
part-number readout).

Detailed working notes: [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md) and
[BIOS-PATCHING-RESEARCH.md](BIOS-PATCHING-RESEARCH.md).

---

## Current status of the colour fault

**Fix v3.3 is in the display bridge's own firmware (Fix v3 plus a built-in
panel reader, a clean start-up after sleep, instant brightness changes and its
name built in). It also has native
brightness, replacing `decksight-brightnessctrl`, and a faster link that
allows 81-90 Hz in Game Mode: see [BRIDGE-FIX.md](BRIDGE-FIX.md)** to install
it, or [BRIDGE-FIX-HISTORY.md](BRIDGE-FIX-HISTORY.md) for how we got there.

- **Fix v3 starts the panel once, the way Valve's OLED Deck does:** the panel
  sleeps before the bridge's video output resets and wakes once the new video is
  stable. On one Deck, 140 of 140 refresh-rate changes had the right colours with
  no double flash, and Game/Desktop switches were all good.
- **Fix v3.2 also fixes wakes from sleep:** the bridge is off during sleep, and
  the Deck's own start-up used to run the panel the stock way, so about 2 wakes
  in 4 had the fault on v3.1. Now the bridge drops that start-up and starts the
  panel itself. 20 of 20 wakes were good.
- **Fix v3.3 turns off the panel's slow dimming,** so brightness and HDR
  highlights change at once, and the firmware reports its own name.
- Fix v2 and v1 instead correct a bad start with a second panel start. With Fix v1,
  40 out of 40 refresh-rate switches ended with a clean picture
  (2 showed the fault for a moment before it cleared), and sleep/wake was fine.
  Without a fix, about 5% of mode changes (8 of 162) stayed bad.
- No version needs a BIOS change or a background service.
- All versions have only been tested on one Deck, and long-term use hasn't been tested.
- Full technical record: [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md).

The earlier software fix, `tools/decksight-panel-service.py` (installed with
`tools/install-panel-service.sh`), still works for anyone who doesn't want to
flash the bridge. With Fix v1, v2 or v3, uninstall it:
`sudo bash tools/install-panel-service.sh uninstall`.

### Likely root cause

The BIOS contains a readable copy of the bridge's own firmware, which REA found
and extracted. That firmware, our hardware tests and the EC's code all fit this
explanation:

1. When the incoming video restarts (for example, on a mode change), the
   bridge **resets its video output to the panel**.
2. It appears to notify the EC. But once the panel is running, the EC's display
   code **doesn't act on that**, so the panel isn't initialised again.
3. Sometimes the panel is then left showing wrong colours or static. Repeating
   the EC's own panel off and init sequence, with a reset of the bridge's video
   output, clears it.

Waking from sleep is different. The bridge's reset comes **before** the EC sets
the panel up, so the panel isn't skipped, yet wakes still sometimes go bad. But
when the EC starts the panel's video again, it doesn't reset the bridge's video
output first. Our fix does both. So the best explanation so far is that a
reliable start needs **both a fresh panel setup and a clean start of the
bridge's video output**. In our tests, each one alone sometimes went wrong, and
the two together haven't so far. This hasn't been proven.

The bridge and EC details come from reading the code and running parts of it in
an emulator. They have not been traced on a Deck. **Why** the panel goes wrong
is still unknown; incorrect alignment in its receiver is the best fit so far.
Details are in [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md).

To clear the fault by hand (Desktop mode, tested on one Deck only):

```
sudo python3 tools/decksight-dsi-restart.py panel --repeat 5 --host-reset
```

---

## 1. Firmware: what DeckSight changes in the stock BIOS

### Reproducible from source (confirmed)

`tools/bios/decksight_bios.py` rebuilds ShadeTechnik's signed r04 BIOS from
Valve's stock `F7A0133_sign.fd` **byte-for-byte**:

```
python3 tools/bios/decksight_bios.py bios/F7A0133_sign.fd r04.fd \
    --signatures-from bios/F7A0133_DeckSight_signed_r04.fd --audit
```

The output has the same SHA-256 as the shipped r04 file
(`4c0b33f4…03ea`), and all three signatures verify against the rebuilt
content. All panel data comes from named values in
`tools/bios/decksight_panel.py`, not from binary patches.
`tools/bios/test_decksight_bios.py` checks this.

### Every difference between stock and r04 (confirmed)

A byte-level comparison of the 16 MiB flash image accounts for every changed
byte. Nothing else differs.

| Area | Stock (Steam Deck LCD) | DeckSight r04 |
|---|---|---|
| **Panel EDID** (EC, both copies) | `VLV` 0x3001 "ANX7530 U", 800x1280, 10x15 cm | `DSO` 0x5001 "DeckSight", 1080x1920, 9x16 cm, plus a CTA-861 extension with HDR metadata. The full 256-byte EDID goes into free EC space (`0x7DCF`) |
| **Bridge eDP capabilities** (DPCD table) | 2 lanes, 1.62 Gbps | 2 lanes, 2.7 Gbps. `LINK_BW_SET` is written as 5.4 Gbps (`0x14`), above the advertised maximum; this is carried over unchanged |
| **Bridge panel timing** (OCM table) | 800x1280 @ 60 Hz, H 32/20/20, V 16/2/26 | 1080x1920 @ 80 Hz, H 136/1/24, V 20/1/15 |
| **DSI mode** (`SW_PANEL_INFO_1`) | `0x48`: burst mode | `0x44`: non-burst with sync events |
| **DSI lanes** (`SW_PANEL_INFO_0`) | 4 | 4 (unchanged) |
| **Panel power-on commands** (DCS table) | Valve LCD sequence | New OLED sequence (see section 2) |
| **EC code** (3 bytes) | display id 2 | display id 1 (selects the new DCS table); EDID push pointer → `0x7DCF`; EDID push length 128 → 256 bytes |
| **EC checksum** | — | recomputed |
| **Boot splash** | Steam Deck logo | DeckSight logo; both UEFI driver volumes recompressed |
| **BIOS version string** | `F7A0133` | `F7A0133 DS` |
| **Signature** | Valve (`CN=Jupiter`) | Insyde `CN=QA Certificate.` |

**Bug inherited from the DeckHD patcher:** the panel command table in the
EC's second copy is byte-reversed. Copy 1 is correct. It is unknown whether
the EC ever runs copy 2.

### Firmware fixes available as build options

These produce a raw flash image (`--biosimg-only`). They cannot be signed
without the key, so they are ready for whoever holds it.

| Option | Change |
|---|---|
| `--fix-ec2-swap` | write the panel command table correctly into EC copy 2 |
| `--burst` | DSI burst mode (`0x48`, as stock) |
| `--rate-select V` | value of the panel's refresh-rate register `0x48` (r04: `0x03`) |
| `--hdr-colorimetry` | add a BT2020 colorimetry block to the EDID (KDE needs it to offer HDR) |
| `--edid FILE` | use any 256-byte EDID |
| `--stock-splash` | keep Valve's boot logo |

### How the EC brings the display up (confirmed)

The embedded controller (ITE IT5570, 8051) runs a 27-state display power
sequencer. Its state is at EC RAM `0x0FD2`, readable from Linux at physical
`0xFE700FD2` (`tools/decksight-ec-display-state.py`).

Power-on order: power rails → bridge firmware ready → EDID → bridge link
table → bridge panel table → **wait for eDP video from the GPU** → panel
power-on commands → on.

The ACPI method `DPCY` (EC command `0xCB`) runs this whole sequence without
suspending. `tools/decksight-display-cycle.py` triggers it and retrains eDP
when the EC reaches the wait-for-video step.

---

## 2. The panel

### Controller chip: probably a Chipone ICNA35xx, possibly the ICNA3512 (inferred)

The panel power-on sequence in the DeckSight firmware begins with the vendor
unlock commands `9C A5 A5` and `FD 5A 5A` and uses register `0x9F` as a page
select. That pattern matches the mainline Linux driver
`panel-chipone-icna35xx`, merged in June 2026, for Chipone's ICNA3512 and
ICNA3520 display driver ICs.

The geometry matches the driver's ICNA3512 panel as well:

| | DeckSight (firmware / EDID) | ICNA3512 panel (Linux driver) |
|---|---|---|
| Resolution | 1080x1920 (portrait) | 1080x1920 |
| Active area | 90 x 160 mm | 89 x 160 mm |
| Vertical total | 1956 lines | 1956 lines |
| DSI lanes | 4 | 4 |

### Possibly the same panel as (unproven)

The Linux driver uses the ICNA3512 panel in:

- **AYN Odin 2 Portal**
- **Ayaneo Pocket DS** (top screen)

The driver describes these as "some Tianma panels", so the panel is
**possibly a Tianma 7.2" AMOLED**. No part number has been read from the
panel itself.

### Specifications

**Published by ShadeTechnik** ([info page](https://www.shadetechnik.com/decksight_info)):
7" AMOLED, 1920x1080, 10-bit colour, 800 nits, HDR. The specs list gives 80 Hz
as currently working on the Steam Deck, but an update on the same page
(25 February 2025) calls 75 Hz "about the max stable refresh rate" because of
MIPI bandwidth. It lists 144 Hz as a panel capability that is unsupported or
not yet working on the Deck. Other coverage of the launch listed 60 Hz and
in-cell touch.

Research (2026-11-29) firmed this up: the DDIC is confirmed Chipone ICNA3512,
and the panel's vertical timing (VFP/VSA/VBP 20/1/15, vtotal 1956) is an exact
match to the Linux ICNA3512 mode used by the AYN Odin 2 Portal and Ayaneo
Pocket DS top screen (160x89 mm = 7.2"). The glass maker is probably Tianma
(kernel attribution only; no part number or datasheet is public). See
FIRMWARE-FIX.md and GREEN-CAST-FINDINGS.md.

**From the DeckSight EDID (confirmed):**

| | |
|---|---|
| Identity | `DSO` / 20481 / "DeckSight". This is a self-assigned ID, not the panel maker's |
| Mode | 1080x1920 @ 60.0003 Hz, 143.18 MHz, totals 1220 x 1956 |
| Primaries | R 0.6816, 0.3154 · G 0.2402, 0.7158 · B 0.1376, 0.0458 · white 0.3095, 0.3164 |
| Gamma | 2.2 |
| HDR | SDR and ST 2084 (PQ), static metadata type 1, max and max frame-average luminance ~497 cd/m² |
| Input | 8 bits per colour |

**How the bridge drives it (confirmed, live registers):**

| | |
|---|---|
| Bridge | Analogix eDP → MIPI DSI (ANX7530 family) |
| eDP input | 2 lanes x 2.7 Gbps |
| DSI output | 4 lanes, RGB888, non-burst with sync events, continuous clock, no DSC |
| DSI timing | 1080x1920, H 136/1/24, V 20/1/15 (totals 1241 x 1956), 80 Hz |

**How Linux drives the same chip elsewhere (for comparison):** DSC
compression (2 slices of 540 pixels), non-continuous clock, 120–165 Hz. The
driver does not set `MIPI_DSI_MODE_VIDEO`, so it appears to run the panel in
**command mode** (inferred from the flags; the device-tree binding text says
"video interface"). In command mode the panel generates its own timing from
an internal frame buffer, and burst or non-burst does not apply.

DeckSight instead runs it in uncompressed **video mode, non-burst**, so the
panel must track the bridge's timing line by line. Compression, burst mode and
command mode are all bridge settings (`SW_PANEL_INFO_0/1`) that the bridge
firmware appears to apply only when the EC sends its table at power-up.
Writing them later had no effect. `tools/decksight-panel-override.py` is
designed to replace that table at power-up without changing the BIOS. It has
turned on burst mode on the first hardware attempt, with no BIOS change: the
live DSI host changed from non-burst (`VID_MODE_CFG = 0x3f01`) to burst
(`0x3f02`). **Whether burst mode prevents the colour fault has not been
tested.** The setting is lost on sleep, reboot or a stock display cycle.

### Panel power-on sequence (confirmed; meanings partly inferred)

| Command | Meaning |
|---|---|
| `9C A5 A5` | Chipone vendor unlock |
| `11`, wait 60 ms | exit sleep |
| `48 03` | refresh-rate select (Linux uses `0x20` for 165 Hz, `0x00` for 120 Hz; `0x03` is unknown) |
| `53 69` | display control (Linux uses `0xE0`) |
| `51 09 00 00 00 00` | brightness |
| `34`, `44 00 10`, `35` | tearing-effect off, scanline 16, on |
| compression mode `01` then `00` | DSC on, then off |
| `FD 5A 5A` | Chipone vendor unlock (second key) |
| `9F 02`, `ED 00 30` | page 2, register `0xED` (unknown) |
| `9F 01`, `B4 10 00 00 03 10` | page 1, register `0xB4` (unknown) |
| `29` | display on |

### Open questions

- The panel's exact part number and supplier.
- What `0x48 = 0x03`, `0xED` and `0xB4` do on this chip.
- Whether the panel supports burst video mode (stock Steam Deck LCD and
  DeckHD both use it; DeckSight does not).

---

## Sources

- [DeckSight info page](https://www.shadetechnik.com/decksight_info) (specifications, DSC and bandwidth notes)
- [DeckSight on Crowd Supply](https://www.crowdsupply.com/shade-technik/decksight) (published specifications)
- [Linux panel-chipone-icna35xx driver, v4 series](https://ratatoskr.run/dri-devel/2026/06/17100039/t)
- [ICNA35xx PPS fix](https://ratatoskr.run/lkml/2026/07/17326914/t)
- [DeckHD BiosMaker](https://github.com/DeckHD/BiosMaker) (patching model, `chicago_registers.h`)
