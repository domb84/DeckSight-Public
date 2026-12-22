# DeckSight brightness: how bright the panel can go, and what stops it

Between 2026-12-17 and 2026-12-19 we measured how bright the DeckSight OLED
can get and searched the panel's driver chip (Chipone ICNA3512) for a setting
that would let small highlights go very bright while keeping full white safe.
In short:

- **The panel can reach about 1000 nits** in a window covering a quarter of the
  screen. The setting that unlocks it is `53 E0`, the HBM1 brightness range.
- **Full-screen white breaks into rolling bars above about 500 nits.** Every
  test points to the power supply, not the panel.
- **No panel setting limits brightness by picture content.** ACL, MCL, HDR mode
  and a set of undocumented switches were all tested; none does it.
- **Dimming the panel after a bright frame is too late.** About 20 ms of overload
  starts the bars, so a helper program that watches the picture can't prevent them (§7).
- **The best firmware-only answer is a fixed top of about 484 nits** (Fix v3.7, tested as build E39; §8):
  about 15% more than Fix v3.6 and 50% more than r04.
- **The DeckSight takes all its power from the Deck's 3.3 V LCD-VDD line**, which
  carried 72 mA for the stock LCD. A separate, stronger supply wire is the likely
  way to go further (§6). It hasn't been tried.

Nits are estimates, good to about 10%: they come from camera and phone readings of
a small white square, and a completely white screen probably reads lower. They
compare well with each other, less well with other devices' figures.

Facts are tagged as in [PANEL-REFERENCE.md](PANEL-REFERENCE.md): **HW** seen
on the Deck, **DS** the ICNA3512 datasheet (page numbers only; the datasheet is
under NDA), **SRC** another public source, **INF** our inference.

## 1. How the light was measured

- **Camera light meter** (the DeckSight Tests menu's Measure screen, photographed
  with fixed exposure, then `decksight.py light-meter PHOTO...`). The more
  trustworthy number. Fix v3.6 at its top level (`0x09E8`) measured **419 nits**.
- **Phone light app**, typed into `test brightness-steps` as readings. Fast,
  and it repeats well, but it read **about 15% high** (480 where the camera said
  419). Phone numbers below are marked "phone".
- "Bars" means full white breaking into horizontal bands that roll down the
  screen, a few seconds after the level is set.

## 2. What the panel can do

### 2.1 The four brightness ranges (`53h` bits 7-6)

`53h` picks one of four brightness ranges; `51h` (up to 13 bits, `0x1FFF`)
picks the level inside it. Each range is a fixed ceiling, whatever the
picture shows (HW, round 10).

| `53h` | Range | 10% box at `0x1FFF` (phone) | 33% window at `0x1FFF` (phone) | Full white (phone) |
|---|---|---|---|---|
| `20` / `21` / `29` | normal | about 75 | 64 | 63, no bars at any level |
| `61` / `69` (r04, Fix v3.6) | HBM3 | about 380 | 330 | 310-340, no bars at any level |
| `A1` / `A9` | HBM2 | about 900 | 730 | 490 at `0x0BC0`, bars above |
| `E0` / `E1` / `E9` | HBM1 | 1100-1200 | **1000, no bars** | 470-480 at `0x0BA0`, **bars from `0x0BC0`** |

(HW, 2026-12-18.) The released firmware sends `53 61`, so it sits in the HBM3
range. That's why levels above `0x09E8` changed nothing there: the ceiling was
the range, not the panel.

### 2.2 The HBM1 ladder (`53 E0`, 10% box, phone)

| Level | Phone nits | Level | Phone nits |
|---|---|---|---|
| `0x02D1` | 1 | `0x0900` | 360 |
| `0x0471` | 21 | `0x0A00` | 370 |
| `0x05BF` | 60 | `0x0B00` | 500 |
| `0x070D` | 140 | `0x0C00` | 580 |
| `0x07B4` | 200 | `0x0DBB` | 740 |
| `0x0859` | 270 | `0x0FFF` | 980 |
| | | `0x1200`-`0x1FFF` | 1000 (flat) |

`53 E0` doesn't dim the low and middle levels. The light keeps rising to about
`0x1000` and is flat above it (HW).

### 2.3 Where the bars start

