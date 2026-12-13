# Updating the ANX bridge firmware ourselves — feasibility

Static reverse engineering of the stock LCD BIOS (F7A0133), DeckSight r04, the
OLED Deck's BIOS (Galileo F7G0112) and their EC firmware, followed by the
hardware test log. **The current release and reference build is Fix v3.3
(`0xFC` = E28: Fix v3.2 with the panel's dimming off and its name at DPCD
`0x380`; Fix v3.2 is `0xF9`, Fix v3 `0xEB` = the `0xE9` design + 2 x 5.4 Gbps
eDP, with the 40-90 Hz `Gamescope/DeckSight.lua`); Fix v3.2, v3.1, v3, v2
(`0xE3`) and v1 (fix4, `0xDE`) are the fallbacks**: see
[BRIDGE-FIX.md](BRIDGE-FIX.md) to flash it and
[BRIDGE-FIX-HISTORY.md](BRIDGE-FIX-HISTORY.md) for a summary. Sections say what
was tested on hardware; the early feasibility sections are static analysis. Addresses are in the files named; helper scripts live
in `~/Dev/rea-work/` (not in the repo).

For the confirmed facts in one place (pins, registers, commands), see
[BRIDGE-REFERENCE.md](BRIDGE-REFERENCE.md) and
[PANEL-REFERENCE.md](PANEL-REFERENCE.md).

## Summary

- The bridge (ANX7580 family) runs its own 32 KB 8051 firmware ("OCM") from
  its own SPI flash. The BIOS carries a copy (FFS `9043a177-…`, identical in
  stock and r04) and a DXE driver (`ANX7580OCMflash`) that can write it.
- **No signature anywhere in that chain.** The image has a CRC-32 that we can
  generate. UEFI Secure Boot and the Insyde capsule signature cover the BIOS
  image, not the bridge's flash. Writing the bridge never touches the BIOS.
- The BIOS **does not re-flash the bridge on its own.** It only does so when
  CMOS byte `0xF9` is 1 **and** the EC is stuck waiting for the bridge to
  report ready. A custom image that reports ready survives reboots and BIOS
  updates.
- Linux already reaches the bridge through the EC's ANX mailbox (our tools use
  it), and that mailbox has the 8-bit read/write the flash protocol needs.
- The OLED Deck's bridge firmware is the same code base as ours **plus a
  panel driver** (it sends the panel's DCS commands itself). That's the
  template for what we'd add.

## How the BIOS flashes the bridge (`ANX7580OCMflash`, ED63405E-…)

Gate (all must hold):

1. Extended CMOS (`0x72/0x73`) byte `0xF9` == 1. The driver clears it at once.
   Nothing else in the BIOS or ACPI sets it (searched all modules; ACPI only
   reads it as `IUA3`/`CMF9`).
2. EC display state `0x0FD2` is 4 or 5 (read through `0xFE700FD2`), i.e. the
   EC is looping "wait for bridge ready".

Then:

1. Set EC `0x03F9` bit 2 (the EC's bridge code checks it and stays off the bus).
2. Halt the bridge MCU: page `0x01` reg `0x89 |= 0x40`; page `0x31` reg `0x40 &= ~0x20`.
3. Erase 4 KB sectors `0x1000`–`0x8FFF` (the OCM's 32 KB; flash `0x0000–0x0FFF`
   is never touched).
4. Program in 32-byte chunks, reading each back and comparing.
5. Restore page `0x31` reg `0x40`, clear `0x03F9` bit 2, reset the machine (`0xCF9 = 0x0E`).

Bridge flash controller (page `0x01`): `0x36 = 0x06` write enable, `0x33` command
(`0x40` set-up, `0x01` program, `0x02` read, `0x20` sector erase), `0x0F/0x10`
address high/low, `0x32 = 0x1F` length 32, data buffer `0x00–0x1F`, `0x37 = 0x20`
erase size. Register addressing: page = block | (register >> 8), then the low
byte. That's the same scheme the EC mailbox uses (page `0xC0` = DSI).

Transport: the driver talks to the bridge through I2EC (`0x2E/0x2F`, SuperIO
regs `0x10/0x11/0x12`) into an EC hardware block at `0xCE00` (command at
`CE01`, status `CE0B`, buffers `CE80`/`CEB0`), which the EC firmware never
references. Most likely an IT5570 I2C engine; not identified.

## The EC side

- EC state 5 (`F31B`) reads bridge block 1 and continues only if the first
  byte is `0xF0` or `0xF2`; otherwise state 4 and retry. That loop is the
  BIOS's "re-flash allowed" condition.
- EC mailbox `0x0BA4` (physical `0xFE700BA4`), serviced only in display states
  `0x16`/`0x19`: command low nibble 1 = READ8, 2 = WRITE8, 3 = READ32,
  4 = WRITE32; bit 7 = busy. Slave = page, offset = register.

## The image

- Header at code `0x100`: version. Stock `01 06 04`, Galileo `04 02 02`. The
  OCM copies it into page `0x01` regs `0x98/0x99`.
- **CRC-32** (poly `0x04C11DB7`, reflected input, init `0xFFFFFFFF`, output not
  reflected, no final XOR) over `0x0000–0x7FFB`, stored big-endian at `0x7FFC`.
  Verified on both stock and Galileo images. Neither OCM contains CRC code, so
  the bridge's mask ROM is presumably the checker (inferred).
- Stock OCM uses `0x0000–0x3E11`; about 16 KB is free for additions.

## Is the bridge the only thing we'd have to change?

It depends on which BIOS stays on the Deck.

**Keep DeckSight r04, add a better bridge firmware (smallest change).** r04
already supplies DeckSight's EDID, DPCD, panel timing table and panel DCS
init through the EC. A custom OCM only needs to add what Galileo's does: on
host power-up (DPCD `SET_POWER` = 1): DSI reset → full panel init → video →
display-on; on power-down: display-off → sleep-in. That's the firmware form
of our boot service. Nothing else changes.

**Go back to the stock Valve BIOS.** Then the stock EC pushes the LCD's EDID
(800×1280), the LCD's DPCD and timing tables, and **an LCD init sequence to
the OLED** (`display_id` from a GPIO picks table `0x6E55` or `0x6CC5`; both
contain `0x36` address mode, `0x39` idle-on and `0x3A` pixel format writes
that would upset the OLED). A custom OCM would have to override the EDID,
DPCD, timing table and re-initialise the panel after the EC's LCD sequence,
while the EC is also driving the same DSI host. Possible in principle, but a
much bigger and more fragile 8051 project. The payoff would be normal Valve
BIOS updates.

## Secure boot and checksums

| Check | Covers | Affects a bridge flash? |
|---|---|---|
| Insyde capsule RSA-SHA256 + Authenticode | the BIOS image | no (BIOS not modified) |
| UEFI Secure Boot | OS boot loaders | no |
| EC firmware checksum (`0x1F7FE`) | EC image | no (EC not modified) |
| Bridge read-back compare | each 32-byte chunk | yes, our tool must do it |
| OCM CRC-32 at `0x7FFC` | bridge image | yes, we can generate it |
| EC "ready" byte | bridge running | yes, keep the stock handshake code |

## Recovery if a flash goes wrong

- Image doesn't boot or never reports ready → EC loops in 4/5 → set CMOS
  `0xF9 = 1` from Linux and reboot → the BIOS restores the stock OCM. Needs
  Linux access without the internal display (USB-C display or SSH).
- Image boots and reports ready but the picture is wrong → the BIOS won't
  help; re-flash stock with our tool (same access requirement).

## Read path: proven on hardware (2026-11-29)

`tools/decksight-bridge-flash.py dump` reads the bridge flash through the EC
mailbox with the BIOS's read sequence (address `0x0F/0x10/0x31`, length `0x32`,
`0x33 = 0x02`, wait for `0x05` bit 7, data `0x60–0x7F`). 8-bit and 32-bit reads
agree. The full OCM (`0x1000–0x8FFF`) read in 77.5 s (423 B/s); CRC valid and
**byte-identical to the BIOS copy** (v1.06.04). The OLED was unaffected and the
controller status stayed `0xF2`, consistent with the OCM running from RAM.

## Write path (built, simulator-tested, not yet run on hardware)

`tools/decksight-bridge-flash.py write IMAGE` / `restore` follows the BIOS
sequence exactly: halt MCU (`0x01:0x89 |= 0x40`, `0x31:0x40 &= ~0x20`), unprotect
(`0x4B |= 1`, WREN, WRSR `0x00`), erase the eight 4 KB sectors `0x1000–0x8FFF`,
protect, unprotect, program each 32-byte chunk (WREN, address, length, data
`0x11–0x30`, wait, `0x33 = 0x01`) with an immediate read-back compare, protect
(WRSR `0xFC`, `0x4B &= ~1`), full read-back compare, restore `0x31:0x40`. It
takes a fresh backup first, needs a typed `FLASH`, and blocks sleep/shutdown
with `systemd-inhibit`. Writes are allowlisted per register and value, and
erase/program addresses are confined to `0x1000–0x8FFF`. About 62,000 mailbox
operations, roughly 6 minutes. `--simulate` runs the whole sequence on a model
that enforces write-enable, protection and erase-before-program.

Findings that shaped it:

- EC `0x03F9` bit 2 (set by the BIOS while flashing) is a power-side flag the
  EC derives from its own GPIOs; no display or mailbox code reads it. The tool
  leaves it alone.
- In idle state `0x16` the EC's display handler does nothing (a bare `ret`);
  in idle the EC only touches the bridge for mailbox commands.
- A failed mailbox transfer is retried by the EC on every tick until it
  succeeds (the busy bit stays set). So a command is never abandoned: on a
  timeout the tool waits for the EC to drain, then stops.
- ACPI's panel methods (`WDBV`, `CABC`, `GAMA`, … on `VFCD`) use the same
  mailbox, but nothing in ACPI calls them and this kernel's `steamdeck` driver
  exposes no attributes for them. The only other mailbox users are
  `decksight-brightnessctrl` and `decksight-panel`, which must be stopped.
- The OCM's own flash routines run only on ISP commands written to DPCD
  `0x52D` over AUX. That's a second, Analogix-native update path (not used),
  and it means the OCM runs from RAM, not from the flash.
- If a write fails part-way, the old firmware keeps running from RAM: don't
  reboot, run the command again (tested in the simulator).

Live read-only results (2026-11-29): bridge flash `0x0000–0x0FFF` is all
`0xFF` (empty). Registers before any write: `0x01:0x05 = 0xF2`,
`0x01:0x4B = 0x18`, `0x01:0x89 = 0x00`, `0x31:0x40 = 0x3C` (bit 5 set, the one the
BIOS clears; confirms page `0x31` works through the mailbox), `0x01:0x38 = 0x00`.

## Recovery path: force the EC idle, then use the mailbox

If the bridge firmware is broken, the EC loops in display states 4/5 waiting
for the ready byte, and the mailbox (serviced only in `0x16`/`0x19`) stops
working. `--recovery` writes `0x16` to EC `0x0FD2` (state 4/5 only, refused
otherwise). The idle handler is a bare `ret`, so the EC stays there and services
the mailbox again. Checked against the real r04 EC code in the emulator: a
never-ready bridge loops 4↔5 indefinitely; after the override, READ8/WRITE8
complete, reach the bridge, and the EC stays idle (`tools/test_bridge_flash.py`,
class `Recovery`). The bridge is powered and answering I2C in state 5 (the EC
reads it there). This is the planned recovery for a failed write; the BIOS's
CMOS-flag path remains a second fallback.

### Rejected: the BIOS driver's I2EC transport

The BIOS driver reaches the bridge through SuperIO `0x2E/0x2F` → D2 → an EC I2C
engine at `0xCE00` (acquire `0x1060 = 0x10/0x80`, `0xCE00 = 1`, `0xCC00 = 0x80`;
transfer registers `CE01–CE0B`, buffers `CE80`/`CEB0`; bridge behind I2C `0x47`
page select and `0x43` registers). Live pure reads (2026-11-29) showed I2EC does
read EC memory (`0x0FD2 = 0x19`), but the engine block is **live at runtime**:
`i2ec-survey` saw 38 bytes in `0xCC00`/`0xCE00–0xCEFF` change within one second,
in patterns that look like battery/charger data, and the "busy" byte non-zero.
It is very likely the EC's own SMBus engine (reached indirectly by the EC
firmware). Taking it over at runtime could disrupt battery/charger traffic,
and the BIOS's release (zeros) would leave it misconfigured until the EC
resets, which a reboot doesn't do. The tool keeps `i2ec-status` and
`i2ec-survey` as read-only diagnostics and never acquires the engine.

## Write path: proven on hardware (2026-11-29)

`restore` (stock image over the stock image) completed on the Deck; after a
full power-off and power-on the bridge reports `0x16 0x04`, ready `0xF2`, and
`verify` shows the flash byte-identical to stock. The only register that
differs from before: `0x01:0x4B`, which has read `0x18`, `0x10` and `0x08` on
three boots. The tool only writes bit 0, so bits 3/4 are status bits that vary
between boots (not the flash protection, which stayed the same).

## Building our own images

`tools/bios/ocm_patch.py BASE OUT [patches] --audit` starts from the stock
v1.06.04 image (checked by SHA-256 `ee18a7ce…`; the BIOS copy and a dump of the
bridge are identical), applies named patches, recomputes the CRC and lists
every changed byte. With no patches it reproduces stock exactly.
`tools/bios/asm8051.py` is a small 8051 assembler for writing patches in
assembly; its encodings match Rizin's disassembly for 84 instruction forms.
Stock uses `0x0000–0x3E11`, so `0x3E20–0x7FFB` (about 16.5 KB) is free.

First image: `--version-build 0xD5` changes only header byte `0x102` (reported
as bridge `0x01:0x99`; `0x100/0x101` are also published as DPCD `0x50A/0x50B`, so
they stay stock) plus the CRC. If the bridge runs it, `decksight-bridge-check.py`
shows `0x16 0xD5`, which proves the bridge accepts images we build.

## First custom image: runs on hardware (2026-11-29)

`ocm-v1.06.D5-test.bin` (stock with header byte `0x102 = 0xD5`, CRC recomputed)
was written with `write`; after a full power cycle the bridge reports
`0x16 0xD5`, ready `0xF2`, `verify` is byte-identical, and the display works.
So the bridge's boot ROM accepts images we build, and the full chain
(build → flash from Linux → boot → roll back) works on hardware.

## Stock OCM map for patches (v1.06.04)

| What | Where | Notes |
|---|---|---|
| reset → `main` | `0x3414` → `0x37D7` | Keil C; `SP = 0xEF`, so the stack is only `0xF0–0xFF` |
| main loop | `0x382A: lcall 0x3057; lcall 0x3779; sjmp 0x382A` | hook: redirect the `lcall 0x3779` at `0x382D` and tail-jump to `0x3779` (no extra stack). `0x3779` takes no register arguments |
| scheduler / timers | `0x3057`; video-event handler `0x1101` (via `0x0FDC` from `0x30FC`) | |
| Timer 0 ISR | vector `0x000B` → `0x29F9` | reloads `TH0:TL0 = 0xE5A2` (6750 counts; 1.000 ms if 27 MHz / 4, unverified) and counts down 16-bit soft timers in IRAM (`0x18:19`, `0x12:13`, `0x10:11`, `0x14:15`, …) |
| busy delay | `0x3DAB` (R7 × 9 × 256 `djnz`) | uncalibrated; use the timer tick instead |
| DSI host reset | `0x2AF3` (`PWR_UP` 0→1 …) | called on stream-stable (`0x60C0` bit 0, at `0x112B`) and recalculate (`0x22F0` bit 1, at `0x116B`), plus `0x209C`, `0x29F6`, `0x3A53` |
| EC notifications | `0x0190` (`INT_NOTIFY_MCU0`) + soft interrupt `0xA044 \|= 1` | recalculate sets bit 2 at `0x1171` |
| free code | `0x3E20–0x7FFB` | |
| free IRAM | `0x1E`, `0x1F` | the firmware never switches register banks (only PSW write is bank 0 in the T0 ISR) |
| free page-1 regs | e.g. `0x01:0xC0–0xEF` | unreferenced by the OCM and the EC table (avoid `0x00–0x8F`: flash controller, `0x89` MCU control) |

Valve's Galileo firmware waits only a short busy loop (`0x001E`, 25 × `djnz`)
after each DCS packet instead of polling the DSI command FIFO.

Diagnostic image `--probe-counters` (`ocm-v1.06.D6-probe.bin`): the Timer 0
vector points to `inc 0x1e; ljmp 0x29f9` (no stack, no flags); the main-loop
hook folds that into 16-bit counters at `0x01:0xE0/E1` (ticks) and `0xE2/E3`
(loop passes) and tail-jumps to `0x3779`. `decksight-bridge-flash.py counters`
reads them twice. It measures the real tick length and proves injected code
runs.

## The fix: `--panel-restart` (first image `ocm-v1.06.D7-fix1.bin`)

The bridge firmware runs the boot service's proven sequence itself after every
"video stable", in step with the video start. The record table is generated
from `decksight-dsi-restart.py`'s own `steps("panel", host_reset=True)`: display
off, 64 ms, sleep in, 150 ms, command mode, r04 panel init, `PWR_UP = 0`, 5 ms,
video mode, `PWR_UP = 1`, then video mode and host running are always restored.

- Trigger: the stock "video stable" routine `0x3C1F` ends at `0x3C43` with the
  EC interrupt; that now jumps to `vs_hook`, which raises the same interrupt and
  arms the fix (state `A1`, deadline now + settle).
- State machine in the main-loop hook: `A1` → if the EC switches the DSI host
  to command mode it is doing its own init (boot/wake; emulated r04 EC: command
  mode +29 ms after VIDEO_STABLE, back to video at +118 ms) → `A2` wait for
  video → `A3` short pause → restart (reason 2). If no EC init within the
  settle time → restart (reason 1, a mode change). `A4` = cooldown, so a restart
  can never retrigger itself. If the EC never finishes, it gives up.
- Restart routine: only if the DSI host is in video mode and running; waits
  (bounded) for the generic FIFOs to empty after each packet plus one tick of
  pacing; delays are 4 Timer 0 ticks per stated ms until the tick is measured.
- Stack: Timer 0 hook adds none; main-loop path at most +6 bytes (checked in
  the emulator); stock routines keep their depth (tail jumps).
