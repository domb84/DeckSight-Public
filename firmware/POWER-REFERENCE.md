# Display power reference

What we know about the DeckSight's power use, and how to lower it. Written 2026-12-19, at Fix v3.7.

Goals: the same light as Fix v3.7 for less power, then more light if the saving allows it.

Tags: **HW** seen on the Deck, **DS** panel chip datasheet (page number), **MOD** module maker's
specification, **SRC** public source, **INF** our own inference.

## Short version

- **A smaller ELVSS voltage works** (the pixels' negative supply): the same light for less power, and more
  light before the bars start. With offset `88`, full white at about 484 nits took **0.72 W less**, or could go
  **9% brighter**. `8B` and `8C` save about another 0.2 W over `8A`. See [ELVSS offset](#elvss-offset).
- **`8A` and `8B` are the two to take further** (chosen 2026-12-20). `8C` gains nothing clear over `8B`, and `8D`
  and up look wrong on dim pictures. **Fix v3.8 sends `8B` in every wake** (tested as E40-E42), with the top
  at `0x0B6B` (about 520 nits).
- Otherwise, only less light is known to lower the panel's load: a lower level or a darker picture.
- The panel's own power savers, ACL and MCL, **do nothing on this panel**, whatever we send or when; no one else has used them on this chip family either. Closed 2026-12-20.
- Still to measure: the saving at everyday brightness, and refresh rate.
- Burst mode, LPDT, ULPS, "normal mode", LTPO, a lower HBM range and the temperature command
  [won't help](#looked-into-and-closed).

## Where the power goes

The whole OLED runs from the Deck's 3.3 V LCD supply, connector pins 15-16. The stock LCD's 22 V
backlight supply (pins 34-36, 38-39) is unused. **Never connect pins 34-36.** They are current sinks.

3.3 V is below the 3.8-4.8 V the module asks for (MOD). Best guess: the module's power chip takes it directly,
with no step-up in the cable, since an SGM3838 accepts 2.5-4.8 V (SRC). Not proven (INF). See the
[wiring diagram](PANEL-REFERENCE.md#2-connectors-and-pins). The
module's power chip (SGM3838) then makes three supplies, which the panel chip sets:

| Supply | Value | Feeds |
|---|---|---|
| ELVDD | 4.6 V | the pixels, positive side |
| ELVSS | −0.8 to −6.4 V (DS p.10); probably −2.0 to −4.0 V here, by brightness (INF, from Chipone's setup file) | the pixels, negative side |
| AVDD | 6-8 V, typically 7.3 V (DS p.10) | the panel chip's analogue parts |

Pixel power is roughly current × (ELVDD − ELVSS), so there are two ways to cut it: less current (less
light), or a smaller ELVSS.

### Figures we have

| What | Power | Source |
|---|---|---|
| Stock LCD, 400 nits | 1.10 W: 0.24 W at 3.3 V + 0.86 W backlight | SRC, developer's bench test, November 2024 |
| DeckSight prototype, full white, brightness still limited | 0.76 W (230 mA at 3.3 V) | SRC, same test. Not comparable with today's full white |
| Full white at about 470 nits | about 2-2.5 W, 0.6-0.9 A from the 3.3 V supply | INF, never measured |
| Full white against black, levels `0x0919`-`0x0FFF` in the range `53 61` | very roughly 3 W at the battery, conversion losses included | INF, refit of one run ([below](#what-weve-measured)) |
| Same type of module, normal / high brightness | 4.4 W / 5.84 W | MOD, DXQ |
| Similar module (Panox), 800-nit full white | 0.75-0.8 A at 4.2 V, about 3.2 W | MOD |
| Odin 3, level 4095 against 3413, full white | +73% | SRC |
| DeckSight against LCD Deck battery life, one game | 1:29 against 2:30 | SRC. The resolution differs too, so not all of it is the panel |

The last row matters: 1080p also costs GPU power. Some of the battery gap may be better solved by
rendering at a lower resolution than by changing the panel.

### Supply limits

- The connector is rated 0.2 A per contact with all loaded, and the LCD supply has two contacts (SRC).
- The same 3.3 V converter also feeds the SSD and the touch chip. No BIOS or EC setting changes it.
- Too much light gives **rolling bars** (HW). At full white they start just above level `0x0A6A`, about
  484 nits, which is Fix v3.7's top. About 20 ms of overload is enough to start them.
- The bar edge is a useful **relative** load meter: a setting that really lowers the load should move
  the edge up **at the same light**.

More: [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) sections 5 to 7.

## What we've measured

Two runs on battery, both 2026-12-16 on test build E32, both whole-Deck power. **Neither can be used to
compare settings.**

| Run | Result | Why it's weak |
|---|---|---|
| `brightness-power` | black 8.06 W, `0x0900` 7.00 W, `0x0A00` to `0x0FFF` 8.2-8.4 W | Black reads higher than white. The gauge averages over about 10 s and the Deck's own load drifted from 7.6 to 8.6 W |
| `brightness-steps` | about 6.5-6.6 W up to `0x07B4`, 6.7-6.75 W from `0x0900` up | Steps were often about a second, shorter than the gauge's average |

**The gauge is slow, not random.** In the first run the readings climb all the way through every step (5.25 to
7.71 W at `0x0900`), and the test took the middle value. A 6 s lag fits them best. Refitted with it, black is
about 5-6 W and full white about 8.1-9.1 W (INF: one run, with drift).

The `brightness-steps` run also used a range (`53 61`) that caps the light up there, so its flat top says
nothing about higher levels. Every later run was on the charger, where the gauge gives no reading.

On 2026-12-19 `test elvss --power` and `--power-all` gave the first readings that can compare settings. They're
in the next section.

## ELVSS offset

### What it is

Each pixel is an OLED with a transistor in series, between ELVDD (+4.6 V) and ELVSS. The transistor sets the
current, so it sets the light. Voltage the OLED doesn't need is lost there as heat. A smaller ELVSS removes some
of that loss. With too little, the transistors can't hold the current: the picture dims, then its colours go
wrong (INF).

The fifth byte of `51h` offsets ELVSS: bit 7 turns it on, bit 6 is the sign, bits 5-0 the size (DS p.169).
`8A` is on, sign 0, size 10. The datasheet gives neither the scale nor the direction.

- **Direction: sign 0 makes the voltage smaller** (INF, but every result fits). Sign 1 made the bars start
  **earlier**: `C4`, in the logs of 2026-12-18. The original r03 firmware sent `C4`. **Don't send `C4` or `C8`.**
- **Scale: probably 0.1 V a step** (INF). The module's power chip is told its voltage as a count. If it's the
  SGM3838 that Chipone's setup file names, 21 is −4.0 V, 31 is −3.0 V, 36 is −2.5 V, 41 is −2.0 V and 53, the last,
  is −0.8 V. Counts from 54 up set other supplies, to values the chip allows, and nothing is stored (SRC,
  SGM3838 datasheet table 2).
- **Starting point, by brightness** (Chipone's setup file, group 4 `CC`-`CF`: `15 1F 24 29 29`; our panel's own
  values are unknown):

  | Level | Count | ELVSS | Largest offset that still fits |
  |---|---|---|---|
  | `0x0DBB` up | 21 | −4.0 V | 32 |
  | `0x0A05` up | 31 | −3.0 V | 22 |
  | `0x0516` up | 36 | −2.5 V | 17 |
  | below | 41 | −2.0 V | **12 = `8C`** |

  The dim pictures agree with the last row: `8C` worked and `8D` didn't.

### Each offset

All on 2026-12-19, Fix v3.7, 85 Hz, warm panel, one Deck (HW, except the estimated column).

| Offset | Last clean full white | Estimated top (INF) | Full white | Dim pictures |
|---|---|---|---|---|
| off | `0x0AA0` | 484 nits (Fix v3.7) | normal | normal |
| `84` | `0x0AE0` | - | normal | normal |
| `86` | `0x0B20` | - | normal | normal |
| `88` | `0x0B60` | 529 | normal | normal |
| `8A` | `0x0BA0` | 545 | normal | normal |
| `8B` | `0x0BA0` | 545 | normal | normal (a slight purple seen at first was KDE's night mode, 2026-12-22) |
| `8C` | `0x0BC0` | 555 | normal | slight purple reported, probably night mode as with `8B` (not rechecked) |
| `8D` | `0x0BE0` | 565 | normal | **wrong at low levels** |
| `8E` | `0x0C00` | 575 | normal | **wrong at low levels** |
| `8F` | - | - | **bars and odd colours** at `0x0B40` | not tried |

- The last clean levels up to `8A` come from sudden white in steps of `0x20`, the same on both passes. From `8B`
  up they were found by hand, also in two passes (`8A` then read `0x0B80` and `0x0BA0`).
- The estimated top is 3% of light below the bars, as in Fix v3.7, by the brightness curve. `88` was measured
  against no offset; the rest follow from it. Extra dimming from `8B` up isn't counted.

### Light

A run `153037` is saved as `~/decksight-suite/20261219-153037-elvss-summary.txt`, and so on.

| Comparison | Result | Run |
|---|---|---|
| `84` against off, both at `0x0A00` | −1.7%, too noisy to say | `153037` |
| `88` against off, both at `0x0A00` | **−8.8%** (95% range −17 to −1): it dims at a given level | `153037` |
| `88` at `0x0B26` against off at `0x0A6A`, both 3% below their bars | **+9.3%** (6.6 to 11.9) | `154210` |
| `8A` at `0x0B6B` against `86` at `0x0AF5`, both 3% below their bars | **+6.6%** (5.3 to 8.0) | `161452` |

With the curve, the third row gives 8.7% dimming for `88`, which agrees with the second. From `86` to `8A` the
same sum gives only about 1% more dimming.

### Power

Whole Deck, on battery, full white.

| Comparison | Result | Run |
|---|---|---|
| `88` at `0x0AC0` against off at `0x0A6A`, the same light | **−0.72 W** (standard error 0.04, 8 of 8 lower): 8.88 W against 9.62 W. APU +0.02 W | `155758` |
| `8B` against `8A`, both at `0x0AC8` | −0.18 W (95% range −0.33 to −0.03), median −0.15, lower in 10 of 12 rounds | `171007` |
| `8C` against `8A`, both at `0x0AC8` | −0.23 W (−0.38 to −0.09), median −0.18, lower in 11 of 12 rounds | `171007` |
| `8C` against `8B` | −0.05 W (±0.07): can't be told apart | `171007` |

- The light match in the first row is good to about 3%, worth about 0.1 W (INF).
- 0.72 W is more than 0.8 V explains (0.3-0.4 W, INF). Either a step is bigger than 0.1 V, or the supply wastes
  less at a lower load.
- `8A` was never compared with no offset directly. It should save somewhat more than `88` (INF).
- All of this is near the top. At everyday brightness the panel draws much less, so expect fewer watts (INF).

### Choosing one

Chosen on 2026-12-20: **`8A` and `8B` are the best two to test further.** Same estimated top (545 nits); `8B`
saves about 0.18 W more at full white. (The slight purple first noted with `8B` turned out to be night mode.)

- **`8A`**: two steps of room at dim levels.
- **`8B`**: most of the extra saving, one step of room at dim levels.
- **`8C`**: no room left at dim levels, and no clear saving over `8B`.
- A cold or ageing panel probably needs more voltage, so it would run out sooner (INF). Not tested.
- Big offset when bright and smaller when dim: tested live in Band 0 (`0x0F80`,
  `>= 0x0DBB`, −4.0 V) with `IRC-GC` (**HW, 2027-01-01**): `51h` byte 5 = `0x90`
  and `0x93` still showed rolling bars on 100% full white, and `0x90` washed out
  dim Desktop greys (~130 nits, black stayed true black). Staying in Band 1
  (`< 0x0DBB`, −3.0 V) with plain `8B` ELVSS, `B7` Data Remap off, and `IRC-GC`
  reached an estimated **~704 nits peak w/ `8B`** (`~778` pre-`8B`, `0x0C38`)
  under the 60 Hz sudden `0%->100%` edge (~727 nits est. w/ `8B`, ~803 pre-`8B`;
  uncalibrated, 40–50 Hz untested) ([BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md)
  §10). (Xiaomi `n16t` uses group `F` `B3` to disable group 2/4 OTP reload, but
  `51h` byte 5 is the safer route over touching group 4 here.)

### Before a release

- the safe top with the chosen offset (`auto-limit-check --max`), and long runs on full white
- a new brightness curve, because the panel is dimmer at each level
- dark greys on a cold panel
- sleep, wake, mode and refresh changes
- power at everyday brightness

### Don't read group 4

Reading `CC` and `C9` during a restart (2026-12-19) got no answer and the panel stayed black until the test
was stopped. The same offset worked without the read. Reads close to other restarts broke the panel before
(PANEL-REFERENCE.md), so either may be the cause.

## What works

| Thing | Effect | Notes |
|---|---|---|
| Lower level | less light, less load | **HW.** Watts saved per level not measured |
| Darker picture | same | **HW.** Black pixels are off. How much light the panel can carry falls as the lit area grows |
| Panel sleep (`28`, `10`) | panel off | **HW.** Works every time. A shorter screen timeout is the simplest saving |
| Low brightness range, `53 20`/`21`/`29` | at most 63-75 nits, no bars at any level | **HW.** Power at the same light not compared |
| Middle range, `53 61`/`69` | at most about 320-380 nits | **HW.** Same |
| HDR mode (`57 08` with group 5 `B3` and group 14 `B5 61`) | about 15% dimmer everywhere at `0x0B00` (2026-12-18). Near the edge (`0x0BA0`, E40, `test elvss --hdr`, 2026-12-22): full white 8% dimmer (420-450 against 450-490), a 25% box the same (560 either way); full white's last clean level about 3 steps higher | **HW.** At most a weak limiter: the gap is about the readings' spread, and 8% isn't worth HDR mode's side effects. Closed. `57 08` alone goes dark and also killed an external display |

## What doesn't work

| Thing | Result |
|---|---|
| ACL, `55h` | No effect at any value, rate or range (HW) |
| MCL, `5Dh` | No effect with any encoding tried (HW) |
| `71h` temperature input | No effect (HW). It's a value the host sends, not a sensor (DS p.207) |
| Panel fading, `53` bit 3 | Slower level changes, but the same bars on and off (HW) |
| VGL −7.9 V (group 2 `B8`, from AYN) | No real change (HW) |
| Group 5 `B2`, `B3`, `B6`, `B8`, `BA`, `CE` test values | No gain. Some `CE` values freeze the panel at about 250 nits; `BA` gave bars and a blue cast (HW) |
| Oscillator trim (group F `CE`, not group 5's), as in the withdrawn Fix v3.5 | Green at low brightness (HW) |
| AMD's panel power saving (ABM) | Not offered for OLED; on this chip it only drives a backlight PWM. Its picture statistics can be read, but nothing uses them (HW, SRC) |
| AMD's newer OLED dimming (CACP) | Needs a newer display engine, DCN 3.1.4 or later (SRC) |
| Dimming by picture content | A service reacts in 16-24 ms: too slow to stop bars (HW). It could still save power, but **it was dropped by choice; don't restart it unless asked** |
| Bridge dims by content | The bridge firmware can't see the picture |
| DSC, the panel's scaler, command mode | None could be made to work. They would have cut link power, and command mode might have let the panel refresh itself. See [DSC-INVESTIGATION.md](DSC-INVESTIGATION.md) |

Valve's OLED Deck does use its panel's ACL: the bridge turns it on above about 650 nits and off below 600
(`55 03` / `55 00`). The same idea would suit us, but our panel ignores the command.

## What to try next

Best first.

1. **`8A` and `8B` at everyday brightness**, against no offset, then a firmware that sends the better one at every
   wake: see [ELVSS offset](#elvss-offset).
2. **Refresh rate.** 40-85 Hz works in Game Mode, and 48, 50, 60, 72, 75 and 85 Hz on the desktop. The
   power difference was never measured. It needs no new firmware, so it is an easy test. (60 Hz
   did not move the bar limit, so don't expect less **pixel** power; any saving is in the link, panel
   chip and GPU.) Estimate for 85 to 60 Hz: 40-80 mW, scaled from a phone (INF). That may be too small for
   the gauge, so compare 85 with 40 Hz first.
3. **DC mode, `53 E4`** (`E0` plus bit 2), at low and middle brightness. Its power was never measured. Dimming by a
   steady smaller current instead of short pulses can make OLEDs more efficient (INF). But it may do nothing here: it
   only works "when HW_ENs is 1" (DS p.173), a setting we can't see, and it changed neither the low-brightness bands
   nor the light at full white (HW).
4. **A warmer white.** Blue is usually the least efficient colour on an OLED (INF), so less blue should save power at
   the cost of colour. The Deck can do it in software. The panel's colour modes (`59h`) are undocumented presets, not
   power savers.
5. **1280×800 or 720p rendering, scaled by the Deck.** Not a panel saving, but may be the biggest one for
   games. The panel still gets 1080p.
6. **Cheap checks**, for information only: `panel-read request --preset ddb` (the module's identity, never read)
   and `--preset errors` after bars (`8Fh`, bits not documented). One read at a time, well away from other
   restarts.
7. **Group 12 (`9F 0C`) `IRC` hardware APL limiting and per-level `51h` ELVSS**
   (**HW/REF/INF**): see [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) §10 and
   [PANEL-REFERENCE.md](PANEL-REFERENCE.md) §5.5. Band-0 `51h` byte 5 = `0x90`/`0x93` still
   barred on `0x0F80` full white (and washed out dim greys). Band 1 (`< 0x0DBB`, `8B` ELVSS)
   with `B7` Data Remap off, `IRC-GC` (`ocm_patch.py --irc-abl hdr-band1`), 2-step soft wake,
   and 1024-millinit brightness table reaches an estimated **~704 nits peak w/ `8B`**
   (`~778` pre-`8B`, `0x0C38`) / ~405–423 nits full white w/ `8B` (~447–467 pre-`8B`,
   gamma 2.2) under the 60 Hz 1-frame sudden `0%->100%` edge (~727 nits est. w/ `8B`,
   ~803 pre-`8B`; uncalibrated, 40–50 Hz and `C5` blue weighting remain to test).

Changing ELVSS per brightness band (group 4) could do better than one offset, but the group is
[risky to touch](#dont-read-group-4) and our panel's values are unknown.

Documented, but not tried on purpose. Each needs care:

| Command | What it is | Catch |
|---|---|---|
| `39` / `38` | idle mode on / off | Keeps only the top bit of each colour, so 8 colours in all (DS p.152). Unusable |
| `12`, `30`, `31` | partial screen | Only useful if part of the screen can stay off |
| Group 7 | PWM pulse counts | Can bring the brightness bands back |
| Group 4 `C8` | AVDD, the panel chip's own supply: `48 48 48 53 53 53` = "AVDD 7.3 V, ELVDD 4.6 V" in the commented bench script (SRC; corrects the earlier guess of `C9`, which holds the band thresholds) | [Risky group](#dont-read-group-4), and our panel's values are unknown |

### Looked into and closed

| Idea | Why not |
|---|---|
| HBM off, or a lower HBM range | `53` bits 7-6 cap the level; they don't change how the pixels are driven. The normal range reads 64 nits at `0x0FFF` and 63 at `0x1FFF` (HW), about what `0x04F6` gives in any range, so raising the level doesn't help. Fix v3.7 already has the HBM bit (bit 0) off: `53 E0`. HBM2 and HBM1 get bars at the same light (HW) |
| Burst mode | Works in video mode (HW), but the bridge already sends each line about 1.23 times faster than needed and then rests. At 85 Hz burst's longer line doesn't fit (INF) |
| LPDT | A slow command channel, hundreds of times too slow for video |
| ULPS, deep standby | Only with the screen off: see [Low-power modes](#low-power-modes-static-dim-blank-and-asleep) |
| "Normal mode" (`13h`) | Only means "not partial screen" (DS p.126). Already on |
| LTPO mode (`63h`) | The command exists (DS p.193: bit 0 on, bit 1 mode control, bits 7-4 one of 16 unexplained modes), but LTPO is a kind of glass, and this module's is LTPS (MOD). The datasheet also calls the chip an "LTPS AMOLED driver IC" (p.7). **Never sent on the Deck**, so this is reasoning, not a test result |
| ACL, MCL | No missed condition or order found in the datasheet. Rechecked 2026-12-20: one page each (p.177, p.189), allowed in every mode, no enable bit; our byte layout matches; the manufacturer unlock (`9C A5A5`, `FD 5A5A`) is already sent. The ICNA35xx Linux driver merged in June 2026 (AYN, Ayaneo panels) sends no ACL either (SRC). By eye with 8B on (`test elvss --acl-eye`, 2026-12-20): ACL rates 1 and 3, sent at start-up or just after display on, looked the same as 8B alone; MCL 1 was never close to black. Three searches the same day (public code, datasheets and module specs, handheld forums) found no one who has used ACL or MCL on any ICNA35xx. Chipone's public CO5300 datasheet keeps its ACL settings on a separate manufacturer page ("BC/ACL"), with `55h` only an on/off switch, so ours probably needs factory settings we can't see (INF). Chipone's patents (CN110223658A, CN112435636A) describe an ACL that measures each frame inside the chip, starts above a stored threshold and dims to a stored floor; the group 5 `BB` table (100% down to 56%) has that shape, but no public source names the switch. The commented bench script names no group 5 register as ACL; `B8`/`BA` are zeros there and `B9` (`90 78 5A 3C` x3) is unnamed. Static inspection of Chipone's `ICNA3512_TOOL` (`Gamma3512.dll` in `Darcy-Lee/THU_COB_test_macro`) and Xiaomi `n16t` / Huawei `abr` device trees later agreed: none has `55h`/`5Dh` controls, `Form_Gamma` confirms group 5 `BB`-`C6` (`BA` thresholds) is static DBV compensation rather than ACL, `ACL_MD` in `Form_FPS` is a fingerprint-circle bit, and group `A` `B5` bit 0 is labelled `MACL` after SPR with no tuning form. **Closed for good** |
| Oscillator as the cause of the bars | Unlikely: the edge follows the total light, in both HBM ranges (HW). One check is left: the bar edge with `panel-write try osc-126` |

The link speeds in our other notes (1.19 and 1.33 Gbps per lane) leave out that 1.23 factor. The real ones are
probably about 1.43 at 80 Hz and 1.44 at 85 Hz, above the panel's 1.3 rating (INF, never measured). It works, but
don't push the link further.

The datasheet's own power-saving list is short: brightness control, ACL/MCL, and always-on display
(DS p.9). "Dynamic ELVSS" is only named there, with no command.

### Hardware

Unproven, and none is worth building before the supply has been measured under load:

- a thicker bypass wire and capacitor for the 3.3 V supply: less voltage loss, more headroom
- feeding the module 4.0-4.2 V from the Deck's main supply: bypasses the 3.3 V path and lowers the current, if VBAT is first separated from 3.3 V and VCI
  (3.6 V at most). Other handhelds
  with this panel chip feed it straight from a battery cell.

Section 6 of [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) has the details.

## Getting to full power

Researched 2026-12-20, taking 3.3 V straight into the module as the best guess (no step-up in the cable).

**Is 3.3 V too low?** Not for the power chip. An SGM3838 takes 2.5-4.8 V and gives at least 700 mA on ELVDD and ELVSS
from 2.7 V up (SRC), and TI's similar TPS65632A takes 2.9-4.5 V (SRC): phone batteries sag to about 3.3 V too. It is below
the module specs (3.8 or 4.0 V at least, MOD). A lower voltage means more current for the same power, and some loss
of efficiency. What's unusual is the thin feed, not the voltage.

| Full white | Power into the module | Current at 3.3 V |
|---|---|---|
| today's 484 nits | 2-2.5 W (INF) | 0.6-0.8 A |
| 800 nits | 3.2-4.4 W (sister module; DXQ spec) | 1.0-1.5 A |
| Rating of Deck pins 15-16 | | 0.4 A, or 0.28 A with every contact loaded |

Contact resistance is 0.1 ohm at most per pin (SRC), so about 0.05 V is lost at 1 A in the mainboard connector. That
alone is too little to explain the bars. The flex, the load switch, the shared 3.3 V regulator or VCI dipping on
the same line are the other suspects (INF). Only a voltage measurement at full white can tell.

| Route | Gets to | Needs |
|---|---|---|
| ELVSS offset `8A`/`8B` | about 545 nits full white | firmware only |
| Higher peak for small bright areas | about 1000 nits in small windows (HW). Bars came at 800 nits with half the screen white, 1110 with a third | something that limits large white areas in time. Dropped by choice on 2026-12-19 |
| Short thick 3.3 V + GND wire beside the cable | unknown: removes the pin and flex limits, then the load switch and regulator decide | opening the Deck, soldering, measuring first |
| Separate 4.0-4.2 V supply from the Deck's main rail to VBAT | the module's specified 800 nits (INF) | VBAT cut off from 3.3 V and VCI (3.6 V maximum); in practice a new cable or board |
| Same, fed from VLED (pins 38-39) | same | new cable with a converter, and the old backlight driver's output measured first |

VLED read 8.7 V on a stock Deck, and a full Deck battery is about 8.7 V too, so those pins may pass battery voltage
through (INF). Two contacts at 0.4 A would then carry about 3.5 W. No level, refresh rate or panel command raises
what the 3.3 V supply can deliver.

## Low-power modes: static, dim, blank and asleep

Reviewed 2026-12-20: the whole datasheet, our bridge firmware and the EC's lists. **Nothing here has been tried
yet.** The datasheet gives no current figures for any mode, so every saving has to be measured.

### What happens today

| State | Panel | Bridge | Supplies |
|---|---|---|---|
| Screen off, Deck awake | `28`, 50 ms, `10`: scanning, oscillator and converters stopped (DS p.121) | stays powered (HW) | panel's 3.3 V probably stays on (INF) |
| Suspend | same, then the EC sends its own `28`/`10` | loses power (HW) | the EC drops GPI5, GPI6 and GPA5 (FW, read not run); then GPH6, most likely the panel's 3.3 V (INF) |
| Shutdown | same | off | as suspend (FW) |

So little is left to save in suspend. One night read about 0.16 W for the whole Deck (77% to 72% in 7.8 h, 1% steps).

### Candidates

| Function | Helps | Notes |
|---|---|---|
| **Bridge deep power-down** | screen off | The stock `power_down` (`0x34A0`) has a deeper branch that also turns the DSI transmitter off, chosen by `0x01:9E` bit 4. r04 writes `C0`, so it's never used (FW, one reading of the code). Risk: its wake calls the full DSI reset (`0x2AF3`), the cause of the old colour fault. Emulator first |
| **Stop the DSI clock**, then ULPS | screen off | After `10`, `0xC0:94` 1 to 0. Put it back before the wake. The bridge's ULPS register isn't known. Probably small (INF); deep power-down may already cover it |
| **Idle mode** `39`, off with `38` | dim or static | 8 colours (DS p.152). AYN uses it for doze on this chip, in command mode (SRC). Saving not stated |
| **Always-on display** `90 01`, off with `90 00` | dim, static | Listed as a power saver (DS p.9); has its own pixel supply, typically 4.6 V and −1.5 V (DS p.11). No restriction stated, but video bypass isn't mentioned either, so it may go black. `90 81` adds pixel shifting |
| `48 33` (HF3 timing set) | on | Picture normal in the touch tests. Power never compared |
| `63 01` (LTPO), off with `63 00` | on, static | Long shot: LTPS glass |

Not worth trying:

- **Deep standby `4F 01`**: needs a reset pulse (DS p.168). The Deck probably drives a reset line (EC pin GPA5), but
  whether the cable carries it is unknown: check continuity from Deck pin 10 to OLED pin 28 first. A full power cut may also leave
  it (INF), but where we have one the panel is already off.
- **Panel self-refresh**: the panel's memory is 28.7 Mbit (DS p.8) and an uncompressed frame is 49.8 Mbit, so it can't
  fit without DSC. That may be why `48 02` was black (INF). The bridge doesn't offer PSR either (HW).
- **`22`** (all pixels off): nothing says the scanning or supplies stop. `10` is better.
- **Partial screen**: black pixels are already off.
- **EC cutting the power at screen off**: needs a BIOS change and a slower wake.

### A missed sleep

In our bridge firmware, a screen-off that arrives while a video start is still being handled skips `28`/`10` and
isn't retried; nor is one where video stopped first (FW, not seen on the Deck). The panel would then stay awake.

## How to measure it

The only power reading is the Deck's battery gauge (`BAT1`). The panel has no sensor. The gauge reports
**whole-Deck** power, **only while unplugged**, about 6 s behind. The APU also has its own power
reading (`amdgpu`, `power1_average`); record it too, to spot when the Deck rather than the panel changed.

1. Unplug the charger. Close games and downloads, turn Wi-Fi off, keep the fan steady.
2. Let the Deck settle for a few minutes.
3. Hold each setting **at least 30 s** and drop the first 15-20 s: the gauge lags by about 6 s.
4. Alternate: A, B, A, B, at least four times. Compare neighbours, so slow drift cancels.
5. Don't put black screens between steps. They upset the average.
6. Stay below the bars: `0x0A6A` without an offset.
7. **Match the light, not the level.** A setting that also dims has saved nothing. Use a phone in a fixed
   spot with locked exposure; `decksight.py light-meter` helps.
8. First run A against A. If that shows a difference, the method can't be trusted yet.

Start with the biggest difference, full white against black at `0x0A6A`. It should be 2 W or so. If it
doesn't show clearly, smaller savings won't either.

`test elvss --power` works this way for the ELVSS offset: off against `88`, eight times, 40 s each.
`--power-all` compares `8A`, `8B` and `8C` in 12 rounds of 32 s. They can show a difference of about 0.15 W.

The older `test brightness-power` command is **not suitable**: its levels go far above the safe top, its
steps are short and it puts black between them.

For better numbers, put a current meter in the 3.3 V supply to the panel.

## Tools

| Command | Use |
|---|---|
| `decksight.py test elvss` | The ELVSS offset: light, colours, bar edge. `--manual` gives you the controls, `--power` and `--power-all` measure on battery |
| `decksight.py test brightness-steps` | Panel settings, including `53` ranges. Levels there can go above the safe top: expect bars |
| `decksight.py test auto-limit-check --max --from LEVEL --to LEVEL` | Finds the bar edge |
| `decksight.py light-meter PHOTO...` | Compares light with a phone camera |
| `decksight.py test abm-stats` | Reads how bright the picture is |

Runs are saved in `~/decksight-suite/`. Battery readings, when there are any, are in the `watts` field.

Panel settings are sent as "panel writes", which take effect when the panel next wakes (a short blink) and
are gone after a full shutdown. So a setting can be tested without building new firmware.

## Don't

- **Never write `95h`** (permanent memory) or **`4Fh`** (deep standby: no proven way out). `90h` (always-on display) is
  an ordinary setting, allowed for a careful test since 2026-12-20.
- Don't write manufacturer registers without a known-good source. See [PANEL-REFERENCE.md](PANEL-REFERENCE.md)
  section 8.
- Don't read or write group 4 (the panel's supplies), and don't send an ELVSS offset above `8C`.
- Read the panel only while it is asleep. Some answers are power-up values, some are what we set (`54h` read
  our `61`), so don't rely on either.
- For any new refresh rate: 1956-line frames (others show bands when dim), pixel clock under about
  200 MHz, line rate under about 174 kHz (touch fails above it), 85 Hz at most.
- Don't change the EC's start-up of the panel.
