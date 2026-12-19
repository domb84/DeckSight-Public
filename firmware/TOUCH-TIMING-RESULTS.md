# Touch-vs-blanking-timing results

**2026-12-17: the cause is the panel's line rate (see "The cause" at the end), so 90 Hz is off
the table for good.** Fix v3.5's image and `DeckSight-90hz.lua` are removed from the repository (the
history below still names them). The release is Fix v3.7 (Fix v3.3 with a wider brightness range and its own EDID) with
`DeckSight-85hz.lua`, which now uses a 1956-line frame (166 kHz at 85 Hz).

**Final, 2026-12-14: locked to 85 Hz again (Fix v3.3 + `DeckSight-85hz.lua`). Fix v3.5 is withdrawn.**
Fix v3.5's oscillator trim (`CE 06`) did make 90 Hz touch clean, but it also turns the screen green
below about 16% brightness, in Game Mode and Desktop Mode alike (greys go green/blue, blacks lift,
banding). Flashing Fix v3.3 back cleared it; every other cause was ruled out (see "Fix v3.5's
low-brightness regression" at the end). Every trim that helps touch (OSC1 digit 2 or more) causes
it, and the ones that keep the colour right (`00`, `01`) don't help touch, so no single value does
both. A per-rate trim (06 only at 90 Hz) was rejected: the green would show at 90 Hz.

**Earlier (2026-12-13, superseded): Fix v3.5 ran 90 Hz with clean touch.** The 90 Hz touch noise
comes from the panel itself, and its oscillator trim moves it: group F `CE` (undocumented; the panel
reads `00` because the stock start-up never sets it; every vendor script sends `22`). Measured with
the `noise:` line of `test touch-timing` (spikes per 1000 reports at 90 Hz): `00` 44.9, `22` 15-30,
`05`-`07` 0.8-2.8, `08` 104 (89 Hz: 0.4-0.8). The story is below in order: the 85 Hz cap and why,
E29's panel writes, rounds 2-4, the oscillator sweep, blanking with the trim, E31, the regression.

**Earlier conclusion (superseded): locked to 85 Hz.** `Gamescope/DeckSight-85hz.lua` capped Game
Mode at 85 Hz because touch broke in a band from ~89.6 Hz through at least 91 Hz and nothing on
the display-timing side fixed it. That script is still there for Fix v3.3.

Every custom display timing tried with `decksight.py test touch-timing`, and what happened.
Append to this as we go - don't re-test a row that's already here unless something about the
setup changed. Timings are `(front porch, sync width, back porch)` in pixels/lines; clock is the
resulting pixel clock. All at 1080x1920.

Mechanism so far: cutting a back porch to (or near) zero on either axis causes a black screen
(loses lock), regardless of clock. Raising the pixel clock on its own, with sync pulses intact,
has not broken anything up to 204.1 MHz (the old "200 MHz bridge limit" in BRIDGE-REFERENCE.md
was from older testing with different timings and a different failure mode - doubled/black
picture - and doesn't apply to this recipe).

Vertical turns out far more fragile than horizontal: it only tolerates its one proven shape
(3/14/18, or similarly-sized back porch) - trimming its sync pulse, or even just its front porch
from 3 to 1, both corrupted the picture (getting brighter/garbled), same as a too-small back
porch does. Horizontal tolerates sync or front-porch cuts fine, picture-wise, up to 204.1 MHz.

Touch degrades GRADUALLY as the horizontal front porch shrinks approaching 90Hz (89.3 fine, 89.6
some oddness, 89.9 worse, 90 worse still) - not a sharp cliff right at 90. That looked at first
like blanking TIME being the real driver, but two isolating probes at 85Hz (far from 90) - one
with 90Hz's tight blanking at a correspondingly low clock, one with generous blanking pushed to
90Hz's elevated clock level - BOTH came back fine. So neither blanking time nor raw clock
frequency, on their own, causes bad touch. It's specifically the refresh rate value near 90Hz.

91Hz (h fully untouched, same proven-safe v, clock 206.4 MHz) was also bad touch - so this isn't a
single-point notch exactly at 90.0Hz, it's a band that spans at least ~89.6-91Hz. Consistent with a
phase-lock/beat-frequency idea: the touch IC's own scan/report rate is plausibly close to 90Hz: at
89Hz the phase between touch sampling and display refresh drifts fast enough to average out
display noise, near 90-91Hz the drift is slow enough that bad phases persist. 89Hz and 89.3Hz are
the highest clean rates confirmed. Going further above 91Hz means pushing the clock past the
proven-safe 204.1 MHz ceiling into territory with a real (if moderate) documented risk of the
worse "doubled picture, then black, needs full power-up" failure, for shrinking odds of finding a
gap in the band.

## 90 Hz attempts

| H (fp/sync/bp) | V (fp/sync/bp) | htotal | vtotal | clock (MHz) | Result |
|---|---|---|---|---|---|
| 8/16/16  | 3/14/43 | 1120 | 1980 | 199.58 | Bad touch (phantom/repeated detections) - the original known-broken control |
| 8/16/46  | 1/3/6   | 1150 | 1930 | 199.75 | Bad touch |
| 8/16/24  | 3/14/29 | 1128 | 1966 | 199.59 | Bad touch |
| 8/16/30  | 3/14/19 | 1134 | 1956 | 199.63 | Bad touch (least bad of this batch) |
| 8/16/36  | 3/14/9  | 1140 | 1946 | 199.66 | Black screen |
| 8/16/39  | 3/14/3  | 1143 | 1940 | 199.57 | Black screen |
| 48/32/0  | 3/14/18 | 1160 | 1955 | 204.10 | Displays fine, bad touch (h fully untouched, only clock raised vs. the working 89Hz) |
| 48/19/0  | 3/14/18 | 1147 | 1955 | 201.82 | Displays fine, bad touch (same clock as the working 89Hz, h sync trimmed instead) |
| 48/32/0  | 3/10/10 | 1160 | 1943 | 202.85 | Corrupt/black (v sync cut) |
| 35/32/0  | 3/14/18 | 1147 | 1955 | 201.82 | Displays fine, bad touch - h front-porch cut this time, v unchanged from the working 89Hz. Best 90Hz touch result so far (still bad, but least bad) |
| 48/32/0  | 1/14/8  | 1160 | 1943 | 202.85 | Corrupt/black (v front-porch cut, same vtotal/clock as the v-sync-cut row above - so it's not specifically the sync pulse, vertical just doesn't tolerate any change here) |
| 48/26/0  | 3/11/9  | 1154 | 1943 | 201.80 | Corrupt/black (both sync pulses trimmed moderately) |
| 44/32/0  | 3/14/18 | 1156 | 1955 | 89.3 Hz, not 90 - 201.82 | Fine (89.3Hz, listed here for the front-porch gradient, see note below) |
| 40/32/0  | 3/14/18 | 1152 | 1955 | 89.6 Hz, not 90 - 201.79 | Some oddness (89.6Hz) |
| 36/32/0  | 3/14/18 | 1148 | 1955 | 89.9 Hz, not 90 - 201.77 | Worse (89.9Hz) |
| 48/32/0  | 3/14/18 | 1160 | 1955 | 91 Hz, not 90 - 206.37 | Bad touch (91Hz probe - rules out a single-point notch exactly at 90.0Hz; the bad zone spans at least ~89.6-91Hz) |
| 48/32/30 | 3/14/18 | 1190 | 1955 | 209.32 | Corrupt/black (90Hz with a real back porch added, not just floor-trimmed - testing whether MORE blanking at 90Hz itself helps, it didn't; this is the first 90Hz candidate to corrupt rather than just give bad touch, at a higher clock than the clean 91Hz probe) |

Every 90Hz attempt so far has either corrupted the picture (every one that touched vertical
beyond its one proven shape) or displayed fine with bad touch (every one that kept vertical
untouched and only changed horizontal, or just raised the clock) - none have worked. The
horizontal front-porch cut (35/32/0) is the best touch result of any 90Hz attempt so far, but
still clearly worse than 89Hz. The four rows just above are actually 89.3/89.6/89.9/91Hz, not 90 -
kept in this table because 89.3-89.9Hz are the same front-porch-cut recipe stepping towards 90Hz's
value (showing the gradual degradation, see the top-of-file note), and 91Hz is a probe just past
90 that confirms the bad zone isn't a single point.

## Other refresh rates

| Hz | H (fp/sync/bp) | V (fp/sync/bp) | htotal | vtotal | clock (MHz) | Result |
|---|---|---|---|---|---|---|
| 80 | 48/32/80 | 3/14/61 | 1240 | 1998 | 198.20 | Good (the original known-good reference) |
| 81 | 48/32/73 | 3/14/61 | 1233 | 1998 | 199.55 | Good |
| 82 | 48/32/58 | 3/14/61 | 1218 | 1998 | 199.55 | Good |
| 83 | 48/32/43 | 3/14/61 | 1203 | 1998 | 199.50 | Good |
| 84 | 48/32/29 | 3/14/61 | 1189 | 1998 | 199.55 | Good |
| 85 | 48/32/15 | 3/14/61 | 1175 | 1998 | 199.55 | Good |
| 86 | 48/32/1  | 3/14/61 | 1161 | 1998 | 199.49 | Good |
| 87 | 48/32/0  | 3/14/40 | 1160 | 1977 | 199.52 | Good |
| 88 | 48/32/0  | 3/14/18 | 1160 | 1955 | 199.57 | Good |
| 89 | 48/32/0  | 3/14/0  | 1160 | 1937 | 199.98 | Black screen (zero v back porch) |
| 89 | 48/32/0  | 3/14/18 | 1160 | 1955 | 201.83 | Good |
| 89.78 | 48/32/0 | 3/14/1 | 1160 | 1938 | 201.83 | Black screen (v back porch 1, same clock as the working 89Hz - confirms it's the tiny back porch, not the clock) |
| 89 | 48/19/0 | 3/14/18 | 1147 | 1955 | 199.57 | Good - the same h sync cut (32->19) used in a bad 90Hz attempt is fine here, isolating the cause to the 90Hz rate itself, not the sync cut |
| 85 | 35/32/0 | 3/14/18 | 1147 | 1955 | 190.6 | Good (90Hz's tight blanking, but at 85Hz's rate/clock - isolates blanking time from rate, touch is fine) |
| 85 | 116/32/0 | 3/14/18 | 1228 | 1955 | 204.1 | Good (85Hz's own rate but pushed to 90Hz's elevated clock level via a huge front porch - isolates clock frequency from rate, touch is fine) |

Up through 86Hz: keeping both axes' front-porch/sync exactly as 80Hz has them, and only trimming
back porch, tracked clean every time. 87-88Hz needed trimming vertical back porch too (horizontal
already at its floor) - also clean, as long as the back porch stays meaningfully above zero (18
works, 1 and 0 both go black). 89Hz is the highest confirmed-clean rate so far, by two different
routes now (back-porch-only, and with the h sync pulse also trimmed). The two 85Hz probes above
confirm neither short blanking nor a high pixel clock, on their own, causes bad touch - only the
rate itself, near 90-91Hz, does.

## Final conclusion

**Mechanism.** Every variable we could isolate - horizontal/vertical blanking size, which axis it
comes from, and raw pixel clock up to 204.1 MHz (and once, by accident while testing something
else, 209.3 MHz) - was ruled out as the cause of the bad touch. Only the refresh rate VALUE
matters: clean at 89 Hz and 89.3 Hz, degrading gradually from 89.6 Hz, and confirmed bad all the
way through 91 Hz. The two 85 Hz isolation probes (90Hz's tight blanking at a low clock; loose
blanking pushed to 90Hz's clock) both came back clean, which is what finally separated "rate"
from "blanking/clock" as the actual driver.

Follow-up web research (not specific to this hardware, but the closest documented match we could
find) points at a beat/resonance between the display's refresh rate and the touch controller's
own fixed internal scan rate: patent US8836666B2 describes exactly this kind of beat note between
a touch controller's drive/demodulation frequency and a periodic noise source, and a peer-reviewed
paper on a 120Hz AMOLED touch IC gives a model where the coupled noise frequency is proportional
to the display's refresh rate (times horizontal resolution, plus h-sync harmonics) - which is
consistent with the rate itself being what matters, not blanking or clock. No public FocalTech
scan-rate figure exists to confirm the exact resonant frequency, and no other handheld/tablet
forum reports of a refresh-rate-band touch bug turned up (Legion Go, ROG Ally, Odin 2, etc.) -
plausibly because those devices' touch firmware already does the frequency-hopping/sync mitigation
that's the standard fix for this class of problem, which is implemented on the touch controller's
side, not the display's. We don't control FocalTech's firmware here, so there's no equivalent fix
available from this project.

**Decision.** Locked Game Mode's dynamic refresh range to 40-85 Hz (`Gamescope/DeckSight-85hz.lua`,
`firmware/README.md`). 89 Hz and 89.3 Hz tested clean too, but 85 Hz has the most margin from the
confirmed-bad band (≥89.6-91 Hz) and was the rate used as the isolation baseline in the two probes
above, so it's the best-tested of the candidates. 86-88 Hz were also individually confirmed clean
in the "Other refresh rates" table and would be a reasonable middle ground if more headroom is
ever wanted, but weren't stress-tested the way 85 Hz was. Don't raise the Game Mode cap above 85
Hz without re-reading this file; if revisiting this, the open thread is whether FocalTech has an
undocumented command to retune or disable its internal scan-rate lock (nothing found in the
command set so far points at one).

## Panel-side lead: per-rate PWM registers (E29)

**The lead.** AYN's Odin 2 Portal uses the same panel family (ICNA3512, FocalTech FT3519 touch on
the same module) and runs it at 60, 90, 120, 144 and 165 Hz with working touch. At every rate
change its driver re-sends a small set of manufacturer registers
(`rea-work/odin2portal/dsi-panel-icna3512-1080p-dsc-cmd.dtsi`, `timing@3` = 90 Hz):

| Register | AYN 60 Hz | AYN 90 Hz |
|---|---|---|
| group 1 `B3` "Timing Control1" | `00 E0 A0 10 C8 00` | `00 E0 40 10 A8 00` |
| group 7 `B2` "PWM Control 1" | `04 18 08 0C 02 00 C4` | `04 10 08 0C 04 00 C4` |
| group 7 `D3` "PWM HMD WD1 MODE0" | `88 4A 4A 88 4A 4A 00 EB` + 7 x `00` | `55 80 80 55 80 B0 00 9C` + 7 x `00` |
| group 7 `CB` "PWM HMD Control 1" | `01 01 01 01 04 09 2C` | `01 01 01 01 04 06 1C` |

The values scale with the frame: `B2` byte 2 is 24 at 60 Hz and 16 at 90 Hz (24 x 60 = 16 x 90 =
1440 Hz: the emission PWM is held at one frequency), and `D3`'s last byte is about the frame
length in 20-line units (235 x 20 = 4700, the 60 Hz frame of 4696 lines; 156 x 20 = 3120, the
90 Hz frame of 3128 lines). r04's init (and so Fix v3.3's) never writes any of them, so the panel
runs its OTP defaults at every rate, and its emission PWM, the strongest periodic noise source
an on-cell touch sensor sees, scales with the refresh rate. That matches every result above:
only the rate mattered, never the blanking or the pixel clock. (On the DSI side the bridge always
sends its own fixed 1956-line frame, so the panel's line rate scales with the rate too.)

**Not proven.** No public source gives these registers' meaning; the units above are inferred
from AYN's numbers. AYN drives the panel in command mode (with its own 3128-line frame at 90 Hz);
DeckSight runs video mode with 1956 lines, so AYN's values may not mean the same thing here.
Whether this panel answers reads of manufacturer registers is unknown (the E16-E20 page-1 reads
were of user commands).

**E29 (build `0xFD`, "DeckSight E29 panel writes")** = Fix v3.3 plus:

- **writes in every wake**, right after the wake's own `9F 01` + `B4` (still unlocked, before
  video starts): for each entry `9F group` + a DCS long write, then `9F 01` again. What is sent is
  chosen at run time through DPCD `0x3A0` (zone 7, AUX-writable): 0 = nothing (the wake is
  byte-identical to Fix v3.3's), 1-4 = a preset of AYN's exact values, `0xFF` = a host list at
  `0x3A1-0x3BD`. `0x3BE` counts the wakes that sent writes. All of it is 0 at bridge power-up, so
  a system sleep, a Game/Desktop switch or a shutdown always returns to plain Fix v3.3.
- **reads on any group**: the reader's page select comes from DPCD `0x37D` (0 = `9F 00`, as
  before), so the panel's current group 1/7 values can be read.

| Preset | Sends |
|---|---|
| `odin-90` | everything AYN sends for 90 Hz (the table's right column) |
| `odin-60` | the same registers with AYN's 60 Hz values |
| `odin-90-pwm` | group 7 only (`B2`, `D3`, `CB`), 90 Hz values |
| `odin-90-timing` | group 1 `B3` only, 90 Hz value |

Emulator: every Fix v3.2/v3.3 reader and wake test passes on E29, plus new ones for the write
packets, list bounds, read group and power-up (`tests/test_ocm_patch.py` `PanelWrites`). Without
`--panel-writes` the builder still produces Fix v3.3 byte for byte.

**Panel register state.** The writes go to the panel's volatile registers (no OTP command is
ever sent). They stay set while the panel keeps power, including after `select off` (which only
stops re-sending them). A full shutdown (`sudo systemctl poweroff`, wait 10 s) brings back the
OTP defaults.

**First read (2026-12-13): manufacturer reads work, and the panel's PWM defaults are AYN's 60 Hz
values** (`D3` and `CB` byte for byte; `B2`'s first 4 bytes). So at every DeckSight rate the
panel runs a PWM set tuned for a 60 Hz, 4700-line frame. `B3` reads AYN's 60 Hz value too. `odin-60` is therefore a near-null control
(for both groups); `odin-90` is the real test. Note: `kscreen-doctor --dpms off; sleep 3; kscreen-doctor
--dpms on` triggers the wake in Desktop Mode (it has no refresh-rate choice); wait a few seconds
before `results`.

### Test plan

All in Desktop Mode, with the charger in.

1. Flash E29, then shut down fully and power on:
   `sudo python3 firmware/tools/decksight.py write ~/decksight-bridge/ocm-v1.06.FD-panel-writes.bin`
   `status` should show "DeckSight E29 panel writes (build 0xfd)".
2. Read the defaults (one request at a time, with a refresh-rate change in between):
   `sudo python3 firmware/tools/decksight.py panel-read request --preset pwm`, change the refresh
   rate once, then `panel-read results`. Then the same with `--preset timing`.
3. Baseline: `sudo python3 firmware/tools/decksight.py test touch-timing`. The 90 Hz candidate
   should still give bad touch, since nothing is selected yet.
4. `sudo python3 firmware/tools/decksight.py panel-write select odin-90`, change the refresh rate
   once, check that `panel-write status` counts a wake, and look at the picture (flicker,
   brightness, colour, banding). Then run `test touch-timing` again.
5. If 4 changed the touch: shut down fully, then try `odin-90-pwm` and `odin-90-timing` separately
   to find which register does it. If 4 changed nothing: shut down fully, then try `odin-60`.
6. If the picture goes wrong at any point: `sudo systemctl poweroff`, wait 10 s, power on.

| Firmware / preset | Default reads (`pwm`, `timing`) | Picture | 80 Hz touch | 89 Hz touch | 90 Hz touch |
|---|---|---|---|---|---|
| E29, off | `pwm` (2026-12-13): `D3`, `CB` = AYN 60 Hz exactly; `B2` `04 18 08 0C` + `04 18 08` (first word = AYN 60 Hz; the rest repeats it, probably only 4 bytes answered). `timing`: `B3` `00 E0 A0 10` + `00 E0` (first word = AYN 60 Hz; 90 Hz has `40` for `A0`), `B4` `10 00 00 03 10` = r04's own write (validates the reads) | | | | |
| E29, `odin-90` | read back after: `B2` `04 10 08 0C`, `D3`/`CB` = AYN 90 Hz exactly: the panel took them | fine, no visible change | | | **same bad touch as without** |

**Result (2026-12-13): ruled out.** The panel took AYN's 90 Hz values (read back exactly) and the
picture stayed fine, but 90 Hz touch was unchanged. So the panel's PWM rate (cut by a third at
90 Hz here) and its `B3` timing value aren't the cause. What E29 did establish: manufacturer
reads and writes both work on this panel, from the bridge, at run time.

**Next check: is the touch chip locked to the display?** `test touch-timing` now prints the touch
chip's report rate in each window (hold a finger down for a few seconds). If it follows the
refresh rate (about 80/s at 80 Hz, 89/s at 89 Hz), the chip times its scans from the panel's
frame signal, and a fixed-length scan that no longer fits an ~11.2 ms frame would explain the
gradual onset at ~89.6 Hz. The next experiment would then be the panel's TE output (`34` TE off,
`44` TE scanline), both documented user commands that the next wake resets. If the rate is the
same at every refresh rate, the chip runs on its own clock and the beat explanation stands.


**Result (2026-12-13): the touch chip runs on its own clock.** Report rate with a finger held:
124.7/s (median gap 8.02 ms) at 80, 89 and 90 Hz alike, with a tight spread. It isn't locked
to the display, so TE isn't the route. What's left can't be fixed by re-syncing from the display
side; the fix belongs in the touch chip's noise handling (its own firmware). Ruled out from the
bridge so far: panel PWM/timing registers (E29), TE, blanking, pixel clock. The panel's line rate
isn't it either: at the bridge's fixed DSI line time it follows the pixel clock, and 89 Hz vs 90 Hz
at the same 201.8 MHz differ. Long shot left: DSI burst mode (changes the panel's data cadence).
Practical option: 86-89.3 Hz all tested touch-clean, so a Game Mode cap of 88 Hz keeps a margin
below the ~89.6 Hz onset.

**Burst mode checked (2026-12-13): not workable at 90 Hz as the bridge does it.** Burst runs on
this panel (EC takeover 2026-11-28, build DD 2026-11-29: picture fine), but only at 40-80 Hz, and
it didn't help the colour fault it was tried for. The bridge's burst set-up stretches the DSI line
1.2x, to 1117 byte clocks, sized from the r04 table's 1241-px line. With the lanes at 1.23x the
pixel data (0.9225 byte clocks per pixel), that needs an input line of at least 1211 px: 98% of
the 80 Hz line (1240 px), but 103-106% of the 85-90 Hz lines (1175-1147 px), so the DSI line
outruns the input above ~82 Hz. A 1211-px line at 90 Hz with the only working vertical (1955)
needs 213 MHz, past the bridge's 209-210 MHz picture limit. Patching the stretch out would
leave burst different from today only in where the lanes rest during each line, a low-odds
change for a noise problem whose source hasn't been found.

## Round 2 (2026-12-13): touch-chip noise mode and the panel's own settings

From three research passes: the panel's driver chip has no firmware to dump or reflash (only
OTP-loaded registers, all readable), and the touch chip's noise handling lives in its own
firmware, which only the module vendor can rebuild. What we can try without flashing:

- **Touch chip** (`decksight.py touch-chip`): FocalTech's HID vendor channel (report 6, protocol
  from fwupd's focal-touch plugin). `read` reads chip ID, firmware version and mode registers;
  `noise-mode on` sets `0x8B` (FocalTech's charger/noise mode: stronger filtering, usually
  frequency hopping), volatile.
- **Panel** (`decksight.py panel-write try NAME`, E29's host list, no reflash), one value each,
  all from vendor sources:
  - `hf3`: `48 33`, from Chipone's video-mode bench script. The panel holds four per-mode register
    sets (group 7: normal `B2`/`CB`/`D3`, HF1 `B3`/`CC`/`D5`, HF2 `B4`/`CD`/`D7`, HF3
    `B5`/`CE`/`D9`). Their frame-length fields match the vendor's video timings (`CE` `07 A4` =
    1956 in HF3; `CB` `09 2C` = 2348, half the 60 Hz frame of 4696). Normal mode, which DeckSight
    uses, is set up for 4696 lines; HF3 is set up for 1956, the frame our bridge actually sends.
  - `osc-126` / `osc-ayn`: group F `CE 22` (Chipone, Linux) or `CE 52` (AYN). r04 sends neither.
  - `src-keep`: group 2 `D6` "KEEP LAST DATA", the commented alternative in Chipone's script.
  - `vgl-7v9`: group 2 `B8`, AYN's pvgl-7v9 command.
  - `gpo-tp`: group 2 `EF 00 9F 85 86 88`, the OTP script's GPO map (TE, TP_VSYNC, TP_HSYNC outputs); added after the `sync` dump read `EF` as all zeros.
- **Read-only dump first:** `panel-read request --preset modes|wd|sync|power|osc`.

| Test | Result |
|---|---|
| `touch-chip read` | answers on report 6 (output/input): chip ID `0x5452` (in fwupd's focal-touch quirks, upgrade ID `0x545E`, flash protect), firmware `0x12`/`0x01`, vendor `0x44`, work mode 0, report rate `0x0C`, noise mode 0, ESD 0, glove 0 |
| `touch-chip noise-mode on`, 90 Hz | set (`0x8B` 0 -> 1, read back), **90 Hz touch still poor** |
| dumps (`modes`, `wd`, `sync`, `power`, `osc`) | `modes`: `CC` `01 01 01 01 04 03 D2`, `CD` and `CE` `01 01 01 01 04 07 A4` = Chipone OTP exactly (HF1/HF2/HF3 sets all made for 1956-line frames). `CB` read first came back `01 01 01 01` + repeat: **the first read of every run repeats its first 4 bytes** (also `B2`, `B3` earlier); presets now read `0A` first to absorb it. `wd`: `D5` (HF1) `33 72 72 33 72 72 00 C4`, `D9` (HF3) `66 E4 E4 66 E4 E4 00 C4` = Chipone OTP exactly; the throwaway `0A` read `08` (asleep, as expected for a read during the wake). `sync` (group 2): `D6` `10 00 2A 1F 00 10`, `DD` `01 05 05 05 05 05`, `DE` `00 0D 0D 0D 0D 01` = OTP; **`EF` (GPO map) `00 00 00 00 00`, OTP/bench `00 9F 85 86 88`**: every GPO output is off, including GPO3/GPO4 = TP_VSYNC/TP_HSYNC, the panel's sync outputs for a touch chip. Fits the touch chip free-running at 124.7/s. New experiment `gpo-tp` writes the OTP value. `power` (group 2): `B7` `00 40 3F 10 10 15 00 06 06 05 06 06 05 06 06 05`, `B8` `00 00 00 72 29 x5` = OTP exactly (VGL -7.1 V per the bench note). `osc` (group F): **`CE` `00`, OTP script `22`** (126 MHz both oscillators): the second register that differs from the OTP script; `osc-126` writes the OTP value |
| `gpo-tp`, 90 Hz touch / report rate | 90 Hz touch same as before; report rate unchanged (124.8 / 124.8 / 124.7/s at 80 / 89 / 90 Hz). Sent (status: 28 wakes with writes), but `EF` still reads `00 00 00 00 00` on the next wake, while the same read's `D6`/`DD`/`DE` are right. So either `EF` ignores the write or it reads back as zeros (then group F `CE` = `00` may be the same). Either way the touch chip did not change: **ruled out in practice** |
| `hf3`, picture / 90 Hz touch | with `osc-126` (`try osc-126 hf3`): picture normal, 90 Hz touch the same as `osc-126` alone, maybe a little worse: **no gain** |
| `osc-126`, 90 Hz touch | **90 Hz touch "much better"** (user, first try, 2026-12-13); report rate still 124.7/s, so the touch chip's timing did not change: the panel's noise did. Repeated against a same-boot baseline: again **much better, not perfect** (some misreads left) |
| `src-keep`, 90 Hz touch | |
| `vgl-7v9`, 90 Hz touch | |

## E30 (0xFE): the oscillator fix built in

`osc-126` helped twice (much better at 90 Hz, some misreads left), so E30 makes it permanent:
E29 plus `9F 0F, CE 22, 9F 01` in every wake and start-up, at E29's place (after the wake's `B4`
write, before video mode), before E29's selected writes, so a test list can still change it.
Built with E29's options plus `--panel-osc`, `--version-build 0xFE`, `--name "DeckSight E30 panel
osc"` -> `~/decksight-bridge/ocm-v1.06.FE-panel-osc.bin` (SHA-256 `9997b80e...cc8d`). The same
command without `--panel-osc` rebuilds E29 byte for byte. Emulator: E29's tests plus `PanelOsc`.

| Test | Result |
|---|---|
| E30, 90 Hz touch with nothing selected (`panel-write select off`) | |
| `osc-ayn` (`CE 52`, on E29), 90 Hz touch | similar to `osc-126`. Both values share the low nibble `2` (Chipone: `CE 22` = "OSC2 126M, OSC1 126M", so likely one nibble per oscillator): OSC1 is probably what matters. E30 keeps Chipone's `22` |
| E30, refresh changes / sleep / Game Mode switches (no regressions) | |

## Round 3 (2026-12-13): the touch chip's scan rate

The panel-side changes (`osc-126`/`osc-ayn`) only made 90 Hz a little better, so E30 stays a test
build. Every result so far says only the refresh rate matters (90 Hz with 1930-1980 lines all
bad, 89 Hz with 1955 clean; clock, blanking, PWM ruled out). The touch chip scans on its own clock
(124.7/s), so the suspect is the interaction between its scan rate and the frame rate: near 90 Hz
the frame's noise may land on the scans in a slow pattern that the chip's filtering can't average
out. Test: change the scan rate (`touch-chip report-rate`, register `0x88`, FocalTech's
`FTS_REG_POINT_RATE`, 10/s units, this chip `0x0C`). If the bad band moves or goes away, that is
the mechanism, and the fix is one touch-chip setting, not bridge firmware. Volatile (power-off
resets it; `report-rate 0x0C` restores it). Run after a full shutdown, so the panel has its
defaults (no `osc-126`).

| Test | Report rate measured | 80 / 89 / 90 Hz touch |
|---|---|---|
| `report-rate 0x0A` (about 100/s) | 124.7/s: register took the value (`0x0c -> 0x0a`) but the scan rate didn't move | same as default; 90 Hz poor |
| `report-rate 0x0E` (about 140/s) | 124.7/s: same, the firmware ignores `0x88` | same as default; 90 Hz poor |

This module's firmware stores `0x88` but scans at a fixed 124.7/s regardless, so the scan rate can't be moved from the host and the scan-vs-frame idea can't be tested this way.

## Round 4 (2026-12-13): which oscillator

The oscillator is the only setting that has moved 90 Hz touch, so it gets a closer look. Chipone's
datasheet (ICNA3512 Preliminary V0.00, in the csvke repo) names two internal oscillators, OSC1
("OSC128") and OSC2 ("OSC155"), and documents user command `80h` OSCCALIB (bits 1:0 = calibration
enables for OSC2/OSC1, bits 6:4 = target selection; default `00`). Group F `CE` (manufacturer,
not in the datasheet) looks like one digit per oscillator: Chipone `22` = "OSC2 126M, OSC1 126M",
AYN `52`. Every Chipone script, including the finished-module ones run after OTP, sends `9F 0F,
CE 22`, so `CE` is probably not stored in OTP and the host is expected to send it (r04 never does).

| Test | Result |
|---|---|
| `CE` read-back after `osc-126` (is it readable?) | **reads `22`**: the write lands and `CE` is readable, so the panel's `00` before was real (the oscillators ran at their unset default) |
| `osc1-126` (`CE 02`), 90 Hz touch | still misreads (user); report rate 124.9/124.9/124.8/s (every other run 124.7) |
| `osc2-126` (`CE 20`), 90 Hz touch | still misreads, much the same (user) |
| `osc2-ayn` (`CE 50`), 90 Hz touch | |
| `osc-cal` (`80 03`), 90 Hz touch | |

**Measuring instead of feeling (2026-12-13).** The oscillator changes are small, and by feel
`osc-126`, `osc1-126` and `osc2-126` can't be told apart. `test touch-timing` now prints a
`noise:` line per window, from the raw reports: jitter (each point's distance from the midpoint
of its neighbours, ~0 for smooth moves), spikes (runs of jitter over 15 px, one per misread),
flickers (contacts under 80 ms) and reports with 2+ contacts. Protocol: in every window, slide
one finger slowly in circles for the whole 20 s, without tapping the buttons.

| Run (one boot, in order) | 80 Hz noise | 89 Hz noise | 90 Hz noise |
|---|---|---|---|
| baseline (after a full shutdown, nothing selected) | 0 spikes; jitter 0.5 / 95% 1.1 px | 1 spike (0.4/1000); 0.7 / 2.1 px | **106 spikes (44.9/1000); 3.0 / 27.6 px** |
| `osc-126` | 0 spikes; 0.5 / 1.1 px | 1 spike (0.4/1000); 0.7 / 2.0 px | **37 spikes (15.1/1000); 2.5 / 10.8 px** |
| `osc1-126` (`CE 02`) | 0 spikes; 0.7 / 1.5 px | 1 (0.4/1000); 1.0 / 2.2 px | **44 spikes (18.0/1000); 2.7 / 11.0 px** |
| `osc2-126` (`CE 20`) | 0 spikes; 0.7 / 1.6 px | 1 (0.4/1000); 1.0 / 2.5 px | **146 spikes (67.3/1000); 3.8 / 47.1 px: worse than baseline** |

First numbers: the 90 Hz fault is position noise (spikes and wide jitter on one held contact), not phantom contacts or flickers (0 of each). `osc-126` cuts the 90 Hz spikes about 3x (44.9 -> 15.1 per 1000) and the 95% jitter from 27.6 to 10.8 px, but 90 Hz is still far from 89 Hz (0.4 per 1000).

**OSC1 is the lever (2026-12-13).** OSC1 at digit 2 alone (`CE 02`) gives nearly all of `CE 22`'s gain (18.0 vs 15.1 per 1000, baseline 44.9). OSC2 at digit 2 alone makes 90 Hz worse (67.3). So the touch noise follows the panel's oscillators, with OSC1 moving it the right way and OSC2 (lowered) the wrong way. 80/89 Hz unchanged throughout.

| Run (same boot, continued) | 80 Hz | 89 Hz | 90 Hz |
|---|---|---|---|
| `osc2-ayn` (`CE 50`) | 0 spikes; 0.7 / 1.4 px | 1 (0.4/1000); 1.0 / 2.2 px | **160 spikes (73.7/1000); 4.0 / 47.0 px: worse** |
| `osc-ayn` (`CE 52`) | 0 spikes; 0.7 / 1.5 px | 1 (0.4/1000); 1.0 / 2.1 px | **56 spikes (23.6/1000); 2.5 / 14.0 px** |

90 Hz spikes per 1000 by `CE`: `00` 44.9, `02` 18.0, `22` 15.1, `52` 23.6, `20` 67.3, `50` 73.7. OSC1 = 2
helps in every combination; OSC2 changed alone (2 or 5) makes it worse, but with OSC1 = 2 the
difference between OSC2 0, 2 and 5 is small (15-24, run-to-run spread not yet measured).

**Documented CE values (search 2026-12-13): only `22` and `52`.** Chipone's scripts (bench, OTP, both
finished-module scripts, the RK3288 dts), AYN's Linux driver (`panel-chipone-icna35xx.c`, also used
for the Ayaneo Pocket DS top panel) and the upstream ICNA35xx patches all send `9F 0F, CE 22`; only
AYN's Android dtsi sends `52`. The ICNA3520 init sends no `CE`. The datasheet only names the
oscillators (OSC1 "OSC128", OSC2 "OSC155") and the `80h` calibration command; `CE` itself is
undocumented. So the sweep below goes beyond every vendor value (user's OK, 2026-12-13), with
`panel-write osc CE` (one value, volatile; a full shutdown restores `00`).

| CE (OSC2, OSC1) | 80 Hz | 89 Hz | 90 Hz spikes per 1000 / 95% jitter |
|---|---|---|---|
| `22` (repeat, for run-to-run spread) | 0 | 0.4 | 29.7 / 18.9 px (first run 15.1 / 10.8: spread roughly 2x) |
| `21` | 0.4 | 0.4 | **82.8 / 50.8 px: worst yet** |
| `23` | 0.8 | 0.4 | **8.8 / 9.9 px** |
| `24` | 0 | 0.4 | **4.9 / 8.1 px: best yet** (user: huge improvement) |

**OSC1 digit is a clear dial (2026-12-13).** 90 Hz spikes per 1000 with OSC2 = 2: OSC1 1 -> 82.8, 2 -> 15-30,
3 -> 8.8, 4 -> 4.9. Higher OSC1 digit = less noise, steadily. (OSC1 0, the panel's unset default, gave
44.9 with OSC2 0: `0` may mean "untrimmed", not the bottom step.) 80/89 Hz unchanged. Next: 25-28.

| CE | 80 Hz | 89 Hz | 90 Hz spikes per 1000 / 95% jitter |
|---|---|---|---|
| `25` | 0 | 0.4 | 6.1 / 9.2 px |
| `26` | 0 | 0.4 | **2.8 / 8.0 px: best** |
| `27` | 0 | 0.4 | 5.7 / 8.6 px |
| `28` | 0 | 0.4 | **104.2 / 69.5 px: cliff, worst of all** |

OSC1 digit, 90 Hz spikes per 1000 (OSC2 = 2): 1: 82.8, 2: 15-30, 3: 8.8, 4: 4.9, 5: 6.1, **6: 2.8**, 7: 5.7,
**8: 104.2**. A plateau at 4-7 (3-6 per 1000, within the run-to-run spread of each other), then a cliff at
8. Digit 8 may be the sign bit of a signed 4-bit trim (8 = the lowest setting), which would also explain
why 1 is bad. Every value: picture fine, 80/89 Hz unchanged. Best so far `26`, still about 7x noisier
than 89 Hz (0.4). Next: repeat `26`, then OSC2 with OSC1 = 6 (`06`, `56`).

| CE | 80 Hz | 89 Hz | 90 Hz spikes per 1000 / 95% jitter |
|---|---|---|---|
| `26` (repeat) | 0 | 0.4 | 4.8 / 7.9 px (first run 2.8) |
| `06` | 0 | 0.4 | **0.8 / 6.7 px: at 89 Hz's level (0.4-0.8)** |
| `56` | 0 | 0.8 | 4.0 / 7.8 px |

**`CE 06` brings 90 Hz spikes down to 89 Hz's level** (0.8 per 1000, 2 spikes in 20 s; 89 Hz runs give
1 spike, 0.4-0.8). OSC2 is best left at its default `0`, as the OSC2-only tests already suggested; OSC1 at
6 does the work. Median jitter at 90 Hz is still a little higher (2.5 px vs 1.1 px at 89 Hz). Next: repeat
`06`, and `05` / `07` either side.