| Picture | Fine | Bars |
|---|---|---|
| Full white, HBM1 | `0x0BA0` (about 470 phone) | `0x0BC0` (sometimes `0x0BE0`) |
| 33% window, HBM1 | `0x1FFF` (about 1000 phone) | none seen that day; bars after 1-3 s the next day (§7.1) |
| 50% window, HBM1 | | yes |

The limit follows the **total light on the screen**: about 450-500 phone-nits
averaged over the whole screen (HW). §7.1 has the more careful measurements.
The panel itself can go much brighter.

## 3. Panel settings that did and didn't help

All tests below were sent as panel writes after each wake (RAM only, gone at
power-off), through `test brightness-steps` and the bridge's test list (HW).

### 3.1 What works

| Setting | Effect |
|---|---|
| `53 E0` (HBM1 range, BCTL on) | Unlocks about 1000+ nits in small and medium windows. This is what AYN sends on the Odin 2 Portal, and what Armada sends on the Ayaneo Pocket EVO (SRC) |
| `51` up to `0x0FFF`-`0x1000` with `53 E0` | Light rises to about 1000, then flat to `0x1FFF` |
| `HBM_EN` (bit 0) and smooth dimming (bit 3) | No measurable difference: `E0`, `E1` and `E9` read the same |
| AYN's group 5 `B3` ("BC Control 2") | Not needed for brightness (`53 E0` alone gives the same light); needed only for HDR mode (below) |

### 3.2 What was proved not to work

| Tried | Result |
|---|---|
| `55h` ACL (automatic current limit): rates 1-3, values 0-1023, in the normal, HBM2 and HBM1 ranges, with and without `HBM_EN`, with AYN's `B3` | No change at all: same readings, bars at the same level (rounds 5, 11, 12) |
| `5Dh` MCL (max current limit): 1-1023; other encodings `5D 80 40`, `C0 40`, `10 00`, `FF FF`, a single byte; with AYN's `B3`; with ACL on | No change at all. MCL 1 still read 470. The datasheet (DS p.189) draws MCL as a fixed curve that squashes the brightest greys, so it would cap small highlights too, even if it worked |
| `71h` temperature from the host, `00`-`FF` | No change |
| `51h` fifth byte, ELVSS offset (`C4`, `84`, `C8`, `88`) | Corrected 2026-12-19: `84` and `88` moved the bars up to `0x0C00`-`0x0D00`; `C4` moved them **down**. The light read 440-470, too noisy to say whether it stayed the same. Test: `test elvss` ([POWER-REFERENCE.md](POWER-REFERENCE.md)) |
| Group 2 `B8`, AYN's VGL -7.9 V | Bars at `0x0BE0` instead of `0x0BC0`; within the usual spread |
| `57 08` HDR mode | Dark, unless group 5 `B3` holds AYN's "BC Control 2" bytes. With them: about 15% dimmer **everywhere** (full white 340-350 vs 420; a 10% box 390-400 vs 440-480). A global dimmer, not a content limit |
| `57 04` sunlight readable + group 14 `B7` | No change |
| Group 14 `B5` / `B6` (HDR control, HDR dimming) with HDR off | No change |
| Group 5 `B8` (all `FF`, each byte `FF`) | No change |
| Group 5 `BA` | Bytes 1-2 `FF FF` gave rolling bars **even at 59 nits** (a picture function); `01` or `0F` gave a blue cast. Not a limiter |
| Group 5 `CE` `E9`, or bytes 2-3 `FF` | Brightness frozen at about 250 at every level (the level is ignored). Not a limiter |
| Group 5 `B6` table fills, `B2` and `B3` bit changes | No change |

Reading the panel's registers back confirmed that its brightness-control block
(group 5 `B2`, `B3`, `B5`, `B9`, `BA`, `BB`) holds exactly Chipone's bench
values (HW). Reading ACL/MCL back isn't possible: the panel can only be read
while it sleeps, and by then it shows its power-up values.

## 4. What the research found

- **No content limiter exists to switch on (DS).** The datasheet's power-saving
  list is brightness control, ACL/MCL and always-on display. It has no ABL, APL,
  eco or energy mode. "Local HBM" is the fingerprint-sensor circle, and "dynamic
  ELVSS" is only named.
