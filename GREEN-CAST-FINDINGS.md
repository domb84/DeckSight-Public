# DeckSight Green Cast / Corruption — Findings Summary

Consolidated findings from manual reproduction testing of the intermittent
colour cast / corruption issue on the DeckSight OLED display.

## Manual reproduction results

Triggers tried, with success rates:

| Trigger | Result |
|---|---|
| DPMS off/on | 0/30 — never reproduced it |
| Real suspend → resume | 3/20 (pink/yellow cast — blue channel missing) |
| Rapid refresh-rate changes via custom DRM modesets (40–80 Hz, colour-bar test pattern) | Fastest, most reliable repro — multiple casts and static per 40-cycle run |

Key behavioural findings:

- **The bad state is sticky/latched, not transient.** Once triggered, it
  persists through further modesets and DPMS cycles. In one 40-modeset run:
  only 1 of 4 modesets from a good picture broke it, and only 1 of 35
  modesets from a bad picture cleared it. It can also **escalate** — one run
  went from colour cast to full static, which then itself stuck.
- **Only a real suspend→resume reliably clears it.** DPMS and KWin's own
  60 Hz modeset do not.
- **The corruption is moving noise with a dropped colour channel**, not a
  frozen frame — confirmed directly by visual observation.

## Relationship to the MIPI bridge, and why the fault sits downstream of it

Signal path: **APU → eDP link → ANX bridge (eDP-in / MIPI-DSI-out) → OLED panel.**

Everything on the *upstream* side of the bridge — the eDP link itself and the
GPU's output — checked out identically healthy in every sample taken, good
state or bad:

- **eDP link (DPCD):** 2 lanes × 2.7 Gbps, trained, locked, aligned, zero
  symbol errors — in every single capture, regardless of what the panel was
  showing.
- **amdgpu's output:** 8 bpc, sRGB colourspace, consistent link settings —
  again identical in good and bad states.
- **eDP debugfs status** (PHY settings, PSR/Replay state, DSC, backlight):
  nothing abnormal while the panel was visibly in a static+yellow-cast state.
- The one real bandwidth-related finding — amdgpu silently dropping to 6-bit
  colour at ≥75 Hz because the 2×2.7 Gbps link can't carry 8-bit at that
  pixel clock — is a separate, well-understood phenomenon, not the cast
  itself (the cast also happens at low refresh rates with plenty of
  bandwidth margin).
- **DRM CRC capture** (the standard kernel mechanism for verifying GPU
  output integrity) was attempted but came back **inconclusive**: zero CRC
  records across every available source, despite visibly observing moving
  noise on the panel at the time. That contradiction was never resolved —
  either this hardware/pipeline configuration doesn't support CRC capture,
  or there's a limitation in how the debugfs interface was being read.
  Abandoned as a dead end rather than a finding either way.

**Conclusion:** since nothing upstream of the bridge ever shows a fault, the
problem has to be **inside the bridge's internal state/reformatting logic,
on its MIPI-DSI output, or in the panel's own handling of that DSI stream**
— i.e., downstream of (or within) the bridge, not in the eDP link feeding it.

One concrete, logged anomaly that fits this picture: **after a real
suspend/resume, the bridge's advertised DPCD capability jumps to 4 lanes /
5.4 Gbps (its own hardware power-on defaults) instead of the 2×2.7 Gbps r04
programs at boot** — meaning resume takes a different init path than cold
boot and doesn't fully reapply the boot-time bridge configuration. (The
*active* trained link stayed at 2×2.7G in every sample regardless, so this
is a capability-announcement mismatch, not proof the active link itself
misbehaves — but it's the strongest concrete lead for *why* resume-type
events are where the fault surfaces.)

## Direct mailbox experiment (2026-10-01)

Bounded direct reads through the EC mailbox are now confirmed. During a live
colour fault the bridge reported a stable MIPI TX, idle command FIFO, zero in
both 32-bit DSI error latches, RGB888 pixel coding, and a 1080-pixel DSI video
packet.

The colour bars refined the visual symptom: it is a deterministic cyclic
cross-feed rather than a dropped component. Red becomes yellow, green becomes
cyan, blue becomes magenta, while white and grey remain neutral.

One active attempt to request panel DCS status changed the scan mapping while
leaving the colour cross-feed unchanged: the image top appeared at the bottom
and the remaining image shifted upward. This proves that the DSI command-path
experiment touched a live scan/position state but not the colour-fault state.
The native `CMD_MODE_CFG` was subsequently read as `0x010f7f00`, exactly the
value used by the experiment, ruling out replacement of that register as the
cause. The remaining possibilities are the queued DCS/BTA transaction itself,
its missing response handling, or panel-specific command interpretation.

Static analysis of the production brightness controller confirms the basic
mailbox write format. It writes a three-byte brightness payload to `0xC0:0x70`
and then the little-endian DCS-long-write header `0x00000339` to `0xC0:0x6C`.
The diagnostic utility retains an explicit `--panel-dcs-read` experiment, but
it is known to alter panel scan state and must not be used as a diagnostic or
recovery action. Future command writes require a verified ANX command-mode/BTA
sequence; read-only register snapshots remain appropriate.

The signed r04 image was unpacked with `uninsyde` and the official UEFIExtract
NE A75. This recovered byte-identical copies of the `ANX7580OCMflash` and
`OemAcpiPlatform` EFI drivers. The ANX module is bridge-firmware flash logic;
the OEM ACPI module is an ACPI-table loader. Neither contains a verified panel
DSI read/BTA receive sequence or an embedded DSDT/SSDT payload. Full recursive
extraction stops at malformed/overlapping proprietary Insyde container nodes,
so the installed AML table remains the missing authoritative artifact.

The live DSDT was subsequently captured and decompiled with ACPICA `iasl`.
Its `RDDI (Arg0)` method establishes the intended read sequence: write
`0x00000137` to `GEN_HDR` (`0x6C`), write `(Arg0 << 8) | 0x06` to the same
register, wait 20 ms, then read four bytes from `0xC0:0x70`. It contains a
specific routing bug: both header writes target slave `0x0C`, while the receive
read targets `0xC0`. The native `CMD_MODE_CFG` is `0x010f7f00` and native
`VID_MODE_CFG` is `0x00003f01`. The prior active experiment incorrectly set
the video-mode low-power-command bit (`0x0000bf01`); `RDDI` does not alter that
register. Therefore its scan shift cannot be attributed to the native command
sequence itself, and any corrected experiment must preserve the video-mode
register exactly and use the firmware's 20 ms wait rather than status polling.

The corrected sequence was sent once to MIPI port 0 for DCS `Get Power Mode`
(`0x0A`) and returned `0x0000009c`. This is a valid panel response: booster
on, sleep out, normal display mode, and display on. It proves that the command
reaches the OLED and that response data is available through `0xC0:0x70`.
However, the image scan rolled again while the cyclic colour cross-feed was
unchanged. A direct DCS read is therefore an active panel operation on this
hardware, not a harmless diagnostic; do not issue further reads until the
source of the scan-state side effect is understood.

Read-only timing capture identifies the missing command margin. The host is in
video mode (`MODE_CFG = 0`) with LP transfers enabled in all six video blanking
regions (`VID_MODE_CFG = 0x00003f01`), but `DPI_LP_CMD_TIM = 0` and
`BTA_TO_CNT = 0`. It has no explicit LP-command time allocation or BTA timeout
programmed for traffic injected into the live video stream. The active DSI
timing is 1920 lines with vertical `vsa/vbp/vfp = 1/15/20`; horizontal values
are `hsa/hbp/hline = 1/18/931` in host byte-clock units. This explains how a
DCS read can receive a valid response while still disrupting scan alignment:
the command is not framed by a verified runtime video-to-command transition.
Do not use direct panel DCS as a recovery path; the remaining viable software
recovery is the complete firmware suspend/resume initialization sequence.

That recovery is intermittent, not deterministic. A real suspend/resume has
recovered the panel, but another run cleared the colour cast while leaving full
random image noise; a later identical run recovered it again. A fresh
full-width status snapshot in that noise state was identical to the
colour-cross-feed snapshot: stable TX, empty command FIFO, RGB888, unchanged
video and timing registers, and zero in both 32-bit DSI error latches. Thus the
exposed DesignWare host does not represent the failure even after the complete
OS suspend path; the state is internal to the ANX pipeline or the OLED panel
beyond these registers. The differing outcomes from the same resume sequence
also support a resume-time initialization race or marginal lock condition over
a persistent host configuration error.

In that noise state, the static colour bars from `drm_modecycle.py` revealed a
left-to-right noise crawl. Its speed changed when the test changed refresh
rate. The test keeps resolution and porch geometry fixed, varying only the
pixel clock and frame cadence. This rules out static GPU-framebuffer corruption
and is consistent with a horizontal pixel/byte phase slip in the ANX DSI
serializer or line FIFO, or in the panel receiver. It does not yet distinguish
between those components, but it is more specific than an unclocked or stuck
panel image.

A seeded direct-modeset baseline in the narrow 58--62 Hz range reproduced the
colour fault on its third request: `59 -> 61 -> 60` Hz. The final 60 Hz state
was labelled `other-colour`; its eDP snapshot remained normal (2 lanes at 2.7
Gbps, aligned, no reported errors, D0, PSR disabled). KWin's restoration
modeset after the test sometimes clears the symptom, as it did in this run;
that is an existing intermittent recovery, not a change made by the test.

An A/B stepped-transition attempt falsified the simple rate-ramp mitigation.
With the same target sequence and a maximum 1 Hz step plus a one-second dwell
after every intermediate modeset, the panel again entered the `other-colour`
state on the fourth final target (62 Hz, reached through `61 -> 62`). Thus a
smaller pixel-clock discontinuity and a basic post-modeset settle delay do not
prevent the fault. Since the tool labels only after the final step, it cannot
say whether that 1 Hz transition or the final 62 Hz state was the immediate
trigger; it does show that any simple stepped-rate policy is insufficient.

A reshaped vertical sync was tested next: `vfp/vsync/vbp = 3/15/60` instead of
the standard `3/14/61`, keeping `vtotal` and each requested rate's pixel clock
unchanged. Using the same seed, this survived the `59 -> 61 -> 60` sequence
that broke the standard timing, so the reshape changed the outcome of that
specific transition. The run still reached `other-colour` by request 7
(`60 -> 59 Hz`, a 1 Hz change). The operator initially reported visible
corruption from request 5 onward (`62 -> 58 Hz`, a 4 Hz change), which would
mean the label at request 7 only confirmed a state that was already latched —
consistent with the documented sticky/latched behaviour, where `--stop-on-bad`
records the confirmation point rather than necessarily the trigger point.
However, the operator flagged this real-time observation as unverified and is
re-running the test, so request 5 as the trigger is a hypothesis, not a
finding. Future timing experiments should have the operator call out the exact
iteration number verbally the moment corruption appears, rather than only
entering a label at the next prompt, and that report should be treated as
provisional until repeated.

A follow-up run combined the reshaped vsync with a 1 Hz maximum step and a
one-second intermediate dwell, but was started without first confirming the
panel was in a good state — it was left corrupted from the previous run. Every
label in that run therefore reflects a pre-existing latched state rather than
a fresh reaction to its transitions, and it must not be used as evidence for
or against either mitigation. Any timing or stepping experiment must begin
from a visually confirmed good state (fresh reboot, or a visually verified
`rtcwake` recovery), and that confirmation should be noted alongside the
result.

The same combined test was repeated starting from a panel the operator
visually confirmed was clean. It reached `other-colour` by request 7
(`60 -> 59 Hz`, a direct 1 Hz step under the active `--max-rate-step 1`
ramp). This is a confirmed result: reshaping vsync to `3/15/60` and limiting
every transition to 1 Hz with a one-second dwell, combined, still did not
prevent the fault. Neither mitigation, alone or combined, has prevented
corruption in a confirmed-clean-start test. The remaining candidates are a
porch/timing geometry not yet tried, a magnitude- or direction-dependent
trigger unrelated to step size, or a fault that is not actually caused by the
DRM modeset itself but by something state it disturbs (e.g. link retraining
timing) that the current overrides do not control.