| CE | 80 Hz | 89 Hz | 90 Hz spikes per 1000 / 95% jitter |
|---|---|---|---|
| `06` (repeat) | 0 | 0.4 | 2.8 / 6.7 px |
| `05` | 0 | 0.8 | 2.0 / 7.2 px |
| `07` | 0 | 0.8 | 2.0 / 6.8 px |

**Plateau confirmed: `05`-`07` give 0.8-2.8 spikes per 1000 at 90 Hz** (default `00`: 44.9; 89 Hz: 0.4-0.8),
about 20x quieter than the default. `06` is the middle of it, clear of the bad low digits and the cliff at
`08`, so it is the value to build.

## E31 (0xFE): `CE 06` in every wake

E30 (`CE 22`) was never flashed; E31 replaces it on the same build number. Builder: `--panel-osc CE` now
takes the value (`--panel-osc 22` still rebuilds E30 byte for byte, and E29 is unchanged). Built with E29's
options plus `--panel-osc 06`, `--version-build 0xFE`, `--name "DeckSight E31 osc trim 06"` ->
`~/decksight-bridge/ocm-v1.06.FE-osc-trim-06.bin` (SHA-256 `b464c549...d544`). E29's `panel-write` still
works on it (a `panel-write osc` value is sent after E31's own `CE 06`, so it overrides it until a full
shutdown).