- Page 1 `0xE0–0xE9`: ticks, loop passes, state, deadline, restart count, last
  reason (bit 7 = not attempted), switch (`0xD1` = off). If those registers
  aren't storage, it never triggers (tested). `decksight-bridge-flash.py
  fix-status`, `fix-off`, `fix-on`.
- Emulator tests (`tools/bios/test_ocm_patch.py`): the DSI writes equal the
  proven sequence and every delay is long enough; refusal outside video mode;
  mode-change, EC-init, EC-stuck, switched-off, cooldown and not-storage
  scenarios; `vs_hook` keeps the stock interrupt and R0–R7/B.

Known limits: the brightness daemon's DCS (`0x51`) goes through the EC to the
same DSI host and could interleave with a restart (rare; same as with the boot
service), and each restart sets the table's brightness until the daemon
reapplies it. Running the boot service at the same time would restart twice:
disable it while testing the firmware fix.

## fix2 on hardware (2026-11-29)

`ocm-v1.06.D8-fix2.bin` (fix registers at `0x01:0xB9–0xC2`; fix1's `0xE0–0xE9` do
not hold values) runs: counters advance, **Timer 0 tick = 1.13 ms** (885
ticks/s; consistent with 24 MHz / 4 = 1.125 ms, not 27 MHz), main loop
≈ 1586 passes/s. After boot: 4 restarts, last reason "mode change", state
idle, so the boot's several video starts each triggered one restart with the
cooldown in between. With `DELAY_SCALE = 4` the delays are ~4.5x the stated
ms; a tick is longer than 1 ms, so `DELAY_SCALE = 1` already honours every
stated delay.

Never write page 1 `0x80–0x8F`: writing `0x5A` to `0x01:0x80` stopped the bridge
answering I2C until a power cycle (system-control block; `0x89` is the MCU-halt
control).

## fix2 test results and fix3 (2026-11-29)

fix2 on the Deck: `drm_modecycle -n 40 --settle 4 --cleared` gave **40/40 ok**
(baseline without a fix ≈ 5% bad, 8/162); `fix-status` showed 39 restarts
(mode change). Sleep/wake tests fine; after a wake: 1 restart "after the EC's
own init". User-visible: the switch is instant, then black, then static, then
the picture resyncs.

fix3 (`ocm-v1.06.D9-fix3.bin`): display-on (`0x29`) moved from the end of the
init (sent in command mode, so the lit panel shows its memory as static) to
after the switch to video plus 40 ms, as Valve's Galileo firmware orders it;
`DELAY_SCALE = 1` (1 tick = 1.13 ms ≥ 1 ms); settle 282 ms instead of 1.13 s.
Waits ≈ 360 ms per restart instead of ≈ 1.4 s.

## fix3 on hardware (2026-11-29)

`drm_modecycle -n 40 --settle 2 --cleared`: **37 ok, 3 cleared, 0 bad** (the
3 showed the fault briefly before the bridge's restart fixed it). No static;
the restart blink is much shorter. Sleep/wake fine. The boot service is not
needed with this firmware (it was disabled for all fix tests).

## fix4 = Fix v1: shorter blink (`--fast-restart`)

`ocm-v1.06.DE-fix4.bin` (`c4cd7ba2…`; build with `--version-build 0xDE
--panel-restart --fast-restart`). It differs from fix3 by three wait values
(plus the version byte and CRC), and the fix3 build is unchanged.

| Emulated with 1.13 ms ticks | fix3 | fix4 |
|---|---|---|
| Settle after `VIDEO_STABLE` (ticks) | 250 | 100 |
| Wait after display-off / sleep-in (ticks) | 64 / 150 | 20 / 108 |
| Display-off to display-on | 380 ms | 282 ms |
| `VIDEO_STABLE` to display-on | 662 ms | 396 ms |

- Excludes any blank time before the bridge reports `VIDEO_STABLE`.
- fix4 sleep-in to sleep-out: 124 ms (at least 120 needed). Sleep-out to
  display-on: 134 ms. The 60 ms sleep-out wait (Linux: 120) and the 40 ms
  wait before display-on are unchanged.
- The EC starts its own panel init 29 ms after `VIDEO_STABLE` in the emulator;
  the settle is 113 ms. If the EC takes longer than that on hardware, the two
  sequences could overlap, so test boot and sleep/wake.
- A DSI reset during a restart or its cooldown still does not trigger another
  restart. The shorter settle makes a late second reset more likely to land
  there, so test for faults that remain.

### fix4 on hardware (2026-11-29)

`0x99 = 0xde`, ready `f2`. With the fix on, `drm_modecycle -n 40 --settle 2
--cleared` (`20261129-201027.jsonl`) gave **38 ok, 2 cleared, 0 bad**.
`fix-status` went from 3 to 44 restarts (40 switches plus, most likely, the
return to the desktop), and the last reason was a mode change. The user
reported several sleep/wake cycles as fine (number not recorded). Repeated
cold boots were not tested separately. Blink times are emulated, not measured.
Released as **Fix v1**.

## Native brightness (released in Fix v2, `0xE3`)

Replaces `decksight-brightnessctrl`. This is how Galileo handles brightness:
the bridge reports OLED and AUX backlight support in DPCD `0x317`. The AMD
driver then writes the level in millinits to `0x320` and sets `0x32E` bit 0,
and the bridge sends DCS `0x51`. Emulated Galileo levels follow
`4094 * (nits / 1000) ^ (1 / 2.2)`. Those values are for Valve's panels and
aren't used here. The driver behaviour was checked in mainline Linux 7.2, not
Valve's kernel.

| Image | Options added to Fix v1 | SHA-256 |
|---|---|---|
| `0xE1` | `--native-brightness`: handles levels, but doesn't tell the driver | `3f10d41c…` |
| `0xE2` | also `--advertise-oled`: sets `0x317 = 0x13` | `71de7359…` |

Apart from the version and CRC, they differ only in the code that sets `0x317`.
`0xDF` and `0xE0` were earlier builds without the DPCD zones below. They were
never flashed and shouldn't be.

**DPCD zones (2026-11-29).** On Fix v1, the read-only check passed: `0x317` and
`0x320`-`0x32F` read 0 over AUX and in the bridge. The first test write to
`0x320` failed with `EIO`. The kernel returns `EIO` for a refused write, but
other AUX errors can cause it too. The chip header calls `0x3180`-`0x318C`
`FLOATING_DPCD_ZONE_0/1`. Stock (`0x3033`) sets zones 0-1 to `0x29` and `0x08`.
Galileo (`0x45CF`) sets the same two, then zones 2-7 (`0x3190`-`0x31BC`) to
`0x18`, `0x19`, `0x1B`, `0x2A`, `0x2B` and `0x2C`.

Each value appears to be a DPCD address >> 5, i.e. a 32-byte block: `0x29` =
`0x520` (which includes stock's ISP controls at `0x52D`), `0x18` = `0x300`
(includes `0x317`) and `0x19` = `0x320` (includes the brightness registers).
The images set only zones 2 and 3.

**Confirmed on the Deck (Fix v1, no flashing):** zones 0-1 read `0x0029` and
`0x0008`; zones 2-3 read `0x0202` and `0x0203` before the change. After `unlock`
set zones 2-3 to `0x0018` and `0x0019`, `regtest` passed for `0x320`-`0x325`,
`0x32E`, `0x317` and `0x32F`. Each AUX write appeared in the bridge's matching
page `0x13` register, and the original values were put back. Before `unlock`,
only the `0x320` write had been tried (`EIO`). Both zones were set together, so
the exact block boundaries weren't tested.
`decksight-brightness.py unlock` writes the same values at runtime, until
power-off, and only if zones 0-1 match, so the idea can be tested on Fix v1
without flashing.

**`0xE1` on the Deck (2026-11-29):** after a full power-off, the firmware had
set zones 2-3 itself. Manual levels of 50, 10, 100 and 30 % were all taken, and
the user saw the brightness change. At 30 % (149.5 nominal nits), 10 refresh
switches were all ok (`20261129-211948.jsonl`). Restarts went from 3 to 14: 10
switches plus, most likely, the return to the desktop. The stored level was
unchanged and control was 0. The user saw it stay at 30 % with no flashes. It
woke from sleep brighter, as expected, because nothing resends the level.

**`0xE2` on the Deck (2026-11-29): the AMD driver switched to AUX brightness.**
After a power-off, `0x317` = `0x13` and `max_brightness` = 496000 (it was
65535), matching the predicted range for this EDID. Linux brightness was 173600
(35 %). Without any `set` command, the bridge had level 169.763 nits and control
0, so the driver sent a level and the bridge took it. That's slightly below the
straight-line value (174.25 nits). sysfs still reports a non-linear scale, so the
driver's custom brightness curve is the likely reason. The driver also wrote
`0x32F` = 1. It hasn't been seen writing 0 before video stops.

Later in the same boot, after four sleep/wakes with no display errors in the
kernel log, the Linux brightness was 30 % and the bridge had 145.8 nits with
control 0. The bridge had been powered off since then: one restart, "after the
EC's own init". So a level was sent after the last wake, but it isn't known
whether the driver restored it or the slider moved. A refresh run ended early
(`20261129-214403.jsonl`, two switches, one labelled ok). Restarts went from 1
to 4, and the level was unchanged afterwards. DPCD reported a maximum of 4 x 5.4 Gbps
while running 2 x 2.7. That's the known value after a wake, already seen with
stock bridge firmware, so it isn't from `0xE2`. Still to test: a full refresh
run, and the user's checks in both modes, with the light sensor and at wake.

- **Start-up:** `0x200A` runs before the wait for the EC's table, while HPD is
  still forced low. It sets DPCD zones 2-3, clears `0x320`-`0x32E`, whose contents are unknown at
  power-up, and sets `0x317` in `0xE2`. The zero read-back makes the driver use
  its own saved value.
- **Updates:** checked on each main-loop pass. A level is sent only when the
  fix is idle or in cooldown (never in A1-A3), the stream is stable (IRAM
  `0x66` = 1), the DSI host is running in video mode, and both FIFOs are
  empty. Otherwise it stays pending. The request bit is cleared before the
  level is read, so an update during a send isn't lost. The stack stays within
  the existing limit.
- **Restarts:** the level is sent just before display-on, so the panel doesn't
  light up at the init table's full brightness. If no level has been set, the
  restart sends exactly what Fix v1 does. The EC's own init at boot and wake
  still sends `0x0900` until the bridge's restart.
- **Limits:** level 0 is ignored. Everything else maps to `0x280`-`0x900` with
  a straight line over 1-496 nits, the driver's range for the r04 EDID and
  about the same feel as the old service. Light output has not been measured.
- **Off switch:** `0xD2` in `0x01:0xB9` until power-off. This register is shared
  with `fix-off` (`0xD1`), so only one can be off at a time.
- **Not used yet:** DPCD `0x32F`, the possible early warning.
- **Tools:** `tools/decksight-brightness.py` (`status`, `zones`, `unlock`,
  `regtest`, `set`, `off`, `on`). `set` only works on `0xE1`. Tests: `tools/test_brightness.py` and
  `NativeBrightness` in `tools/bios/test_ocm_patch.py`.

### Black screen on Game Mode -> Desktop with `0xE2`, and `0xE3` (2026-11-29)

**Symptom (user, `0xE2`):** Game Mode worked, but the OLED went black on every
switch to Desktop Mode, until a sleep/wake. The user doesn't think it happened
before. The kernel log had no amdgpu errors. A gamescope crash was logged once,
but nothing links it to the black screen.

**Recording** (`watch-20261129-220211.log`, read-only, about 50 ms per sample,
pasted up to 168 s of the 180 s). Two earlier changes turned DPCD `0x32F` off
and on once, and each got a normal restart. The Desktop switch did it twice:

| Seconds | Event |
|---|---|
| 29.73 | panel signal off; sink out of sync about 0.1 s later |
| 31.04 / 31.09 | signal on, then **off again** |
| 31.14 | state `A1` for the first video |
| 31.25-31.55 | sink out of sync, but the restart is running |
| 31.60 | signal on again |
| 31.65-32.20 | restart finished; cooldown `A4` |

`restarts` didn't rise after that. So the restart ran for video that was already
going away, and the second `VIDEO_STABLE` was ignored. If a later DSI reset
cleared the queue, the display-on command (`0x29`) may have been lost, but that
wasn't observed. **Fix v1 has the same weakness** (`E2` didn't change the state
machine), but this exact timing has only been recorded on `E2`.

**Early warning:** in all three changes, `0x32F` went to 0 about 0.1-0.15 s
before `SINK_STATUS` dropped. That roughly matches mainline's 150 ms
`OLED_PRE_T11_DELAY`. It's promising for sleeping the panel before the DSI
reset, but needs finer timing.

**`0xE3` = Fix v2** (`--follow-panel-enable`, SHA-256 `0eadeed1…`, emulator-tested,
then flashed) is `E2` plus:

- Start-up sets `0x32F` to 1, so BIOS and boot video still get restarts until
  the driver says otherwise.
- In `A1`, `A3` and `A4`, if `0x32F` bit 0 is 0, go to the new state `A5`. From
  there, the next `VIDEO_STABLE` goes to `A1`, and EC command mode goes to `A2`. If
  the signal is on for `FOLLOW_MS` (1000 ticks, 1130 ms) with no new
  `VIDEO_STABLE`, do a backup restart (reason 3).
- It checks the signal's level, not a change. An off period that starts during
  the blocking restart is seen afterwards, as long as it outlasts the restart.
  The shortest recorded was about 0.5 s; a restart takes about 0.3-0.4 s. The
  restart never writes `0x32F`, so it can't trigger itself.
- The backup restart skips the cooldown. The first version waited 500 ticks
  and then used it, and **the replay showed the same failure** when the second
  video came late. The recording allows up to about 635 ms after the signal.

**`0xE3` on the Deck (2026-11-29):** the user reports that the black screen is
fixed. In that boot up to 22:28, the log shows one Game -> Desktop switch, with
no sleep or amdgpu errors after it. No recording was made on `0xE3`, so the new
states weren't seen on hardware. A refresh run ended early
(`20261129-222628.jsonl`): two changes, with one labelled ok and the other not
labelled. The last restart reason was 1, a normal mode change. Still to test:
more mode switches, sleep/wake, cold boots, the screen turning off when idle and
a full refresh run.

`FollowPanelEnable` replays the recording. `E2` misses the second video whenever
it arrives in the cooldown. `E3` restarts for it at every time tested, including
longer restarts and much later video. Other tests cover normal switches, boot,
wake, long off periods, repeated toggles and loops.

### Brightness curve and KDE's EDR: `0xE4` (2026-11-30, emulator-tested, not flashed)

With Fix v2, KDE 6.7.3's EDR starts for a PQ video (ffplay, `tools/hdr/edr_check.py`):
at 40 %, sysfs brightness rose from 198401 to 496000 in about 3 s, then came
back down. **The user saw a white window get brighter during the video, then
dim again when it stopped.** KWin expects light to follow `(0.04 + b) / 1.04`
at slider position `b`, and darkens everything else to match. Getting brighter
means the panel's light rose by more than KWin's 2.36x. Ignoring the driver's
curve, v2's straight line (about `0x51A` to `0x900`) only does that if light
rises faster than about level^1.5. **The real exponent hasn't been measured**;
2.2 is what Valve's bridge uses for its own panels.

`0xE4` (SHA-256 `87a4c2ef…`) is Fix v2 plus `--brightness-gamma 2.2`. Only the
brightness table, version byte and CRC differ. The limits are still
`0x280`-`0x900`. On a 2.2 panel, the model keeps white within 2 % at every
5 % step from 5 to 100 % (v2: up to about +52 %). If the real exponent is 1.8,
white would dim by 4-18 % at 10-80 %. On a 2.2 panel, the same slider position
is also brighter than on v2: about +36 % at 10 %, +54 % at 20-30 %, +48 % at
40 % and +14 % at 80 %.

The first highlights clip had no peak brightness, so KWin assumed 10,000 nits
and its tone mapping put 1,000 nits at 0.95x normal white. That explains why no
patch looked brighter than white, so that run says nothing about highlights.
The clips now include their peak. `exact.mp4` (400 nits) fits in the headroom
at 40 %, so KWin shouldn't compress it.

## Early panel sleep: `0xE5` (2026-12-02, emulator-tested, NOT to be flashed)

Superseded by `0xE6`: E5 sleeps the panel early and then still runs the full
restart (two fixes stacked), which doesn't tell us which order is right.


`--sleep-on-panel-off` (needs `--follow-panel-enable`). `0xE5` (SHA-256
`b010f464…`) is Fix v2 plus this option. On `0xE2`, DPCD `0x32F` dropped
about 0.1-0.15 s before `SINK_STATUS`, while video was still running. So when
the driver clears `0x32F` with the fix idle or cooling down, `0xE5` sends
`05 28` (display off), waits 20 ticks and sends `05 10` (sleep in). The DSI
reset that follows happens with the panel asleep, closer to Valve's order.
Fix v2's restart still runs when video comes back, so faults are still
corrected.

- It only sends in idle or `A4`, never in `A1`-`A3` where the EC may be using the
  link, and only with video mode, the host running, `0x66` = 1 and empty
  FIFOs. All waits are bounded. Result codes in DPCD `0x331`: 1 = sent, `0x81`
  command mode, `0x82` host in reset, `0x83` no stable video, `0x84` FIFO
  busy, `0x85` stopped after display off. `0x330` counts sleeps sent. Both
  are shown by `decksight-brightness.py status`.
- With `fix-off`, it sends nothing and behaves exactly like v2 (tested).
- The stack stays within the existing limit, and the v1 and v2 builds are
  unchanged. `SleepOnPanelOff` reruns every `FollowPanelEnable` test, including
  the replay of the recorded Desktop switch: it sleeps once, then restarts once
  for the second video.
- **What to measure:** v2 showed the fault briefly before the blink cleared it
  in 2-3 of 40 changes ("cleared"). If the panel is asleep during the reset,
  those brief faults should stop and each switch should be one continuous
  black. This does NOT yet test whether the full restart is still needed;
  that's a later build with a lighter wake-up.

## One sequence, two wake orders: `0xE6` (2026-12-02, emulator-tested, not flashed)

`--wake-after-sleep` (needs `--sleep-on-panel-off`). Image
`ocm-v1.06.E6-wake-order-test.bin`, SHA-256 `355f07de…`. Instead of E5's
early sleep plus a full restart, the panel gets one sequence, as on Linux and
Valve's OLED bridge: when the driver turns the panel off (`0x32F` = 0), sleep
it (`28`, 20 ms, `10`); when video is stable again, **only wake it**: the restart
table from "command mode" on (`9C`, `11`, 60 ms, the init, video, level, `29`).
So there is no second display-off/sleep-in. The panel sleeps for at least
120 ms before sleep-out (tested on the recorded Desktop switch).

Two wake orders, chosen at runtime (DPCD `0x332`, `decksight-brightness.py
order A|B`, back to A at power-off):

- **A** (default): no link reset (`PWR_UP`) at the switch to video, like the
  EC's own wake-up path, which went bad 3 times in 20.
- **B**: the DSI host reset (`PWR_UP` 0, 5 ms, 1) as video starts, which every
  v1/v2 restart has had (201 of 201 good where known).

If the panel wasn't put to sleep by us first (start-up, wake from suspend where
the EC does its own init, or video without an "off"), it does v2's full
restart, so those paths are unchanged. **E6 doesn't correct faults on the wake
path**: a bad wake stays bad, which is the point of the test. Counters:
`0x333` asleep, `0x334` wakes A, `0x335` wakes B, `0x336` full restarts (8-bit),
shown by `status`. `WakeAfterSleep` reruns every earlier test; v1, v2 and E5
build unchanged.

## Panel start-up commands compared (2026-12-02)

All three are for the Chipone ICNA3512. The Odin 2 Portal Android set-up is
from AYN's device tree in LineageOS
(`dsi-panel-icna3512-1080p-dsc-cmd.dtsi`, `timing@4`, 60 Hz).

| | DeckSight r04 (the EC; Fix v1/v2 repeat it) | Linux mainline | Odin 2 Portal Android |
|---|---|---|---|
| Hardware reset | none (no reset line control known) | 20/20/20 ms pulse | 1/0/1, 20 ms each |
| Wait after sleep out (`11`) | **60 ms** | 120 ms | 120 ms |
| `48` (DSI mode) | `03` | `20` (165 Hz) | `00` at 60/90 Hz, `20` at 165 Hz, `30` at 144/120 Hz; comment: "HFR_MODE ..., DSI_MODE = Command Mode - Through GRAM" |
| `53` (write control display) | **`69`** | `E0` | `E0` |
| DSC | turned off (`07` packets) | on: PPS packet | on: vendor `C6`/`C7`-`C9` (10 bpc, 10 bpp, one 1080 x 20 slice) |
| Tearing effect | `34`, `44 00 10`, `35` | `35 00` | `35` |
| Page `0x0F` reg `CE` | not set | `22` | `52` |
| Other vendor writes | page 2 `ED 00 30`; page 1 `B4 10 00 00 03 10` | none | PWM/HBM area (page 7 `E5`), CE, edge, contrast, HDR, HDR dimming, SLR and paper mode (page 14), `BC Control 2` (page 5), `Timing Control 1` and PWM control, which change with refresh rate |
| Unlock `FD` relocked | no | no | yes (`FD A5 A5`) |
| Display on | then video | after PPS + 20 ms | then wait 120 ms |
| Brightness (`51`) | `09 00` = `0x900` (6 bytes) | through the backlight device (max 4096) | Android max 3515 |

The meanings come only from the vendor's comments. Nothing is from a
datasheet.

- `48 03`: the Android comment suggests the low bits select the DSI mode. `03`
  is probably video mode (DeckSight runs video mode); the high bits select
  high-frame-rate modes.
- `53`: AYN's ICNA3520 device tree (same family, Odin 2 Thor / Odin 3)
  describes its `53 E0` as "HBM_MODE = HBM1, BCTL = On, BC_DIM_EN = Off,
  BC_DC_EN = Off, HBM_EN = Off". Those are five fields in one byte, but **the
  bit positions aren't given**. `E0` = `1110 0000`, so HBM_MODE and BCTL are in
  bits 7-5, and BC_DIM_EN, BC_DC_EN and HBM_EN are 0 somewhere in bits 4-0. In
  standard MIPI DCS, bit 5 is BCTL, bit 3 is display dimming and bit 2 is
  backlight. If Chipone follows that, r04's **`69` = `0110 1001`** has a
  different HBM_MODE in bits 7-6, BCTL on, **dimming on (bit 3)**, and bit 0
  set (HBM_EN or BC_DC_EN?). All of this is inferred. Dimming on would make
  the panel fade brightness changes, which matters for EDR's quick changes,
  and a set HBM/DC bit could affect peak brightness or PWM. **Test it while
  watching, not blind.** The ICNA3520's `48` comments: `00` = normal, `10` = HF1
  mode, DSI_MODE = through GRAM. So r04's `03` is probably a different
  DSI_MODE (video) in the low bits.
- The 60 ms sleep-out wait is shorter than both others use (120 ms). Commands
  sent while the controller is still starting up are a possible factor in bad
  starts (not tested).
- The Android picture-enhancement registers (CE, edge, contrast, SLR, paper
  mode) aren't set by DeckSight, so they're at the controller's defaults or
  were set some other way. They may affect colour and sharpness.
- **Suggested order for tests, one change at a time, through
  `decksight-panel-dcs.py` on a running panel or as a firmware build:**
  (1) 120 ms after sleep out in the restart table, (2) `53 E0`, (3) `CE 22`.
  Don't copy the Android PWM/HBM or timing blocks: they're tied to
  that device's command mode and refresh rates.

**E6 result on the Deck (2026-12-04): failed.** Order A gave colour faults
when Game mode started and on Desktop switches, and after a few switches the
screen went black and stayed black (hard reset). The runtime order setting
never reached order B: **the bridge loses power on every Game/Desktop switch
and suspend**, so DPCD RAM settings and counters reset each time. The
emulator found how a black screen can last: after our sleep, a restart that
is skipped (`rs_skip`: link not running) leaves the panel asleep, and nothing
wakes it until the next video event.

## Proper wake: `0xE7` (2026-12-05, emulator-tested, not flashed)

`--proper-wake`. Image `ocm-v1.06.E7-proper-wake.bin`, SHA-256 `07cbad0e…`.
It does one sequence per Game/Desktop switch or refresh change, in the
Linux/Valve order, with nothing to set at runtime:

- Driver turns the panel off (`0x32F` = 0): display off, **50 ms** (Linux),
  sleep in.
- Video stable again: wake with the link reset as video starts (E6's order B,
  now built in): command mode, `9C`, sleep out, **120 ms** (Linux; r04 60),
  the init, link reset, video, level, display on.
- **Safety net (new state `A6`):** if the panel is still asleep 0.5 s after
  the driver wants it on, wake it again (reason 4), and keep retrying. Counted
  in DPCD `0x337`. 60 random event timelines with skipped wakes all end awake.
- Boot and wake from suspend are unchanged: the EC's own init, then v2's
  full restart. The boot logo has never shown the fault.

`ProperWake` reruns every earlier test. v1, v2 and E6 build unchanged.
`status` shows `asleep`, `wakes`, `full restarts` and `safety-net wakes`.

## What the OLED Deck's bridge does at a video start (REA/Rizin, 2026-12-05)

Stock (LCD and r04 share the same bridge firmware): `video_event_handler`
(`0xFDC`) calls `dsi_host_reset` (`0x2AF3`) on every "stream stable" (`0x60C0`
bit 0, call at `0x112B`) and every recalculation (`0x116B`). That routine
pulses `PWR_UP` **and rewrites `PHY_RSTZ` (`0xA0` = `0F C0 10 00`) and
`LPCLK_CTRL` (`0x94` = 1)**, under a panel that is still running.

Galileo (F7G0112): its handler (`0x2776`) calls `0x0026` (vertical blanking
from the incoming height) and `0x5F1C`, which **only pulses `PWR_UP`**.
`0xA0`/`0x94` are written only in its full DSI set-up `0x0844`, called once
from the start-up path (`0x2C1B`, after the panel start-up `0x5FBE`). And by
then the panel is asleep with the link in command mode: on `0x32F` off it
sends `28`, `10`, waits 120 ms and switches to command mode (`0x531E`).

## Valve design: `0xE8` (2026-12-05, emulator-tested, not flashed)

`--valve-wake`. Image `ocm-v1.06.E8-valve-design.bin`, SHA-256 `8c4b8c06…`.
It copies the Galileo design onto DeckSight's own panel settings:

- `0x32F` off: display off, 50 ms, sleep in, **120 ms, command mode**.
- While asleep, `video_event_handler`'s reset (both call sites redirected) is
  **`PWR_UP` 0 → 1 only**. When awake (boot, wake from suspend, fix-off) it is
  stock `dsi_host_reset`, so boot is unchanged. Counter: DPCD `0x338`.
- Video stable: sleep out, 120 ms, DeckSight's init, video, level, display on,
  with **no extra reset** (E6's order A table).
- Command mode while asleep is ours: the EC checks in A1/A5 and the restart's
  "video mode" check are skipped while asleep (the EC only inits after the
  bridge powers up, which clears the flag).
- E7's safety net (0.5 s, reason 4).

`ValveWake` reruns every earlier test. v2 and E7 build unchanged. `status`
shows `asleep`, `wakes`, `full restarts`, `safety-net wakes`, `light resets`.

## Valve only: `0xE9` (2026-12-05, flashed and tested on the Deck)

`--valve-only`. Image `ocm-v1.06.E9-valve-only.bin`, SHA-256 `a5993e7b…`.
E8 without any of v2's corrections, so the panel only ever gets one start:

- The reset at **every** video start is the light one (`PWR_UP` only), as on
  Galileo, which sets up the PHY only at start-up. `video_init`'s own reset
  (`0x209C`) is stock, so the bridge's start-up is unchanged. Fix-off goes
  back to stock.
- **No v2 restarts.** A restart asked for while the panel is awake (after the
  EC's start-up at boot, wake or a Game/Desktop switch, or video without an
  "off" first) sends nothing; it's counted in `0x336`. Boot is the EC's
  start-up alone, as on r04.
- Sleep, command mode, wake and the safety net as E8.
- DPCD `0x339` counts the EC's start-ups, so a fault can be traced to our wake
  or to the EC path.

**Result on the Deck (2026-12-05):** colours right on every change, and no
double flash. 40 refresh changes (`drm_modecycle.py -n 40 --settle 2
--cleared`) were all good; Game/Desktop switches were good too. `status` after
the refresh changes: 43 sleeps, 43 wakes, 181 light resets, 1 EC start-up,
1 restart not sent, 0 safety-net wakes. After a switch the counters had
started again (the bridge loses power): 1 EC start-up, 9 light resets, no
fault. r04 faulted on 5 of 102 refresh changes, so 40 good ones is a strong
start, but not yet proof (about a 1 in 8 chance at that rate); a longer run,
more switches and sleep/wakes are still to do.
A second run (`-n 100 --settle 0.5 --cleared`) was also all good: 140 of 140
in total, which would happen by luck at r04's rate only about 1 time in 1,100.
Game/Desktop switches were all good as well. **E9 is the reference build** from
here on; later builds are compared against it. (Superseded 2026-12-11: the
reference build is now Fix v3.3, `0xFC`, which keeps E9's design.)

If the EC start-up path ever faults on E9, see E10 below (built, then
dropped): the bridge owns the start-up as on Galileo.

## Bridge start-up: `0xEA` / E10 (2026-12-05, DROPPED: never flashed, kept for information)

`--bridge-start`. Image `ocm-v1.06.EA-bridge-start.bin`, SHA-256 `40d87d45…`.
E9 plus the one remaining difference from Galileo: the bridge, not the EC,
starts the panel.

**Dropped before testing.** It adds about 0.2-0.3 s of black to every boot,
wake and Game/Desktop switch (the EC's start-up runs to the end, then the
bridge's own start), and E9 already showed no faults on any path tested. E9
stays the reference. The option, its tests and the status fields remain, in
case E9 ever faults on the EC start-up path (EC start-ups going up at a
fault), which is the one problem E10 would address.

- At power-up (boot, wake, every Game/Desktop switch) the bridge arms a hold
  (DPCD `0x33A` = 1).
- At the first video start, instead of the light reset it holds the DSI host
  in reset (`PWR_UP` = 0, `0x33A` = 2). The EC then sends its whole start-up
  (display off, sleep in, command mode, init, display on) into a host that
  sends nothing, so the panel stays dark and untouched.
- When the EC is done (command mode, then back to video, then 100 ms), the
  bridge switches to command mode, releases the host and sends the proven
  start once: Fix v1/v2's sequence (sleep out, init, video, level, display on).
- Fallbacks, so the host is never left held: no EC start within 1 s of video
  stable (reason 1), the EC never finishing within 1 s (reason 5), or no
  "video stable" within 2 s of the hold (state A7, reason 5). Each ends in the
  same single start.
- Fix-off at the first video start: stock reset, no hold.
- Everything after start-up (sleep, wake, light resets, safety net) is E9.

Why it should be safe for the EC: in the emulator with the real r04 EC code
(`test_ec_takeover.py`), the EC's panel start-up only reads three bridge
status registers (`0x01:05`, `0x90`, `0x91`) and never the DSI host; its panel
packets are one-way writes to `GEN_HDR`, `GEN_PLD_DATA` and `MODE_CFG`. It
reaches its idle state, not its failure state `0x18`.

Not known until it runs on the Deck:

- whether the DSI host drops packets written while it is held (Linux's
  dw-mipi-dsi driver configures it with `PWR_UP` = 0, so register writes are
  accepted). `0x33C` records the FIFO status at the release: `0x05` means
  empty, so the EC's packets were dropped. Anything else means they were
  queued and were sent at the release (a double start).
- whether anything else in the stock firmware releases the host during the
  hold. Bit 7 of `0x33C` is set if so.

`status` shows: EC start-ups, bridge start-ups, the hold state and the
release status, plus E9's counters.

## The panel's datasheet (closest match, 2026-12-02)

No datasheet for DeckSight's own panel is public. The closest is **Hongguang
HG070FH002** (7" 1080 x 1920 AMOLED, **ICNA3512**, FT3519 touch, module
89.13 x 160.91 mm; the Linux driver gives the Odin 2 Portal panel as 160 x 89
mm, and says "some Tianma panels"). It is likely the same glass family,
**not confirmed** to be ours.

| | Min | Typ | Max |
|---|---|---|---|
| Normal white (nits) | 720 | 800 | 880 |
| HBM white (nits) | 900 | 1000 | 1100 |
| Gamma (grey 16-240) | 2.0 | 2.2 | 2.4 |
| VDDI (logic) | 1.65 V | 1.8 V | 1.95 V |
| VCI (analogue) | 2.65 V | 3.0 V | 3.6 V |
| VBAT (on-module EL PMIC) | 4.0 V | 4.2 V | 4.8 V |

Colour (CIE 1931, typ): white 0.310/0.316, red 0.682/0.315, green
0.240/0.716, blue 0.138/0.046; "NTSC 100 %"; contrast 100,000:1. No 0x51
setting-to-nits table. So Shade Technik's 800 nits is this panel's typical
normal-mode white; which `0x51` value reaches it isn't stated. The measured
gamma 2.36 is inside the 2.0-2.4 tolerance.

Main FPC, 39 pins (connector OK-F302-39115):

| Pins | Signal |
|---|---|
| 1-3, 9, 12, 15, 18, 21, 24, 27, 32 | GND |
| 4-8 | VBAT (EL PMIC supply) |
| 10, 11, 39 | not used |
| 13/14 | D3 P/N |
| 16/17 | D0 P/N (bidirectional: DCS reads) |
| 19/20 | CLK P/N |
| 22/23 | D1 P/N |
| 25/26 | D2 P/N |
| 28 | **RST** (display reset) |
| 29 | VDDI |
| 30 | VCI |
| 31 | TE (tearing effect out) |
| 33-38 | touch: AVDD, DVDD, SDA, SCL, RESET, INT |

The panel makes its own OLED voltages (ELVDD/ELVSS) from VBAT, so the board
only supplies VBAT, VDDI and VCI. **RST is a real pin.** Linux, AYN's Android
and (by its init) Valve all pulse it before the init; nothing in r04 that we
know of does. Who drives it on DeckSight (the bridge, the EC, or a fixed
pull-up) is unknown and the next thing to find.

## Display stream compression (DSC) on the panel link (2026-12-02, feasibility)

- **The panel supports it**: Android runs the ICNA3512 with DSC at 10 bpc and
  10 bpp, one 1080 x 20 slice per line, in command mode.
- **The stock bridge firmware has partial support**: `SW_PANEL_INFO_1` bit 1
  becomes IRAM `0x9D` = 2 (`f_0666`, `0x06C0`). Emulating set-up with DSC on
  changes only `0x0148` (0 to `0x15`), PLL `0x7010` (`0x40` to 0) and DSI
  `0xC0F0` (1). It doesn't change any DSI timing and **doesn't program the PPS
  registers** (page `0x02` `0x80`-`0xEF`; set-up only uses the computed timing
  at `0x0214`-`0x0226`). `0x9D` is read in about 12 more places
  (`0x05EC`, `0x07F0`-`0x0860`, `0x2274`-`0x2312`), which haven't been traced.
  So DSC would need PPS programming written by us, the panel's DSC set-up, and
  checks of every `0x9D` path.
- **It only helps the bridge-to-panel link.** The host link is 2 x 2.7 Gbps =
  4.32 Gbps of data. 1080 x 1920 with the Lua blanking (1240 x 1998) at 8 bpc
  needs 24 bits x 2.48 Mpx per frame, so about 72 Hz is the limit. **80 Hz
  (198.2 MHz x 24 = 4.76 Gbps) shouldn't fit at 8 bpc**, so the driver probably
  sends **6 bpc** at about 73-80 Hz (not checked: needs root to read
  `/sys/kernel/debug/dri/0/eDP-1/output_bpc` or similar). 90 Hz would need a
  faster host link (HBR2 or 4 lanes; the bridge reports 4 x 5.4 Gbps as its
  own defaults after a wake, but the board wiring and the APU's eDP lanes
  haven't been checked) as well as DSC on the panel link.
- **Mainline Linux (2026-06)** runs the Odin 2 Portal at 165 Hz with DSC 1.1,
  8 bpc, 8 bpp (3:1), 2 slices of 540 x 20, sent as a PPS packet after
  `48 20`. The panel accepts both 8 bpc DSC and uncompressed RGB888 (r04).
- DSC on the panel link alone **gains nothing**: the 2 x 2.7 Gbps host link is
  the limit, and the DSI link already carries what the host link delivers.
  Higher rates need the host link first (HBR2, or eDP DSC passed through
  the bridge, which the stock firmware has no sign of). It doesn't relate to
  the colour fault.
- **Verdict: possible, but a large project with two unknowns that need
  hardware tests (host link speed, then PPS).** Check bpc at 80 Hz first.

### Measured on the Deck (2026-12-05, `tools/decksight-link-check.py`, read-only)

Runs at Desktop 60 Hz, Game mode timings at 60 and 80 Hz (`drm_modecycle.py
--link-check`), and after a sleep/wake. Files in `~/decksight-dsc/`.

- **eDP link: 2 x 2.7 Gbps in every case** (driver: current, verified and
  reported all `2 0xa`). 80 Hz needs 4.76 Gbps at 8 bpc against 4.32 Gbps,
  so it can only be 6 bpc (debugfs `output_bpc` printed only "Maximum: 8").
  8 bpc ends at about 73 Hz (Lua timings) / 75 Hz (EDID timings); 10 bpc at
  about 58-60 Hz.
- **DSI: lane clock follows the pixel clock.** `VID_HLINE` = 931 in every mode;
  0.87-0.89 Gbps per lane at 60 Hz, 1.19 at 80 Hz, always RGB888
  (`DPI_COLOR_CODING` 5), so the bridge expands 6 bpc input to 8 bpc. DSI
  timing registers are identical at 60 and 80 Hz.
- **After a wake only DPCD `0x001`/`0x002` change**: `0a 82` (2 lanes, 2.7) to
  `14 c4` (4 lanes, 5.4, TPS3), the bridge's own defaults; at boot r04's EC
  table writes `0a 82`. The driver keeps the link it verified at boot. The
  extended block `0x2200` always reads `14 19 c4 c1` (rev 1.4, a non-standard
  rate byte `0x19`, 4 lanes) and is ignored (`0x00E` bit 7 is 0).
- **The eDP DSC capability block is filled in but switched off**: `0x060` =
  0 (no DSC), but `0x061`-`0x06C` = `12 00 00 00 00 01 00 00 01 02 00 08`
  (DSC 1.2, block prediction, RGB, 8 bpc, slice width up to 2560); FEC
  capability `0x090` = `0x0F`. Unchanged after a wake. Whether a DSC decoder
  exists behind it is unknown.
- Bridge DSC parameter block (page `0x02` `0x80`-`0xEF`): all zero. Page
  `0x70` `0x00`-`0x1F`: `15 .. 08 .. 40 .. c0` at offsets 0, 8, `0x0C`,
  `0x10`. XDATA `0x0148` = 0 (DSC off). DSI vendor registers `0xF0`-`0xFC` = 0.
- No PSR, no VRR range.

### HBR2 trains on the Deck (2026-12-05, `tools/decksight-hbr2-test.py`)

After a sleep/wake (bridge advertising `14 c4`), amdgpu's debugfs
`link_settings` was set to `2 0x14`: the link retrained at **2 x 5.4 Gbps**,
both lanes locked and aligned (`0x202`-`0x204` = `77 00 01`), DPCD `0x100` =
`14 82`. Switched back to 2 x 2.7 after 20 s with no problem. The only kernel
message was the usual HDCP "DTM TA is not initialized" line. The
picture looked normal. **10-minute run with video (`--watch 10`): 0 symbol
errors on both lanes, link locked at every 2 s reading**, normal picture by
eye, clean switch back. 4 lanes not tried (not needed).

The driver's "verified" link stayed 2 x 2.7, and that is what it uses to
choose colour depth for a mode. To get 8 bpc at 80 Hz, the bridge has to
advertise 5.4 Gbps at boot, before the driver first reads it (r04's EC table
writes 2.7).

### E9 + HBR2: `0xEB` (2026-12-05, flashed and tested on the Deck)

`--valve-only --advertise-hbr2`. Image `ocm-v1.06.EB-e9-hbr2.bin`, SHA-256
`198f1318…`. E9 unchanged, plus: at every bridge power-up the EC writes the eDP
link capability (DPCD `0x001`/`0x002`) as `0a 82` (2 lanes x 2.7 Gbps); the
bridge's main loop, which runs about every millisecond, puts back `14 c2`
(2 lanes x 5.4 Gbps, enhanced framing, TPS3), the combination soak-tested
above. It counts each fix in DPCD `0x33D` (expect 2 per power-up: one per
byte). Option A agreed with the user: this also applies to the boot logo's
link. Expected gain: 80 Hz at 8 bpc instead of 6 bpc; the eDP side has room
up to about 145 Hz at 8 bpc.

`status` shows the advertised link, the link in use and the count. Every E9
emulator test still passes on it.

**Result on the Deck:** boot logo and Game mode normal. `status`: advertised
`14 c2`, in use 2 x 5.4, put back 2 times. The driver now verifies
2 x 5.4 Gbps at boot (`link_settings` current, verified and reported all
`2 0x14`), so 80 Hz has room for 8 bpc (4.76 of 8.64 Gbps). 40 refresh changes
(40-80 Hz) all good at 2 x 5.4; E9's counters as before (46 sleeps and wakes,
197 light resets, 0 safety-net wakes). DSI unchanged: 1.19 Gbps per lane at
80 Hz.

### Above 80 Hz on E11: the bridge's pixel clock is the limit (2026-12-05)

Single modesets with `drm_modecycle.py` on `0xEB` (eDP 2 x 5.4 Gbps):

| Mode | Timings (H fp/sync/bp, V fp/sync/bp) | Pixel clock | DSI per lane | Result |
|---|---|---|---|---|
| 80 Hz | Lua 48/32/80, 3/14/61 | 198.2 MHz | 1.19 Gbps | good |
| 85 Hz | Lua | 210.6 MHz | 1.26 | picture doubled side by side, bright line down the middle |
| 90 Hz | Lua | 223.0 MHz | 1.34 | black |
| 80 Hz | 8/32/40, Lua V | 185.4 MHz | 1.19 | good |
| 85 Hz | 8/32/40, Lua V | 197.0 MHz | 1.26 | **good** |
| 90 Hz | 8/16/16, 3/14/43 | 199.6 MHz | 1.33 | **good** |

85 Hz failed at 210.6 MHz and worked at 197 MHz with the same DSI rate, so
the limit is the bridge's pixel clock (between 199.6 and 210.6 MHz), not the
DSI link (1.33 Gbps per lane works). The doubled picture fits a bridge that
switches to two pixels per clock above about 200 MHz while its output side
still expects one; a firmware setting for that mode has not been looked for.
Short blanking costs nothing on the panel side, because the bridge sends the
panel its own DSI timing (HSA 1, HBP 18, VSA 1, VBP 15, VFP 20) whatever the
host sends.

**Released as Fix v3 (2026-12-05).** 40 refresh changes at 40-90 Hz with these
timings were all good. `Gamescope/DeckSight.lua` now offers 40-90 Hz with them
(the original is kept as `Gamescope/DeckSight-80hz.lua`). In Game mode,
`tools/display/decksight-ball.py` (an SDL2 frame-timing test added as a
non-Steam game) ran at a steady 90 Hz with no missed frames. Not yet done: a
long soak at 90 Hz.

**Over-limit incident (2026-12-05):** 85 Hz with the long Lua blanking
(210.6 MHz) again, for a register comparison. No bridge register differed
from 80 Hz (`0x01:48`, page `0x70`, DSI), apart from the driver retraining at
a higher drive level (DPCD `0x103`/`0x104` `01` to `02`). Afterwards the
picture was **green**, with every bridge register normal. A 60 Hz change then
left it **black**: the bridge ran its sleep and wake twice (sleeps and wakes
108 to 110, `asleep 0`, no safety-net wakes), but the panel didn't come back.
Only a sleep and wake (the EC's full start-up) brought it back. Likely cause:
garbled DSI data at 210 MHz changed panel settings that only a power-up
resets. `drm_modecycle.py` now refuses modes above 200 MHz unless given
`--allow-over-limit`.

Room above 90 Hz at 1080 x 1920: none with one pixel per clock (120 Hz needs
249 MHz for the active pixels alone). A two-pixels-per-clock mode in the
bridge would move the limit to the DSI lanes (about 1.73 Gbps per lane at
120 Hz, against 1.33 tested). DSC on the DSI link would cut that by about 3.

## E12/E13: panel read-back and a DSC test switch (2026-12-05)

Image `~/decksight-bridge/ocm-v1.06.EC-panel-probe.bin` (build byte `0xEC`,
SHA-256 `7d690c9f33cfe0b55efdfbbd03e1f8214c14b1ff8093a09478e0d506edbf6390`).
Built with Fix v3's options plus `--panel-probe`:

```
--version-build 0xEC --panel-restart --fast-restart --native-brightness --advertise-oled
--follow-panel-enable --valve-only --advertise-hbr2 --panel-probe
```

Fix v3 (`0xEB`) plus two things that run **only when a tool asks for them**,
so boot and normal use stay exactly Fix v3. A request is acted on once, at
the next wake: the video is back (state A1), the panel is still asleep, and
the wake has not been sent. It runs from the main loop before the state
machine, so the wake follows straight after. Nothing survives a power-off
(suspend, Game/Desktop switch); start-up clears all of it.

**Request and results:**

| Where | Use |
|---|---|
| DPCD `0x33E` (AUX) | request: bit 0 = read the panel, bit 1 = DSC output wanted (cleared = off) |
| DPCD `0x33F` (AUX) | status: bit 0 = reads done, bit 1 = DSC output on, bits 4-7 = commands with fewer bytes than asked (max 15) |
| bridge `0x13:40`-`0x13:59` (mailbox) | the replies, in the order below, each in a slot of its size |
| bridge `0x13:60`-`0x13:6F` (mailbox) | bytes received per command |

The results sit past the AUX zones (`0x300`-`0x33F`), so the tool reads them
over the EC mailbox (page `0x13`).

### 1. Reading the panel

Why it is safe this time: the one earlier read (GREEN-CAST-FINDINGS, Get Power
Mode = `0x9C`) worked but rolled the picture, because the EC mailbox put it
into **live video**. Here the reads happen inside our wake, before sleep-out,
in command mode, with no video going to the panel. That is where Valve's
Galileo firmware reads its panel ID (`0x3C14`) too.

Read method, copied from Galileo's helper at `0x41B3`: `GEN_HDR` = `N << 8 |
0x37` (maximum return size), `GEN_HDR` = `cmd << 8 | 0x06` (DCS read, no
parameter), then poll `CMD_PKT_STATUS` (`0xC074`) bit 4 (read FIFO empty)
once per tick for at most 34 ticks, and read `GEN_PLD_DATA`
(`0xC070`-`0xC073`) byte by byte; reading the four bytes takes one word off
the FIFO. Anything left in the FIFO is thrown away before each read (at most
8 words). If any reply was short, `PWR_UP` is pulsed once at the end to reset
the host's read state. One wake takes about 20-30 ms longer; at most about
0.6 s if the panel never answers.

The byte count is in whole FIFO words: the host doesn't say how many bytes of
a long reply were real, so a 3-byte reply to an 8-byte request counts as 4.

Standard MIPI DCS reads only. They change nothing in the panel, and no
manufacturer bank is unlocked or selected:

| Slot | DCS | Bytes | What it is |
|---|---|---|---|
| `0x40` | `04` | 3 | display ID |
| `0x43`-`0x45` | `DA` `DB` `DC` | 1 each | ID1, ID2, ID3 |
| `0x46` | `A1` | 8 | device descriptor block (supplier ID, supplier data) |
| `0x4E`-`0x53` | `0A` `0B` `0C` `0D` `0E` `0F` | 1 each | power mode, address mode, pixel format, display mode, signal mode, self-diagnostic |
| `0x54` | `05` | 1 | DSI error count |
| `0x55` | `03` | 1 | compression mode (as the panel sees it) |
| `0x56` | `52` | 2 | brightness the panel holds |
| `0x58`-`0x59` | `54` `56` | 1 each | control display, CABC |

Power mode will read as asleep (sleep-out bit clear), because the reads come
before the wake.

### 2. DSC switch (the bridge's encoder; the panel is not told)

When `0x33E` bit 1 differs from `0x33F` bit 1: set or clear the EC table's DSC
flag (`0x01:B1` bit 1), put the two IRAM copies `f_0666` makes of it
(`0x9A`, `0x9D`: 2 with DSC, 1 without) straight into IRAM, clear DSI `0xF0`
(`dsi_setup` writes 1 with DSC but nothing without), then run `dsi_setup`
(`0x0103`), `timing_recalc` (`0x213F`) and `dsi_host_reset` (`0x2AF3`), and
go back to command mode. The wake then sends the panel's start-up as usual.

`f_0666` itself is not called (it needs 8 bytes of stack). The emulator
checks that the result matches the stock route (`f_0666`, `dsi_setup`,
`timing_recalc`, `dsi_host_reset` with the flag) byte for byte, over all of
XDATA and IRAM `0x77`-`0xC1`, both ways. On a warmed-up bridge DSC on changes
only: `0x01:48` `0x00` → `0x15`, `0x01:B1` `0x44` → `0x46`, `0x70:10` bit 6
cleared, DSI `0xF0` 0 → 1. The DSI video timing is unchanged.

(Emulator note: `dsi_setup` writes the DSI video timing only from its second
call on, once `timing_recalc` has left its values; the tests warm the
emulated bridge with one video start first, as the Deck always has.)

**The panel isn't told to decompress, so expect noise, odd colours or black**
until DSC is switched off (`request --dsc off` and another wake) or the Deck
is powered off.

Stack: the reads run at the restart's depth (loop hook + 4); the DSC calls
reach loop hook + 8 (stock reaches `dsi_setup` 12 deep through
`porch_recalc`).

### Tool and test steps

`tools/decksight-panel-probe.py` (root):

```
sudo python3 tools/decksight-panel-probe.py request --read
sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode     # the wake; label it with Enter
sudo python3 tools/decksight-panel-probe.py results
sudo python3 tools/decksight-panel-probe.py regs --label dsc-off
sudo python3 tools/decksight-panel-probe.py request --dsc on
sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode     # picture expected to break
sudo python3 tools/decksight-panel-probe.py regs --label dsc-on
sudo python3 tools/decksight-panel-probe.py request --dsc off
sudo python3 tools/display/drm_modecycle.py -n 1 --same-mode     # picture back
```

`regs` reads `0x01:48`, `0x01:B1`, DSI `0x04`-`0x74` and `0xF0`-`0xFC`,
`0x70:00`-`0x1F` and the DSC parameter block `0x02:80`-`0xEF`. Main question:
**does the hardware fill in its own DSC parameters (a PPS) when the encoder is
on?** If yes, that block is what the panel needs (compression mode `07 01`
plus a PPS packet) in the next build. If no, we choose the parameters (slice
1080 x 20 and 8 bpp, as AYN uses with this controller) and write them
ourselves.

Tests: `tools/bios/test_ocm_patch.py` `PanelProbe` (every Fix v3 test again,
plus: exact read packets and reply layout, short replies, a silent panel
giving up after 34 ticks per command, nothing unless asleep in A1 with the
fix on, DSC on/off equal to the stock route, start-up clears `0x33E`-`0x36F`,
Fix v3 and E9 still build byte-identical) and `tools/test_panel_probe.py`.

### E12 on the Deck (2026-12-05) and E13

**DSC switch: works.** With `request --dsc on` and one wake, the live
registers changed exactly as emulated: `0x01:48` `0x00` → `0x15`, `0x01:B1`
`0x44` → `0x46`, `0x70:10` `0xC0` → `0x80`, DSI `0xF0` 0 → 1; DSI timing
unchanged. The panel showed the colour bars, and then the desktop, squeezed
into the **bottom third**, green above. That fits a working 3:1 encoder
(24 → 8 bits per pixel): each DSI line carried a third of the data, so the
panel (not decompressing) packed three lines into one of its own. The picture
stayed recognisable, not noise. Switching off and another wake brought
everything back to normal. The block `0x02:80`-`0xEF` stayed **all zero**
with DSC on, so the encoder's parameters are not there (or not readable).

**Panel reads: nothing.** All 16 reads timed out and `CMD_PKT_STATUS` stayed
`0x15` (read FIFO "empty"). Galileo's helper at `0x41B3` polls bit 4 at most
34 times, 1 ms apart, and then **reads `0xC070` anyway**. The DSDT read that
returned `0x9C` (GREEN-CAST-FINDINGS) didn't poll at all, it waited 20 ms.
E12 skipped the read on a timeout. So on this chip the status bit probably
never shows a reply.

**E13** (`--panel-probe` changed in place, build byte `0xED`): every word is
read after the poll, as Galileo does. The counts at `0x13:60`-`6F` are now
the FIFO words the status bit showed as arrived; `0x33F` bits 4-7 count the
commands where it showed none. The data register as it was before the first
read is kept at `0x13:5A`-`5D`, so a stale value can be told from an answer.
Image `~/decksight-bridge/ocm-v1.06.ED-panel-probe-reads.bin`, SHA-256
`6aaf28f560e0d5668edc3dac57f534aca86d139c5c5c97619cc9dc88034d080f`. With a
status bit that never moves, the reads take about 17 x 34 ticks (about
0.65 s) at that one wake; E12 on the Deck already spent about that and the
wake was normal.

**Where are the encoder's settings? (static analysis of both images,
2026-12-05).** Neither the stock image nor Valve's OLED Deck (Galileo) image
ever touches `0x02:80`-`0xFF`, and neither holds anything like a PPS or rate
control table. The only DSC-dependent writes in stock are the three above
(`0xC0F0`, `0x0148`, `0x7010`). Galileo has no DSC at all: it hard-codes
`0x01B1` = `0x48` (DSC bit clear), never writes `0xC0F0`, and never sends
DSI type `0x07` (compression mode) or `0x0A` (PPS). So the encoder runs on
**hardware defaults**, and the PPS the panel would need has to be worked out
from what the hardware does. Other facts found:
- IRAM `0x9A` is a mode index 0-9 from ports, video mode and DSC; its only
  reader (`0x2328`) acts on 6/7 only (2 ports).
- `0x0148` by configuration: 1 port 0/`0x15` (DSC); 2 ports mode 2 `0x24`/`0x16`;
  4 ports `0x48`. Probably a clock or packing ratio (speculation).
- Stock `f_2DC5` (`0x2E19`-`0x2E47`) tests `0x0140` bit 0, prints "DSC.",
  multiplies two values derived from Htotal by 3 and writes `0x20E8`/`0x20EC`.
  The firmware never sets that bit, so it may be a hardware DSC status
  (unproven). Galileo keeps the same x3 logic.
- The chip has four DSI hosts (pages `0xC0`, `0xD0`, `0xE0`, `0xF0`).
- Never read `0xC070`-`0xC073` outside a DCS read (pops the read FIFO), nor
  `0xC0BC`/`0xC0C0` (clear on read).

`decksight-panel-probe.py scan` (read-only) dumps pages `0x01` (`0x40`-`0x4F`,
`0x90`-`0xBF`), `0x02`, `0x20:E0`-`EF`, `0x70` and the DSI host, and `scan
--against FILE` diffs two scans, to find where DSC on shows.

**Scan diff, DSC off vs on (E13 on the Deck, 2026-12-05).** 15 registers
differ; 5 are our own counters (`0x01:BA`-`BD`, `BF`). Besides the four the
firmware writes (`0x01:48`, `0x01:B1`, `0x70:10`, DSI `0xF0`), the hardware
changed by itself:
- `0x01:4B` `0x10` → `0x18` (bit 3 set): looks like a DSC status bit.
- `0x02:7A` `0x08` → `0x0C` (bit 2 set), and `0x02:7C`-`7F` `00` → `08 08 08 08`.
  Nothing in either firmware touches these. `8` matches 8 bits per pixel
  (24 → 8, the 3:1 seen on the panel); four copies may be four slices or
  four lanes/encoders (unknown).
- `0x0140` bit 0 (the research lead) did not change.
Nothing else in the scanned range moved: no slice size, no rate-control
values. The encoder exposes only its rate, so a matching PPS would have to
use DSC's standard parameters for 8 bpc / 8 bpp, with the slice size found
by trying.

Panel reads with E13 (before the wake, panel asleep): all `00`, the data
register `00` before the reads too, read FIFO empty: the panel didn't answer.
The earlier read that worked (`9C`) was with the panel awake.

DSC is parked: the 85 Hz long-blanking mode failed with a lower DSI load than
the working 90 Hz short one, so the limit is the bridge's input pixel clock,
and output-side compression can't raise it.

## E14: the panel's upscaler and 720x1280 (2026-12-05)

`ocm-v1.06.EE-scaler-test.bin`, build `0xEE` = E13 + `--panel-scaler`.

**E14 failed on the Deck (2026-12-05): don't flash it.** Black screen after the
boot logo and after every Game/Desktop switch; only a suspend brought the picture
back. Cause: bridge XDATA `0x1340`-`0x137F` is not RAM (writes are lost, reads
give 0). Only DPCD blocks a zone maps (`0x3180` + 8n = block >> 5) hold data. E14
saved the wake table's position at `0x137E` in every wake, so every wake stopped
after its `48 03`: no brightness, tearing, manufacturer init or display on. The
emulator treats all of XDATA as RAM, so no test caught it. It is also why every
E12-E14 read result was `00`. The tests under test 1 also showed that a mode
change alone doesn't sleep the panel, so `drm_modecycle.py --size` now turns the
output off first.

**E15** (`0xEF`, built, not flashed) keeps the position on the stack. Going back
to full size writes 1080x1920 as constants, and the switch only starts from
exactly that size. Zones 4-5 map `0x340` and `0x360` as RAM for the results
(Galileo maps `0x360` with zone 4), and `0x37F` = `0x5A` at power-up shows
whether that worked. Its tests run a wake with `0x1340`+ missing, and it must
match E11's exactly.

**E15 on the Deck (2026-12-05).** The marker held, so zones 4-5 work, and the
panel's replies were real for the first time. The panel answers reads after
sleep out (`0A` = `98`: booster on, sleep out, normal mode, display still off;
`54` = `69`; scanline around 590). `48` takes effect (`49` reads back `03` or
`02` as sent). `42` doesn't: `43` reads `50` whatever was sent, even `42 00`,
and bit 6 isn't in the datasheet. Every test went black and needed a suspend:
720x1280 input with `48 03` and no scaler, 720x1280 with `48 02` + `42 12`,
and plain 1080x1920 with only `48 02` (that wake also read DSI error count 1,
signal mode `01`). So video through the panel's memory doesn't work with a
plain `48 02` (the datasheet asks for a "display mode change sequence" it
doesn't give), and the upscaler needs that memory or command mode. Once the
return to full size didn't happen (status stayed at 720). **720p is parked**;
Fix v3 is the build to run. The only route left is the bridge driving the panel
in true command mode, which needs ANX support we haven't found, plus the
unknown mode-change sequence.

**The panel side.** Chipone's preliminary ICNA3512 datasheet (V0.00, Sep.
2021, published in github.com/csvke/panel-chipone-icna3512; marked
confidential, so it is summarised here, not copied) documents two user
commands that matter:
- `42h` (write scale-up) turns the panel's upscaler on, with ratio x2, x1.5 or
  x1.33. One parameter byte: bit 4 = on, bits 1-0 = ratio. The write and read
  (`43h`) pages list the ratios in different orders, so x1.5 is `42 12` by the
  write page or `42 11` by the read page. Default `00` (off) after any reset.
- `48h` (the command we called "rate select") picks the panel's input mode:
  `00` command mode (through the panel's frame memory), `02` video through the
  frame memory, `03` video bypassing it; bits 5-4 pick a high-refresh mode.
  r04's init and every wake send `48 03`. `49h` reads it back.
- The upscaler page says it **only works in command mode**. Our bridge sends
  video. `48 02` (video through the frame memory) is the documented middle
  ground, and what E14 tests first. The memory holds 28.7 Mbit: a 720x1280
  frame (22.1 Mbit) fits uncompressed, a 1080x1920 one (49.8 Mbit) doesn't.
- `2Ah`/`2Bh` (column/page address) set the drawn area; optional in E14.
No public driver sends `42h`. The "SLR" register in AYN's files is sunlight
readability, not the scaler.

**The bridge side.** The stock firmware builds its whole output from the EC's
panel table. With 720x1280 in it (`0x01:A0`/`A1`, `A8`/`A9`) it programs
720x1280 output (VID_PKT_SIZE 720, VACTIVE 1280, line 881 pixels) with no code
changes, emulated byte for byte against the stock route. 720x1280 at 144 Hz
with that line needs 170 MHz, under the ~200 MHz input limit.

**What E14 adds** (all on request in DPCD `0x33E`, nothing otherwise; the
emulator shows a wake with no request writes exactly what E11 writes):
- Bit 3: when the next video starts while the panel is asleep (the same
  moment E12's DSC switch uses), save the EC's size bytes, write 720x1280, and
  run what the stock firmware runs when the EC writes its table (`0x2078`:
  `f_0666`, `f_3712`, timing, DSI set-up) and a host reset. Clearing the bit
  puts the EC's bytes back the same way. Status bit 3 = running at 720x1280.
  The stack goes 10 deep, as stock's own `video_init` does at every power-up.
- Bit 2 (+ bits 4-5, 6, 7): in **every** wake, right after the wake's own
  `48 03` (120 ms after sleep out, still in command mode), send `48 03` or
  `48 02` (bit 6), `42` with `00`/`12`/`11`/`10` (bits 4-5), and with bit 7 the
  2A/2B area for the size being sent. Every wake re-sends `48 03`, so a test
  setting has to be re-sent each time. Only these four commands exist in the
  firmware. What was sent is kept at bridge `0x13:70`-`75`.
- Bit 0: the reads now run in the wake too, after sleep out and the commands
  (E13's reads with the panel asleep got nothing). The list adds `43h` and
  `49h` (scaler and DSI mode read back), `0Dh` and `45h` (scanline); 20 bytes.

**Steps** (Desktop mode; the request is lost on suspend or a Game/Desktop
switch, which also resets the panel, so that is the universal undo):
```
sudo python3 tools/decksight-panel-probe.py request --size 720 --gram on --scaler 12 --read
sudo python3 tools/display/drm_modecycle.py --size 720x1280 -n 1
sudo python3 tools/decksight-panel-probe.py results
```
`drm_modecycle.py --size 720x1280` refuses to run without the 720 request,
sends 720x1280 (H 8/16/137, the bridge's 881-pixel line, at 60 Hz unless
`--rates` says otherwise), and before giving the screen back to KDE requests
full size with `48 03` and `42 00`, so the desktop's own modeset restores
everything. Then try `--scaler 11`, `--gram off`, `--window on`.

### 3. Above 200 MHz: no firmware needed yet

A read-only comparison first: `decksight-link-check.py --extra` at 80 Hz
(197 MHz, good) and at 85 Hz with the long Lua blanking (210.6 MHz, doubled
picture), adding `0x01:48` and `0x70:00`-`0x1F`. If the hardware switches
itself into two pixels per clock above about 200 MHz, a register there should
change. The firmware's own mode table hints at the encoding: `0x01:48` is
`0x15` (1 port, DSC), `0x16`/`0x24` (2 ports) and `0x48` (4 ports).

## 120 Hz and the panel's memory: what the firmware and specs say (2026-12-06, static only; see the next section, which corrects the DSC part)

Searched the stock OCM (`tools/bios/ocm_source.py generate`, names now in
`ocm_annotations.py`), the Galileo OCM by byte pattern, Analogix's product
pages and the Linux amdgpu source. Nothing was run on the Deck.

**Analogix's ANX7580 page:** DP 1.4 input up to 4 lanes x HBR2.5, input
bandwidth "up to 4K x 2K x 60Hz"; **one** MIPI DSI port, 4 lanes, "up to
1.5 Gbps per lane"; "3:1 DSC support" on the MIPI output. No pixel clock,
command mode or frame buffer figures. The dual-port parts are ANX7530/7533.

**What the firmware does with the clock and DSC:**
- `timing_recalc` writes `0x01:49` (bits 1-0 DSI ports 1/2/4, bits 3-2 the
  `SW_PANEL_INFO_0` mode code, bit 4 panel order) and `0x01:48` from ports,
  DSC and mode. With one port and no DSC (DeckSight) `0x01:48` = 0. The other
  values are for 2 or 4 ports, which this chip doesn't have.
- `dsi_pll_setup` (`0x13C0`) sets the DSI lane rate = pixel clock x 24 bpp /
  (4 lanes x ports): x6 for us. There is no pixel-clock limit or
  two-pixels-per-clock setting anywhere in it, or in any register the firmware
  writes. That fits the 85 Hz measurement (no register changed at 210 MHz):
  the doubled picture is the hardware itself, probably its input stage (built
  for 4K60, so it must run several pixels per clock) handing pairs to an output
  path set up for one port without DSC. **No firmware switch for it was found.**
- `input_fifo_setup` (`0x2DC5`): when the **input** stream is DSC-compressed
  (`0x01:40` bit 0; the debug string is `DSC.`) it multiplies the measured line
  by 3 and sets IRAM `0x61` = 1, which makes the lane rate pixel clock x 2
  instead of x 6. That is what a bridge does with a stream the GPU has
  already compressed (pass-through), and the bridge's DPCD has DSC decoder
  caps filled in (`0x061`-`0x06C`, `0x060` = 0). **Not proven, though, that it
  can't also compress itself** (correction, same day): `SW_PANEL_INFO_1` bit 1
  (panel DSC, IRAM `0x9D`) is a separate flag that sets `0x01:48` = `0x15`,
  clears `0x7010` bit 6 and enables the DSI host's compressed packets
  (`0xF0` = 1) with no compressed input, and page `0x02` has an unused
  register block (`0x80`-`0xEF`) about the size of a PPS. But no code
  programs that block or lowers the lane rate for the panel flag alone, so an
  encoder, if there is one, isn't set up by the stock firmware. `0x01:40` is
  also read by the SPI flash code, so bit 0's meaning isn't certain.

**120 Hz without DSC is ruled out by two hardware limits:**
- the ~200 MHz input pixel clock (120 Hz needs 249 MHz for active pixels
  alone), with no firmware setting found to lift it;
- the DSI spec limit of 1.5 Gbps per lane: 90 Hz already runs at 1.33, and
  120 Hz needs about 1.77. At 1.5 the most is about 100 Hz, and that needs
  about 224 MHz of pixel clock.

**120 Hz with DSC from the GPU** would fit easily (lane rate about 0.53 Gbps
at 120 Hz, the bridge's clock sees a third of the data, eDP 2 x 5.4 is plenty),
but it is blocked on the GPU side: Van Gogh (DCN 3.0.1) has three DSC
encoders (`res_cap_dcn301.num_dsc = 3`), yet `dcn301_resource.c` never sets
`dc->caps.edp_dsc_support` (DCN 3.1 sets it unconditionally), and amdgpu only
uses DSC on an eDP sink when that cap is set (from memory of `amdgpu_dm.c`;
the function wasn't read in this search). So it would need a modified amdgpu
kernel module, then: the bridge advertising DPCD `0x060` = 1, the panel
running DSC in video mode (Android uses command mode), a PPS sent to the panel
over DSI (the stock firmware sends none; our patches can send long packets),
and whatever `48` needs for 120 Hz. Valve's kernel and SteamOS updates make a
custom amdgpu impractical for users. **The open route is a DSC encoder in
the bridge itself**, if it exists: it would need no kernel change, and if the
~200 MHz limit is the DSI host's pixel input it would also be lifted (the
compressed stream is a third of the data). Unknowns: whether the encoder
exists, where the 200 MHz limit sits, the PPS for the encoder and the panel,
and DSC in video mode on the panel.

**Why the panel's memory mode (`48 02`) and command mode don't work:**
- **The frame doesn't fit.** The panel's memory holds 28.7 Mbit. A 1080x1920
  frame at 24 bpp is 49.8 Mbit; DSC at 8 or 10 bpp is 16.6 or 20.7 Mbit. The
  memory is sized for DSC-compressed frames, which is how Android runs this
  panel (DSC, command mode). So uncompressed full-size `48 02` can't work,
  which matches E15 test 6 (black, DSI error count 1).
- **The bridge has no command mode.** The stock firmware writes the DSI host's
  `MODE_CFG` (0x34) as 0 (video mode) unconditionally, never writes
  `EDPI_CMD_SIZE` (0x64) or the video chunk registers, and sets `CMD_MODE_CFG`
  = `0x010F7F00` (commands in low power, tear-effect off). No other code path
  exists in the stock image. Command-mode pixels would need the video pipeline
  wired to the DSI host's eDPI interface plus TE sync; nothing shows the
  ANX7580 has that, and it isn't documented.
- **720x1280 through the memory** (fits uncompressed) also went black. Not
  proven why: the datasheet's mode-change sequence isn't published, and the
  upscaler page says it only works in command mode anyway.
- Everything here depends on DSC: with a compressed stream a full frame would fit
  the panel's memory, which is also what panel self refresh would need.

## The bridge has a DSC encoder (2026-12-06, research, nothing flashed)

This replaces the "pass-through" reading in the section above.

**Evidence:**
- **Analogix's ANX7580 product brief** (AA-004748-PB-1, Dec. 2016; the live
  link is gone, a Wayback copy works) has a block labelled **"Line Buffer with
  DSC Encoder"** between the input FIFO and the MIPI link, and lists "3:1 DSC
  (VESA) on it MIPI Output Transmitters". The ANX7533 brief has the same block;
  the ANX7530 (no DSC) has only "Line Buffer".
- **Analogix's "Chicago" host driver**, published in Project North Star
  (leapmotion/ProjectNorthStar, `Electronics/Firmware/src/Program/Lib_Chicago`,
  for the ANX7530 family), names the registers:
  - `0x01:40` = `R_DSC_CTRL_0`, bit 0 = `DSC_EN`. **So the stock firmware's
    `DSC.` path (`input_fifo_setup`) is the encoder's switch, not compressed
    input**, and its x3 and lane-rate x2 maths belong to encoding.
  - page `0x02` = `SLAVEID_PPS`, `0x80`-`0xEF` = `PPS_REG_0`-`PPS_REG_111`
    (the 112-byte PPS the encoder uses); `0x02:7C` = `DSC_DEBUG_2` (FIFO
    overflow/underflow bits).
  - `0x01:EF`/`F0` = `H_BLANK_L`/`H`.
  - `SW_PANEL_INFO_1` bit 1 = `REG_PANEL_DSC_MODE`.
- **How the driver enables 3:1 DSC** (`DSC_ONE_TO_THREE`): the panel table holds
  the **compressed** timing (a third of the width), the EDID and pixel clock
  given to the GPU are **3x** that (the real panel width), and then: set
  `REG_PANEL_DSC_MODE`, write `H_BLANK` = ((HFP + HSYNC + HBP) x 3 x panels) x
  1.2 + 1, set `DSC_EN`, write the PPS to page `0x02` from `0x80`. Only the
  sample panel's code does this (and its `pps_table` isn't in the repository).
  The driver cites "ANX735X Programming Guide 5.1.2.2", which isn't public.
- The stock OCM already does its side when the table says DSC: `0x01:48` =
  `0x15`, clears `0x7010` bit 6, DSI host compressed packets (`0xF0` = 1),
  lane rate pixel clock x 2. What it doesn't do (the host MCU's job in
  Analogix's design, the EC's on the Deck): the PPS, `H_BLANK`, `DSC_EN`.
  Galileo has none of this (hard-coded no DSC).

**The panel side, from AYN's Android device tree** (`dsi-panel-icna3512-1080p-dsc-cmd.dtsi`):
DSC 1.2, 10 bpc, 10 bpp, slice 1080 x 20 (one slice per line), command mode,
and the PPS is written with **manufacturer commands**: `C6 11 88` ("DSC CFG"),
then `C7`/`C8`/`C9` carrying the PPS bytes (`C7 12 00 00 AB 10 A0 07 80 04 38
00 14 04 38 05 46 ...`: v1.2, 10 bpc, line buffer 11, block prediction,
10 bpp, 1920 x 1080, slice 20 x 1080, chunk 1350). Mainline Linux runs the same
panel at 8 bpc / 8 bpp (DSC 1.1, 2 slices of 540 x 20), so 3:1 also works.

**What 120 Hz would look like:** GPU sends 1080x1920 at about 265 MHz (eDP
2 x 5.4 carries it at 8 bpc); the bridge compresses 3:1; the DSI side runs a
360-wide "compressed" timing at about 88 MHz and about 0.53 Gbps per lane.

**Unknowns, in order:** whether the ~200 MHz limit is on the output side (the
85 Hz doubled picture suggests so; the input is specified to 3600x2100 at
60 Hz) or the input side; the encoder's slice and bpc limits (3:1 suggests
8 bpc to 8 bpp); a PPS both ends accept; whether the panel decodes DSC in
**video mode** with `48 03` (Android uses command mode, and the panel memory is
sized for compressed frames, so `48 02` + DSC is the other candidate); the
`C6` settings for 8 bpc.

### Emulated: the stock firmware already drives the encoder path

`test_ocm_patch.StockDscTable` runs the stock set-up (as `video_init` does:
`f_0666`, `f_3712`, `timing_recalc`, `dsi_setup`, `input_fifo_setup`,
`f_3dbf`) with DeckSight's table and with a 3:1 table (360 wide, H 45/1/8,
`REG_PANEL_DSC_MODE`, `DSC_EN`):

| | DeckSight table | 3:1 DSC table |
|---|---|---|
| DSI `VID_PKT_SIZE` | 1080 | **360** (1080 bytes = one 8 bpp line) |
| DSI `VID_HLINE_TIME` | 931 | **311** |
| DSI `VID_HBP_TIME` | 18 | 6 |
| DSI `0xF0` (compressed packets) | 0 | **1** |
| `0x01:48` | `0x00` | `0x15` |
| `0x70:10` (video PLL) | `0xC0` | `0x80` |
| IRAM `0x61` (lane rate factor) | x6 | **x2** |
| D-PHY timers (page `0x08`) | e.g. `0x2E` | about a third (`0x0F`) |
| PPS (page `0x02` `0x80`-`0xEF`) | not written | **not written** |

The DSI PLL (`dsi_pll_setup`, run on the video "recalculate" event) takes its
clock from the DisplayPort link's M/N (page `0x22`), i.e. the real incoming
pixel clock, so x2 gives exactly 8 bpp over 4 lanes. Everything else stays in
video mode. **So only four things are missing, all writes Analogix's design
leaves to the host: the PPS, `H_BLANK`, `DSC_EN` and the compressed table.**

### The PPS: `tools/bios/dsc_pps.py`

A port of Linux's `drm_dsc_compute_rc_parameters` / `drm_dsc_pps_payload_pack`.
`test_dsc_pps.py` checks that it reproduces AYN's 10 bpc / 10 bpp PPS for this
panel **byte for byte** (bytes 0-57: every computed field). AYN uses block
prediction off. It prints two 8 bpc / 8 bpp candidates (VESA 1.1 range
parameters, as Linux uses): one slice per line (1080 x 20, chunk 1080 bytes,
matching the stock code's 360-pixel packets) and two slices (540 x 20, what
mainline Linux uses on this panel). `DSC_DEBUG_2` (`0x02:7C`) names four
buffers (`BUF00`-`BUF11`), so two slices per port is probably supported.

### Command mode (2026-12-06)

- **The bridge:** no pixel command mode anywhere. The stock and Galileo OCMs
  write `MODE_CFG` = 0 (video) and never touch `EDPI_CMD_SIZE` (0x64), the
  register command-mode pixels need. Analogix's own host driver sets
  `MODE_CFG` = 1 only to send low-power commands and back to 0 for video; its
  `DSI_CMD_MODE` enum is unused, and its DSI register list leaves 0x64 out.
  `SW_PANEL_INFO_0` bits 1-0 are the multi-panel layout (one / side by side /
  stacked), not command mode. The brief never mentions command mode or a frame
  buffer ("Display synchronization" is listed under the MIPI outputs and isn't
  explained). A write-and-read-back of 0x64 would only show whether the
  register exists, not whether the video pipeline can feed it. **Verdict: not
  available, and not needed for DSC.**
- **The panel:** AYN runs DSC in command mode through the panel memory with
  tear effect (`48 20` at 165 Hz, `48 30` = high-refresh mode 3 at 120/144 Hz,
  `48 00` at 60 Hz), PPS via manufacturer registers (`9F 01` group, `C6 11 88`
  then `C7`-`C9`). Mainline Linux sends the standard DSI PPS packet instead.
  For us the candidates are video mode with DSC through the memory (`48 02`,
  a compressed frame now fits) or bypassing it (`48 03`), plus `48 3x` at
  120 Hz.
- Command mode would only add the panel's upscaler (its datasheet says command
  mode only) and partial updates.

### What E12 and E15 really showed, and how E16 differs (2026-12-06)

With Analogix's register names, the earlier results read differently:
- **E12's "DSC switch" only set the panel table's DSC flag.** The table stayed
  1080 wide, so the DSI host still expected 1080-pixel packets while the
  encoder produced a third of the data. `0x02:7C` = `0x08` is `DSC_DEBUG_2`
  bit 3 = **`FIFO_UF_ERR_BUF00`, an encoder buffer underflow**, not "8 bpp".
  The encoder's PPS registers were all zero (never written), `DSC_EN` and
  `H_BLANK` were never set, and the panel was never told. The squeezed
  picture showed the encoder output something; nothing more was expected.
  `0x01:4B` is `GPIO_STATUS_1` (flash write protect), not a DSC status.
- **E15's black `48 02` at full size**: an uncompressed frame doesn't fit the
  panel's memory.
- **"DSC is parked: the limit is the input pixel clock"**: true for the
  uncompressed path (85 Hz at 210.6 MHz failed with less DSI load than 90 Hz
  at 199.6 MHz). Whether the DSC path has the same limit is **untested**. The
  ANX7580 is sold as one MIPI port with 3:1 DSC and input "up to 3600 x 2100
  at 60Hz" (about 490 MHz); one uncompressed port carries at most
  4 x 1.5 Gbps / 24 = 250 Mpixel/s, so that rating only makes sense if the
  DSC path takes far more than 200 MHz. That is an argument, not proof.

**New evidence for the panel side:** Chipone's own bench scripts for this
panel (github.com/csvke/panel-chipone-icna3512, `reference/video_120HZ_DSC代码`)
run **DSC in video mode at 120 Hz**: `mipi.video 1920 1080 120 15 412 23 156`,
`mipi.video.enable`, `48 33` (high-refresh mode 3 + video bypassing the panel
memory), and in group 1 (`9F 01`) `C6 11 8A` ("2 decoder, slice width 540,
slice height 20") followed by the PPS in `C7`-`C9`. They also carry the
standard DSI packets (`07 01`, then PPS `0A`). Their 8 bpc / 8 bpp PPS is
**identical** to what `dsc_pps.py` generates for 540 x 20 slices with block
prediction on (all 88 bytes; now a test).

| | E12 | E16 |
|---|---|---|
| panel table | 1080 wide | 360 wide (compressed) |
| `DSC_EN`, `H_BLANK` | not set | set (Analogix's formula) |
| encoder PPS (`0x02:80`+) | zero | Chipone's 8 bpp PPS |
| panel | not told | `9F 01`, `C6 11 8A`, `C7`-`C9` (or `07` + `0A`), `48 03`/`48 33` |

**Remaining risks:** (1) the input clock above 200 MHz in DSC mode, which
decides 120 Hz (60 and 90 Hz stay under it, so they test everything else
first); (2) the encoder's slice support (two 540-wide slices assumed: the
debug register names four buffers); (3) `H_BLANK`'s exact meaning; (4) the
DSI host's generic FIFO for 32-byte `C7`-`C9` writes (smaller than a 128-byte
PPS packet, so the manufacturer route is the safer first choice).

### E20: burst mode while DSC runs (2026-12-06)

**Sweep result (E19, test 1).** No `H_BLANK` (56-260) or input threshold
(`0x150`-`0x200`) value changed `DSC_DEBUG_2` live: `88` throughout. Seen on
screen: black, with occasional corrupted flashes.

**The cause, from the stock code (emulated).** This Deck's panel table has
`0x01:9E` bit 6 set and `0x01:9F` = `0x7B`. So the DSI PLL routine
(`f_3387`, called from `0x13C0`) always runs the lanes **1.23x** faster than
the pixel data. Table byte `0x01:B1` bits 3-2 are the DSI transmit mode
(Analogix's `REG_PANEL_TRANS_MODE`: 0 non-burst pulses, 1 non-burst events,
2 burst). The EC's table says 1.

- In **burst**, `timing_recalc` (`f_38F0`) stretches the DSI line by 1.2:
  375 byte clocks instead of 312. At the 1.23x lane clock that matches the
  input line (2% short), and `VID_MODE_CFG` becomes burst.
- In the **non-burst** mode we used, the DSI line stays at 312 byte clocks
  and finishes 19% ahead of each input line. Plain pixels pass straight
  through, so that's harmless without DSC. But the encoder can't have a
  compressed line ready that early, so its buffer over- and underflows on
  every line.

Analogix's `H_BLANK` formula has the same 1.2 in it, so their DSC design
assumes burst mode. Analogix's own driver also defaults to burst
(`MIPI_TRANSMIT_MODE MOD_BURST`).

**E20** (`~/decksight-bridge/ocm-v1.06.F4-dsc-burst.bin`, build `0xF4`,
SHA-256 `c001dc5e20fd5b9d2df45e1594a344454ca97ec2e9ac891928f01450fcb081bc`):
E19 plus burst mode while DSC runs. The switch writes `B1` bits 3-2 = 2 with
the DSC flag, and refuses unless the EC's mode (1) is there. The stock
set-up then gives `VID_MODE_CFG` burst, HSA 2, HBP 8, `VID_HLINE` 375 and
input threshold `0x226` (emulated; set directly, as in E17-E19). Off puts
mode 1 back. The lane rate is unchanged (1.23x in both modes; emulated).
The `regs` output now names the transmit mode, and the sweep's threshold
range is centred on `0x226`. Emulator: 91 tests pass (the switch equals the
stock routines' result in burst, and burst is refused unless the EC's mode).

### E20 on the Deck, the datasheets re-checked, and E21 (2026-12-06)

**E20 on the Deck:** both tests black (sleep cycle to recover). Burst was
applied exactly as planned (`B1` `0x4A`, `VID_MODE_CFG` `0x3F02`, `VID_HLINE`
375, threshold `0x226`), yet `DSC_DEBUG_2` read `0x88` all the time and the
sweep (`H_BLANK` 56-260, threshold `0x1A8`-`0x2C0`) changed nothing. Burst
was not the cause.

**The panel's datasheet re-checked** (ICNA3512 Preliminary V0.00):
- Its command list has **no `03h`** (and no `0Ch` or `0Dh`). So the
  "`03` = 00, compression off" read from E16 to E20 never meant anything.
- E16-E20 also read everything with **page 1** selected (after the wake's
  `9F 01`). `9F 00` = "Disable MCS Group Selection", i.e. the user command
  set. Some reads there (`0C`, `52`, `04` = 00) were obviously not user
  registers. The per-packet `05` "error counts" are therefore unproven too.
- Useful documented reads: `0Eh` bit 0 = error on DSI, `0Fh` (D7 OTP and
  registers the same, D6 booster/timing met, D0 checksum), `05h`, `8Fh`
  RDERRFLAG (error flags, bits not described), `A2h` RDPPS (the PPS table the
  panel holds, 128 bytes). RDPPS shows directly whether our PPS reached the
  decoder: ours starts `11 00 00 89 30 80 07 80`, the panel's OTP table (from
  Chipone's 10-bit table) `12 00 00 A0 30 A0 07 80`.
- DSC itself: VESA DSC 1.2a, two decoders. Compressed data arrives as the
  standard packets (`0x0B` stream, `07` compression mode, `0x0A` PPS). The PPS
  change "takes effect after the next vertical sync" in video mode. Chipone's
  own 120 Hz DSC video script runs `48 33` (video, bypass GRAM), then after
  `29`: the `07 01` + `0x0A` PPS, then video. Our order matches. Nothing in the
  datasheet says DSC needs GRAM or command mode.

**Analogix's driver re-checked** (`chicago.cpp`, Project North Star): the
host writes the panel table (with the DSC flag) and, in `DSC_setting`,
`H_BLANK`, `DSC_EN` and the PPS. It then sets `MCU_LOAD_DONE` (`0x01:9E`
bit 7), and only after that does the bridge run its own start-up: input FIFO,
PLL, encoder, then link training. The panel's DSC init is sent once video is
stable. The GPU gets exactly 3x the table's horizontal timing (we do: 1248 =
3 x 416).

**What we do differently, and it matters:** we turn the encoder on mid-stream
(in the asleep hook, video already running). The stock firmware never does
that. It also weakens the "live" reading of `DSC_DEBUG_2`: it went
`88 -> 00` only while the output was off. That fits a live status, but it
equally fits bits that latch the first error after the switch and clear at
the next video start. **So "the encoder keeps over/underflowing" is NOT
proven.** It may be a single error at the switch, with the black screen
caused somewhere else.

**E21** (`~/decksight-bridge/ocm-v1.06.F5-dsc-bars.bin`, build `0xF5`,
SHA-256 `4bc81394814079a14efebcef2fb84ee49bd8bdcb814d29800d8eb6da525c7292`)
separates the parts:
- **The bridge's own colour bars** (request bit 3; Analogix
  `VIDEO_BIST_MODE` = `0x01:B1` bit 5). The stock video start then calls
  `f_32F7` instead of the input FIFO set-up. That routine programs the DSI
  PLL from the table alone (not the DP M/N), sets `TEST_PATTERN_CTRL`
  (`0x01:ED`) = `DISPLAY_BIST_EN` and the threshold, then waits and resets
  the host. The 1.2/1.23 stretches are skipped (`IRAM 0x5D` = `0x20`). The
  switch does exactly that, with or without DSC. Off clears `DISPLAY_BIST_EN`
  and runs the normal input FIFO and PLL path again. Emulated: equal to the
  stock routines for bars, bars + DSC (both slice layouts), DSC off with bars
  kept, and back to plain. The one leftover is `0xA000` = `FF`, which every
  stock video start writes anyway (`f_3623` at `0x2007`).
- **Panel reads on page 0, documented commands only:** `9F 00`, then `0A 0E
  0F 05 8F 49 54 0B` and `A2` (8 bytes), then `9F 01` again, at every wake
  with the read bit. So also at the restore's wake, where `05`/`0E` show what
  the panel counted while the DSC video ran. No reads on page 1 any more.

What the tests (`decksight-dsc-test.py 0`-`4`) decide:
- **0, bars without DSC:** must show bars. That proves the bars mode works
  when switched mid-stream. If it's black, mid-stream switching of the
  bridge's video set-up itself is suspect.
- **1/2, bars through the encoder:** a picture means encoder and panel
  decoder both work, so the fault is on the eDP input side. Black with
  `DSC_DEBUG_2` = `00` points at the panel side; check `A2`, `0E` and `05`.
- **3/4, as E20,** now with page-0 reads before and after.
- `A2` = our PPS means the panel took it. The OTP's PPS means our 0x0A packet
  didn't stick.

If everything is black even with bars, the next step is Analogix's order:
the DSC table in place before the bridge's own start-up. On the Deck that is
the EC's power-up path, which risks a black boot, so it needs a separate
decision.

### E21 on the Deck and E22: the DSI timing (2026-12-06)

**E21 results:**
- **Test 0 (bars, no DSC):** clean colour bars. Switching the bridge's video
  set-up mid-stream works.
- **The page-0 reads are real** (the status bits show the replies arrived).
  After power-up the panel holds the PPS `12 00 00 89 30 80 0A 50` (DSC 1.2,
  8 bpc, 8 bpp, 2640 lines: its start-up table).
- **Test 1 (bars through the encoder):** rolling, corrupt static. This is the
  first time the panel showed anything with DSC on. `A2` = **our PPS** (the
  panel took it), `0E`/`05` = 0 (no DSI errors), `0F` = `40` (timing met),
  `8F` = `04` (a new flag, likely a decoder error), `DSC_DEBUG_2` = `0x88`.
  But this test can't work by design: the bridge's bar generator follows the
  compressed 360-wide table (emulated: `htot` 416), so the encoder never gets
  the 1080-pixel lines its PPS describes.
- **Test 3 (eDP picture, as E20):** black. `A2` = our PPS, no DSI errors, but
  `0F` = `00`: the panel's **"booster/timing met" bit is clear**.
- **At the restore of test 3,** with the DSC table already in place before
  the video started, `DSC_DEBUG_2` was `0x88` again at the hook (it reads `00`
  while there's no video). So enabling the encoder mid-stream isn't the whole
  story either.

**The lane factor** (emulated, `f_3387` / `f_38F0`): the EC's table sets
`0x01:9F` = `0x7B`, so the DSI PLL always runs the lanes 1.23x the data rate.
The DSI line is only stretched in burst (x1.2, `f_38F0`). With `9F` = 0 the
stock code uses x1.2 lanes in burst and exactly x1 otherwise, i.e. matched.
At 60 Hz with 1248-pixel input lines (8.418 us):

| timing | lanes | `VID_HLINE` | DSI line vs input |
|---|---|---|---|
| E19: events, `9F` 7B | 1.23x | 312 | 19% short |
| E20/E21: burst, `9F` 7B | 1.23x | 375 | 2.4% short |
| burst, `9F` 0 | 1.2x | 375 | +0.15% |
| events, `9F` 0 | 1x | 312 | exact |

Plain video tolerates the EC's mismatch; the DSC path evidently doesn't (the
panel's timing check failed with the eDP input and passed with the bars).

**E22** (`~/decksight-bridge/ocm-v1.06.F6-dsc-timing.bin`, build `0xF6`):
E21 plus request bits 4-5 = the DSI timing while DSC runs (`DSC_TIMINGS`):
- 0: E20's (burst, `9F` 7B)
- 1: burst, `9F` 0
- 2: events, `9F` 0 (exact)
- 3: E19's (events, `9F` 7B)

The switch writes `B1`'s transmit mode and `0x01:9F`, then the same stock
apply; the threshold is `0x226` in burst and `0x1A8` in events (emulated,
either factor). It refuses unless `9F` is the EC's `0x7B`, and off puts `0x7B`
back. A timing change while on re-applies. Emulated: each timing equals the
stock routines' result for that table, both ways. `regs` shows `0x01:9F`.
`decksight-panel-probe.py request --dsc on --timing events-exact` (or
`burst-matched`, `e20`, `e19`).
SHA-256 `79f384809f831cbfd27b3789a47793f2206f704c92166328ea59e12cc2032252`.

### The encoder errors are live (2026-12-06): a live sweep (NOTE: "live" is not proven, see E21 above)

`dsc-debug` on the Deck: writing `0x88` or `00` to `DSC_DEBUG_2` changed
nothing, but the register changed by itself: `88 88 88 88 00 00 00 88 88 88`.
The `00`s line up with the restore's one-second output-off. So it is a
**live status**: `00` with no picture coming in, `88` (buffer 00 over- and
underflow) the whole time DSC video flows. The encoder never runs clean, so
the black screen is on the bridge side.

Because the status is live, settings can be tried with the picture up, no
reflash: `decksight-panel-probe.py dsc-sweep` writes `H_BLANK` (`0x01:EF/F0`;
56, 68, 168, 174, 185, 195, 202, 215, 230, 260) and then the input FIFO
threshold (`0x20:E8/EC`; `0x150`-`0x200`, stock's set-up gives `0x1A8`),
about 2 s each, and reads `DSC_DEBUG_2` six times per value. It writes only
those four registers and puts them back. `decksight-dsc-test.py` runs it while
the picture is up; don't press anything for the first 90 s. If no value runs
clean, the next firmware applies candidates at the bridge's set-up instead (in
case they only take effect there).

### E19 on the Deck (2026-12-06): the encoder-error test

**E19 result.** Black again in both tests. The panel took the standard `0x0A`
PPS packet with no DSI error, like every other DSC packet, but `03` still reads
`00`, and page-1 `C5` reads `00` (Chipone's "DSC off" value is `01`).
Note: on page 1 this panel reads `00` for several standard registers that it
must hold (`0C`, `52`, `04`), so `03` = `00` there doesn't prove the decoder
is off.

Ruled out since:
- *The DSI host sending RGB packets instead of compressed ones.* In the
  Synopsys DSI host map (Linux names `0xF4` `PHY_TMR_RD_CFG`), `0xF0` is
  `DSC_PARAMETER`, and the stock code already sets its bit 0, compression
  mode, for DSC (emulated diff of every DSI register, plain vs DSC: only
  `0x3C`, `0x4C`, `0x50` and `0xF0` change).
- *Missing panel commands.* Chipone's DSC scripts send `48 33`, sleep out,
  display on, then the PPS (`0x0A`) and compression mode (`07 01`). We send
  all of these except `48 33`, which is their 120 Hz setting; at 60 Hz we
  keep `48 03`. Valve's own wake already sends `07 01` and `07 00`; ours
  turns compression on again after the PPS.
- *Analogix's `DSC_setting`.* Their driver defines it but never calls it, so
  its `H_BLANK` formula is unproven, not a reference.

Open: whether `DSC_DEBUG_2` = `88` (buffer 00 over- and underflow) keeps
happening or was one event at the switch. Between the switch and the wake the
DSI host is in command mode and doesn't take the encoder's output, so a
latched `88` is expected either way.

**The next test needs no new firmware (E19 stays):**
`decksight-panel-probe.py dsc-debug` writes `0x02:7C` and nothing else.
First it writes the set bits back (the usual way to clear error bits), then
`00` if they stay set. After that it reads the register every 0.5 s for 5 s.
`decksight-dsc-test.py` runs it while the picture is up, between `regs` and
`results`. Outcomes:
- it clears and stays clear: the encoder runs clean, so look at the panel side;
- it comes back: the encoder keeps failing, so look at the bridge side
  (timing, `H_BLANK`, slices);
- it can't be cleared: no new information.

The restore now also prints the bridge status it saw while waiting for DSC
off. In E19 it was still on after 8 s, and only switched off at the desktop's
own mode change. Results saved twice in one second no longer clash.

### E18 on the Deck (2026-12-06) and E19

**E18 result.** Black in both tests (suspend to recover). The link was fine,
`VID_HLINE` 312 as planned, and the PPS read back correctly. The panel's DSI
error count (`05`) read `00` after **every** DSC packet (`C6`, `C7`-`C9`,
`07 01`): it took them all cleanly. Yet `03` (compression mode) read `00`
after the `07 01`, so its decoder never turned on. `DSC_DEBUG_2`: `00`
before the switch, `88` right after it (during the bridge's own re-apply,
before any wake), then unchanged. It looks sticky, so it may be one glitch
at the switch, not ongoing errors. The `03` = `50` seen "after the return"
(and in E15/E17) is the results slot being changed later, not a panel answer.

Also: after both tests the bridge still ran DSC. The restore's wake was never
sent ("restarts not sent"), most likely because with the DSC table loaded the
bridge doesn't take the desktop's 1240-pixel line as a stable picture.

Chipone's 120 Hz bench script lets the pattern generator do DSC
(`mipi.vesa.dscfile`); its commented manual equivalent is
`mipi.write 0x07 0x01 0x00` and `mipi.write 0x0A <PPS>`: the **standard DSI
PPS packet** (data type `0x0A`), with exactly our PPS bytes. We had only
written the PPS into the panel's own `C7`-`C9`. The script also has
`9F 01` / `C5 01 // DSC off`.