Every timing test so far has used `DeckSight.lua`'s custom porches as its
starting point, including the vsync reshape. Those are not a verified-good
reference: the firmware's own panel/OCM register (`tools/bios/decksight_bios.py`,
offset `0x69ae`) programs a different native timing — `HFP/HSYNC/HBP =
136/1/24`, `VFP/VSYNC/VBP = 20/1/15`, nominal 80 Hz — with much narrower sync
pulses than the Lua script's `48/32/80` and `3/14/61`. The Lua script's own
comment ("vsync increase seems to improve init sync") suggests its wider
blanking was already an empirical workaround attempt, not a verified-correct
timing. No test run so far has used the panel's actual native timing. This
matters regardless of Game Mode or Desktop: `drm_modecycle.py` performs raw
DRM modesets directly, independent of gamescope, so it is not a Game-Mode-only
test — it reproduces the same class of full-modeset event implicated in the
documented Desktop-side trigger ("changing display modes, including Game UI to
Desktop"), just driven by this harness instead of by a session transition.

Attempting to drive the eDP host link directly with that native timing failed
outright: `amdgpu` rejected every single modeset attempt at 60 Hz with
`ENOMEM`, not intermittently. This is a negative result about the experiment
itself, not about the fault. Its `HSYNC=1`/`VSYNC=1` (single pixel/line) sync
pulses are almost certainly too narrow for the eDP link's own host-side mode
validation, and more fundamentally, offset `0x69ae` most likely programs the
bridge's downstream MIPI/DSI-side panel timing — what the ANX generates to
drive the OLED — not a valid upstream eDP mode for the GPU to emit. The host
and panel sides are different clock domains joined by the bridge's own
conversion logic, so this native timing cannot be fed to the eDP link
directly to test it. Testing the upstream/downstream timing-relationship
hypothesis requires either widening the native sync pulses to the minimum the
eDP link will accept while keeping total line/frame length close to native, or
abandoning direct host-side replication of the DSI-side register in favour of
further EC-firmware analysis of how it configures the bridge's input-side
(eDP) timing to match that fixed output.

Static analysis of the EC firmware's OCM table found a cross-validated,
concrete lead. `tools/bios/decksight_bios.py` writes OCM register `0xb1`
(`SW_PANEL_INFO_1`) as `0x44` for DeckSight, noting the stock Steam Deck LCD
BIOS used `0x48`. Per `chicago_registers.h`, bits `[3:2]` of that register are
`REG_PANEL_TRANS_MODE`. Decoding: DeckSight's `0x44` sets trans_mode `1`
(non-burst sync-events); stock's `0x48` sets trans_mode `2` (burst) — standard
DesignWare DSI video-mode encoding. This matches the live register read
captured earlier in this session: `VID_MODE_CFG = 0x00003f01`, whose low two
bits (`01`) are also mode `1`. The firmware table and the live hardware state
agree exactly, confirming this is the field in question and that the firmware
genuinely programs non-burst sync-events mode for the OLED panel, diverging
from the stock LCD's burst mode.

This is architecturally significant: non-burst DSI modes carry far less
timing slack than burst mode. Burst mode's DSI clock runs faster than the
active-video bandwidth requires, so blanking-interval and line-length
mismatches between the bridge's eDP input and its DSI output can be absorbed.
Non-burst modes must track the input's blanking/active timing much more
tightly, matching every other observation: refresh-rate and timing changes
can trigger the fault, the symptom is a frame-relative phase/colour effect
rather than a protocol violation, and DSI error latches and command-FIFO
status remain clean throughout, since a framing/phase slip in a non-burst
pipeline is not necessarily flagged as an error condition by this controller.

### Hypothesis: byte-level alignment slip in a non-burst pipeline

The cyclic cross-feed (red->yellow, green->cyan, blue->magenta, white/grey
unchanged) is consistent with a one-byte shift in an RGB888 stream (3 bytes
per pixel: R, G, B in sequence). A one-byte rotation makes every channel
read the next channel's data; equal-valued white/grey bytes are unaffected.
Burst mode's idle period after each line's active data gives slack to absorb
a host/bridge line-length mismatch every line; non-burst mode has no such
slack, so a persistent mismatch (the host's DRM `htotal` does not match the
panel's documented native line length) creeps forward by roughly a byte per
line instead of being reset. The creep rate is set by the relationship
between the host pixel/byte clock and the bridge's internal generator clock,
which explains why the observed noise-crawl speed changed with refresh rate.
This does not trip any DSI error latch because packet-level checks (header
ECC, payload length, timeouts) do not validate pixel content semantics; a
byte-shifted but correctly-sized payload is protocol-valid. If the creep is
unbounded, it eventually misaligns actual packet boundaries rather than just
pixel bytes within a line, which would present as full static/noise instead
of a clean colour rotation, consistent with documented escalation from cast
to static. This is a coherent explanatory model, not a confirmed mechanism;
the bridge's internal FIFO/alignment state is not observable from the OS.

**Correction: a whole-stream rotation does not produce the observed colours.**
Shifting the entire RGB888 stream by one byte maps each primary to a different
primary: red reads as (B, R, G) = green, green as blue, blue as red. The
observed result is additive: red becomes yellow (R+G), green becomes cyan
(G+B), and blue becomes magenta (B+R). So only a *fraction* of bytes are
displaced by one channel position, with the rest correct.

The firmware configures 4 DSI lanes (`SW_PANEL_INFO_0 = 0x0c`, lane-count
field 3). That makes a per-lane byte slip a precise fit:

- Bytes are distributed round-robin, so one lane arriving a byte-clock late
  carries the byte from 4 positions earlier.
- Since 4 ≡ 1 (mod 3), each displaced byte lands one channel late (G slot
  carries R, B carries G, R carries B). That is exactly R→R+G, G→G+B, B→B+R,
  with white and grey unchanged.
- With 2 lanes the same arithmetic would give red → magenta, the opposite
  direction.

This points to a lane byte-sync (D-PHY start-of-transmission) loss at the
panel's receiver, rather than a whole-line FIFO creep. That also explains why
the host's DSI error latches stay clean: they cover the host's own receive
path, not the panel's. Unverified. A macro photo of a solid red bar in the bad
state would distinguish the cases: a repeating 4-pixel column structure fits a
lane slip, while row structure fits a line FIFO.

**Observation: host and bridge timings differ.** Three timings are in play.
The live DSI host registers confirm the bridge runs the firmware's own timing
whatever the host sends (`vsa/vbp/vfp = 1/15/20`, `hline` 931 ≈ 1241 × ¾,
i.e. a lane clock sized exactly for non-burst 24 bpp over 4 lanes, with no
burst headroom).

| Source | H total | V total | Rate |
| --- | --- | --- | --- |
| Firmware OCM table / live DSI host | 1241 | 1956 | `SW_PANEL_FRAME_RATE` 80 |
| EDID (KWin desktop) | 1220 | 1956 | 143.18 MHz, 60 Hz |
| `DeckSight.lua` (gamescope) | 1240 | 1998 | 40–80 Hz |

Game Mode ↔ Desktop is therefore a host timing change even at "60 Hz". DPMS,
which never changes the timing, reproduced the fault 0/30. The DeckSight
developer's position is that timing changes will not fix the issue properly,
so this is recorded as context for the non-burst hypothesis (non-burst gives
no slack for any host/bridge mismatch), not as a proposed fix.

### Panel identity and burst-mode support are unknown

The EDID vendor ID decodes to `DSO`/`0x5001` with descriptor text literally
`"DeckSight"` (`edid/decksight_edid.bin` and `tools/bios/r04_edid.bin`,
confirmed by decoding the standard EDID 5-bit manufacturer-ID encoding). This
is a self-authored identity ShadeTechnik writes into the BIOS, not a
registered PnP ID for the real OEM panel supplier, and no panel model/part
number string exists elsewhere in this repository. Whether the physical OLED
panel supports MIPI DSI burst mode at all is therefore unknown. Burst and
non-burst are both standard, panel/TCON-dependent options; many OLED panels
(particularly ones derived from phone-class parts) are designed primarily
for DSI command mode with self-refresh rather than continuous burst video
mode, so ShadeTechnik's non-burst choice could be a required configuration
rather than an arbitrary or mistaken one. Do not assume switching to burst
mode is safe without the panel's datasheet; an unsupported mode could produce
a persistently broken display rather than an intermittent one, and testing it
requires a signed-firmware bypass or SPI reflash, both out of scope without
further authorization.

This does not yet prove non-burst mode is the defect; it may simply be
required by this panel. The concrete next questions are whether the OLED
panel supports burst mode at all, and if so, whether a firmware change to
`SW_PANEL_INFO_1` trans_mode (EC offset `0x69ae + 0xb1`, live register
`0xc0:0x34` low bits) to burst mode reduces or removes the corruption. This
would need to be evaluated against the panel's own DSI capability (not
assumed), and tested only via a flashable BIOS image, not a live register
write while video is active.

## Handoff and next investigation

The EC mailbox is confirmed usable from the OS, but it is shared with
`decksight-brightnessctrl`; concurrent access can interleave its scratch
registers and is unsafe. A future software control service must become the
single mailbox owner or explicitly serialize access with the brightness
controller.

The tested software prevention policy is insufficient. The direct baseline
failed at `59 -> 61 -> 60` Hz, and a seeded ramp using maximum 1 Hz steps plus
one-second intermediate dwells also failed. Do not infer that smaller or slower
DRM transitions prevent this issue. A fixed refresh rate may still reduce how
often a user requests a transition, but it is not a demonstrated cure.

The next read-only engineering task is to determine whether the OLED panel
supports MIPI DSI burst mode, and if so, whether switching `SW_PANEL_INFO_1`
trans_mode from `1` (non-burst sync-events) to `2` (burst) in a test firmware
image removes the fault, since non-burst mode is the leading architectural
hypothesis. If the panel requires non-burst mode, continue tracing the two
embedded 8051 EC firmware copies around the `0xCE` S3-resume command and
`s3_turn_on_eDP` to find how firmware configures the bridge's eDP input timing
to match its fixed non-burst DSI output, and whether the ANX repeats that
configuration on every eDP retrain rather than only at boot. Only an
identified, firmware-approved reset/reinitialization sequence should be
considered for a serialized runtime service or a firmware
patch. Do not send guessed ANX or panel writes while video is active.

A runtime alternative to the test BIOS image now exists:
`tools/decksight-anx-burst.py` (documented in `tools/decksight-anx-burst.md`).
It replays the EC's own panel-table tail with only `SW_PANEL_INFO_1` changed
to the stock burst value `0x48`. That is a single-byte `ANW1` write plus the
firmware's `MISC_NOTIFY_OCM` notification, behind a hard register/value
allowlist. The change is held in bridge RAM only, and a full shutdown restores
r04. Whether the OCM re-runs panel init on a runtime notification is unknown;
the tool reports whether the DSI host registers were reprogrammed.

First live run (2026-10-01, clean panel, eDP-1 enabled alongside an external
display):

- **Baseline:** `0xB1 = 0x44`, `SW_PANEL_FRAME_RATE = 80`, `0x9F/0x9E =
  0x7B/0xC0` (`PANEL_INFO_SET_DONE` already set), `VID_MODE_CFG =
  0x00003f01`, packet size 1080, `hsa/hbp/hline = 1/18/931`,
  `vsa/vbp/vfp = 1/15/20`.
- **The DSI host runs the firmware's timing.** Those timing values are the
  firmware panel table's own, not the host DRM mode's.
- **PHY status bit 0 is probably unwired.** The PHY status byte is `0x28`
  (clock lane and lane 0 out of ULPS) with the lock bit at 0 while video runs
  normally, so that bit is probably not wired on this PHY.
- **Plain re-notify did nothing.** Writing `0xB1 = 0x48` stuck (the OCM did
  not overwrite it), but re-sending `0x9F = 0x7B`, `0x9E = 0xC0` changed no DSI
  host register and nothing visible on the panel.
- **`--rearm` did nothing either.** Clearing `PANEL_INFO_SET_DONE` first
  (`0x9E = 0x80`, then `0x7B`/`0xC0`) also changed nothing. The OCM does not
  treat this notification as a runtime re-init trigger, whether the flag is
  already set or goes from 0 to 1.

- **eDP stream restart did nothing.** With `0x48` stored, an eDP stream
  restart (`kscreen-doctor output.eDP-1.disable`, 3 s, `enable`) also left
  every DSI host register unchanged.
- **Output disable/enable does not power-cycle the bridge.** `0xB1` still read
  `0x48` afterwards, so the EC did not rewrite its panel table. This is
  consistent with DPMS never clearing the fault.

- **A real suspend/resume restores r04.** Run with `0x48` stored
  (`rtcwake -m mem -s 15`), it returned `0xB1` to `0x44`, with every other
  register at its r04 baseline.

The EC rewrites the OCM panel table on resume. Combined with the three failed
runtime triggers above (notify, notify with re-arm, stream restart), this
means the OCM applies `SW_PANEL_INFO_1` only when the EC pushes its table at
bridge power-up, and the EC always pushes `0x44`. **Burst mode cannot be
tested at runtime; it needs a firmware image with `0xB1 = 0x48`**, which can't
be validly signed and so must be flashed with an SPI programmer. The runtime
override is fully reverted by suspend/resume or a shutdown.

This also refines the resume-path lead: on resume the EC does re-push the OCM
panel table (`0x01:0x9D`-`0xB1`), but the bridge's DPCD capabilities still
come back as ANX defaults (4 lanes × 5.4 Gbps) rather than r04's DPCD table.
So resume reapplies the panel table but not the DPCD table: a concrete,
partial difference from cold boot.

## Live DSI host capture in a bad colour state (2026-10-10, Desktop mode)

Two read-only captures, `decksight-anx-status.py --video-config --error-latches`
and `--phy-config`, taken while the panel showed the colour cross-feed in
Desktop mode (no Game Mode transition involved). The error latches were
acknowledged once by this capture; do not read them again for this bad state.

**Unchanged from every earlier capture.** TX stable, no jitter or transition
flags, command FIFO empty, both 32-bit error latches zero, RGB888
(`DPI_COLOR_CODING = 5`), packet size 1080, `VID_MODE_CFG = 0x3f01`,
`CMD_MODE_CFG = 0x010f7f00`, `DPI_LP_CMD_TIM`/BTA/timeout counters zero,
`hsa/hbp/hline = 1/18/931`, `vsa/vbp/vfp/vactive = 1/15/20/1920`. This is the
fourth bad-state comparison in which the exposed host registers do not
differ from a good state.

**Newly read registers.**

| Register | Value | Decoded |
|---|---|---|
| `LPCLK_CTRL` (`0x94`) | `0x1` | clock lane requested in HS, auto clock-lane gating off: **continuous clock** |
| `PCKHDL_CFG` (`0x2C`) | `0x4` | only BTA enabled; **EoTp TX off**, ECC/CRC RX checks off |
| `PHY_IF_CFG` (`0xA4`) | `0x3` | **4 active data lanes**; `PHY_STOP_WAIT_TIME` = 0 |
| `PHY_RSTZ` (`0xA0`) | `0xf` | PHY out of reset, clock enabled, `forcepll` set |
| `PHY_TMR_CFG` (`0x9C`) | `0x00180026` | `hs2lp` = 0, `lp2hs` = 24, `max_rd_time` = 38 (byte clocks) |
| `PHY_TMR_LPCLK_CFG` (`0x98`) | `0x0039002f` | `clkhs2lp` = 57, `clklp2hs` = 47 |
| `CLKMGR_CFG` (`0x08`) | `0x107` | escape clock divider 7, timeout divider 1 |
| `VID_NUM_CHUNKS`, `VID_NULL_SIZE` | 0, 0 | one packet per line, no null packets |

Field decodes follow the Linux `dw-mipi-dsi` register layout from memory and
assume this ANX core matches it; they are provisional until checked against a
databook or a second capture. Only the lane count and the raw values are
firm.

**Consequences.**

- The 4-lane premise of the per-lane byte-slip arithmetic (4 ≡ 1 mod 3) is
  now confirmed in the live host, not only in the firmware table.
- The clock lane is continuous, so non-continuous clock-lane relocking is
  ruled out as the cause.
- `PHY_RSTZ.forcepll` is set, so the `PHY_STATUS` "PLL locked: no" bit is
  meaningless on this configuration. It carries no information.
- Two fields look unprogrammed or marginal and are the most concrete
  start-of-transmission leads: `PHY_STOP_WAIT_TIME = 0` (the databook minimum
  is believed to be 1; the Linux driver uses `0x20`) and `hs2lp = 0`. At the
  estimated line rate (about 1.17 Gb/s per lane, byte clock about 146 MHz,
  derived from `hline = 931` at 80 Hz x 1956 lines), `lp2hs = 24` is roughly
  165 ns, which looks short against a D-PHY LP-to-HS minimum of roughly
  200 ns. That figure is an estimate, not a measurement. The PHY generates the
  real waveform, so these are scheduling windows and not proof of a defect.
- EoTp TX being off is a further candidate, with the same caveat: stock's
  setting is unknown.

**Next captures.** Take `--phy-config` in a verified clean state (cold boot or
a visually clean resume) and after a resume that comes up bad. A difference in
`PHY_TMR_CFG` or `PHY_STOP_WAIT_TIME` between those outcomes would point to a
resume-time init race. Do not write any of these registers live; the earlier
DCS experiment showed live DSI host access disturbs scan state. Any change
belongs in the firmware image or a verified init sequence.

**Good-state comparison (2026-10-10).** A `--video-config --phy-config`
capture in a visually clean state is byte-identical to a second bad-state
capture taken the same way (`diff` reports no differences), and every PHY
register matches the first bad-state `--phy-config` capture. This includes
`PHY_STOP_WAIT_TIME`, `PHY_TMR_CFG`, `PHY_TMR_LPCLK_CFG`, `PHY_IF_CFG`,
`PHY_RSTZ`, `LPCLK_CTRL` and `PCKHDL_CFG`. The good state was not recorded as
reached by resume or by cold boot, so this does not exclude a difference that
only appears on one of those paths.

The DesignWare DSI host configuration, as readable through the EC mailbox, is
therefore **ruled out as the place the fault lives**: it is the same in good
and bad states. The marginal-looking values (`PHY_STOP_WAIT_TIME = 0`,
`hs2lp = 0`) are present in both, so they cannot be what differs between
states, though they could still be what makes the link marginal. The fault
state is inside the ANX PHY or the panel's DSI receiver, beyond what the host
registers expose. Further live host-register captures add no information.

## EC firmware analysis: what can be patched (2026-10-10)

Static analysis of the r04 EC images (8051; copies at BIOSIMG `0x0` and
`0x40000`) with a small purpose-written 8051 disassembler. Read-only; nothing
was flashed or written to the device.

**The panel-init table interpreter is generic.** The routine at `0xf75b`-`0xf829`
walks the table at `0x6e55` (selected when `[0x0356] == 1`, i.e. the
`display_id` byte patched 2→1 at `0xf2d2`; any other id uses a different
panel's table at `0x6a4a`). Each record is 5 bytes: a type byte and four data
bytes. `0xaa`/`0xab` are delays, `0xff` ends the table, and every other type
byte is used as a **register offset for an I2C block write of the four data
bytes to ANX slave `0xC0`** (MIPI port 0, the DSI host), LSB first. Nothing
restricts the offset. In principle a record `(0xa4, 0x00002003)` would set
`PHY_IF_CFG` (lanes plus `PHY_STOP_WAIT_TIME`) and `(0x9c, ...)` would set
`PHY_TMR_CFG`, so the DSI host PHY timing observed in the captures above is
reachable from the BIOS image.

Practical constraints, none yet tested:

- **No free space.** The `0x6e55` table ends at `0x6ed7`, and the next table
  starts immediately. Extra records mean relocating the table to free flash
  and repointing the five `MOV DPTR` immediates at `0xf778`, `0xf781`,
  `0xf78d`, `0xf799` and `0xf7a5`. The patcher already edits 8051 code bytes,
  so this has precedent.
- **Ordering is unverified.** The table runs as the panel-power-on DCS
  sequence, so a PHY write there lands after the bridge's own start-up. It
  has not been established that the OCM does not overwrite it, or that this
  sequence runs identically on boot and on resume (resume is where the fault
  appears).
- **Both EC copies must be patched, and copy 2 is currently broken.** The
  inherited byte-swap defect means copy 2's DCS records are reversed (for
  example a long-write header of `0x39030000` instead of `0x00000339`). If the
  EC ever runs copy 2, the OLED receives malformed init. This is not shown to
  be the cause of the colour fault, but any test image should be built with
  `--fix-ec2-swap`.

**The D-PHY analog timers are not in the EC tables.** The register header
defines `R_MIP_TX_PHY_TIMER_0..21` (slave `0x08`, offsets `0x01`-`0x0E` and
`0x2A`-`0x31`), `R_MIP_TX_TLPX_COUNTER` (`0x18`) and `SET_DPHY_TIMING` (bit 6
of `SW_PANEL_INFO_1`). That bit is set in stock (`0x48`), in DeckHD's patcher
(`SET_DPHY_TIMING | burst`) and in r04 (`0x44`), so the OCM programs D-PHY
timing in every variant. No EC table carries the values, and the
`ANX7580OCMflash` DXE module is only about 11 KB, too small to hold a full
OCM image, so the values most likely come from OCM code in the bridge's own
SPI flash. If so, the host `PHY_STOP_WAIT_TIME = 0` and `hs2lp = 0` readings
are OCM decisions that the BIOS image cannot change directly. They could only
be overwritten afterwards by a table record. This inference has not been
checked against the bridge's flash.

**These analog timers have never been read.** All earlier captures were of the
DesignWare host registers. The bridge-side PHY timers on slave `0x08` are the
one unread register block and are a candidate for a good/bad difference.

**Where this leaves the permanent-fix candidates.** Both firmware routes need
an SPI-programmer flash, since custom images cannot be validly signed:

1. Burst mode (`0xb1 = 0x48`), as already designed. Stock and DeckHD both run
   burst on 4 lanes, so non-burst is DeckSight's only deviation in this
   register. Panel support for burst is unknown.
2. Relocated init table with `PHY_IF_CFG` / `PHY_TMR_CFG` override records.
   Weaker evidence: the values look marginal, but they are identical in good
   and bad states.

## EC display power state machine (2026-11-28, static, Rizin 0.9.1)

Static analysis of r04 EC copy 1, using banked 64 KB views (common
`0x0000`-`0x7FFF` plus one 32 KB bank at `0x8000`). Nothing was written to the
device. Addresses below are bank-relative.

**Port 0x6C command set.** The PMC2 handler (bank 1 `0xB121`) reads the command
from `0x1514` and dispatches through Keil `?C?CCASE` (`0x6477`) at bank 1
`0xAFBD`. The EC accepts 58 commands: `0x30-0x33, 0x3F, 0x55, 0x70-0x74, 0x7F,
0x80, 0x81, 0x86-0x9F` (sparse), `0xAA-0xB5, 0xC0, 0xCB-0xCF, 0xD8, 0xDD-0xDF,
0xE8, 0xE9`. The display-related ones:

| Cmd | ACPI user | Effect |
|---|---|---|
| `0xCB` | `DPCY` | `0x0FE0 |= 0x10`, `0x0FE0 &= ~0x40`, display state `0x0FD2 = 0x1C` |
| `0xCE` | `_WAK` | only if state `== 0x16`: raise GPIO `GPC6` (`0x1603` bit 6) |
| `0xCF` | `_PTS` | lower `GPC6` |
| `0xCC`/`0xCD` | ? | set/clear `0x0BA2`, `0x0B92/93` |

`DPCY` in the DSDT is only `Acquire(Z009); IO6C = 0xCB; Release(Z009)`.

**Display state machine.** XDATA `0x0FD2` is the state, `0x0FD5:0x0FD6` a delay
counter, `0x0FDE` a retry counter, `0x0FE0` flags. Dispatcher at bank 0
`0xF214`. Power-on order:

`01` rail GPI5 → `02` rails GPI6, GPA5 → `03`/`04`/`05` ANX SPI setup and wait
for OCM ready (`0x9440 = 0xF0/0xF2`) → `06` push EDID (skipped when `0x0FE0`
bit 6 is set) → `1F` ANX slave table `0x6965` → `07` OCM panel-info table
`0x69AE` (contains `0xB1 = 0x44`) → `08` delay → `09` `DP_IP 0x28 = 0x08` →
`0A` wait for GPF4 → `0B`/`0E`/`0F`/`10`-`12` → `13` panel DCS init → `14` →
`15` raise `GPC6` → `16` idle. Every failure path also ends in `16`.

Power-off and cycle:

- `1C`: panel-off DCS table at `0x71B9`. Then `1E` if `0x0FE0` bit 5
  (suspending) is set and power state `0x0100 == 0x10`, otherwise `1D`.
- `1D`: runs only if `0x0FE0` bit 4 is set (set by `0xCB`). Writes
  `DP_IP 0x28 = 0x04`, drops GPI6 (or GPH2 on the `0x042C` board variant),
  clears bit 4, then sets **state `01` with delay `0x23`**: a full power-on
  and init, the same sequence as boot.
- `1E` (suspend): drops GPI6 **and** GPA5, then parks at state `02`.
- S3/S5 → S0 entry (bank 0 `0xB2B9`) sets state `01`, delay `0x23`, and sets
  `0x0FE0` bit 6 when `0x0100 == 0x30` (skip EDID push on that path).
- S0 → S3 (bank 0 `0xC3EE` → `0xB57F`) sets bit 5, lowers `GPC6` and sets
  state `1C`.
- The ANX mailbox (`0x0BA4`) is serviced only in states `16` and `19`.

**Consequences.**

- `DPCY` is a firmware-designed display power cycle that re-runs the complete
  bridge and panel init without suspending. Compared with real S3 it (a)
  leaves rail GPA5 up, (b) never toggles `GPC6`, and (c) leaves the SoC rails
  up, so the ANX may not fully lose power.
- The earlier `DPCY` + `_WAK(3)` + eDP re-enable attempt did not account for
  this. `0xCE` is ignored until the state reaches `16`, and nothing waited for
  the re-init to finish. That experiment does not show that a correctly
  sequenced `DPCY` fails to recover the panel.
- `GPC6` is set at the end of init and cleared on suspend. It may be the eDP
  HPD line or a panel enable line; which one it is remains unknown.
- r04 changes three code bytes here. The `0xF3AD` byte is the state-6 EDID
  loop bound (128 → 256), not a brightness clamp; the patcher comment has been
  corrected.

`tools/decksight-ec-display-state.py` reads these variables read-only through
`/dev/mem` and can log state transitions (`--watch`). `0x0F00-0x0FFF` is not
declared in the DSDT, so whether the window reaches `0x0FD2` is unverified
until it is first run.

### Live check and panel identification (2026-11-28)

`decksight-ec-display-state.py --dump` on the live Deck returned
`power=0x10 state=0x19 flags=0x44`, so the host window reaches `0x0FD2`. State
`0x19` is the mailbox-service state that `decksight-brightnessctrl` leaves it
in. Flags bit 6 is set (last power-on came through the resume path) and the low
nibble (`4`) is the last mailbox operation type.

**The display driver IC is very likely a Chipone ICNA35xx, most likely the
ICNA3512.** The r04 DCS init table (`0x6E55`) is:

```
9C A5 A5 / 11 / 60 ms / 48 03 / 53 69 / 51 09 00 00 00 00 / 34 / 44 00 10 /
35 / compression-mode 01 then 00 / FD 5A 5A / 9F 02 / ED 00 30 / 9F 01 /
B4 10 00 00 03 10 / 29
```

The mainline Linux `panel-chipone-icna35xx` driver (merged to drm-misc-next
in June 2026) opens with the same vendor unlock sequence `9C A5 A5`, `FD 5A 5A`
and uses `0x9F` as a page select. Its ICNA3512 panel, used in the AYN Odin 2
Portal and as the Ayaneo Pocket DS top screen, is 1080x1920, 160 x 89 mm,
4 lanes, vtotal 1956. DeckSight's EDID gives 90 x 160 mm and the firmware's
native vtotal is 1920+20+1+15 = 1956. The driver's Kconfig describes these as
"some Tianma panels", so the panel itself is probably a Tianma 7.2" AMOLED.
This is an inference from matching command sequences and geometry, not a
part-number readout.

Differences from the Linux driver that matter for this investigation:

- Linux drives the panel with DSC (v1.1, 2 x 540-wide slices), a
  non-continuous clock and no `MIPI_DSI_MODE_VIDEO` flag, which suggests
  command mode. DeckSight runs uncompressed RGB888 non-burst video mode with a
  continuous clock. It also toggles compression mode `01` then `00`.
- `0x48` is the DDIC's refresh-rate select (Linux: `0x20` = 165 Hz on the
  ICNA3512, `0x00` = 120 Hz on the ICNA3520). DeckSight writes `0x48 = 0x03`
  while the ANX drives 80 Hz native timing and the host varies 40-80 Hz. The
  meaning of `0x03` is unknown. A mismatch between the DDIC's internal
  frame-rate mode and the incoming video cadence is a new, untested candidate
  for the latched fault.