| Test | Result |
|---|---|
| `status` shows "DeckSight E31 osc trim 06 (build 0xfe)"; `panel-read --preset osc` reads `06` | **yes** (flashed 2026-12-13, after a full shutdown; nothing selected; AUX and bridge agree) |
| `test touch-timing` with nothing selected: 90 Hz noise | `--touch-set blanking90`: A 3.4, B 5.7, C 3.2 per 1000 (95% jitter 8.1-9.0 px): same as with `panel-write osc 06` on E29 |
| Daily use at 90 Hz in Game Mode (DeckSight-90hz.lua): touch, sleep/wake, Game/Desktop switches | |

## Blanking with the oscillator trim (2026-12-13)

The old blanking sweeps were judged by feel with the oscillator noise on top. With `CE 06` the remaining
noise is ~20x lower and measurable, so blanking gets a second look: `test touch-timing --touch-set
blanking90`, 80 Hz control plus five 90 Hz shapes that all showed a normal picture before (none above
204.1 MHz). Run on E29 with `panel-write osc 06` (or on E31 with nothing selected).

| 90 Hz shape | H / V | clock | spikes per 1000 / 95% jitter |
|---|---|---|---|
| A reference | 48/19/0, 3/14/18 (1147 x 1955) | 201.8 | 2.8 / 6.3 px |
| B | 35/32/0, 3/14/18 (1147 x 1955) | 201.8 | 3.2 / 6.5 px |
| C | 48/32/0, 3/14/18 (1160 x 1955) | 204.1 | 1.6 / 6.6 px |
| D | 8/16/16, 3/14/43 (1120 x 1980) | 199.6 | **71.5 / 32.5 px** |
| E | 8/16/24, 3/14/29 (1128 x 1966) | 199.6 | **77.3 / 45.8 px** |