- **No public code turns on ACL for any ICNA35xx (SRC).** Checked:
  - AYN's Odin 2 Portal and Odin 3, the MANGMI Pocket Max, the Ayaneo Pocket EVO/DS
    and every Linux driver (mainline, Armada, ROCKNIX, Kettle, batocera)
  - Honor's published sources for the X50, which uses an ICNA3512. They hold no
    panel settings, and Honor's ACL hook on its Qualcomm phones is an empty stub
  - Motorola's moto g85 (ICNA3508): its config is public, and it sends `53 E0`,
    the level, a refresh switch, DC dimming and local HBM, but no ACL
  - the kernel trees of Xiaomi, OPPO/OnePlus/realme, Nothing and Transsion: no
    Chipone OLED panels at all

  Everyone caps the level in host software instead (Odin: 3413, Pocket Max:
  3515, Motorola: `0x0DBA`, `0x0FFF` in sunlight).
- **Every other handheld with this panel feeds VBAT straight from its
  single-cell battery (SRC/INF).** The Pocket EVO's device tree has no VBAT
  supply at all (tied to the battery rail, as on Qualcomm's reference boards);
  AYN and MANGMI only switch it with a GPIO. Amps are available there.
- **The Ayaneo Pocket EVO claims 800 nits across the whole screen (SRC).** No
  review has measured it, for any of these devices. Hongguang's module spec
  agrees with the claim: 800 nits typical, 1000 HBM.
- **What 800 nits full white needs (SRC):** a sister 7" module (Panox
  PO070FMTO) draws 0.75-0.8 A on VBAT at 4.2 V for 800-nit full white; the DXQ
  module with our chip lists 4.4 W normal and 5.8 W HBM.
- **The bridge (ANX7580) can't see the picture (INF from firmware).** It has no
  statistics block, so it can't act as a content limiter either.

## 5. Why full white breaks up: the power path

The DeckSight developer's power test (SRC, video, November 2024):

| | Stock LCD, 400 nits | DeckSight prototype, "worst case" (full white) |
|---|---|---|
| 3.3 V LCD-VDD | 72 mA (0.24 W) | **230 mA (0.76 W)** |
| Backlight, 22 V | 39 mA (0.86 W) | not used |
| Total | 1.10 W | 0.76 W |

What follows from it:

- **The whole OLED runs from the 3.3 V LCD-VDD line.** On the stock LCD that line fed only
  the panel's electronics (72 mA). The 22 V backlight supply is unused.
- **The OLED module needs VBAT of 3.8-4.8 V** (module spec, see
  [PANEL-REFERENCE.md](PANEL-REFERENCE.md) §3), but the cable most likely feeds it
  3.3 V directly, with no step-up: the likely power chip accepts 2.5-4.8 V (INF).