- Linux writes `0x53 = 0xE0`; DeckSight writes `0x53 = 0x69`.

### First live DPCY run (2026-11-28, good panel, Desktop mode)

`decksight-display-cycle.py` sent `0xCB` from state `0x19`. Log:
`19 → 1C (2 ms) → 1D (72 ms) → 01 → 02 → 05 → 06 (150 ms) → 1F (409 ms) →
07 → 08 → 09 (640 ms) → 0A`, then **stuck in `0x0A`**, panel black. State
`0x0A` has no timeout; it waits for GPIO GPF4 (`0x1606` bit 4) to go low, and
only this state machine reads GPF4. Restarting eDP from KDE
(`kscreen-doctor output.eDP-1.disable`, 3 s, `enable`) brought the panel back
shortly afterwards. The state was not captured after the restart.

Interpretation (probable, not yet verified by a state log): GPF4 signals that
the bridge sees valid eDP video. A real resume gets there because amdgpu
retrains the link; `DPCY` alone does not, because the GPU never learns that
the bridge was reset. That explains the earlier "DPCY only powers the display
off" result. The remaining init (`0x0B`-`0x15`, including the panel DCS init)
therefore runs only after the host video is present.

The tool now restarts eDP automatically when the EC sits in `0x0A` for more
than 0.5 s (KDE only for now).

### DPCY on a cross-feed panel (2026-11-28): does NOT clear it

Reproduced with `drm_modecycle.py -n 40 --stop-on-bad` (cross-feed after
`62 -> 49 Hz`, request 26). An EC snapshot in the bad state was identical to
the good-state snapshot (`state 0x19`, flags `0x04`): the EC did nothing during
the faulting modeset, so the bridge or the panel latches the fault by itself.

`decksight-display-cycle.py` then ran a complete DPCY cycle with an automatic
eDP retrain: `19 → 1C → 01 → 02 → 03 → 05 → 06 → 1F → 07 → 08 → 09 → 0A`
(eDP restarted) `→ 0B → 0F → 10 → 11 → 13 → 14 → 16`, done in 3.75 s. **The
panel came back still cross-fed.** The fault therefore survives the GPI6 rail
cut, the OCM handshake, the OCM panel table, the panel DCS sleep/init sequence
and an eDP link retrain.

Real suspend sometimes clears it. Suspend differs from DPCY in four ways:
it also drops rail GPA5, the rails stay off for seconds instead of
milliseconds, amdgpu fully powers down and reinitialises the eDP PHY, and it
lowers GPC6. `--full-rails [--off-ms N]` tests the first two by setting
`0x0FE0` bit 5 before `0xCB`. That makes state `0x1C` take the suspend branch
`0x1E`, which drops both rails, and then stretches the off delay.

### Full-rail cycle on a cross-feed panel (2026-11-28): CLEARED it

Same cross-feed state, after the plain DPCY run above had failed to clear it.
`decksight-display-cycle.py --full-rails --off-ms 1000`: flags `0x24 → 0x34`
(`0xCB`), then `0x1C → 0x02` with bit 5 cleared (`0x14`). That is the suspend
branch `0x1E`, which ran in less than one 2 ms poll. Then the normal init and
eDP retrain to `0x16` in 3.67 s. **The panel came back with correct colours.**

The off-time stretch did not apply (the tool waited for a visible `0x1E`;
fixed since). Both rails were off for only about 6 ms (`0x02` at 74 ms,
`0x03` at 80 ms).

The only difference from the failed DPCY run is that `0x1E` also drops rail
GPA5 (the bridge write, GPI6, init and retrain are the same). Working
hypothesis: the latched fault lives in the GPA5 power domain, probably the
panel DDIC, and DCS sleep/init does not reset it. One success against one
failure: this needs repeats before it counts as reliable.