Result: the three 1955-line shapes (A, B, C) are the same within run-to-run spread (1.6-3.2), so the
horizontal blanking and the clock (201.8-204.1 MHz) don't matter. Both longer-frame shapes (D, E: more
lines, short horizontal) are ~25x worse, back to the untrimmed level: with the trim, the panel's line
count/line rate (or the short horizontal) matters. Shorter frames than 1955 lines aren't an option
(every one tried went black). **No gain from blanking; keep A** (the current 90 Hz timing, lowest clock).

Re-run of A-C only (same boot, `CE 06`): A 6.8 / 7.5 px, B 11.0 / 8.1 px, C 5.5 / 7.6 px. Every shape
about 2x higher than the first run, same order both times (C <= A < B). Averages over the two runs:
A 4.8, B 7.1, C 3.6 per 1000: B slightly worse, A and C within the spread of each other. Whole runs
drifting 2x (here and the two `22`/`26`/`06` repeats) suggests something slow moves the noise, possibly
temperature (an oscillator trim tuned cold may sit differently warm): daily use will show it.

**Release (2026-12-13): E31 became Fix v3.5**, the reference build: E31's exact options with the name
"DeckSight Fix v3.5" (build 0xFE, SHA-256 `7db815fb...1a48`, `firmware/decksight-fix-v3.5.bin`; it
differs from E31 only in the 18 bytes of the name and CRC). `decksight.py install` flashes it and
installs `DeckSight-90hz.lua`; `install.sh` asks for 40-80, 40-85 or 40-90 Hz.