- **The 230 mA was measured before brightness went up.** It was a prototype on
  full white while the BIOS still limited brightness (the developer: "the max
  brightness is limited in the BIOS for the time being"; r03 later raised it "to
  full"). Today's full white at about 470 phone-nits needs roughly 2-2.5 W into
  VBAT, about **0.6-0.9 A from LCD-VDD** (INF, from the module figures above).
- **That's several times what the path was built for.** The panel-side
  connector (Hirose FH26) is rated 0.2 A per contact, with two LCD-VDD
  contacts (SRC).
- **The developer saw it too:** r04 lowered brightness because "current draw at
  the old setting was a bit higher than I like, especially with HDR" (SRC).
  Other owners report bars or flashing on white web pages and in HDR with the
  stock r04 firmware, so the limit varies from unit to unit (SRC).

**The likely mechanism (INF):** as current rises, the voltage reaching the
OLED's power chip drops, and that chip draws even more current to hold its
outputs. (If the cable feeds 3.3 V directly, the display chip's own supply, VCI,
probably shares that line and dips too.) A dip during row programming leaves a band of wrongly charged rows, and
the band moves because the dips aren't tied to the frame. The few-second delay
fits capacitors draining or a switch warming up.

**The module's own power chip is very unlikely to be the limit (SRC/INF).**
Chipone's bench script names an SGM3838. It is rated 700 mA on ELVDD and ELVSS
with fixed current limits of 1.65 A or more, and at the bars edge it runs at
roughly a third of that. When it does trip, it shuts down and stays off (a black
screen until the next wake), which isn't what we see. The multimeter test in §6
can still confirm it: if the 3.3 V input (and VBAT, if separate) stays steady while the bars
appear, the limit is inside the module.

## 6. A possible fix: more power

**Not from software.** The 3.3 V rail comes from a fixed regulator on the
Deck's board and also feeds the touch chip. No BIOS or EC setting raises it;
the EC only switches enables.

### 6.1 What is on the Deck's display connector (SRC)

The full 39-pin pinout (from an open-source board for the stock BOE panel,
matching a stock Deck's measured voltages):

| Pins | Signal |
|---|---|
| 1-25 | As in PANEL-REFERENCE.md §2.1: 15-16 LCD-VDD 3.3 V, 12-13 IOVCC 1.8 V, 8 touch 3.3 V |
| 26, 29, 32 | GND |
| 27 / 28, 30 / 31 | DSI lanes D1, D2 |
| 34, 35, 36 | LED string returns (the backlight chip's current sinks: **never connect anything**) |
| 38, 39 | VLED, the backlight booster's output: **8.7 V measured** on a stock Deck |
| 33, 37 | not connected |

- **LCD-VDD** comes through a tiny 4-ball load switch right beside the display
  connector on the mainboard. Parts in that package are rated 1-2 A and have
  no current limit, so the switch itself is probably not the bottleneck (INF).
  The 3.3 V buck behind it also feeds the SSD.
- **VLED** (pins 38-39) sits at battery level or above, and the DeckSight
  doesn't use it.
- A leaked boardview of the LCD board exists (DAF7AMB1EF0 rev F, shared on repair
  forums behind a login). It would show the exact tap points and fuses.

### 6.2 Ways to feed it, ranked

0. **Measure first** (full black, then full white at `0x0B80` and `0x0BC0`):
   - the voltage at the mainboard connector's pins 15-16, at the cable board's
     3.3 V input, and on VBAT if it can be reached; the difference between the
     first two is the drop in the connector and flex
   - pins 38-39 with the DeckSight running (for option 4)
1. **A short bypass wire for LCD-VDD.** Run 3.3 V and GND from the load switch's
   output (pins 15-16) to the cable board's 3.3 V input, with about 100 µF at
   the far end. It keeps the power-on order and fixes connector and flex
   losses; the load switch then sets the limit at about 1-2 A.
2. **A buck converter from the Deck's battery rail to 3.3-3.4 V (2-3 A),
   switched on by LCD-VDD.** Fuse the tap at 1-2 A, keep it from fighting
   LCD-VDD with an ideal diode, and tap the system rail after the charger,
   not the battery itself.
3. **A buck from the battery rail straight to VBAT (4.0-4.2 V, 1.5 A), switched
   on by LCD-VDD**, like the phones and handhelds do. The most efficient, and it
   bypasses the 3.3 V path, but it needs the cable's VBAT point, cut off from 3.3 V.
4. **A cable redesign that uses VLED (pins 38-39)** with an on-cable buck rated
   for at least 45 V input: no new wires. Only for the cable's maker, and only if
   the measurement shows VLED sitting steady at battery level.

For any of them:
- **Keep the panel's power order:** VCI before VBAT at power-on, VBAT off first
  (PANEL-REFERENCE.md §3).
- **Stay inside the limits:** VBAT 3.8-4.8 V, VCI 2.65-3.6 V. Fuse the tap.
- **More light means more heat, faster battery drain and more burn-in risk:**
  about 3-4 W more at full white.
- **Don't tap small local rails:** a Deck LED mod that drew from a controller
  board's 5 V pad destroyed a power chip.

**Two more measurements that help:**
- **Slow-motion video of the bars** (240 fps). The bar count and roll speed give
  the frequency of the disturbance: a converter cycling (Hz to kHz), or something
  tied to the frame.
- **Battery power on the gauge** (on battery, black vs full white held for 30 s
  each at `0x0900`-`0x0B80`), for the real wattage at the bars edge.

**After a successful fix**, the firmware side is easy: the bridge already sends
`53 E0` in Fix v3.7, and raising its top level from `0x0A6A` toward
`0x0FFF` is a table change.

## 7. Can the light follow the picture?

The idea: let small highlights reach 800-1000 nits and dim only when much of the
screen is white. It was measured on 2026-12-19 on test build E38 (`53 E0`, 85 Hz)
and then dropped: the firmware-only version doesn't work, and the version that might
needs two extra programs.

### 7.1 How much light the supply carries

White boxes that stay still, 5% more light every 6 s (HW, `test auto-limit-check --find`):

| White part of the screen | No bars | Bars at | Seen after |
|---|---|---|---|
| 100% | 495 | 520 | 3.1 s |
| 85% | - | 495 (15 s after earlier bars) | 0.7 s |
| 70% | 630 | 662 | 1.4 s |
| 60% | 700 | 735 | 1.6 s |
| 50% | - | 800 | 1.6 s |
| 33% | - | 1110 | 2.3 s |

The edge follows about `507 x white^-0.68` nits. Put another way, the brighter the
level, the less light the whole screen may give on average: about 500 nits at level
500, 440 at 630, under 400 at 800 and about 290 at 1110.

Held longer (HW, `test bounce`, 60 Hz, level `0x1FFF`, about 1110 nits):

| White box | Result |
|---|---|
| 26%, moving | no bars in 2 min 22 s (stopped by hand) |
| 27%, still | flicker after about 10 s |
| 27%, moving | bars after 28 s |
| 33%, moving | bars after 1-2 s |

60 Hz was no better than 85 Hz, and moving the box didn't clearly help (one run each).

**The edge moves.** It differs between days, and it drops as the panel is worked:
on sudden full white it was about `0x0A9E` (511 nits), and after half an hour of
tests that kept causing bars it was `0x0A87` (499 nits). Both times `0x0A80` failed, it was about 15 s
after bars at a higher load.

### 7.2 The display engine can measure every frame

Each ABM block in the Deck's display engine has a statistics unit: sum of luma, min
and max, a count of near-white pixels and a histogram. amdgpu never starts it for this
panel, because a panel that reports AUX brightness (as the bridge has since Fix v2)
is treated as OLED. It works once the kernel's own start-up values are written
(HW, `test abm-stats --enable`, which writes the old values back afterwards):

| Register (ABM0) | Written | Meaning |
|---|---|---|
| `HG_SAMPLE_RATE`, `LS_SAMPLE_RATE` | `3`, then `1` | count every frame (after resetting the frame counter) |
| `HG_MISC_CTRL` | `0x100` | histogram settings |
| `IPCSC_COEFF_SEL` | `0x20402` | luma = R 2, G 4, B 2 |
| `LS_MIN_MAX_PIXEL_VALUE_THRES` | `1000 << 16` | near-white = luma 1000 of 1023 or more |
| `HGLS_REG_READ_PROGRESS` | `0x81010000` | clear the missed-frame flags |

Black read 0, white 1020 of 1023, grey 128 read 512, and 33% and 10% windows read 33.0%
and 10.0% near-white pixels. The 24 histogram registers hold 32 packed 24-bit counts.

Nothing built in uses it (SRC, amdgpu/Gamescope/KWin source): AMD's ABM is hidden for
OLED and PWM-only on this APU, its OLED feature (CACP) needs newer display hardware,
Gamescope and KWin use MaxFALL only as metadata, and eDP has no per-frame message
from the GPU to the screen.

### 7.3 Reacting to the picture is too slow

`test auto-limit` reads those statistics about 240 times a second and sends the level
over AUX. The bridge passes a level on in under 1 ms, but a frame can only be measured
once it has been sent to the screen: the lower level goes out 16-24 ms after a white frame starts (HW).

From a 26% white box to full white (HW, `--jumps` and `--fade`):

| How the light comes down | Bars |
|---|---|
| after the jump, to 450 nits, starting from 1110 | 11 of 11 |
| the same, starting from 800 or 600 nits | 2 of 2 |
| after the jump, down to 200 nits first | 2 of 2 |
| **before** the jump | 0 of 5 (one press, reported as a mistake, left out) |

So a moment of overload starts the bars, and they then carry on at a level that is
safe by itself.

**The panel's own fading doesn't help.** With `53` bit 3 on, bars came 3 of 3 times
in each of three ways (a jump to white at `0x0B80`, the light lowered after the jump, the
light jumping up to `0x0B28` on full white). With it off, the same. The firmware keeps
it off, so the slider is instant.

### 7.4 Darkening the picture instead (not pursued)

With the panel fixed at a level and bright pictures drawn darker, the right light
arrives with the frame itself. A 26% white box followed by a full grey screen (HW, `--greys`):

| Panel level | Full screen, no bars | Bars |
|---|---|---|
| 1110 nits | - | 240 nits |
| 800 nits | 400 nits (3 of 3) | none seen |
| 630 nits | 460 nits (3 of 3) | none seen |

In Game Mode a Gamescope ReShade effect could do this (SRC: it runs on the game's frame just
before compositing). It would need the effect plus a helper to raise the panel level,
would cost GPU time, wouldn't count the Steam overlay, and wouldn't work in
Desktop Mode. The work stopped here on purpose: nothing but firmware is wanted on the
Deck. `--drawn` tests the rule with moving pictures and was never run.

### 7.5 The highest top that is safe for any picture

Sudden full white from black, from a 26% box and with the light jumping up, at a
fixed level (HW, `test auto-limit-check --max`):

| Test | Clean | Bars |
|---|---|---|
| 45 s runs | `0x0A90` (2 of 2) | `0x0AA0` (1 of 2), `0x0AB0` (1 of 1) |
| 10 s runs | `0x0A98`, `0x0A9A`, `0x0A9C` (2 of 2 each) | `0x0A9E` (1 of 4), `0x0A9F` (1 of 2) |
| 20 s runs, half an hour later, one level down at each failure | **`0x0A87` (3 of 3)** | every level from `0x0A9D` down to `0x0A88` |

Fix v3.7's top, `0x0A6A` (about 484 nits), is 3% less light than `0x0A87`.

## 8. Firmware state

| Build | What it does |
|---|---|
| Fix v3.6 | `53 61` (HBM3), top `0x09E8`, about 419 nits |
| E37 | Fix v3.6 + the bridge's own EDID: the Game Mode script's refresh rates and the measured colours |
| E38 | E37 + `53 E0`, a measured brightness curve, EDID peak 520. Top `0x0B80`: **bars on full white** |
| E39 | E38 with the top at `0x0A6A`, about 484 nits, and EDID peak 488 |
| **Fix v3.7** (released) | E39 under its release name |

It has been checked for minutes at a time on one Deck, not yet in long, hot
gaming sessions. How to build it: [HOW-IT-WORKS.md](HOW-IT-WORKS.md#build-it-yourself).

**The measured curve:** from E38 on the light rises in a straight line with the
backlight level, so the driver's nits are real ones. The middle is much brighter than
on Fix v3.6, and the dim end has fewer very dark steps (estimates):

| Backlight level | Fix v3.6 | Fix v3.7 |
|---|---|---|
| 1% | 1 nit | 5 nits |
| 10% | 3 | 49 |
| 25% | 17 | 121 |
| 50% | 65 | 242 |
| 75% | 193 | 363 |
| 100% | 419 | 484 |

**Compared with other firmware and screens:**

| Screen | Panel level | Maximum |
|---|---|---|
| DeckSight r01/r02 | `0x0FFF` with `53 2C` | not measured reliably in that mode |
| DeckSight r03 | `99 19` (`0x1919`) with `53 61` | about 420 nits (the HBM3 ceiling) |
| DeckSight r04 | `0x0900` | about 324 nits |
| Fix v3.6 | `0x09E8` | about 419 nits |
| **Fix v3.7** | `0x0A6A` | about 484 nits |
| Steam Deck LCD | - | 400 nits (Valve) |
| Steam Deck OLED | - | 600 nits SDR, 1000 HDR peak (Valve) |

Without more power to the panel, about 484 nits is the end of the firmware road.

## 9. Tools

- `test brightness-steps --white` or `--window N`: steps through the levels
  on a white screen or box, sends panel test settings from a list (Y changes
  the setting), and records typed readings. The counter at the bottom left
  shows "TEST n OF m".
- `light-meter PHOTO...`: real nits per level from photos of the menu's Measure screen.
- `panel-read request --preset bc-1 … bc-6, hdr-1, hdr-2`: reads group 5 and
  group 14 registers while the panel sleeps.
- `test abm-stats [--enable] [--block N]`: reads the display engine's per-frame
  brightness statistics; `--enable` switches them on for the test (§7).
- `test auto-limit-check --max` (Fix v3.7, E38, E39): finds the highest level that is safe for any
  picture; `--from`/`--to` narrow the range, `--down-from` steps down with 20 s runs.
  Its other modes (`--find`, `--check`, `--jumps`, `--greys`, `--drawn`, `--fade`) are the tests in §7.
- `test bounce`: a moving white box at a fixed level, to see how long it holds.
- `test auto-limit [--watch] [--limit N]` and `test auto-limit-speed`: the dropped
  helper prototype and its reaction time (§7.3).