### Second full-rail run (2026-11-28): static → cross-feed, NOT cleared

`drm_modecycle.py --stop-on-bad` went to **static** on request 3 (`74 -> 46 Hz`).
`--full-rails --off-ms 1000` this time logged `0x1E` and stretched the off
time: both rails were off for about 1.0 s (`0x02` at 74 ms, `0x04` at 1083 ms).
The rest of the init and the retrain were normal. **The panel came back
cross-fed**: the state changed but was not fixed.

Revised hypothesis: a one-second cut of both rails should erase any latched
state in their power domains, so the fault is more likely decided anew at
every initialisation (a race, or a marginal lane/byte synchronisation as the
link starts). That fits the vendor's "about one third of initialisations"
figure and the intermittent suspend recovery, and it means the earlier
full-rail success may have been chance. GPA5 is not shown to matter.

| Start | Recovery | Result |
|---|---|---|
| cross-feed | plain DPCY | cross-feed |
| cross-feed | full-rails, ~6 ms off | ok |
| static | full-rails, ~1 s off | cross-feed |

Next: per-attempt success rates (`decksight-display-cycle.py --repeat N
[--alternate]` logs to `~/decksight-greencast/cycles.jsonl`), and a way to
detect the bad state so a retry loop can run unattended.

### Panel register 0x48 at runtime (2026-11-28)

`tools/decksight-panel-dcs.py` sends DCS writes through the EC mailbox (same
path as the brightness daemon). `48 00` (the Linux 120 Hz value on the sister
ICNA3520) took effect **live**: the panel brightened steadily to full white,
with a blue bar about 15% from the left (one panel scan line, since the panel's
native orientation is portrait). `48 03` (r04) restored it immediately. So
`0x48` is live and controls panel-internal timing or emission, and r04's `0x03`
is presumably a slower mode. Further values are tested with `--hold` (auto
revert) to limit time at high brightness.

`48 02` (held 5 s): brightened like `48 00`. `48 01` (held 5 s): many lines
across the display, no brightening. Both reverted cleanly to `48 03`. The low
two bits act independently: clearing bit 0 causes the brightening (probably
emission timing) and clearing bit 1 causes the lines (scan timing). `0x03` is
the only working combination, so r04's value looks deliberate. The low bits
are not a hidden timing mismatch, and this lead is mostly closed. Higher bits
are untested.

Next: `decksight-anx-status.py --dphy-timers` reads the bridge-side MIPI TX
D-PHY timers (slave `0x08`, `0x00`-`0x0E`, `0x18`, `0x2A`-`0x31`, `0x3A`),
the only per-lane timing block never captured, for a good/bad comparison.

### Bridge D-PHY timers, good vs bad (2026-11-28): identical

`decksight-anx-status.py --dphy-timers`, all 25 bytes the same in a good state
and a bad state (the user confirmed the panel was still bad after the second
capture; the type of fault was not recorded):

`00 09 00 0a 00 14 00 0a 00 2e 00 0a 00 13 00 09 12 00 12 00 15 00 15 00 00`

A changed timer setting is therefore not what distinguishes the states. This
does not show that the settings are adequate: a marginal value would look the
same in both states, and the byte pairing, units and D-PHY meaning of each
timer are unknown. It also does not place the fault in the panel receiver.
The bridge blocks that follow the incoming video (main link `0x20`, video
`0x60`, PLL `0x70`, DP top `0xA0`, SerDes `0x0A`) have not been compared.

### Bridge video-path controls, and a DP_IP 0x28 correction (2026-11-28)

`chicago_registers.h` names `DP_IP 0x28` as `SYSTEM_CTRL_0`, with bit 2
`FORCE_HPD_EN` and bit 3 `FORCE_HPD_VALUE`. By those names, the EC's `0x04`
(states `1D`/`1E`) forces HPD **low**, and `0x08` (state `09`) stops forcing
it. It is not a bridge power-down write. The EC therefore does signal a
disconnect, so the earlier claim that the GPU never learns about the reset is
unproven. Why `DPCY` stalls in `0A` until eDP is restarted is still unknown.

The header also defines controls that bear on a fault triggered by incoming
timing changes: video, main-link and video-PLL resets (`0xA01C`, `0xA020`),
`MAIN_VID_CHANGE_RST_EN` and `VIDEOPLL_AUTO_RST` (listed under `0xA014`),
FIFO-error recovery in `MAIN_LINK_CTRL` (`0x209C`), and the video FIFO
pre-filler (`0x20E8`/`0x20EC`). None has been read or tested yet.
`decksight-anx-status.py --video-path` reads the config and live registers
and leaves out interrupt and error latches.

### Bridge video path, cross-feed vs good (2026-11-28)

Captured in KWin's 60 Hz mode in both states: M/N = `0x43E0/0x8000` x 270 MHz
= 143.17 MHz, matching the 143.18 MHz desktop mode. A plain DPCY cycle between
the captures cleared the cross-feed, so plain DPCY has now cleared it on 2 of 3
attempts from cross-feed.

- **Config: all 14 registers identical** (`7f 1f 00 00 00 13 c0 00 a4 01 08 58 c0 00`).
- **Live: one difference.** `LINK_LAYER_STATE_2` (`0x2284`) read `0x12` when bad
  and `0x13` when good. The header does not name bit 0. With one sample per
  state, and a full re-init in between, this may be normal toggling or an
  effect of the re-init. It is not a detector until repeated sampling shows it.
- `RST_SEL_1 = 0x1F`: the automatic resets named in the header, including
  `MAIN_VID_CHANGE_RST_EN` and `VIDEOPLL_AUTO_RST`, all read as set. If the
  names and polarity are right, turning them on is not an available fix.
- `MAIN_LINK_CTRL = 0xC0`: `FORCE_MN_READY` and `FORCE_M_N` are set; all four
  FIFO reset, refill and compensation bits are clear. By name, the bridge uses
  forced M/N values for its video clock and has FIFO recovery off. The forced
  values and their effect are unknown. These settings are the same in both
  states, so they could make the fault possible but do not tell the states apart.

`--video-path` now also reads the forced M/N values, and
`--sample-link-state N` counts repeated reads of `0x2284`.

### 0x2284 ruled out as a detector; forced M/N values read (2026-11-28)

200 samples per state, all in KWin's desktop mode:

| State | 0x11 | 0x12 | 0x13 |
|---|---|---|---|
| good | 5 | 136 | 59 |
| good, after another DPCY | 4 | 147 | 49 |
| cross-feed | 5 | 145 | 50 |

The distributions overlap, so `0x2284` does not separate the states. The
earlier single-read difference was ordinary toggling. The low byte of the
reported M also moves between `e0` and `e1`. All 20 config registers,
including the forced M/N values, are the same in all three captures.

Forced M/N, taking the `_3` register as the high byte, is `0x15FAAA/0x008000`.
Decoded like the reported M/N (x 270 MHz) that is 11.87 GHz, which is
impossible, so the format or units differ and the clock is unknown. All three
captures used the same host mode, so they cannot show whether these values
follow a mode change. `drm_modecycle.py --bridge` reads the registers after
each label, with the tested mode still active. It has been checked with
simulated reads only, not on hardware.

This cross-feed was labelled at `41 -> 73 Hz`, request 19.

### First --bridge run (2026-11-28): forced M follows the mode; panel went black

`drm_modecycle.py -n 60 --stop-on-bad --bridge` stopped after request 1
(46 Hz), labelled cross-feed. The panel was last reported as cross-fed before
the run, so **do not count this as a new fault or use it in the fault rate**.
The run captured 38 bridge values at 46 Hz:

| | Desktop, 143.18 MHz | 46 Hz, 113.97 MHz |
|---|---|---|
| Reported clock (M/N x 270 MHz) | 143.17 MHz | 113.96 MHz |
| Forced M | `0x15FAAA` | `0x115AAA` |
| Forced N | `0x008000` | `0x008000` |
| FIFO pre-filler | `0x01A4` | `0x01A4` |
| `MAIN_LINK_CTRL` | `0xC0` | `0xC0` |

- **Forced M changes with the host mode.** The theory that it is a fixed clock
  that ignores mode changes is wrong. Something updates it, probably the bridge
  firmware (not observed). The forced M ratio (1.2665) does not match the pixel
  clock ratio (1.2563), so the format is still unknown; more rates are needed.
- The FIFO pre-filler, the other config registers read, DSI hline (931), VFP
  (20) and `VID_MODE_CFG` (`0x3f01`) did not change. Only two modes were
  compared, both cross-fed or not known to be good at 46 Hz, so this says
  nothing about good versus bad.

**After the run the internal panel was black.** The script had exited, VT1 was
active, there was no leftover sleep inhibitor, eDP was connected, enabled and
DPMS on, KWin had it at 1080x1920 @ 60 Hz, and the backlight was set (49572 of
65535). The cause is unknown. `--bridge` was new in this run, both the register
reads and the daemon pause/restart, so the tool may have caused it. The daemon
was restarted straight after the VT switch, where its brightness command could
overlap KWin's modeset. It now waits 5 s. That is a precaution, not a proven
fix. This is also the first black panel outside an EC power cycle.

### Correction: which display went black is unclear (2026-11-28)

The section above says the **internal panel** went black after the `--bridge`
run. The user said "the main display", and later used "main screen" separately
from "the oled we're trying to fix". It may have been the external monitor.
Until the user confirms, do not treat it as an OLED or bridge event, or as
evidence that bridge reads or the daemon restart disturb the panel.

### Static after sleep/wake; GPU-side logs do not detect it (2026-11-28)

The OLED was static after a sleep/wake. `drm_modecycle.py -n 5` (no `--bridge`)
then started from static and stayed static through all five modes (43, 46, 49,
62, 59 Hz). **These are not five new faults**; leave them out of the fault rate.
The advertised link maximum was 4 x 5.4 Gbps, the known post-resume value; the
active link was 2 x 2.7 Gbps.

Today's labelled "after" snapshots (62 ok, 4 cross-feed, 6 static) have 65
logged DPCD/amdgpu fields. Leaving out time fields, **no single field has
static values that never appear in an ok snapshot**. One static record predates
the sleep, which helps separate static from post-resume effects. Combinations
of fields and cross-feed on its own were not tested, and five of the six static
records come from one continuous static state.

`decksight-anx-status.py --fault-flags N` reads the bridge's main-link, DP IP,
video, PLL and top-level interrupt/error flags. It has not run on hardware.
Reads may clear flags, and the bridge firmware may clear them first, so zero
does not prove that no error happened.

### Bridge error flags while static (2026-11-28): good comparison still needed

`--fault-flags 30` on a static OLED after sleep/wake and five mode changes.
Every register gave the same value in all 30 reads:

| Register | Value | Set bits (header names) |
|---|---|---|
| `MAIN_LINK_INTR0` `0x22C0` | `00` | none |
| `MAIN_LINK_INTR1` `0x22C4` | `44` | MSA_UPDATE, VOTING_ERROR |
| `MAIN_LINK_INTR2` `0x22C8` | `0C` | BE and BS count error in line |
| `MAIN_LINK_STATUS_0` `0x22F0` | `00` | none |
| `DPIP_INTR` `0x3320` | `0F` | align unlock, training fail, AUX error, format change |
| `VID_INT` `0x60C0` | `3A` | VSYNC_DET, V/H resolution changed, video type changed |
| `PLL_INTR` `0x7090` | `04` | APLL (audio) unlock |
| `DP_TOP INTR` `0xA048` | `80` | VIDEO_ON |

- FIFO overflow, FIFO underflow and VPLL unlock were **not set**. The bridge
  firmware may have cleared them earlier, so this does not rule them out.
- The values never changed, so either reads do not clear these flags or they
  are set again straight away. These reads cannot tell which. If the flags
  stay latched, the set bits may be left over from the sleep or mode changes.
- The line errors and VOTING_ERROR are candidates only. There is no good
  capture yet. A capture straight after DPCY is not a fair control by itself,
  because the re-init may clear old flags. It also needs good captures after
  ordinary mode changes and after sleep/wake.

The next `cycles.jsonl` entry (plain DPCY, ended ok) has `before` recorded as
`ok`, because Enter was pressed at the first prompt. The user had just reported
static. Until they confirm whether the OLED had already recovered, leave this
attempt out of the recovery counts.

### Correction: plain DPCY cleared static (2026-11-28)

The user confirmed that the OLED was static for the `--fault-flags` reading,
and that the DPCY cycle then brought it back good with no sleep in between. So
the `cycles.jsonl` entry for session `20261128-201541` should have `before` as
`static`, not `ok` (Enter was pressed at the prompt). The log itself is left
as recorded. This replaces the note above that left the attempt out.

Recovery attempts from a bad state so far:

| Method | Start | Good / attempts |
|---|---|---|
| plain DPCY | cross-feed | 2 / 3 |
| plain DPCY | static | 1 / 1 |
| full-rails | cross-feed | 1 / 1 |
| full-rails | static | 0 / 1 (became cross-feed) |

The flag reading from the good state after this cycle has not been supplied:
the second paste has the cycle output only, with no `--fault-flags` lines.

### Bridge error flags, static vs good (2026-11-28): one register differs

Good reading (`--fault-flags 30`) after the plain DPCY cycle that cleared
static. Each register again gave the same value in all 30 reads.

- **Seven of eight registers match the static reading**, including
  `MAIN_LINK_INTR1 = 44` (VOTING_ERROR) and `MAIN_LINK_INTR2 = 0C` (BE/BS line
  errors). Those bits are also set on a good panel, so their presence does not
  identify this static state. This does not show whether either is happening
  now, because the flags may be latched.
- **`DPIP_INTR` (`0x3320`): static `0F`, good `05`.** The extra bits when
  static are `ALIGN_STATUS_UNLOCK_INTR` (bit 3) and `AUX_CH_ERR_INTR` (bit 1).
  By name, both concern the incoming eDP link or its AUX channel.

This is one reading per state, with different histories: static followed a
sleep/wake and five mode changes; good followed a DPCY re-init and one eDP
restart. If the bits are latched, history alone could explain the difference.
It is not a detector, and it is not evidence that the eDP link causes the fault
(link status was healthy in the logged snapshots).

Next control: from the good state, run five mode changes and read again if the
panel stays good. If bits 3 and 1 are set on that good panel, they do not
identify the fault. If they stay clear, test good after sleep/wake, then static
or cross-feed without a sleep.

### DPIP_INTR ruled out; flag values do not separate the states (2026-11-28)

Control run: five mode changes from good (54, 41, 72, 68, 43 Hz), all labelled
ok, good on the desktop, no sleep. `--fault-flags 30` then gave
`DPIP_INTR = 0F`. **All eight registers match the static reading.** Bits 3
and 1 (`ALIGN_UNLOCK`, `AUX_ERR`) can be set on a good panel, so the values of
these flags do not identify the fault. The `05` after DPCY fits flags that
latch during mode changes and are cleared by the bridge reset.

