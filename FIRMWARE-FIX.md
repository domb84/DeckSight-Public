# DeckSight colour-fault firmware fix — design notes

**Audience: a firmware engineer able to build and *sign* a DeckSight BIOS (e.g.
ShadeTechnik), or anyone with an SPI programmer. Nothing here can be flashed
with the official tool without a valid Insyde signature, which we do not have
and did not try to obtain.**

Everything below is from static reverse engineering plus an 8051 emulator
(`tools/bios/ec8051.py`) and read-only live captures. The `--fix-video-reset`
build option is **emulator-verified only; it has never run on hardware.** The
deployed, tested fix today is the software service
(`tools/decksight-panel-service.py`); see `README2.md` and
`GREEN-CAST-FINDINGS.md`.

## What goes wrong (recap)

The colour fault (cross-feed / green cast, or static) appears when video to the
panel **starts** — a mode change, a display restart, or a wake. From the bridge
firmware (OCM, extracted from the BIOS) and the EC firmware:

- When the incoming eDP video becomes stable or is recalculated, the **bridge
  resets its DSI host** (routine `0x2AF3`: `PWR_UP` 0→1, `PHY_RSTZ`, `LPCLK`)
  and notifies the EC via `INT_NOTIFY_MCU0` (`0x01:0x90`) bits `VIDEO_STABLE`
  (bit 1) and `VIDEO_RE_CACULATE` (bit 2), plus a soft interrupt.
- The EC acts on `VIDEO_STABLE` **only at start-up** (display state `0x0B`).
  Once the panel is running (idle states `0x16`/`0x19`), its display code
  ignores the notification, so after a mode change the panel is **not
  re-initialised**.
- The EC's own init (states `0x11`→`0x15`) is: `MODE_CFG`=command → panel DCS
  init → `MODE_CFG`=video, **with no DSI host (`PWR_UP`) reset**.

Hardware results (good start → bad):

| Path | fresh panel init | host reset as video starts | bad rate |
|---|---|---|---|
| bridge reset after a mode change | no | yes | 8/162 |
| `video --host-reset` (our tool) | no | yes | 2/54 |
| EC start-up after wake | yes | no | 3/20 |
| `panel --host-reset` / the service | **yes** | **yes** | 0/201 (known) |

**Working hypothesis: a reliable start needs both a fresh panel init and a DSI
host reset as video resumes.** Not proven; why the panel latches the bad state
is still unknown (best guess: byte/lane misalignment in the panel receiver).

## Fix part 1 — PWR_UP pulse in state 0x15 (BUILT, emulator-verified)

State `0x15` (bank 0 `0xF86B`) ends init with `MODE_CFG`=video and no reset.
`--fix-video-reset` redirects `0xF873` to a stub in free flash (`0xFB60`,
inside the `0xFB5D`–`0xFE00` 0xff run) that performs:

```
PWR_UP = 0   (0xC0:0x04 = 0x00000000)   ; DSI host into reset
MODE_CFG = 0 (0xC0:0x34 = 0x00000000)   ; video mode (the original write)
PWR_UP = 1   (0xC0:0x04 = 0x00000001)   ; release reset as video starts
ljmp 0xF894                             ; back into state 0x15
```

Each write reuses the EC's own block-write helpers (`0xFB04`/`0xFA80`/`0xFB0F`/
`0xF129`), so it is the same I2C path the firmware already uses. Applied to both
EC copies; checksum recomputed. Audit (`--audit`) shows only three changed
ranges per copy: the `0xF873` redirect (3 B), the `0xFB60` stub (108 B), and the
checksum. Emulating the built image confirms the write order above and that the
cycle still reaches idle `0x16`, panel init (state `0x13`, 24 writes) unchanged.

Build:

```
python3 tools/bios/decksight_bios.py bios/F7A0133_sign.fd out.bin \
    --biosimg-only --fix-video-reset --audit
```

**Covers:** every path that runs the EC's init — boot, wake, DPCY. Directly
targets the 3/20 wake failures (which currently init without a reset).
**Does NOT cover** plain mode changes, because the EC never runs state `0x15`
then (see part 2). Not hardware-tested: whether the PWR_UP pulse must straddle
`MODE_CFG` exactly this way, and the (currently zero) inter-write delay, are
guesses from the software tool's behaviour.

## Fix part 2 — re-init on the bridge notification (DESIGNED, not built)

To cover mode changes, the idle EC must respond to the bridge's notification by
re-running its init. Sketch:

1. In the display state machine's idle handling (entered from the periodic task
   at `0x3121` → state dispatcher `0xF214`, states `0x16`/`0x19`), poll
   `INT_NOTIFY_MCU0` (`0x01:0x90`) using the existing bridge-read path
   (`0xF082`), a few times a second.
2. If `VIDEO_STABLE` or `VIDEO_RE_CACULATE` is set, clear the handled bits and
   set the display state to `0x11` (which runs `0x11`→`0x15`). With part 1 in
   place, that re-inits the panel **and** resets the DSI host.
3. Guard against re-entrancy and against running while the OS mailbox
   (`0x0BA4`, shared with `decksight-brightnessctrl`) is mid-transaction.

Free space for the routine: bank 0 `0xFB5D`–`0xFE00` (after the stub),
`0x1796A`+, `0x1AD2C`–`0x1D000`. Not built because it is a larger, re-entrant
change that cannot be hardware-tested here, and the software service already
covers mode changes well. An interrupt-driven version (if the bridge soft-IRQ
is wired to an EC GPIO — unconfirmed) would be cleaner than polling.