**E19** (`~/decksight-bridge/ocm-v1.06.F3-dsc-test4.bin`, build `0xF3`,
SHA-256 `8d4cb87908d2477ced1d046555352474f535920b4412366678514c3eaf784db7`):
E18 plus:

1. The standard PPS packet (type `0x0A`, all 128 bytes) after `C9` and before
   `07 01`, with a `05` read after it (six error slots now, `0x375`-`0x37A`;
   `DSC_DEBUG_2` samples move to `0x37B`-`0x37E`). The payload-FIFO wait is
   16 x longer for the 32-word packet.
2. A read of page-1 `C5` at the end of the reads (read only; Chipone's script
   names `01` as DSC off).
3. `drm_modecycle --dsc` (and so the test script) switches DSC off while it
   still sends the 1248-pixel line, waits up to 8 s for the bridge's status to
   show DSC off, and only then restores the desktop's mode.

Emulator: all 88 `PanelDsc` tests pass, including the whole wake compared
packet by packet with the `0x0A` packet's 128 bytes taken from `dsc_pps.py`.

### E17 on the Deck (2026-12-06) and E18

**E17 result.** The link stayed up (2 x 5.4G, lanes [7, 7], aligned) and the
DSC wake completed (wakes with DSC 1, switches 1, `CMD_PKT_STATUS` `0x15`, the
payload FIFO never full), but the screen stayed black in both tests (a suspend
recovered it). While the picture should have been up, `DSC_DEBUG_2` (`0x02:7C`)
read **`0x88`**: overflow and underflow on the encoder's buffer 00 (Analogix's
header: bits 7-4 `FIFO_OF_ERR_BUF00-11`, bits 3-0 `FIFO_UF_ERR_BUF00-11`; it
gives no clear-on-read rule). Panel reads: `05` (DSI error count) = `01`
(E15 without DSC read `00`), `0E` = `01`, `03` = `50` (meaningless, as E15's
`43`). In test 2 the EC restarted the display on the way back (state `0x13`),
which reset the bridge, so its results were lost.