Limits: latched flags record past events, so they cannot show whether an error
is happening now. Clearing them and watching for new ones would need writes
and has not been tried. Cross-feed was not sampled with `--fault-flags`. This
does not show that the bridge is healthy.

Today's labelled mode changes from a good start: 4 faults in 71 (about 1 in
18). This leaves out the runs that started bad, and the one unlabelled change
where the user quit, which may have been a fault. At that rate 30 clean trials
happen by chance about 18% of the time, so the old DPMS result (0/30) is **weak
evidence** that restarting video at the same timing is safe. 60 clean trials
would happen by chance about 3% of the time, and 100 about 0.3%.

### What the developer has said, and what it means for a lock (2026-11-28)

**Discussion #60 (2026-07-26, whole thread read).** Asked for a 60 Hz-locked
BIOS, ShadeTechnik replied "you are drawing the wrong conclusions", said "The
only refresh rate in the current EDID is 60hz", and said 80 Hz is "all
gamescope stuff", changed in the Lua file. Asked what does trigger the fault,
they gave no answer in the thread. They do **not** give a cause, or say whether
one fixed timing would help. The note above that the developer says timing
changes will not fix the issue properly is **not supported by this thread**;
its source is unknown.

**Info page (read).** Does not mention the fault. It gives 75 Hz as about the
maximum stable rate because of MIPI bandwidth, says the bridge supports DSC
but the Deck does not have it enabled, and calls DSC hard to get working. It
says the BIOS EDID will include 60 and 80 Hz (2025-02-25), which conflicts with
#60. The r04 EDID has only 60 Hz, which agrees with #60.

**Known-issues page: not read directly; its text did not load.** A search
summary says "wrong color on initialization" was improved on 2025-06-19,
was still listed on 2025-08-12, and that the listed issues are not hardware
issues and will be fixed by BIOS or software updates. Triggers (wake, mode
changes, Game UI to Desktop), the one-third figure and the sleep/wake
workaround come from this repository's older notes and were not re-checked. The
one-third figure is from before the 2025 improvement, so it is not a current
rate.

**ShadeTechnik's own commits.** `fae5949` (2025-09-01) added "Omitted RRs with
less stable inits" and "vsync increase seems to improve init sync", and changed
vsync/vbp from 10/42 to 14/61. So they suspected that rate and blanking affect
init. The list in that commit still has every rate from 40 to 80 Hz, so the
"omitted" comment does not match it. `6829a1f` (2025-08-25) changed only the
front porch to set the rate (keeping the pixel clock nearly fixed, if used as
gamescope intends) and was reverted the next day; the reason is not recorded.

**Two different locks.**
- A **BIOS lock** would not change the mode list: the BIOS EDID is already
  60 Hz only, and gamescope creates the other modes. `SW_PANEL_FRAME_RATE = 80`
  in the OCM table is a separate bridge setting, not an EDID mode; its exact
  effect is unknown.
- A **single host timing** in both sessions has not been tested. `de80bb9`
  (2026-06-30) only capped the list to 40-60 Hz, so it still allowed 21 rates,
  and its 60 Hz timing still differed from the EDID's. The installed file now
  matches the repository copy and offers 40-80 Hz.

A single timing can only remove timing changes between modes. It cannot
address init on boot or wake.

### Replacing the EC's panel table without flashing (2026-11-28)

**Status: works in emulation against the real EC code. Not run on hardware.**

The earlier conclusion that burst mode cannot be tried without a firmware
image assumed that the EC's power-up table could not be intercepted. Linux can
write EC RAM, so it may be possible:

1. State `07` sends 21 (register, value) pairs, one per tick, with the two
   notify writes last (pairs 20 and 21). That leaves about 19 ms to pause it
   using the EC's own delay counter (`0x0FD5`, one byte write).
2. Park in `0x16`, where the mailbox works. The mailbox and state `07` both
   send bytes with the same EC routine (`0xF0CF`).
3. Send the 19 settings, read every one back, then send notify.
4. Continue at `08` with the stock 200-tick delay.

If the pause is late, nothing is replaced. The two EC routines were only found
as calls from the main loop (`0x3068`, `0x3221`), not from interrupt code. That
is a static search, which can miss indirect calls.

**Emulator** (`tools/bios/ec8051.py`): runs r04 EC copy 1. An unmodified DPCY
cycle reproduces the logged state order and, up to `0A`, its timing to within
about 10 ms. Bridge replies, GPIO and transfer times are simulated, so it says
nothing about how the bridge or the panel behaves. Which EC copy the Deck runs
is unknown. The copies differ in the panel command table, which this does not
replace.

**Tests** (`tools/test_ec_takeover.py`): 12 pass, with 100 random timings for
the main takeover tests and fewer for the slower ones. Host accesses land in
the middle of EC routines. With random host stalls of up to 100 ms, 40 runs
replaced the whole table, 60 missed and used the stock table, and none sent a
mix. Faults and interruptions at each tested step recovered to r04's table.

Deliberately removing safety checks first showed that three of five were not
being tested, so the tests were strengthened. Those that were then caught:
notify not yet sent, stale mailbox request, read-back, and resume state. The
low-byte check in `release()` is a second safeguard (a wrapped delay is also
corrected). The index reset was not caught when removed, and was not re-tested
after panel-off commands were added to the recovery check. The tests also
found that `0x18` was not handled, which is now fixed.

**Corrections:** `0x18` is a failure state where the EC stops (reached, for
example, when `0B` times out waiting for the bridge), not a mailbox state. The
earlier statement that every failure path ends in `0x16` is wrong. `0x19` is
the idle state after a mailbox request.