## Both EC copies

Patch **both** copies (`0x00000` and `0x40000`); the builder does. Copy 2's
panel DCS table is byte-reversed (the inherited DeckHD bug); build any real
image with `--fix-ec2-swap` as well. Which copy the EC runs is unknown.

## Panel identity and timing (for reference)

The DDIC is a **Chipone ICNA3512** (confirmed by the init prologue `9C A5 A5`/
`FD 5A 5A` and `0x9F` page select matching the mainline `panel-chipone-icna35xx`
driver). Same panel as the AYN Odin 2 Portal / Ayaneo Pocket DS top screen
(160×89 mm ≈ 7.2"); glass maker is probably Tianma (kernel author's
attribution; no part number found). No Chipone or panel datasheet is public —
the Linux driver is the best reference. Sources are in `GREEN-CAST-FINDINGS.md`.

Timing vs the Linux ICNA3512 panel's native mode:

| | Linux ICNA3512 | DeckSight bridge→panel |
|---|---|---|
| H FP/SA/BP, htotal | 98 / 1 / 23, 1202 | 136 / 1 / 24, 1241 |
| **V FP/SA/BP, vtotal** | **20 / 1 / 15, 1956** | **20 / 1 / 15, 1956** |
| lanes / format | 4 / RGB888 | 4 / RGB888 |
| video mode | non-burst | non-burst |
| clock lane | non-continuous | **continuous** (LPCLK_CTRL=1) |
| DSC | **on** (2×540, 8bpp) | **off** |

The **vertical timing is identical** — strong evidence it is the same panel and
that its native vertical porches were copied. These are not proposed fixes
(timing changes did not prevent the fault in testing), but if the reset fix ever
proves insufficient, the panel's known-good values to try are: horizontal
blanking 98/1/23, and a non-continuous clock.

## Candidate init-content differences (UNTESTED; do not apply blind)

DeckSight's panel DCS init (EC `0x6E55`) differs from the known-good Linux
ICNA3512 init in content, not just timing. Each is a possible factor in how
robustly the panel locks; none is tested, and `0x48 00` is known to drive the
panel to full white (`decksight-panel-dcs.py` history), so test only via a
flashable image with someone watching the OLED:

| DeckSight | Linux ICNA3512 | note |
|---|---|---|
| `48 03` | `48 20` (165 Hz) / `00` (120 Hz) | refresh/mode select; `0x03` meaning unknown |
| `53 69` | `53 E0` | write_control_display |
| (absent) | `9F 0F` then `CE 22` | a page-0x0F tuning step Linux does |
| compression `01` then `00` | PPS programmed, DSC on | DeckSight disables DSC |
| `9F 02` / `ED 00 30`, `9F 01` / `B4 10 00 00 03 10` | not present | DeckSight-specific vendor writes |

## Reference design: the stock OLED Steam Deck (Galileo)

Valve's OLED Deck drives its MIPI OLED through the same ANX bridge family, and
it doesn't show this fault. Its BIOS (F7G0112, signed, from Valve's evlaV GitLab
`jupiter-hw-support`) contains its own bridge OCM firmware (FFS
`7bddef2b-2c80-4413-9497-1b98f6d63233`, 32 KB, a newer production build of the
same Analogix code). Static analysis plus emulation shows a different split of
responsibilities:

| | DeckSight (LCD-board firmware) | Galileo |
|---|---|---|
| Who sends the panel DCS init | the EC (states `0x11`–`0x15`), at start-up/wake only | **the bridge OCM itself** |
| DSI host reset | OCM, on video stable/recalculate | OCM, when the host powers the sink up (`5F8B`) |
| Init order | EC: command mode → init → video (no reset) | reset → DSI set-up → *10 ticks later*: command mode → sleep-out → init → **video mode → brightness → display-on (`0x29`)** |
| Power-down | not handled by the OCM | display-off (`0x28`) → sleep-in (`0x10`) → command mode (`5802`) |
| Panel variants | one | two (Samsung `F0 5A 5A` init `42E2`; BOE `FE`-page init `318B`), picked by reading panel ID (`3C14`) |

Key routines in the Galileo OCM: `4C9A` deferred-event scheduler (flag plus
16-bit countdown); `2673` periodic monitor reading XDATA `0x1600 & 7` (probably
DPCD `0x600` SET_POWER; unverified); `5FBE` schedules the init event `0x96`;
`5F1C` `PWR_UP` 0→1; notifications to the EC still go through `0x0190/0x0191`.

**What this suggests for DeckSight:** in Valve's design the panel init and the
start of video are one sequence run by the bridge, always after a DSI reset,
and display-on comes *after* video mode starts. DeckSight splits that sequence
between two processors and only re-runs the EC half at start-up or wake. That
matches our finding that a reliable start needs both a fresh init and a reset.
The software service already performs both. A closer imitation of Galileo
would also send display-off/sleep-in before the restart and display-on last.

**Update 2026-11-29:** Galileo's panel off/on sequence follows DPCD `0x32F`
(backlight enable) through `0x531E`. See "Galileo vs stock on a video restart"
in BRIDGE-FIRMWARE.md, which replaces the trigger described here.

This is static analysis and emulation, not hardware testing. The `0x1600` =
SET_POWER mapping and the exact event that reaches `5FBE` are inferred.

## Status

- Part 1 built and emulator-verified (`--fix-video-reset`), 9 BIOS tests pass.
- Part 2 designed only.
- Neither flashed nor hardware-tested. The software service is the live fix.