## Fix v3.5's low-brightness regression (2026-12-14)

Reported in daily use: below about 16% brightness the picture turns green instead of getting darker
(greys tinted, blacks lifted, banding on dark gradients), in Desktop and Game Mode. Full-screen video
hid it best. Checked with the new `test picture` (grey and colour ramps at a fixed brightness, each
setting sent live through `panel-write`'s host list, shuffled and unnamed, A good / X bad):

| Checked | Result |
|---|---|
| KDE colour profile source (was EDID after the HDR tests) | set back to sRGB: fixed a desktop-only tint, not this |
| GPU / bridge link | 8 bpc RGB, HBR2 x 2, as before |
| Driver brightness (sysfs -> DPCD 0x320) | linear as expected (5% = 25.75 nits ... 50% = 248.5) |
| `53h` WRCTRL: 61 (ours), 65 (DC), 21 / 20 / 24 (HBM area / off), 69 (r04, dimming), E0 (AYN and csvke drivers) | all green |
| Full shutdown (any volatile panel writes from the experiments) | still green |
| Bridge tables Fix v3.3 vs v3.5 (both rebuilt byte-for-byte) | differ only by `9F 0F, CE 06, 9F 01` and the (empty) host-list record |
| **Flashing Fix v3.3** | **fixed** |
| `CE` live, 10% brightness | `00` good 3/3; `01` good 1, unsure 1; `02` `03` `05` `06` `07` `22` `24` `26` bad every time |
| `vgl-7v9` with `CE 06` (VGL -7.9 V: leakage theory) | still green |
| `vgl-7v9` with `CE 00`, 90 Hz touch | 139 spikes per 1000 (worse than `00` alone, 44.9) |
| `CE 01`, 90 Hz touch | poor (by feel; the numbers weren't saved: `touch-timing` now saves them) |

Why the trim does both (best guess from the datasheet, not measured): the internal oscillator clocks
the DDIC's step-up circuits (VGL1, VINIT, VOUT2/VOUT4) as well as its timing. Retrimming it shifts
their switching, which moves the electrical noise away from the touch chip's band at 90 Hz, and moves
the voltages that matter most at the lowest grey levels, where each pixel's current is tiny.

Left untested (long shots, no lead): `src-keep`, `osc-cal`. Outcome: Fix v3.3 is the reference build
again, `decksight.py install` flashes it with `DeckSight-85hz.lua`, and `install.sh` offers 40-80 or
40-85 Hz only.

## The cause: the panel's line rate (2026-12-17)

The touch chip's datasheet (FT3519T) gives its drive clock as 50-400 kHz, typically 150 kHz. The
panel draws lines at refresh rate x lines per frame. With our ~1955-line frame, the bad band
(89.6-91 Hz) is a line rate of 175-178 kHz, and clean 89.3 Hz is 174.6 kHz. Every earlier probe
away from 90 Hz kept ~1955 lines (166 kHz at 85 Hz), so a 176 kHz line rate at another refresh rate
had never been tried. `test touch-timing --touch-set linerate`, E34 (`CE 00`), slow circles:

| Timing | H | V | Lines | Line rate | Clock | Spikes per 1000 | 95% jitter |
|---|---|---|---|---|---|---|---|
| 85 Hz, Game Mode's shape | 48/32/15 | 3/14/19 | 1956 | 166 kHz | 195.4 MHz | 0.4 | 2.5 px |
| 85 Hz, short h | 8/16/16 | 3/14/19 | 1956 | 166 kHz | 186.2 MHz | 0.4 | 2.2 px |
| **85 Hz** | 8/16/16 | 3/14/133 | 2070 | **176 kHz** | 197.1 MHz | **157.7** | 126 px |
| **80 Hz** | 8/16/16 | 3/14/262 | 2199 | **176 kHz** | 197.0 MHz | **145.8** | 109 px |

**Confirmed: the line rate breaks touch, not the refresh rate.** The touch report rate stayed at
124.4/s throughout (the chip never syncs to the display); it picks up the panel's line switching
when that is near its own drive frequency. This also explains the earlier results: more lines at
90 Hz made touch worse (1966 lines = 176.9 kHz, 1980 = 178.2 kHz), and the oscillator trim (`CE`)
only lowered the amplitude of the same noise.

What it means for 90 Hz: 90 Hz can't go below 176 kHz (fewer than ~1955 lines is black, the
panel's PWM frame), and going above the band is capped by the bridge: line rate = pixel clock /
htotal, and with the shortest proven htotal (1120) 200 MHz gives at most 178.6 kHz (204.1 MHz:
182 kHz), still inside or at the edge of the band. The remaining routes are on the touch side
(its drive frequency, or the panel's sync into its GPIO3 "TE input for display SYNC"; the panel's
GPO map `EF` reads zero and the `gpo-tp` write didn't stick). Rule for any timing: keep the line
rate well below ~174 kHz (or check its 2x harmonic: 45 Hz x 1956 lines = 88 kHz is half of 176).

Harmonic check, `--touch-set harmonic` (Game Mode's 48/32/80, 3/14/19, 1956 lines), same day:

| Rate | Line rate | Spikes per 1000 | Jitter median / 95% |
|---|---|---|---|
| 40 Hz | 78 kHz | 0.4 | 1.1 / 3.0 px |
| 45 Hz | 88 kHz (half of 176) | 0.4 | 2.2 / 6.3 px |
| 50 Hz | 98 kHz | 0.4 | 1.1 / 3.2 px |

At 45 Hz the 2x harmonic is just visible (jitter doubled) but there are no spikes: not a problem in
use. 40-85 Hz in Game Mode is safe.