**Order for hardware tests** (`tools/decksight-panel-override.py`): `control`
first (r04's table unchanged), and burst only if control works. Success for
control is `result: replaced`, `0xB1 = 0x44`, and the same DSI values as
before. Burst counts as applied only if the DSI `VID_MODE_CFG` low bits change
to 2 or 3; `0xB1 = 0x48` alone does not show that. Applying it is not a fix:
that needs a fault-rate comparison (baseline 4 in 71).

### EC table takeover: control run worked on hardware (2026-11-28)

`decksight-panel-override.py control`, first attempt, `result: replaced`:

- Paused in state `07` at record 0 of 21, before notify.
- All 19 settings were sent and read back correctly, then notify was sent.
- Resumed at `08` and ran `09 → 0A`, then the automatic eDP restart, then on to
  `16` in 3.29 s after the handover. The 203 ms in `08` matches the stock
  200-tick delay.
- Afterwards `0xB1 = 0x44`, `VID_MODE_CFG = 0x3f01`, packet size 1080,
  HSA/HBP/HLINE 1/18/931: the usual r04 values.

This shows that the pause, mailbox writes, read-back and handover all work on
the real EC, and that the bridge still starts up with that sequence. The values
were the same as stock, so it **does not show that the bridge applies changed
values** sent this way. Burst tests that: it only counts as applied if the
`VID_MODE_CFG` low bits become 2 or 3. The OLED's state after this run was not
reported. Reverting from burst has only been tested in the emulator.

### Burst mode applied at runtime, without flashing (2026-11-28)

`decksight-panel-override.py burst`: `result: replaced`, all 19 settings read
back, EC back at `16`. **The bridge is using burst mode:**

| | Non-burst (control) | Burst |
|---|---|---|
| OCM `0xB1` | `0x44` | `0x48` |
| DSI `VID_MODE_CFG` | `0x3f01` | **`0x3f02`** |
| HSA / HBP / HLINE | 1 / 18 / 931 | 2 / 22 / 1118 |
| Packet size | 1080 | 1080 |

HLINE is counted in lane byte clocks and rose by a factor of 1.20. If the line
time did not change, the link went from about 1.17 to 1.40 Gbps per lane. That
is an estimate, not a measurement. It would give burst mode some slack in each
line, but a faster link could also be less reliable.

This replaces the earlier conclusion that burst mode needs a firmware image.
It also shows that the bridge applies values changed by the takeover. The user
typed `keep`, so burst mode was left on. The OLED's picture was not reported,
and going back to r04's settings has not been tried on hardware.

**This does not show that burst mode prevents the fault.** Next: the mode-cycle
test with burst still on, checking afterwards that `VID_MODE_CFG` is still
`0x3f02`. Any sleep or DPCY cycle restores r04's table, which would make the
results invalid. Baseline: 4 faults in 71 labelled changes.

### Burst mode does not prevent cross-feed (2026-11-28)

`drm_modecycle.py -n 60 --stop-on-bad` with burst on: 11 ok, then
**cross-feed on request 12** (`51 -> 71 Hz`). Afterwards `VID_MODE_CFG` was
still `0x3f02` and HSA/HBP/HLINE 2/22/1118, so the run counts. Non-burst mode
is not required for the fault. One fault in 12 is too few to say whether burst
changes the rate (baseline 4 in 71).

### New candidate: the bridge's 80 Hz setting (2026-11-28)

`SW_PANEL_FRAME_RATE` (`0x9D`) is 80 in r04 and 60 for the stock LCD. It is
separate from the EDID and gamescope modes discussed in #60. Byte clock =
HLINE 931 x 1956 lines x frame rate. **If the bridge fixes its lane clock from
this setting**, one host line lasts this many byte clocks (HLINE is 931):

| Host mode | Set to 80 Hz | Set to 60 Hz |
|---|---|---|
| Desktop/EDID 60 Hz (1956 lines) | 1241 | **931.0 (match)** |
| Lua 58 Hz (1998 lines) | 1257 | 943 |
| Lua 60 Hz (1998 lines) | 1215 | 911 (too short) |
| Lua 80 Hz (1998 lines) | 911 (too short) | 684 (too short) |

None of the modes checked matches r04's 80 Hz setting. The 60 Hz match is
expected from the arithmetic (same rate, same line count); it is not evidence
by itself. The assumption is unproven: HLINE stays 931 in different host modes,
which also fits a lane clock that follows the host, and forced M does change
with the mode. A fixed lane clock at 60 Hz would be about 0.87 Gbps per lane
rather than 1.17, which would also ease signal-integrity limits.

Test: the new `rate60` profile changes only `0x9D` (80 to 60). Use EDID
porches (H 32/8/100, V 8/2/26) at 40-60 Hz only. Game Mode timings (1998 lines)
may be too fast at 59-60 Hz, and all rates above 60 Hz would be. Today's
baseline does not match these conditions (2 in 33 with a target of 60 Hz or
less, Lua timings), so a clean run also needs a `control` run with the same
host modes. Emulator tested only; not run on hardware.

### First rate60 run: applied, still cross-fed; first hardware revert worked (2026-11-28)

Started from a cross-fed OLED (left over from the burst test).
`decksight-panel-override.py rate60`: `result: replaced`, `0x9D = 60`,
`0xB1 = 0x44`, `VID_MODE_CFG = 0x3f01`, HSA/HBP/HLINE 1/18/931. **The colour
cast was still there.** Enter at the prompt ran a stock cycle, which restored
`0x9D = 80`, and **the OLED came back good**. The mode-cycle test was not run.

- **The automatic revert works on hardware**, at least from `rate60` (the first
  hardware test of it).
- The user reported only the colour cast with `0x9D = 60`, so the panel showed
  a picture at that setting. A good picture has not been seen yet.
- The other DSI values read were the same at 60 and 80. HLINE is a count of
  byte clocks, not a clock speed, so this **does not show whether the lane
  clock changed**. The fixed-clock assumption is still untested, and a stored
  `0x9D = 60` does not prove that the bridge uses it.
- `rate60` did not clear an existing cross-feed in this one start. That is not
  evidence about prevention, or that r04's 80 Hz setting is better: every
  restart can come up good or bad, and plain DPCY has also failed to clear
  cross-feed. This is one restart with each setting.

Stock cycles from a bad state have now ended good in 4 of 5 attempts (3 of 4
from cross-feed, 1 of 1 from static). `rate60` from cross-feed: 0 of 1.

### rate60 does not prevent cross-feed either (2026-11-28)

`rate60` from a good start: applied (`0x9D = 60`), good picture, kept. Then
`drm_modecycle.py -n 60 --stop-on-bad` with EDID porches at 40-60 Hz only:
15 ok, then **cross-feed on request 16** (`51 -> 49 Hz`). The user reported no
sleep or other tool in between. The capture afterwards showed `0x3f01` and
1/18/931; it does not read `0x9D`.

| Setup | Faults / changes | 95% range |
|---|---|---|
| r04 settings, Lua timings, 40-80 Hz | 4 / 71 (5.6%) | 1.6-13.8% |
| burst, Lua timings, 40-80 Hz | 1 / 12 (8.3%) | 0.2-38.5% |
| rate60, EDID porches, 40-60 Hz | 1 / 16 (6.2%) | 0.2-30.2% |

**None of these is needed for the fault:** non-burst mode, the bridge's 80 Hz
setting, the Lua porches, or host rates above 60 Hz. Each could still affect
how often it happens: the ranges are wide, and each run stopped at its first
fault. The similar rates do not show that the settings make no difference.

What every one of these faults had in common is that the host changed timing
and the eDP video restarted, while the EC did not re-initialise the panel (as
seen in an earlier fault). The next test separates those two: `--same-mode`
turns the eDP output off for 1 s and back on with one fixed timing that
matches the EDID's clock and totals. Dry run only so far. Sleep/wake faults
need their own test either way.

### A video restart with identical timing triggers cross-feed (2026-11-28)

A stock DPCY cycle cleared the previous cross-feed and put r04's settings
back. `drm_modecycle.py -n 60 --stop-on-bad --same-mode` then turned eDP off
for 1 s and back on at the same 60 Hz EDID timing each time: 15 ok, then
**cross-feed on restart 16**.

- **The host timing does not have to change.** Restarting the eDP video is
  enough, so a 60 Hz lock or one shared timing cannot fully prevent the fault.
  It could only reduce the number of restarts.
- The old DPMS result (0 in 30) did not show that restarts are safe. At about
  6% per restart, 30 clean trials would happen by chance about 15% of the time.
- 1 in 16 is not a precise rate. It does not show that timing changes have no
  effect on how often the fault happens.
- This test does not show whether the bridge transmitter or the panel receiver
  goes wrong. Both see the DSI link restart if the bridge stops it along with
  the eDP video, which has not been confirmed.

Stock cycles from a bad state have now ended good in 5 of 6 attempts (4 of 5
from cross-feed, 1 of 1 from static).

### How the EC starts panel video, and a DSI-only restart (2026-11-28)

Running r04 EC copy 1 in the emulator shows the order of its bridge writes:

1. `1C` (power-off): display off (`28`), 64 ms, enter sleep (`10`), with video
   still running.
2. `11`: `0xC0:0x34` (`MODE_CFG`) = 1, so the DSI host enters **command mode**.
3. `13`: the whole panel init table, ending in display on.
4. `15`: `0xC0:0x34` = 0, back to **video mode**.

So the EC sends the panel init in command mode and starts video to the panel
only afterwards. The earlier idea that init runs during live video was wrong.
Whether the bridge also stops and restarts its DSI output when eDP restarts
(mode changes or `--same-mode`) has not been observed. The EC's panel init is
not known to run again at that point.

`tools/decksight-dsi-restart.py` restarts only that side, using the mailbox's
32-bit write, which uses the same EC routine (`0xF129`) as the EC's own writes:

- `video`: `0x34` = 1, 30 ms, then `0x34` = 0. The panel is not reset.
- `panel`: the EC's off commands, 150 ms, command mode, r04's init table, then
  video mode. Power stays on.

Neither touches eDP, bridge power or the EC state machine. In the emulator, the
registers and values written by `panel` match the EC's, in order. Differences
from the EC: no power cut, mailbox writes are spaced further apart, and the
added 150 ms wait. `tools/test_dsi_restart.py` (5 tests) also checks that video
mode is restored after a failure or Ctrl+C at any write. That assumes a working
mailbox and a running process: it cannot cover SIGKILL, a crash or a stuck
mailbox. Not run on hardware. Whether the panel tolerates either action is
unknown, and what `MODE_CFG` does is inferred from the DesignWare layout.

How to read the results (the bridge and panel interact, so neither result is
proof on its own):
- From **bad**, `video` clears the fault: restarting DSI video is enough to
  change the state, without a panel or eDP reset.
- From **good**, `video` causes the fault: the DSI restart alone can trigger
  it, with no eDP restart. A long clean run would point upstream, or to
  something else that an eDP restart does.
- From bad, only `panel` clears it: points to panel state. It also restarts
  DSI video, so compare it with enough `video` tries first.

### BREAKTHROUGH: a DSI-only restart both causes and clears the fault (2026-11-28)

`decksight-dsi-restart.py video` on hardware (r04 settings; only `0xC0:0x34`
written: 1, 30 ms, 0):

- From cross-feed: cross-feed after restarts 1-5, then **good on restart 6**.
- From good: good on restart 1, then **bad on restart 2**. The user saw a
  **blue cast**, unlike the usual green/yellow cast. The log says `cross-feed`
  because there was no blue label yet.

The tool does not touch the eDP link, the EC sequence, bridge power or panel
power, and sends no panel commands. So **stopping and restarting the DSI
host's video output is enough to change the state in both directions.** A
fault in the eDP link or a missed panel re-init is not needed. This does not
show which side of the DSI link goes wrong: the bridge transmitter (host or
PHY) and the panel receiver both take part in a video start. It also does not
prove that faults after an eDP restart or a sleep use the same mechanism, but
it is now the leading explanation.

Eight restarts are too few for a rate. They also do not show whether each
start is independent: the OLED stayed bad after 5 of 6 restarts from a bad
state. This forced stop can land mid-frame, so its fault rate may differ from
that of natural restarts.

More than one colour cast fits several possible lane or byte alignments (the
per-lane slip idea above), but does not prove it.

**Next:** measure the fault rate with r04's settings using `video --repeat 30
--no-stop`, then compare one setting at a time. Variants change one DSI host
register while video is stopped, check that it stuck, and put it back on exit:

- `noncontinuous` (`0x94`: 1 to 3). Linux uses a non-continuous clock with
  ICNA35xx panels, though apparently in command mode.
- `stopwait` (`0xA4`: 3 to 0x2003). r04's `PHY_STOP_WAIT_TIME` is 0; Linux's
  `dw-mipi-dsi` driver uses 0x20.

The register meanings come from the Linux DesignWare layout and have not been
confirmed for this bridge. Neither variant has run on hardware. The bridge
firmware may also overwrite these registers when eDP restarts, so even a good
result needs a check after a real mode change and after sleep.

### The picture is also shifted, and a DSI host reset test (2026-11-28)

After the last DSI-only restart test (the one that ended with the blue cast),
the user noticed that the picture had "rolled around by a few pixels": the
application menu was visible on the bottom of the OLED. Not known yet: where
that menu normally sits, how many pixels it moved, whether the shift began
with the blue cast, and whether naturally occurring faults are shifted too.

- The panel scans in portrait, so its lines run vertically in landscape. If
  content wrapped from top to bottom, the offset is **along each line**. A
  sideways wrap would mean whole lines are offset instead.
- Both earlier DCS reads also moved the top of the image to the bottom, and
  **left the colour fault unchanged** (see the 2026-10-01 section). So the
  shift and the colour fault can change separately, and may not share a cause.
- **Idea:** switching `MODE_CFG` mid-line may leave part of a line in the DSI
  host's buffers, which would offset the lines that follow. The EC and our tool
  both switch modes without a host reset. Linux's `dw-mipi-dsi` driver holds
  the core in reset (`PWR_UP = 0`) while it changes mode (from memory, not
  re-checked). The Analogix header (`chicago_registers.h`) also names
  `0xC0:0x04` `PWR_UP`.
- **Limits:** a whole-stream byte shift turns red into green or blue, not the
  red-to-yellow seen in the usual cast. Leftover data alone does not explain
  the usual cast; a per-lane offset fits it better. What a host reset clears on
  this bridge, and whether its settings survive one, is unknown. **The shift
  and the blue cast may be side effects of our forced mode switch**, which
  means this reproducer may not match the natural fault exactly. It did clear
  a naturally triggered cross-feed, but whether that good picture was shifted
  was not recorded.

`--host-reset` is now an option: `34 = 1`, 30 ms, `04 = 0`, 5 ms, `34 = 0`,
`04 = 1`. It sends nothing unless `0x04` reads 1, and after any failure or
Ctrl+C it restores and checks both video mode and `0x04 = 1`. Labels can now
end in `r` for a shifted picture, which counts as bad. 10 tests pass, with a
simulated bridge for the failure cases. Not run on hardware.

### Each DSI-only restart shifts the picture further (2026-11-28)

Sleep/wake brought the OLED back good and removed the earlier wrap. Then
`video --repeat 30 --no-stop` with r04's settings. Labels: 4 ok, 8 ok+shifted,
15 blue+shifted, 2 blue, 1 cross-feed+shifted. The unshifted labels are not
reliable: the user said the first tests were shifted too, before they noticed
the `r` option. They also saw a purple cast, which had no label yet, so some
blue labels may have been purple. Ignoring shift: 12 normal, 18 with a cast.

- **The shift builds up.** The user reports that the picture moved up by a few
  pixels on every restart. After 30, the top 20% of the screen was at the
  bottom. That is roughly 216 of 1080 pixels, or about 7 per restart if steady.
  It is an estimate by eye, not a measurement. Since the panel's lines are
  vertical in landscape, this is an offset **along each line**.
- The offset carries over from one restart to the next, so something is not
  reset when `MODE_CFG` changes. Leftover data in a buffer, or an out-of-step
  read/write pointer, would fit. Where that is (bridge video FIFO, DSI host
  buffer or panel) is unknown. Sleep/wake clears it.
- Several casts (blue, purple, green/yellow) fit changing byte or lane
  alignments, but the colour changes were not matched to the size of each
  shift. A whole-stream byte shift still does not explain red to yellow.
- **This is not a faithful reproduction of the natural fault.** About 60% of
  these restarts had a cast, against about 6% of mode changes or eDP restarts,
  and the usual cast was rare. No shift has been reported with a natural fault,
  but nobody has checked for one. The "BREAKTHROUGH" section above overstated
  this. What still stands is that a DSI-only restart can change the alignment
  and colours, and that one cleared a natural cross-feed (whether that picture
  was shifted was not recorded). Natural restarts may have a smaller version of
  the same problem, but that is unproven.

Next: `--host-reset` from a normal picture. If the shift stops, the reset
clears the state that builds up. If not, the bridge video path is next
(`RST_VID_RESET`/`RST_MAINLINK_RESET` in `0xA01C`, FIFO recovery bits in
`0x209C`, none of them tried). Ask before writing to those.

### The DSI host reset: 10 of 10 clean restarts (2026-11-28)

After a sleep/wake gave a normal picture, `decksight-dsi-restart.py video
--repeat 10 --no-stop --host-reset` gave **10 of 10 good, with no cast and no
shift**. Without the reset, 18 of 30 had a cast and the shift grew throughout.
For the casts alone, one-sided Fisher p = 0.0008, assuming that restarts are
independent. They may not be, and the runs were not alternated. Each reset run
passed its read-back checks (video mode, and `PWR_UP = 1`).

- Resetting the DSI host core while video restarts **stopped the casts and the
  growing shift that our forced restarts cause.** So the state that builds up
  is cleared by the reset, either directly or as a side effect. The reset also
  changes how DSI output stops and starts, so this does not prove where that
  state is held, or that it is leftover FIFO data.
- 0 bad in 10 still allows a bad rate of up to about 26% (95% upper limit).
- **It has not been tested on the natural fault.** Our restarts differ from it
  (see above), and every reset here started from a good picture. Next: does
  the reset clear natural faults, and do mode changes followed by a reset stay
  good?

`drm_modecycle.py` now has:
- `--host-reset on-bad`: after a bad label, reset and label again, in the same
  mode, before KWin can change it. Records each before/after result and
  carries on if the reset worked.
- `--host-reset always`: reset after every mode change, before labelling. This
  tests what a service would do.

Both pause the brightness daemon. The reset function was checked with a
simulated bridge (success, mailbox failure, unexpected register value). The
new mode-change code has not run on hardware.

### The DSI host reset did not clear a natural fault (2026-11-28)

`drm_modecycle.py -n 60 --stop-on-bad --host-reset on-bad`, r04 settings: 30 ok,
then **cross-feed on request 31** (`43 -> 65 Hz`). The reset ran in that same
mode with no error, so its read-back of video mode and `PWR_UP = 1` passed.
**The OLED was still cross-fed** (1 attempt, 0 cleared). Whether the picture
was shifted was not reported. No reset ran before the fault, so this run counts
towards the normal-settings rate: 5 faults in 102 mode changes.

- **One host reset is not a reliable fix for the natural fault.** One attempt
  cannot rule out that it sometimes works.
- It stopped the casts and growing shift caused by our forced restarts (10 of
  10), but not this natural fault. They are probably at least partly different
  problems, as suspected. The forced restart **without** a reset is not a valid
  stand-in for the natural fault when testing fixes.
- The natural state survived a DSI host core reset. It could be held before
  the host (bridge video path), after it (D-PHY), or in the panel. This does
  not say which. Register read-back does not show that a reset cleared
  everything inside the host.
- Earlier, plain DSI restarts did change a natural cross-feed to normal colours
  (on restart 6). Those restarts also shift the picture, so they may have moved
  the alignment rather than fixed the cause. Whether that picture was shifted
  was not recorded.
- Running the reset after every mode change (`always`) is now a lower priority.
  It uses the same reset, though it would run before a fault is seen. It should
  not be turned into a service on this evidence.

Next, on the same kind of natural fault: up to 10 resets, then (if still bad)
up to 10 plain restarts, recording colour **and** position each time. No new
registers are needed.

### A natural fault has no shift, and the host reset cleared it on the 5th try (2026-11-28)

This is the same fault as above (request 31, `43 -> 65 Hz`). It was still there
after KWin's mode change back to the desktop. The user reported the usual
**green/yellow cast with the picture in its normal place**.

`decksight-dsi-restart.py video --repeat 10 --host-reset`: still green/yellow
after restarts 1-3, then **normal colours and position on restart 4**. With the
earlier reset in the mode-cycle test, 1 of 5 resets cleared this fault. The
plain restart comparison was not needed, so it was not run.

| Host-reset restart from | Bad afterwards |
|---|---|
| good (10 forced restarts) | 0 / 10 |
| bad (this natural fault) | 4 / 5 |

One-sided Fisher p = 0.004, if the tries are independent. All of the bad starts
come from one fault, and all of the good starts from one run, so this is
suggestive only.

- **Natural fault: wrong colours, no shift.** This is the first time its
  position was checked. The shift seen earlier came from our plain restarts,
  which are a poor stand-in for this fault.
- **The outcome seems to depend on the state before the restart.** That argues
  against "every start is an independent dice roll". Something may usually
  survive a DSI host reset, but sometimes change when video restarts.
- A single clear can be luck, and the host reset may not have caused it: the
  video restart that comes with it could have.
- Not established: where that state is held. Candidates are the D-PHY (including
  clock-lane or lane alignment that persists while the clock runs), the panel
  receiver, and the bridge's earlier video stages. `LPCLK_CTRL = 1` means a
  continuous clock has been requested. Whether the clock lane really keeps
  running through a host reset has not been measured.
- As a manual recovery tool, host-reset restarts are quicker than DPCY, have
  shown no shift so far, and can be repeated until the picture is normal.
  This is not a fix.

### The host-reset restart reproduces a fault that looks natural (2026-11-28)

Three more `video --host-reset` runs from good: 10/10 good, 10/10 good, then
**green/yellow cast, not shifted, on restart 1** of the third. Totals for
host-reset restarts with r04 settings (restart log only):

| Start | Bad afterwards | Shifted |
|---|---|---|
| good | 1 / 31 (3.2%) | 0 |
| bad (one natural fault) | 3 / 4, or 4 / 5 with the mode-cycle reset | 0 |

- The same cast with no shift, at a rate similar to mode changes (5 in 102,
  4.9%). One event is too few to show that the rates or causes match, but this
  is a **much better stand-in for the natural fault** than plain restarts.
- The tool does not touch eDP, EC state, panel commands or power. So **a DSI
  video restart with a host reset is enough to produce this picture.** That
  supports a fault that starts between the bridge's DSI output and the panel.
  It does not show that natural faults start there, or which side is at fault.
  DSI timing relative to the incoming video may also matter.
- The OLED was left in this state for the next test.

**Clock restart test (the user agreed to it; not run on hardware).**
`--clock-restart` sends: `34=1`, 30 ms, `94=0`, 10 ms, `94=1`, 10 ms, then the
same host-reset sequence (`04=0`, 5 ms, `34=0`, `04=1`). The order described to
the user had the reset between stopping and starting the clock. It was changed
so that the tested host-reset sequence stays intact and video still starts as
the reset is released, which avoids bringing back the shift. The registers and
values are the same.

It reads `PHY_STATUS` (`0xB0`) at four points: video stopped, clock off, clock
back on, and in host reset (which adds one read's delay to the reset). In the
Linux DesignWare layout, bit 2 means the clock lane is stopped; this is not
confirmed on this bridge, and reads may not be valid during reset.
- Stopped after `94=0`: the clock restart did what was intended.
- Already stopped before that, or stopped in host reset: the existing sequence
  may already restart the clock, so this test would add little.
- Never stopped: it is not a valid clock-restart test, whatever the picture.

14 tests pass on a simulated bridge, including an error or interrupt at every
write and a failure at each status read. They cannot test the real clock or
how the panel reacts to losing it.

### The host reset already stops the clock lane, and the fault survives it (2026-11-28)

**Second bad episode** (green/yellow cast caused by a host-reset restart):
`video --host-reset` left it bad twice, then cleared it on restart 3.

**First clock restart** (from good, one try): the panel coped and stayed good.
`PHY_STATUS` readings:

| Stage | Value | Clock lane |
|---|---|---|
| video stopped | `0x1fb8` | running |
| clock off (`94 = 0`) | `0x1fbc` | stopped |
| clock back on (`94 = 1`) | `0x1fb8` | running |
| in host reset (`04 = 0`) | `0x1fbc` | stopped |

Only bit 2 changes, exactly with `0x94`. That supports the Linux layout for
that bit and confirms that `0x94` controls the clock lane. By the same layout,
all four data lanes are in the stop state at all four stages.

- **The normal host reset seems to stop the clock lane too**, so
  `--clock-restart` adds little. The in-reset reading is less certain (the
  status may not be live during reset), but it matches the clock-off value.
- If so, the fault survived restarts in which the clock lane and all four data
  lanes stopped. A clock lane that simply keeps running through the reset is
  **unlikely to be what preserves the fault**. Lane status was only read in
  the one good run, not in the bad ones.
- Stopped lanes do not mean the PHY was reset: its PLL, serialiser or
  calibration state may be kept. The panel's receiver may also keep state.

Host-reset restarts so far, two bad episodes (not counting `--clock-restart`):

| Start | Bad afterwards |
|---|---|
| good | 1 / 31 |
| bad | 6 / 8 (includes the mode-cycle reset) |

One-sided Fisher p = 0.00006, if tries are independent. The second episode
agrees with the first: **a bad state usually survives a host reset** (2 of 8
cleared).

Stock DPCY cycles cleared 5 of 6 bad states, against 2 of 8 for the host reset
(p = 0.05: suggestive, with different faults and conditions). DPCY also
re-initialises the panel, cuts bridge power (GPI6), reloads the bridge
firmware's settings and restarts eDP. To split those, next is `panel
--host-reset`: the EC's panel-off and init commands (no power cut) followed by
the host reset. It uses no new registers and has 15 passing simulated tests.
Not run on hardware. If it clears bad states far more often than the host
reset alone, that points to panel state. If not, a D-PHY reset (`0xA0`) or the
bridge's video resets (`0xA01C`) are next (ask first).

### Panel restart with host reset: panel copes, and it cleared a fault first time (2026-11-28)

`panel --host-reset` (the EC's panel-off and init commands plus the host reset,
with no power cut):
- From good, one try: **the panel restarted normally** and stayed good.
- A third bad episode came from `video --host-reset`, on restart 23 from good.
  The user labelled it green/yellow without a shift. **One panel restart
  cleared it.**

`video --host-reset` from good is now 2 bad in 54 (3.7%), counting all runs.

- One first-try clear is not proof: at the host reset's rate (2 of 8 tries), it
  would happen by chance about 25% of the time. More separate faults are
  needed.
- If it keeps clearing faults much more often than the host reset alone,
  something in the panel off/init sequence matters. That would suggest state
  in the panel receiver, but the action also adds delays and a longer time
  with video stopped, so it would not prove it. A timing-only control would be
  needed.

**Clearing a fault is not enough for an automatic fix.** There is no detector,
so a service would have to run after every video start, usually from a good
picture. If a panel restart itself goes bad about 3.7% of the time, as video
restarts do, running one after each start would leave about the same final
fault rate. So its own good-to-bad rate decides whether it is useful. Next:
`panel --host-reset --repeat 60` from good. 60 clean restarts would happen by
chance about 10% of the time at 3.7%, and 100 about 2%.

### 60 clean panel restarts (2026-11-28)

`panel --repeat 60 --host-reset` from good, r04 settings: **60 of 60 good**, with
no shift or other fault labelled. With the earlier single try, panel restarts
from good are **0 bad in 61** (95% upper limit 4.8%).

- If the true rate were 3.7% (video + host reset, 2 in 54), 61 clean restarts
  would happen by chance about 10% of the time; at 4.9% (mode changes, 5 in
  102), about 5%. Compared directly, the differences are **not significant**:
  one-sided Fisher p = 0.22 against video + host reset, and 0.09 against mode
  changes. So this is encouraging, not proof that its rate is lower.
- The restarts ran back to back at one host mode (the desktop's). A real mode
  change also restarts eDP and the bridge's video path before ours would run.
- Clearing a bad state has only been tried once (1 of 1), on a fault caused by
  `video --host-reset`, not by a mode change.

**Next, on real mode changes:** `drm_modecycle.py --restart panel` (default is
`video`) now works with `--host-reset`:
- `on-bad`: how often does one panel restart clear a fault from a mode change?
- `always`: mode change, then panel restart, then label, as a service would do.
  If it made no difference (4.9%), 60 clean would happen by chance about 4.9%
  of the time, and 120 about 0.24%.

Simulated checks passed: the right writes for both actions, and, for a failure
at each write, an error reported with video mode and `PWR_UP = 1` restored. The
panel option in the mode-change tool has not run on hardware.

### The panel restart cleared every natural fault tried (2026-11-28)

Both runs used r04 settings, Lua timings (40-80 Hz), `--restart panel`, and no
BIOS change. No restart reported an error.

**`--host-reset on-bad`, 60 changes:** 3 faults, on requests 40 (`60 -> 45`),
45 (`53 -> 65`) and 57 (`58 -> 46`), all cross-feed. **One panel restart cleared
each one.** Normal rate, counting these: 8 faults in 162 changes (4.9%).

**`--host-reset always`:** stopped after 54 changes (`79 -> 63`) on a
`cross-feed` label. The user says they saw the cast and pressed C, but it had
already cleared. In this mode the tool waits 1.5 s before its restart, so the
cast was probably a natural fault that the restart then cleared. The log can't
confirm that: only the one label was recorded, and it is left as it is. On
the user's account, all 54 final pictures were good.

| Measure | Result |
|---|---|
| Labelled bad states cleared by one panel restart | 4 of 4 (3 natural, 1 from `video --host-reset`) |
| Same, video restart + host reset (per try) | 2 of 8 (one-sided p = 0.03) |
| Good picture after a panel restart | 119 of 119 on the user's account (95% upper limit on bad: 2.5%) |
| Same, against 8 in 162 normal changes | one-sided p = 0.011 |
| If the last label is counted as bad | 1 bad in 119, p = 0.051 |

The 119 are 61 from good, 1 stand-in fault, 3 natural faults and 54 from the
`always` run. They mix starting states and were not randomised, the groups are
small, and p-values assume independent trials. The normal rate was not measured
in alternation with the restarts.

**Conclusion:** the panel off/init sequence plus the host reset is the best
candidate fix. It **corrects the picture after a video start; it does not stop
the fault from happening**, so a fault can be visible until the restart runs.
Why it works is not established: panel receiver state fits, but the sequence
also adds delays. Not tested: sleep/wake, boot, Game Mode, long-term use (each
restart is an extra panel off/on cycle), and natural static.

### Service prototype (2026-11-28; not installed, not run on hardware)

`tools/decksight-panel-service.py`:
- Detects starts with a trace probe on amdgpu's `link_set_dpms_on` (present in
  the running kernel), in its own trace instance. The probe tries to record the
  signal type (128 = eDP, from memory of `signal_types.h`) to ignore external
  displays. If the kernel refuses that form, any display start counts.
- Waits 1.5 s after the last start, and needs the EC awake and idle, its
  mailbox free, and eDP on. It gives up after 15 s.
- Stops `decksight-brightnessctrl` for the restart, then starts it again.
- Exits after three failed restarts in a row.
- `watch` only reports starts. `run` also restarts the panel.

12 tests pass (`tools/test_panel_service.py`). The kernel probe, systemd, a
real mailbox conflict and suspending part-way through a restart are not
covered. A kernel message (`DTM TA is not initialized`) appeared with 266 of
266 logged mode changes. It is a possible fallback trigger, but it may also
appear for other displays.

### Service probe failed with EINVAL: a bug in the tool, fixed (2026-11-28)

The first `decksight-panel-service.py watch` run could not add either trace
probe (`Invalid argument`) and exited without watching. It did not touch the
EC, the bridge or the brightness daemon. The kernel has the needed options
(kprobe and fprobe events, BTF arguments, module BTF), lockdown is off, and
`link_set_dpms_on` has one exact match.

Likely cause: Python's `open(path, "a")` seeks to the end of the file, which
some kernel files refuse, so the open failed before the probe was sent. The
same error was reproduced without root on `/proc/self/comm`, and a direct
`os.open(O_APPEND)` plus `os.write` worked there. The cleanup step had the same
bug, and it ignored the error. The tool now writes directly and never uses
`O_TRUNC`, because truncating `dynamic_events` removes every dynamic probe on
the system. If a probe is still rejected, it prints the kernel's `error_log`.

15 tests pass. The new ones cover a write to a real kernel file, no
truncation, and the error log. The earlier tests replaced the write function,
so they could not catch this. **Not yet confirmed on tracefs itself**: the
probe definitions could still be rejected for another reason.

### The service detects eDP starts on hardware (2026-11-28)

After the fix, `decksight-panel-service.py watch` added the filtered probe
("eDP only"). The steps were an idle wait, an eDP off/on, unplugging and
replugging the external monitor, and a sleep/wake. The user gave no exact
times, so the matches below follow the order of the steps:

| Time | Event | Likely step |
|---|---|---|
| 23:12:52 | signal 128 (eDP) | eDP off/on |
| 23:13:21 | signal 32, ignored | external monitor replugged |
| 23:13:47 | signal 128 (eDP) and signal 32, ignored | wake |

There were no other events. This confirms that the write fix works, that the
probe reads the signal type, and that 128 is eDP and 32 the external display
on this setup. The user said the OLED looked fine. Each step was only done
once, and `run` (which restarts the panel) has not been used yet. Game Mode
and boot have not been tested.

### First service run in Desktop mode (2026-11-28)

`decksight-panel-service.py run`, with r04 settings. First an eDP off/on, then
`drm_modecycle.py -n 60 --stop-on-bad --settle 5` with no restart option, so
only the service restarted the panel.

- **Detection:** 25 of 25 eDP starts (1 off/on, 23 mode changes, 1 return to
  the desktop) each led to one panel restart, 2-3 s after the start by the
  printed times. All reported success. External-display starts were ignored.
- **Time per restart:** 0.61-0.62 s (including pausing the brightness daemon),
  except the last, which took 1.39 s. The cause of that is unknown.
- **Pictures:** 22 ok, then `static` on change 23 (`40 -> 65 Hz`), where
  `--stop-on-bad` ended the run. The user said the static appeared "for a
  moment but was fixed, same as the colour shifts". The number of brief colour
  faults, the brightness results and the planned sleep/wakes were not reported.

**When the static cleared is not known:**

| Time | Event |
|---|---|
| 23:20:22.6 | change 23 began; the service saw the start at 23:20:22 |
| 23:20:24 | service restart finished |
| about 23:20:28 | labels accepted (presses before this are dropped) |
| 23:20:33.6 | log file last written (it is flushed straight after a label) |
| 23:20:33 | eDP start, probably the return to the desktop's mode |
| 23:20:36 | second service restart finished |

The service rounds its times down to whole seconds, so the 23:20:33 start fits
after the label.

- If the static cleared at the **first** restart, the service fixed it, and the
  label was for a fault that had already gone.
- If it was still there when X was pressed, **the first restart did not fix
  it**: that would be the first known failure of the panel restart. The mode
  change, the second restart, or both could then have cleared it.

It is not counted either way until the user says which. `drm_modecycle.py
--cleared` now adds an optional input (F or Left) for a fault that cleared
before it was labelled. It counts as a good final picture, and the four default
inputs are unchanged. It was checked with simulated input only.

### Service run, 60 mode changes: 60 good pictures, 4 faults cleared (2026-11-28)

`decksight-panel-service.py run` with `drm_modecycle.py -n 60 --stop-on-bad
--settle 5 --cleared` (r04 settings, Lua timings at 40-80 Hz, no restart option
in the tool): **56 ok, 4 `cleared`, none bad.** The cleared faults were on
changes 8 (`64 -> 68`), 42 (`50 -> 73`), 43 (`73 -> 71`) and 46 (`77 -> 42`).
`cleared` means the user saw a fault that had gone by the time they labelled
it. The type of each fault and the service's output for this run were not
supplied, so "cleared by one restart" relies on the service doing one restart
per start, as it did in the previous run. The user said "all good".

| Measure | Result |
|---|---|
| Good picture after a panel restart (all tests) | 201 / 201 (95% upper limit on bad: 1.5%) |
| Against normal mode changes (8 / 162) | one-sided p = 0.0014 |
| Faults cleared by the first restart | 8 / 8 (4 bad labels, 4 `cleared`; 95% lower limit 69%) |
| Against video restart + host reset (2 / 8 per try) | one-sided p = 0.0035 |
| Faults seen before the service's restart in this run | 4 / 60 (6.7%) |

These leave out the unresolved static, and count the last change of the
earlier `always` run as good, on the user's account. If the static was still
there when labelled: 1 bad in 202 (p = 0.008) and 8 of 9 cleared (p = 0.013).
If the `always` label is also counted as bad: 2 bad in 202 (p = 0.024). These
combine different tests, are not randomised, and assume independent trials.

The 6.7% is in line with the normal rate (4.9%): **the service corrects faults
but does not prevent them.** A fault can be visible for about 2-3 s.

Still to test: brightness (not specifically reported), sleep/wake (the kernel
log shows no wake after 23:26), Game Mode, boot and long-term use. The service
was still running at this point, and the brightness daemon was active with no
automatic restarts recorded.

### Sleep/wake and brightness with the service running (2026-11-28)

The kernel log shows **7 wakes** between 23:34:28 and 23:36:26. The service
kept the same process (PID 141190) throughout, the brightness daemon was active
with no automatic restarts, and a search of the kernel log found no amdgpu
errors, timeouts, hangs or resets. The user reported:
- Multiple sleep/wakes, with **grey static once, which "resolved itself"**. No
  other faults or bad final pictures were reported.
- Brightness "seems to work too".

Limits:
- The service's output was not supplied. It is not confirmed that each wake
  led to a restart, or that a restart cleared the static. The user did not say
  whether it cleared with the dark flash, so it is **not added** to the 8 of 8
  cleared faults, and these wakes are not added to the 201 good pictures.
- 7 wakes is too few. At the earlier rate without the service (3 bad in 20),
  7 good wakes would happen by chance about 32% of the time.
- The planned brightness check (set about 30%, restart, compare) was not
  reported in detail.

Next: Game Mode, using a transient `systemd-run` unit (not installed).

### Boot service and installer (2026-11-28; not installed or run yet)

The user reported that switching to Game Mode "reboots the deck". When checked
at 23:38, the Deck had been up for 10 h 29 min, so it had not rebooted since
this testing began. `/var/lib/systemd/pstore` was empty and no core dumps were
listed; `/sys/fs/pstore` could not be read. This is treated as how this setup
normally switches, not as a crash. A transient unit would not survive that
reboot, so Game Mode needs a real boot service.

**How the brightness service does it:** `install.sh` copies a root-owned
binary to `/var/local/bin`, puts a unit in `/etc/systemd/system`, and runs
`systemctl enable --now`, which starts it at boot (`WantedBy=multi-user.target`).
It turns SteamOS's read-only protection off and on around this, which should
not be needed here: `/etc` is an overlay and `/var` is a writable partition.
SteamOS's default keep list includes `/etc/systemd/system/*.service` and
`*.wants/**`. How updates treat `/var/local` was not confirmed; the brightness
binary there is dated June, and its unit October.

**The panel service** uses the same layout (`tools/install-panel-service.sh`,
`tools/decksight-panel.service`), with these differences:
- Root-owned copies of only the five scripts it needs, in
  `/var/local/lib/decksight-panel`. It runs with `python3 -I -B`, and the folder
  is emptied before each install.
- `install` starts it but does not enable it at boot; `enable` is separate.
- `--at-start` schedules one restart, because the display is already on.
- `Restart=no`, so it stays stopped after three failed restarts in a row.
- **Crash-loop protection** (`--guard`): each start is counted on disk (with
  fsync) before the kernel probe is added. Two minutes of running, or a clean
  exit, clears the count. After two unfinished starts in a row (a crash or
  forced power-off), it does nothing until `reset`. It does not protect against
  crashes after the first two minutes.
- It can also be turned off with `/var/lib/decksight-panel/disabled`.

**Startup order:** the brightness service starts after `multi-user.target`, so
the panel service must list that target too. `systemd-analyze verify
multi-user.target` found no ordering cycle with both units. With that line
removed as a test, it found one, and systemd would have dropped the panel
service's start job to break it.

25 service tests pass, including the guard, installing into a temporary folder
(files, permissions, removal of a planted module, no boot enable), loading the
installed copy on its own, and uninstalling without touching the brightness
unit. Real installation, root ownership, boot, Game Mode and a real crash have
not been tested.

## The bridge's own firmware, and the likely root cause (2026-11-28)

**Found with REA.** REA's UEFI extractor unpacked the stock BIOS
(`ev_a8b6539c647b…`, partial coverage). `ANX7580OCMflash` (FFS `ed63405e-…`)
contains the ID of FFS file `9043a177-a4d0-448d-95fc-b79481b57e55`: 32 KB of
unencrypted 8051 code, with the second half mostly empty. Both copies in the
stock BIOS are the same, and the r04 BIOS has the same file (SHA-256
`ee18a7cee281ffc3…`) and the same updater. REA has no 8051 disassembler set up
here, so the code was read with Rizin and run in `tools/bios/ec8051.py`
(scripts in `~/Dev/rea-work`).

**It is the bridge's program (OCM).** It contains `AUX RST`, `HDCP FW`,
`NEW HBP=%d` and `NEW HFP=%d`, and uses addresses from `chicago_registers.h`.
Running its set-up routines (`0x0666`, `0x3712`, `0x213F`, `0x0103`) with r04's
panel table gives the DSI values read on the Deck: `VID_MODE_CFG 0x3f01`,
HSA/HBP/HLINE 1/18/931, `CLKMGR 0x107`, `PHY_TMR 0x00180026`, `PHY_TMR_LPCLK
0x0039002f`, `CMD_MODE_CFG 0x010f7f00` and others. 23 of 25 D-PHY timer bytes
also match; these routines don't write the other two. The flash copy on this
Deck has not been read, so it could still be another version. The bytes that
seem to be printed as the version are `01 06 04`.

**What it does when video starts** (`0x1115` onwards):
1. On `VID_INT` bit 0 (`VID_STRM_STABLE_INT`), it calls **`0x2AF3`**.
2. When the M/N values become ready again and internal flag `0x55` is 1, it
   calls `0x2AF3` again, sets bit 2 of `0x0190`, and raises a software
   interrupt. The header calls that register `INT_NOTIFY_MCU0` and the bit
   `VIDEO_RE_CACULATE`. Bit 1, `VIDEO_STABLE`, is set by a separate path
   (`0x3C1F`).

**`0x2AF3` resets the DSI host**: `PWR_UP = 0`, `PWR_UP = 1`, `PHY_RSTZ` (low
byte `0x0f`), `LPCLK_CTRL = 1`. In emulation it sent no panel commands and
never wrote a PHY reset value. Our `--host-reset` uses the same `PWR_UP` pulse,
but also switches through command mode. So **the bridge is programmed to do
nearly the same reset that reproduced the fault in our tests** (2 in 54 from
good), which fits its similar rate to mode changes (8 in 162).

**What the EC does about it.** It uses `INT_NOTIFY_MCU0` at start-up: state
`0B` polls for `VIDEO_STABLE`, then the later states switch to command mode,
initialise the panel and return to video mode. That is the only use of `0x90`
as an immediate value in the display code searched. In emulation, with the EC
idle (`0x16` and `0x19`), GPF4 low and both flags set for 3 s, its display and
mailbox routines did not read or write the bridge. That GPF4 is the bridge's
interrupt line is an inference. Other EC code was not run.

### Likely root cause

**When the incoming video restarts, the bridge resets its DSI output and
appears to notify the EC. Once the panel is running, the EC's display code
does not act on that, so the panel is left on and is not initialised again.
Sometimes it then shows the fault. Sending the EC's panel sequence again
clears it.**

| Evidence | Status |
|---|---|
| The bridge firmware resets the DSI host on these video events | Strong: code read and routine run; the event handler has not been traced on the Deck |
| The same reset pulse can trigger the fault without an eDP restart | Shown on hardware (2 in 54), but it also switches through command mode |
| The EC's idle display code ignores the notification | Strong in static search and emulation; not seen on hardware |
| The panel off/init sequence clears the fault | 8 of 8 recorded faults; good after 201 of 201 known results |
| **Why** the panel ends up in that state | **Unknown.** Incorrect lane or byte alignment in the panel's receiver fits best, but the bridge's transmitter or D-PHY, or added delays, are not ruled out. That needs the panel's datasheet or a DSI analyser |

This fits: faults after mode changes and same-timing restarts; no refresh-rate
or timing lock being able to fully prevent them; burst and 60 Hz not preventing
them; and DPCY usually clearing them. Faults after wake don't follow so
directly, because the EC does initialise the panel on that path. The order of
the bridge's resets and the EC's initialisation there needs checking.

**On blaming the bridge:** the bridge's reset is part of the trigger, but it
looks deliberate: the firmware even has a message for the MCU. The stock EC has
the same display code, so this gap may not be new. The stock LCD may simply
cope with it. DeckSight's OLED and its r04 configuration (panel, sequence and
non-burst mode) are what changed. Missing documentation did hide this, but the
BIOS contains readable bridge firmware.

**A proper firmware fix (not built):** when the EC is idle and the bridge
reports recalculated or stable video, re-run the EC's own steps from `0x11` to
`0x15` (command mode, panel init, video mode), probably with the panel-off
commands first. It needs a signed image, so the service does the equivalent
from Linux. Also worth studying: bit 2 of `0x0192` makes the bridge recalculate
the panel porches for the incoming video and redo the full DSI set-up
(`0x289C`). Its current value is unknown. Don't write it without more analysis.

### The bridge's event order, and why wake is different (2026-11-28)

REA can now run Rizin on the OCM file (`ev_c557fd64df46…`,
`ev_6229a5419a20…`). The OCM's event handler (entry `0x0FDC`) and timer routine
(`0x3057`) were run in the emulator. Assumptions: `0x60C0` and `0x22F0` are
write-1-to-clear; the events and timer expiry are simulated; and interrupts,
the OCM's main loop and real timing are not.

| Event | What the bridge does |
|---|---|
| First start: M/N ready | starts a timer from `0x0193`/`0x0194` (header name `VIDEO_STABLE_DELAY`) |
| First start: stream stable | **DSI host reset** |
| First start: timer ends (with the stream stable) | notifies `VIDEO_STABLE`, raises the interrupt |
| **Restart:** M/N ready again | **DSI host reset**, notifies `VIDEO_RE_CACULATE`, raises the interrupt |
| **Restart:** stream stable | **DSI host reset** again |
| **Restart:** timer ends | notifies `VIDEO_STABLE`, raises the interrupt |
| An extra "stream stable" event alone | **DSI host reset with no notification** |

If the timer ends before the stream is stable, the first start's reset and
`VIDEO_STABLE` happen together, in that order. So on these simulated paths
`VIDEO_STABLE` always follows the reset. A mode change that raises both events
gives two resets and two notifications. Which events real mode changes raise
has not been observed. `VIDEO_STABLE` works as the point at which the EC can
set up the panel, which is how the EC uses it at start-up (state `0B`). An extra
stable event would reset DSI without telling the EC, so a fix that relied
only on the notifications could miss it. The service uses Linux's eDP start
instead, so it would also miss an extra event with no eDP start.

**Wake.** In the kernel log from 23:34 to 23:36, the wakes checked show one
display message about 0.8 s after wake. A second, 5-10 s later, comes about
0.8 s before the next sleep, so it belongs to going to sleep. (These messages
don't say which display.) Together with the single eDP start seen when waking
in `watch`, this suggests **one eDP start per wake**, but the number of eDP
starts for these wakes was not recorded. On that path, the bridge's reset and
`VIDEO_STABLE` should come before the EC's panel init (`11`-`15`). So wake
faults (3 in 20) **are probably not caused by a missing panel init**. A later
stray stable event is still possible.

**Refined explanation.** Three ways of starting the panel's video differ in two
ways:

| Start | Fresh panel init | Host reset at the final video start | Bad |
|---|---|---|---|
| Bridge's reset after a mode change | no | yes | 8 / 162 |
| `video --host-reset` from good | no | yes | 2 / 54 |
| EC start-up after wake | yes | **no** (`34 = 1`, init, `34 = 0`) | 3 / 20 |
| `panel --host-reset` and the service | **yes** | **yes** | 0 / 201 (known results) |

The EC switches the host to command mode and back without a host reset. Plain
DSI restarts did the same from a running state, and caused casts and a growing
shift. **Best explanation so far: a reliable start needs both a fresh panel
init and a host reset as video starts.** For EC wakes against the restart, p =
0.0006, but the conditions and power history differ and the wakes were not
controlled, so this is not proof. The delays in our sequence have not been
tested separately. Why the panel ends up in the bad state is still unknown.

**This changes the proposed firmware fix.** Re-running the EC's states `11`-`15`
would repeat the same start without a host reset. It should also hold
`PWR_UP = 0` while `MODE_CFG` returns to 0, then set `PWR_UP = 1`, at start-up
and wake as well as after the bridge's notifications.

**The service's 1.5 s delay** looks reasonable. It starts counting after the
last eDP start and also waits for the EC to be idle, so on wake it should run
after the EC's init. If the bridge raised another stable event later than that,
it could reset DSI after our restart, unless a new eDP start also occurred. The
known results so far (201 of 201) don't show this. The value of
`VIDEO_STABLE_DELAY` on the Deck is unknown.

At the time of checking, the installed service was active, enabled at boot and
had 0 unfinished starts. There had been no reboot or wake since it was
installed. Scripts: `~/Dev/rea-work/ocm_emu.py` and `ocm_events.py`.

## Panel datasheet research and the firmware fix (2026-11-29)

Web research (sources below) and REA/Rizin + emulator analysis of the bridge
(OCM) firmware, done while the service was being tested. No hardware writes.

### Panel identity (firmed up)

- **DDIC: Chipone ICNA3512 — confirmed.** The mainline Linux
  `panel-chipone-icna35xx` driver and the `chipone,icna3512.yaml` binding target
  this chip; the DeckSight init prologue (`9C A5 A5`, `FD 5A 5A`, `9F` page
  select) matches it 1:1. Register `0x48` is confirmed as a refresh/mode select
  (Linux: `0x20`=165 Hz, `0x00`=120 Hz on the sibling), `0x53` as
  write_control_display, `0x9F` as page select, and `0xC6`-`0xC9` as the vendor
  PPS path.
- **Same panel as the AYN Odin 2 Portal and Ayaneo Pocket DS top screen** (both
  `chipone,icna3512`, 160×89 mm ≈ 7.2", matching DeckSight's "7.2 inch").
- **Maker: probably Tianma** — only the kernel author's attribution ("some
  Tianma panels"); no part number, datasheet, teardown or FCC filing found. No
  public Chipone ICNA35xx datasheet exists; the Linux driver is the best spec.
- Near-equivalent off-the-shelf 7" 1080×1920 165 Hz AMOLEDs (possible rebadges,
  unconfirmed): Panox PO070FMTO / YC070AMSHA01, Gesight PO700FH101GG, Tailor
  Pixels TOQ070XVT-01C. Their datasheets don't expose MIPI timing.

### Timing comparison

The Linux ICNA3512 native mode and the DeckSight bridge output share **identical
vertical timing** (VFP/VSA/VBP = 20/1/15, vtotal 1956): strong corroboration of
the same panel with native vertical porches copied. Horizontal differs
(DeckSight 136/1/24 htotal 1241 vs Linux 98/1/23 htotal 1202). Both are 4-lane
RGB888 non-burst video. Differences from the known-good Linux config: DeckSight
uses a **continuous** clock (Linux non-continuous) and **DSC off** (Linux DSC
on, 2×540). Full table and candidate init-content differences in FIRMWARE-FIX.md.

### Bridge (OCM) firmware confirmed via REA + Rizin

REA's `execute_rizin_command` now runs (REA_RIZIN_COMMAND set) and agrees with
the local Rizin and the emulator. The OCM's set-up routines reproduce the Deck's
live DSI registers and 23/25 D-PHY timers. Its video-event handler (`0x0FDC`)
and timer (`0x3057`): first start = DSI reset then `VIDEO_STABLE` after
`VIDEO_STABLE_DELAY` (`0x193`/`0x194`); a restart = reset + `VIDEO_RE_CACULATE`,
reset again when stable, then `VIDEO_STABLE`; an extra stable event = a DSI
reset with no notification. The porch-recalculation path (`0x289C`, prints
`NEW HBP=%d`/`NEW HFP=%d`) recomputes the panel-side horizontal timing from the
incoming video when `0x0192` bit 2 is set.

### Firmware fix

`decksight_bios.py --fix-video-reset` makes EC state `0x15` pulse `PWR_UP`
(0→1) around the `MODE_CFG`→video write, i.e. a DSI host reset as video resumes
— the firmware equivalent of the working `panel --host-reset`. Built and
emulator-verified on both EC copies (audit clean; 9 BIOS tests pass); it covers
the boot/wake path. The mode-change half (idle EC re-running init on the
bridge's notification) is designed but not built. Neither is flashable without
signing, and neither has run on hardware. Details and the datasheet sources are
in FIRMWARE-FIX.md.

Sources: Linux binding
`Documentation/devicetree/bindings/display/panel/chipone,icna3512.yaml`;
driver v4 series (patchew `20260607-icna35xx-v4-0-64de514add34@gmail.com`) and
the PPS-fix follow-up; Ayaneo Pocket DS specs (ayaneo.com/article/892,
notebookcheck 1072035); AYN Odin 2 Portal (liliputing); Panox PO070FMTO
datasheet. "Tianma" is inferred from the kernel Kconfig only.
