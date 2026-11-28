# DeckSight: firmware and panel findings

What reverse engineering of the DeckSight r04 BIOS and the live hardware has
established so far. Statements are marked **confirmed** (checked against the
firmware image or the running Deck) or **inferred** (strong evidence, no
part-number readout).

Detailed working notes: [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md) and
[BIOS-PATCHING-RESEARCH.md](BIOS-PATCHING-RESEARCH.md).

---

## Current status of the colour fault

**There is no finished fix yet, but there is a strong candidate that needs no
BIOS change.**

- The fault appears when video to the panel **starts**. Restarting eDP with
  identical timing can trigger it, and so can restarting only the bridge's DSI
  video with a host reset. A refresh-rate or timing lock can't fully prevent it.
  Burst mode and the bridge's 60 Hz setting were both tried, and the fault
  still happened.
- With normal settings, 8 of 162 mode changes went bad (about 5%).
- Re-sending the EC's own panel-off and init commands, with a reset of the
  bridge's DSI host, **cleared all 4 labelled faults on the first try** (3 from
  mode changes, 1 from a test that looks like the same fault). On the tester's
  account, the picture was good after all 119 of these restarts.
- This corrects the fault after it happens; it doesn't prevent it. The OLED
  goes dark for a moment. **Sleep/wake, boot and Game Mode have not been
  tested**, and the cause is not proven.
- `tools/decksight-panel-service.py` is a prototype that runs this after each
  display start. Its watch-only mode detected eDP starts correctly on hardware
  (display off/on and wake) and ignored an external monitor. The mode that
  restarts the panel has only been tested in simulation. **Don't install it yet.**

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

The 144 Hz figure does not match the 165 Hz mode in the Linux driver's
ICNA3512 entry. That does not rule out the same driver chip, but it is a reason
to treat "the same panel as the Odin 2 Portal" as unproven.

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