A likely cause of the FIFO errors: E17's line didn't divide. The GPU sent 1242
pixels = 3 x 414, so the compressed line is 414 x 3 bytes / 4 lanes = 310.5
byte clocks, but the stock DSI set-up programs a whole number (`VID_HLINE` 311,
emulated). Each line the DSI side runs half a byte clock longer than the input
supplies: the encoder's buffer drifts until it over- or underflows.

**E18** (`~/decksight-bridge/ocm-v1.06.F2-dsc-test3.bin`, build `0xF2`,
SHA-256 `da65c3493b0c2077f36179c682e85285172c3491d8022a92ab9b5a813e1f3eb8`):
E17 with:

1. **An exact line.** Table 360 + 47/1/8 = 416; the GPU sends 1080 + 168 =
   1248 = 3 x 416 (`drm_modecycle --dsc`: 8/16/144, about 148 MHz at 60 Hz);
   the DSI line is exactly 312 byte clocks, and the stock code programs
   `VID_HLINE` 312 (emulated). `H_BLANK` = 202 by Analogix's formula. The
   input threshold `0x2DC5` computes for this table is `0x1A8` (E17's `0x1A5`).
2. **Which packet the panel rejects.** A DCS read of `05` after each DSC
   packet (`C6`, `C7`, `C8`, `C9`, `07 01`), kept at `0x375`-`0x379`. The
   first non-zero count names the packet.
3. **When the encoder errors appear.** `DSC_DEBUG_2` read (never written) just
   before the switch, right after it, after the wake's DSC packets and after
   its reads, at `0x37A`-`0x37D`. `0x88` already before the switch would mean
   the bits are sticky or left from earlier.
4. **Results kept.** `tools/decksight-dsc-test.py` now reads `regs` and
   `results` while the test picture is up (before the restore, which can
   restart the display and reset the bridge), and again afterwards.

Emulator tests: as E17, plus the `05` reads in the wake (the packets in
between are unchanged), the error counts and `DSC_DEBUG_2` samples stored, and
the E18 table giving `VID_HLINE` 312 in the stock code. Fix v3, E13 and E15
rebuild unchanged.

### E16 on the Deck (2026-12-06): the eDP link dropped; E17 fixes the cause

Both tests (two 540-wide slices, one 1080-wide) went black and needed a
suspend. The bridge side was right while the picture should have been up:
table 360 + 45/1/8, `VID_PKT_SIZE` 360, `VID_HLINE` 311, DSI `0xF0` = 1,
`DSC_EN` on, `H_BLANK` 195, the PPS read back exactly, and `DSC_DEBUG_2` =
`00` (no encoder FIFO errors). But the panel was never woken (DSI still in
command mode, `CMD_PKT_STATUS` `0x12`: command FIFO full, no reads, no DSC
packets sent), and the eDP link showed **2 x 1.62G, lanes [0, 0], not
aligned** (every good run: 2 x 5.4G, lanes [7, 7], aligned). DSC stayed on
after the restore because no wake ever completed.

Cause: E16's switch called `0x2DC5` (input FIFO set-up) with the link up. It
ends by writing DPCD `0x100`/`0x101` = `06 82`, the receiver's pre-training
default (1.62 Gbps); stock calls it only before video starts. The link dropped,
and the PLL routine called next read that 1.62. The emulator test compared
E16 against the same routines in the same order, so it couldn't see it.

**E17** (`~/decksight-bridge/ocm-v1.06.F1-dsc-test2.bin`, build `0xF1`, SHA-256
`680ea08a385ecf76e83b839a66811bb4e0e2ba13f1b248c2866096d5f9aaef29`): the
same, but instead of calling `0x2DC5` it sets only what that routine computes
for our two tables: IRAM `0x61` (lane rate /3) and the input threshold
(`0x20E8`/`0x20EC` = `0x1A5` with DSC, `0x1A4` without). `0x7010` bit 7 is
already set at power-up. New test: with the link trained at 5.4 Gbps, the
switch on and off writes nothing at DPCD `0x100`-`0x1FF`. The reference now
runs `0x2DC5` once at power-up, as on the Deck, and undoes its link write in
the switch. The test tool and `drm_modecycle --dsc` now require `0xF1`; the
flash tool lists `0xF0` as broken.

### E16: the DSC encoder test (built 2026-12-06; superseded by E17 and E18, above)

`~/decksight-bridge/ocm-v1.06.F0-dsc-test.bin`, build `0xF0`, SHA-256
`a30a0581e2eeda04a9b5fc6f225c036cf5bf789b29e81a54847e0c91f0c881bb` =
Fix v3 (E11) + `--panel-dsc` (E13's probe frame and E15's results zones and
wake reads, without E15's scaler test). Built with:

```
python3 tools/bios/ocm_patch.py STOCK OUT --version-build 0xF0 --panel-restart --fast-restart \
  --native-brightness --advertise-oled --follow-panel-enable --valve-only --advertise-hbr2 --panel-dsc
```

Nothing changes until asked: with no request every wake is exactly E11's.

**Request** (DPCD `0x33E`): bit 0 = read the panel in the next wake, bit 1 =
DSC on, bit 2 = one 1080-wide slice instead of two 540-wide (only with bit 1).
**Status** (`0x33F`): bit 0 reads done, bits 1-2 what the bridge is running,
bits 4-7 reads with no reply shown. Results (zones 4-5, `0x340`+): the reads
(`03` compression mode first, then `49`, `0A`-`0F`, `05`, `54`, `52`, `04`),
and at `0x370`: `CMD_PKT_STATUS` after the DSC commands, the OR of it after
every payload word (bit 3 = payload FIFO full), wakes with DSC commands,
bridge switches, refusals.

**The bridge switch** (asleep-A1 hook, as E15's size switch): only from the
EC's exact table (1080 + 136/1/24, so going back writes constants; otherwise
the request is dropped and counted). On: the table becomes 360 + 45/1/8,
`H_BLANK` (`0x01:EF`) = 195, `0x01:B1` bit 1, `DSC_EN` (`0x01:40` bit 0), and
112 PPS bytes to `0x02:80`-`0xEF` (8 bpc / 8 bpp, slices 540x20 or 1080x20,
from `tools/bios/dsc_pps.py`). Then the stock apply of `0x2078` (`f_0666`,
`f_3712`, timing, DSI set-up), plus `0x2DC5` (input FIFO; `DSC_EN` sets IRAM
`0x61`, lane rate /3; in E17 only its results, see above) and `0x13C0` (the
DSI PLL, as at every video start), then a host reset. Off: the EC's table, both flags off, the same apply
(`H_BLANK` and the PPS stay; nothing uses them without `DSC_EN`). A slice
change while on only rewrites the PPS and re-applies.

**The panel** (every wake while DSC runs): a new record right after the wake's
`9F 01` + `B4` write (so `FD 5A 5A` unlocked and page 1 selected, as Chipone's
script has it), before video mode: `C6 11 8A` (`88` for one slice), `C7` + PPS
bytes 0-31, `C8` + 32-63, `C9` + 64-87 (DCS long writes of 33/33/25 bytes),
then compression mode on (`07 01`, after the wake's own `07 01`, `07 00`). Then
the reads. `48` stays `03` (60 Hz).

**The GPU side** (E16/E17; E18 uses 47 and 1248, above): 3x the table's line, 1080 + 162 = 1242. `drm_modecycle.py
--dsc` keeps the script's front porch and sync (8/16) and makes the back porch
138: 147.55 MHz at 60 Hz, well under the ~200 MHz limit.

**Emulator tests** (`PanelDsc`, plus every E11 test): the switch leaves
exactly the state the stock routines give for that table (all XDATA and IRAM,
both ways and for a slice change); refused unless the EC's table; nothing
unless asleep in A1 with the fix on; the wake is E11's with the DSC packets
inserted, and still E11's when `0x1340`+ isn't RAM; the panel's PPS split
equals Chipone's 8 bpp lines byte for byte; reads come after `07 01`; stack
no deeper than stock's own `video_init` path. Fix v3, E13 and E15 rebuild
unchanged.

**How to test** (one command per test; Deck buttons answer; DSC is switched
off before the desktop returns; suspend undoes everything):

```
sudo python3 tools/decksight-bridge-flash.py write ~/decksight-bridge/ocm-v1.06.F6-dsc-timing.bin   (E22)
(shut down fully, power on)
sudo python3 tools/decksight-dsc-test.py 1     two slices, events, lanes exactly 2x (exact line)
sudo python3 tools/decksight-dsc-test.py 2     two slices, burst, lanes and line 1.2x
sudo python3 tools/decksight-dsc-test.py 3     one slice, events, exact
sudo python3 tools/decksight-dsc-test.py 4     one slice, burst, 1.2x
(0 = the bridge's colour bars without DSC, 5 = E20's timing)
```

Each test saves the panel's read-back and the bridge registers read while the
picture is up (`regs`: table, `DSC_EN`, `H_BLANK`, `DSC_DEBUG_2` FIFO errors,
PPS checked against what E16 wrote) under `~/decksight-dsc/`.

What the answers mean: a correct picture = the encoder works and the panel
decodes it (next: 90 Hz, then 120 Hz with `48 33`, the latter over 200 MHz:
only with an explicit go-ahead). Black or noise with `03` reading `01` and no
`DSC_DEBUG_2` errors points at the panel side (PPS or `C6`); FIFO errors point
at the bridge side (`H_BLANK`, slices). Remaining risks as above: slice support,
`H_BLANK`'s exact meaning, whether the panel takes the PPS after sleep out.

## E25 = Fix v3.2: Fix v3.1 + the bridge starts the panel (`0xF9`, released 2026-12-07)

**Why:** v3.1 faulted after a wake from sleep. `--wake-test` (the refresh
suite's sleep/wake loop, colour bars on screen) on 2026-12-07: wake 1 good,
wake 2 cross-feed (logged as "static": the X and Y buttons were swapped in the
tool, since fixed), plus one cross-feed seen right after the suite's recovery
sleep earlier that day. Boot has never faulted.

**Cause:** a system sleep powers the bridge off. At the wake the EC runs its
stock panel start-up (as at boot) and the host then starts video with the
panel already awake, so E9 sends nothing ("restart not sent", `0x336`) and the
panel keeps whatever the stock start-up gave it, at r04's odds. Refresh
changes always go through E9's own sleep and wake, which is why they are clean
(140/140). Boot is probably clean because the driver's later panel off/on runs
E9's wake. This is the case E10 (`0xEA`, below) was built for and kept for.

**E25 = E24 + `--bridge-start` (E10).** At the first video start after a
power-up (a wake from sleep, boot, a Game/Desktop switch) the bridge holds the
DSI host off while the EC sends its start-up, then sends the proven start once
itself (details and fallbacks under E10). Everything else is v3.1: E9's sleep
and wake, the HBR2 link and the panel reader. The reader and the hold don't
meet: the reader only runs while the panel is asleep after our own sleep, the
hold only at the first start after power-up, and their DPCD bytes don't
overlap (`0x33A`-`0x33C` against `0x33E`-`0x37F`). `ocm_patch.py` no longer
refuses `--panel-probe` with `--bridge-start`.

Cost, as for E10: about 0.2-0.3 s more black at every boot, wake and
Game/Desktop switch. The user chose this over a wakes-only version (needs a
way to tell a boot from a wake first) and over correcting after the EC's start
(a visible double start).

Image `~/decksight-bridge/ocm-v1.06.F9-v3.2-bridge-start.bin`, SHA-256
`c3dc08888d1131b2cf4563fb6ecd9aa3313b64da9f1e8d3312c41a0201f93448`. Build:
Fix v3.1's options with `--bridge-start` in place of `--valve-only` and
`--version-build 0xF9`. Tests: `FixV32Start` (every E9, E11 and E10 test on
the combined image) and `FixV32Reads` (every E24 reader test on it, the
power-up arming the hold and writing the reader's list). `status` shows E10's
fields: EC start-ups, bridge start-ups, hold state and release status.

To check on the Deck: `--wake-test` (the main test), the boot look, Game/Desktop
switches, the refresh suite, and `status` after a wake: bridge start-ups going
up with each wake, hold back to "none", and the release status with bits 0 and
2 set and 1 and 3 clear (both write queues empty: the EC's packets were
dropped while held; otherwise they were queued and sent at the release, a
double start). The real chip also sets bit 4 (read queue empty), so expect
`0x15`, not the emulator's `0x05`.

**First boot on the Deck (2026-12-07):** EC start-ups 1, bridge start-ups 1,
hold none, release `0x15` (queues empty), then 2 sleeps and 2 wakes of our own
(the desktop starting) and 12 light resets. The hold worked at boot. The
`status` tool first called `0x15` "left queued" (it wanted exactly `0x05`);
fixed.

**Wake test on the Deck (`decksight-refresh-suite.py --wake-test 20`,
2026-12-07):** 20 of 20 wakes looked right (colour bars and on-screen labels,
no user setup). The bridge did the start-up on every wake and the release
was `0x15` every time (the EC's packets dropped). Picture back about 310 ms
after the system resumed. v3.1 had the fault on about 2 of 4 wakes; 20 good
in a row by chance at that rate is about 2 %.

**Refresh suite (`--quick`, 10 switches 40-90 Hz, 2 of them off/on):** all
10 links ok, no faults seen. Picture back 866 ms on average after a rate
change began (803-902 ms dark), 1844 ms for an off/on. Status afterwards:
EC start-ups 1, bridge start-ups 1, hold none, release `0x15`, wakes 11,
restarts not sent 0. The hold isn't involved in refresh changes.

One flag from the suite: switch 1 (90 Hz, the first change after the tool
takes the screen from the desktop) stalled after 47 flips (one flip took more
than 0.5 s), with the link ok, no kernel messages, and the bridge counters
showing an ordinary E9 sleep and wake that had finished before the stall.
Switch 1 was already short on 0xF8 runs (369 and 375 flips where 451 are
expected) and every later switch is full, so this is the first change after
the VT switch, not the firmware.

Game Mode / Desktop Mode switches: good. **Released as Fix v3.2**
(`firmware/decksight-fix-v3.2.bin`, SHA-256 `c3dc0888...`, rebuilt
byte-for-byte from the stock backup with `ocm_patch.py ... --bridge-start`);
`install-v3` installs it, v3.1 and v3 stay as fallbacks.

## E26 = Fix v3.2 with the panel's dimming off (`0xFA`, 2026-12-07; shipped inside Fix v3.3)

r04's start-up sends `53 69`. The datasheet gives `53` bit 3 as dimming. On
the Deck (Fix v3.2, no firmware change): brightness jumps through sysfs
(50000 <-> 496000) **faded** with `69`. With `53 61` sent live
(`decksight-panel-dcs.py 53 61 --hold 60`) they were **instant**. The bridge
sends each level once (transition `0x324` = 0), so the fade is the panel's.

Why off: HDR/EDR changes the panel level and the picture together. A panel
that fades lags the compositor, and highlights come up late.

`ocm_patch.py --no-panel-dimming` (needs `--bridge-start`, since otherwise the
EC's own start-up still sends `69` at every power-up) swaps `69` for `61` in
the proven sequence. The image has three such records (the full restart table
and the two wake tables) and differs from Fix v3.2 in 8 bytes only (build
byte, CRC, three parameters). Bits 7-6 (HBM threshold) and bit 0 (HBM enable)
are left as r04 has them.

Image `~/decksight-bridge/ocm-v1.06.FA-v3.2-no-dimming.bin`, SHA-256
`3426fa716b9fecf80f3ed1020368cf4aa6e4746277fbd558727d64493b291e59`, Fix v3.2's
build command plus `--no-panel-dimming --version-build 0xFA`. Tests:
`NoDimmingStart` reruns every E9/E11/E10 test on it (the start-up's packets
are v2's with `53 61`); `NoDimming` checks the swap and that v3.2 is unchanged.

## E28 = Fix v3.3: E26 with its name built in (`0xFC`, released 2026-12-11, the reference build)

**Released as Fix v3.3 and made the reference build** after the feature test
(all pass), Steam adaptive brightness (pass) and plenty of everyday use on the
Deck with no problems. `firmware/decksight-fix-v3.3.bin` (SHA-256
`bddff5b0...`) rebuilt byte-for-byte from the stock image and identical to the
flashed E28 image; `install-v3` installs it, v3.2/v3.1/v3 stay as fallbacks.

Until now the tools could only show a build byte (`0xf9`) and a table to look
it up. `ocm_patch.py --name "DeckSight Fix v3.3"` (needs
`--native-brightness`) adds 32 bytes to the image: the name, ASCII,
NUL-padded, in a `db` block. At power-up (the same start-up code that opens
the brightness registers) the bridge maps floating zone 6 to DPCD
`0x380`-`0x39F` and copies the name there. Stock maps only zones 0-1 and our
builds 2-5, so the block was unused. The copy reads the `db` block with
`movc a, @a+pc`, so it changes no register other than A, DPTR and R7, which
the start-up already uses.

The tools read the name through the mailbox (page `0x13` = DPCD
`0x300`-`0x3FF`); `status` also reads it over AUX, to show the host sees it.
For an image file, the tools look for the same block (`DeckSight ` followed by
printable text and NUL padding to 32 bytes). Older builds have no name, so the
tools fall back to a table of build bytes (`tools/decksight_version.py`).

Nothing else changes: E28 differs from E26 only inside the start-up block
(`0x4EEF`-`0x4FDB`), plus the build byte and CRC. Image
`~/decksight-bridge/ocm-v1.06.FC-v3.3-named.bin`, SHA-256
`bddff5b083c2cf97ee5ca0a99b70e0b4494900f9ca4b5668cb0f2a71e8635bb8`, E26's build
command plus `--name "DeckSight Fix v3.3" --version-build 0xFC`. Tests:
`FirmwareName` (the start-up serves the name in zone 6 and changes nothing
else it writes, the name is found in the image, E26 is unchanged, bad names are
refused) and `tools/test_features.py` (the tools' side).

To check on the Deck, after flashing and a full power-off:

1. `sudo python3 tools/decksight-brightness.py status`: the first line should
   read `bridge firmware: DeckSight Fix v3.3 (build 0xfc)`, and the AUX row
   should show the same name.
2. `sudo python3 tools/display/decksight-refresh-suite.py --feature-test`:
   dimming (the panel reads `54` = `61`, and brightness jumps are instant),
   the light sensor, the SDR/HDR comparison on the console, and KDE's EDR on
   the desktop.
3. `sudo python3 tools/display/decksight-refresh-suite.py --adaptive-test`,
   then in Game Mode turn Adaptive brightness **off and back on** and move the
   slider once, and cover the sensor; back in Desktop Mode, `--adaptive-report`.

Steam's adaptive brightness (2026-12-11): it works on DeckSight. Steam reads
the sensor itself (`in_illuminance_input`) and writes the kernel's backlight
value; the bridge follows (200/208 changes). Two runs failed first because the
setting was on but idle until toggled. Steam's log says "Unidentified EDID"
(display type 0: the DeckSight EDID is DSO 0x5001, Steam knows VLV/ANX Deck
panels), but that doesn't stop it. Shown a Steam Deck OLED identity
(`tools/decksight-steam-display-type.py`, a Steam-only bind mount, diagnostic)
Steam also writes DPCD `0x320`/`0x32E` over AUX itself with OLED Deck levels up
to 600 nits, which the bridge clamps to its 496-nit table: not needed, not
recommended.

Wakes, Game/Desktop switches and refresh changes were covered by everyday use
before the release.

## E24 = Fix v3.1: Fix v3 with a built-in panel reader (`0xF8`, released 2026-12-06)

**Result on the Deck:** `ids` read while asleep, then 10 screen off/on cycles:
all 10 good, no colour cast. `A0` the same as E23's read (`35 12 00` +
`UJJ5322106903`); `DA` read `50` (E23: `00`), `DB`/`DC` `00`. So reads while
the panel sleeps work and leave the wake alone. Still to do as for any new
image: Game <-> Desktop switches, refresh changes, sleep/wake over normal use.

**E23 (`0xF7`, below) failed on the Deck:** it read inside the wake (E21's
place, after the B4 write, before video mode). The first read run (`ids`:
`DA DB DC A0:27`) worked (`A0` = `35 12 00` + `UJJ5322106903`: ICNA3512
confirmed), but straight after it the colour cast (cross-feed) came back and
the picture jumped up and rolled. A sleep/wake cleared it, and 10 screen
off/on cycles without a request were all good. So reading between sleep-out
and video start is what breaks it.

**E24 = E23 with the reads moved to E13's place:** the asleep-A1 hook, while
the panel is asleep and before the wake starts (FD 5A 5A, 9F 00, the list,
9F 01). The wake is Fix v3's whether or not a read was requested (emulated).
Image `~/decksight-bridge/ocm-v1.06.F8-reads-asleep.bin`, SHA-256
`26ed338b3ea2eda93332d9f8b80e0f5ab2cde71c64d893d3782b132092918a6a`. Same DPCD
layout and tool. Not yet known: whether every command answers while the panel
is asleep (the datasheet allows reads in sleep).

### E23 (superseded)

Meant to replace Fix v3 permanently, so panel registers can be read without
flashing a test build each time. Bridge registers never needed firmware: the
EC mailbox reads them on any build (`decksight-anx-status.py --identity`).

Build: `FIX_V3_OPTIONS` + `--panel-reads`, version byte `0xF7`. Image
`~/decksight-bridge/ocm-v1.06.F7-panel-reads.bin`, SHA-256
`5fb2bf06f98e9c9e5576486d6b0b8bd2b1f772d7ee123ded876a7a32db8fd428`.

What it adds to Fix v3, and nothing else (no A1 hook, no DSC, scaler, size
or bars code):

- At power-up: DPCD zones 4-5 map `0x340`-`0x37F` as RAM (as E15/E21), the
  area is cleared, the RAM mark `0x37F` = `0x5A` is set, and a default list is
  written (`DA DB DC 0A 0E 0F 05 54`, one byte each).
- One extra record in each wake, where E21 read (after the B4 write, before
  video mode). Without a request it returns at once: the wake's packets are
  exactly Fix v3's (emulated).
- With DPCD `0x33E` bit 0 set: `9F 00`, the listed DCS reads, `9F 01`, then
  the bit is cleared and `0x33F` bit 0 set. If a command never showed a reply,
  `0x33F` bits 4-7 count it and the DSI link is reset once (E13's recovery).

| DPCD | Use |
|---|---|
| `0x33E` | request (bit 0 = read at the next wake) |
| `0x33F` | bit 0 = reads done, bits 4-7 = commands with no reply |
| `0x340`-`0x35F` | replies, packed in list order (32 bytes) |
| `0x360`-`0x36F` | list: up to 8 (command, length); length 0 ends it |
| `0x370`-`0x377` | FIFO words the status bit showed, per command |
| `0x378`-`0x37B` | read FIFO before the first read |
| `0x37C` | commands read in the last run |

Tool: `tools/decksight-panel-read.py` (`request [--preset ids|status|colour-1|colour-2]`
or a list such as `0A A0:27`, then one panel wake, then `results`). It only
accepts documented reads (`allowed` lists them); manufacturer registers and
writes are refused.

Costs: one flag check per wake (microseconds); a requested wake is longer by
the reads (about 1-35 ms each, more if the panel stays silent); the reads
happen only in wakes the bridge firmware sends (mode changes, screen off/on),
not after a system sleep, which powers the bridge off and clears the request.

Tests: `PanelReads` (79 emulator tests: every Fix v3 test on the new image,
plus default list, host list, 32-byte limit, empty list, silent panel, no RAM
at `0x1340`, power-up defaults, Fix v3 hash unchanged).

## Preventing the fault instead of correcting it: D-PHY experiments

The restart can't be invisible (sleep-in/out needs ≥ 120 ms), and no readable
register distinguishes a good from a bad panel state, so avoiding the blink
means preventing the bad state when the DSI link restarts. Two never-tested
settings differ from the Linux driver for this panel family:

| | r04 (stock OCM) | Linux | Where the OCM sets it |
|---|---|---|---|
| `PHY_STOP_WAIT_TIME` (DSI `0xA4` bits 8–15) | 0 | `0x20` | DSI set-up `0x0103`: built from the lane count with other bytes 0, written via `0x3832` at `0x03E8` (only writer) |
| `LPCLK_CTRL` (`0x94`) | 1 (continuous HS clock) | 3 (automatic clock lane) | set-up `0x0103` (`mov 0x45,#0x01` at `0x064F`) **and** DSI reset `0x2AF3` (`mov 0x38,#0x01` at `0x2BB7`) |

Found by tracing the emulated set-up (`0x0103`: the DSI/D-PHY set-up, called
at start-up and after the timing recalculation `0x213F` on mode changes) for
writes to `0xC094`/`0xC0A4`, then reading the call sites with REA's Rizin.
The emulated set-up writes `PHY_TMR_LPCLK_CFG = 0x0039002F` (non-zero clock
lane timers) and `PHY_TMR_CFG = 0x00180026`.

`ocm_patch.py --stop-wait N` / `--clock-noncontinuous` (emulator-tested
against the real set-up and reset routines). Test images, each with the fix
included (switch it off with `fix-off` to measure the natural fault rate):
`ocm-v1.06.DA-stopwait.bin` (stop-wait `0x20`), `ocm-v1.06.DB-noncontinuous.bin`.
Plan: 150 refresh switches each with the fix off; baseline ≈ 5% bad, so 0 in
150 would be strong evidence (≈ 1 in 2000 by chance).

## Rebuilding the firmware from source

`tools/bios/ocm_source.py generate BASE OUT.asm` turns the stock v1.06.04
image into labelled assembly that `ocm_source.py build` (our `asm8051.py`)
assembles back **byte-identical**. The source is derived from Analogix's
firmware, so it is generated locally (e.g. into `~/decksight-bridge/source/`)
and not committed; our names and comments are in
`tools/bios/ocm_annotations.py`, which is.

- `dis8051.py`: table-driven disassembler for all 255 defined opcodes, in the
  syntax `asm8051.py` reads (every opcode round-trips; matches Rizin's
  decoding across all 9,191 instructions of the image apart from naming).
- Discovery: recursive traversal from the reset/interrupt vectors; Keil
  `?C?CCASE` (`0x1B2D`) and `?C?ICASE` (`0x1A98`) inline switch tables, a Keil
  `ljmp` switch table and the Keil `?C?COPY` table of 16 `sjmp` (`0x17E5`) are
  decoded. Anything not proven to be code is kept as data, so the rebuild is
  exact either way.
- Current result: 8,855 instructions, **96.9 % of the 15,890 used bytes are
  code**, 104 functions (24 named so far), no traversal conflicts. The rest
  is data: debug strings, a bit-mask table, a register table at `0x3936`,
  switch tables.
- `ocm_patch.py` on the source-built image produces the same fix3
  (`fc2896e3…`) as on the original; `tools/bios/test_ocm_source.py` checks all
  of this.

Found on the way: `dsi_setup` (`0x0103`) runs at start-up, and on later video
starts only when bridge reg `0x01:0x92` bit 2 is set (`porch_recalc`,
`0x289C`, called from `video_stable_notify`). Stop-wait is only written by
`dsi_setup` and nothing overwrites it, so it holds; the clock lane is also
written by `dsi_host_reset` on every video start, which `--clock-noncontinuous`
patches too.

## Combined prevention image: B2 + C (`ocm-v1.06.DC-b2c.bin`)

Built to give the best single chance of preventing the fault (fix3's restart
is still inside; switch it off with `fix-off` to measure):

- **Burst** (`--burst`): the OCM reads `SW_PANEL_INFO_1` (`0x01:0xB1`, from the
  EC's table) at `0x06A3` in `f_0666`; a zero-stack stub forces trans_mode 2
  and writes it back, so `video_init`'s later read sees it too and it survives
  sleep (the EC re-sends the table, the stub runs again). Emulator: running
  `f_0666` + `dsi_setup` gives `VID_MODE_CFG = 0x3F02`, matching the earlier
  hardware burst test (`0x3F01` without).
- **Non-continuous clock** (`--clock-noncontinuous`), which burst makes room
  for: estimated blanking per line ≈ 121 byte clocks in non-burst vs ≈ 308 in
  burst, against ≈ 166 for the clock- and data-lane LP/HS transitions.
- **Stop-wait `0x20`** (`--stop-wait`).
- **Clean reset** (`--clean-reset`): `dsi_host_reset` holds the core in reset for
  2 ticks between `PWR_UP` 0 and 1, and requests the HS clock only once
  `PHY_STATUS` shows the clock lane and all four data lanes stopped (bits 2, 4,
  7, 9, 11; bounded at 20 ticks). Earlier captures showed the stock reset
  already stops all lanes and a 5 ms hold didn't prevent faults, so this part
  adds little beyond stop-wait; non-continuous clock is the main bet.

Checks: no interrupt handler can reach `dsi_host_reset` (instruction-level
reachability), so the tick waits always run with the timer ticking; the
patched reset never goes deeper on the stack than the stock one; write order,
hold time and bounded wait are emulator-tested.

### Hardware results (2026-11-29): neither image prevents the fault

| image | contents (plus fix3's restart) | result |
|---|---|---|
| `DC` | burst, stop-wait `0x20`, clean reset, **non-continuous clock** | no picture on the OLED (Game Mode and desktop) |
| `DD` (`5af7298e…`) | the same with the **continuous** clock | picture fine; restart off: cross-feed on switch 2 |

- The only functional difference between DC and DD is `LPCLK_CTRL` 3 → 1
  (`0x0651`, `0x2BB9`; the version byte and CRC also differ). So in this
  combination the non-continuous clock caused the blank screen. Why is not
  known: the panel may need the clock in video mode, or the clock-lane timers
  may be wrong. `DB` (non-continuous without burst) was never flashed. The
  Odin 2's use of this clock mode is in command mode, so it isn't evidence for
  video mode.
- DD, `fix-off` (`20261129-172226.jsonl`): ok, cross-feed ×2, static ×6, then
  stopped. Bad states persist, so these are **not 8 independent faults**: the
  run has 1 onset in 2 switches that started from a good picture. At the
  baseline onset rate (8/162, about 5 %) at least one in two happens about
  10 % of the time, so this shows DD does not prevent the fault, **not** that
  it is worse. Why cross-feed became static is unknown.
- Use onsets, not total bad labels, in any comparison. A single onset is
  enough to reject prevention.
- The clean-reset wait was only checked in the emulator. There are no
  hardware readings showing whether it saw the stop state or timed out. The
  earlier 5 ms hold (host tool) also failed to prevent faults.

## Galileo vs stock on a video restart (static analysis + emulation, 2026-11-29)

Not tested on a Galileo Deck. The event handlers match almost step for step
(stock `0x1115`, Galileo `0x2776`): both reset the DSI host on stream stable
(`0x60C0` bit 0) and on recalculate (`0x22F0` bit 1). Differences:

| | stock | Galileo |
|---|---|---|
| Reset | `0x2AF3`: `PWR_UP` 0 -> 1, then rewrites `PHY_RSTZ` and `LPCLK_CTRL` with the values set-up already wrote | `0x5F1C`: `PWR_UP` 0 -> 1 only |
| Vertical blanking | no update before the stream-stable reset | `0x0026` runs first: if the height read from `0x2080`/`0x2084` (inferred: incoming vtotal) changed, VFP = height - fixed lines, written to `0x0223`/`0x0224` and DSI `VID_VFP_LINES` (`0xC05C`), between setting and clearing `0xA01C` bit 3 |
| Panel off/on | none | `0x531E` follows DPCD `0x32F` bit 0 (Linux: `DP_SOURCE_BACKLIGHT_ENABLE`) |

- **Vertical blanking** (emulated with 1936 fixed lines): 1956 -> 1998 writes
  VFP 62; an unchanged height writes nothing. A height below the fixed lines
  wraps, so a port needs bounds. Live r04 readings keep VFP at 20. This is not
  needed for the fault: `--same-mode` faulted with both totals at 1956.
- **Panel off/on** (emulated): clearing the bit sends `28`, `10`, a `0x78` delay
  argument, then command mode. Setting it, with DPCD `0x205` == 3 and the stream
  stable, sends `11`, the Samsung init, video mode, brightness, then `29`.
  Linux v6.12 `dce110_blank_stream` normally turns the eDP backlight off, which
  writes `0x32F` on sinks that report OLED/AUX backlight. Valve's kernel and
  Galileo's actual refresh-change path have not been checked.
  **This corrects the earlier claim that the Galileo OCM runs its panel init
  only at start-up.** (Only the Samsung path through `0x531E` was emulated.)
- **The extra reset writes are a weak lead.** The host tool's reset is also
  `PWR_UP` only and still faulted (2/54), though it also switches through
  command mode. Copying `0x5F1C` alone is therefore unlikely to be the fix.

## Open questions before writing anything to the bridge

1. Does the EC mailbox keep working while `0x03F9` bit 2 is set and the
   bridge MCU is halted? If not, the tool must use the BIOS's I2EC path.
2. Does the OCM execute from flash (XIP)? If so, even reading the flash while
   it runs could crash it (recoverable by reboot). The BIOS halts it first.
3. Mask ROM CRC behaviour (inferred, not observable statically).
4. What lives in bridge flash `0x0000–0x0FFF` (must never be written).

## Inferences checked

- XDATA `0x1600` = DPCD `0x600` (`SET_POWER`): page↔XDATA mapping holds for
  three independent anchors (page `0x01` notify/version, page `0xC0` DSI, page
  `0x10+` DPCD writes from the EC); Galileo writes eDP rev `0x03` to
  `0x1700` = DPCD `0x700`. **Confirmed live** (`tools/decksight-bridge-check.py`,
  2026-11-29): internal panel AUX (`/dev/drm_dp_aux0`) DPCD_REV `0x12`,
  SET_POWER `0x01`, eDP rev `0x01` = bridge `0x10:00`, `0x16:00`, `0x17:00`.
- Running bridge firmware reports version `0x16 0x04` (regs `0x01:0x98/99`),
  matching the BIOS copy's header `01 06 04` (version only, not a byte compare).
- The EC's ready check reads bridge `0x01:0x05`; live value `0xF2`. Live
  `0x01:0x01..0x05` = `00 00 03 00 f2`. A custom image must keep setting it.
- What schedules Galileo's panel init: **corrected above**; `0x531E` can run it
  each time DPCD `0x32F` bit 0 is set again, as well as any start-up path. On host
  power-down it sends `0x28`; on power-up it resets the DSI host and notifies
  the EC. Our stock OCM has the same `SET_POWER` monitor but sends the panel
  nothing (zero DSI packet-register references vs 124 in Galileo's).
