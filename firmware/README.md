# DeckSight bridge fix (Fix v3.6)

Fix v3.6 is new firmware for the display bridge chip in your Steam Deck (the
chip between the Deck's processor and the DeckSight OLED), plus an updated Game
Mode script. It:

- **fixes the green/colour cast and static.** The bridge starts the OLED panel
  the way Valve's OLED Deck does, once per change, with no extra blink: at
  every refresh-rate change, sleep and wake, and Game Mode/Desktop Mode switch;
- **gives native brightness control.** The graphics driver sends brightness
  straight to the bridge, as on Valve's OLED Deck, so DeckSight Brightness
  Control isn't needed (and must not run). Brightness changes are instant: the
  panel's own slow fade is turned off. HDR highlights in KDE and Steam's
  adaptive brightness work;
- **goes brighter and dimmer.** The r04 BIOS stops the panel at level `0x900`;
  Fix v3.6 goes to `0x09E8`, the highest level the panel responds to (above it
  the light doesn't change), so full brightness is brighter. The bottom of the
  slider goes from `0x0280` down to `0x0005`, the lowest level the panel still
  responds to: much dimmer, for dark rooms. The slider is a straight line
  between the two, so its lower half is dimmer than before;
- **adds 81-85 Hz to Game Mode.** The link from the processor to the bridge
  runs twice as fast (2 lanes x 5.4 Gbps), so 80 Hz gets full 8-bit colour and
  there's room above it;
- **reports its name.** `status` shows `DeckSight Fix v3.6`.

The 40-85 Hz Game Mode script it comes with also removes the faint bars that
showed on white screens below about 40% brightness (it now uses the panel's
own 1956-line frame).

It doesn't change the BIOS.

**Only for** a Steam Deck **LCD** with the **DeckSight OLED** and the
**DeckSight r04 BIOS**, running SteamOS. Don't use it on a stock Deck, an OLED
Deck or with another panel mod. It's a community fix with no warranty, tested
on one Deck.

## Known limitations

- **85 Hz is the limit.** Above about 89.6 Hz the touchscreen reports phantom
  or jumpy touches. The cause is the panel's line rate (refresh rate x lines
  per frame): near 176 kHz the panel's line switching lands in the touch
  controller's sensing band. 90 Hz can't avoid it (a shorter frame goes black,
  and the bridge's ~200 MHz pixel clock stops it going far enough above), and
  nothing on the display side fixes it. That's why there's no 90 Hz script and
  why Fix v3.5 is withdrawn (see [Withdrawn: Fix v3.5](#withdrawn-fix-v35)).
  Test log: `firmware/TOUCH-TIMING-RESULTS.md`.
- **Maximum brightness is the panel's own limit.** `0x09E8` is the top of its
  calibrated high-brightness band: with a phone meter, about 360 nits on a
  full white screen and up to about 480 nits in a small white window. Higher
  levels change nothing. The levels in between are estimates.
- **No DSC.** The bridge's compression engine faults whatever we tried, so 120 Hz
  isn't possible: [DSC-INVESTIGATION.md](DSC-INVESTIGATION.md).
- A SteamOS update could change how the driver handles brightness. If the
  slider stops working, check `max_brightness` in `status`.

## Install

Plug in the charger and allow about 15 minutes. Have SSH or a USB-C display
ready in case the screen goes dark (see [Going back](#going-back)). In Desktop
Mode, download this repository (`git clone`, or **Code > Download ZIP** on
GitHub and extract it), open Konsole in its folder and run:

```sh
sudo python3 firmware/tools/decksight.py install
```

It shows what it will do and asks you to type `FLASH`. Then it:

1. removes DeckSight Brightness Control, the old panel service
   (`decksight-panel`) and `brightness-wrangler`, if they're installed;
2. saves a copy of the bridge firmware in `~/decksight-bridge/`. The first time,
   this is your **stock backup**: copy it to another device and keep it;
3. flashes `firmware/decksight-fix-v3.6.bin` (about 8 minutes; its SHA-256 is
   checked first);
4. installs the 40-85 Hz Game Mode script (`Gamescope/DeckSight-85hz.lua`). Your old
   `~/.config/gamescope/scripts/DeckSight.lua` is kept as
   `DeckSight.lua.before-fix-v3`.

**Don't turn the Deck off or let it sleep until you see `Done`.** If the write
fails, **don't reboot**: run the same command again. Then **shut down fully**
(`sudo systemctl poweroff`; a restart isn't enough), wait 10 seconds and turn
the Deck on.

Options: `--build` builds the image on your Deck from your stock backup instead
of using the copy in `firmware/` (the SHA-256 must match). `--simulate` runs
everything on a simulated bridge and changes nothing. `--no-backup` skips the
saved copy in step 2.

**If you run DeckSight's `install.sh` again** (for example, for a BIOS update),
**untick "DeckSight Brightness Control"**: it would fight the bridge over the
brightness. `install.sh` asks which Game Mode script to install: choose
40-85 Hz (or copy it yourself:
`cp Gamescope/DeckSight-85hz.lua ~/.config/gamescope/scripts/DeckSight.lua`).

## Check that it worked

```sh
sudo python3 firmware/tools/decksight.py status
```

You should see:

- `bridge firmware: DeckSight Fix v3.6 (build 0xc4)`, and the name row says `same`
- `capabilities ... (OLED: the driver uses AUX brightness)`
- `link caps ... advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4`
- `wake counters ... bridge start-ups 1, release 0x15 (FIFOs empty ...)`
- `max_brightness 496000` (65535 means the driver isn't using native brightness)
- `AUX and the bridge agree.` at the end

Then check by eye: the brightness slider works in both modes, the Game Mode
refresh slider (Quick Access menu, Performance) goes to 85 with a clean
picture after each change, and the picture comes back after Game/Desktop
switches and after sleep.

**Steam's adaptive brightness** works. If it's switched on but the brightness
never follows the room, turn it off and back on in Settings > Display and move
the brightness slider once.

## Tests

All in Desktop Mode, from Konsole. Each one takes over the screen, shows the
buttons to press, and gives the desktop back at the end. Results are saved in
`~/decksight-suite/`. [TESTS.md](TESTS.md) lists every test and tool, with examples.

| Command | What it checks | Time |
| --- | --- | --- |
| `python3 firmware/tools/decksight.py test media` | (once, no sudo) makes the HDR clips the features test needs | 1 min |
| `sudo python3 firmware/tools/decksight.py test features` | dimming off, the light sensor, SDR vs HDR, KDE's EDR | 3 min |
| `sudo python3 firmware/tools/decksight.py test wake 20` | 20 sleeps and wakes, colour bars after each | 10 min |
| `sudo python3 firmware/tools/decksight.py test refresh` | 30 refresh-rate switches across 40-85 Hz (`--quick`: 10) | 6 min |
| `sudo python3 firmware/tools/decksight.py test adaptive` | logs Steam's adaptive brightness while you use Game Mode; then `test adaptive-report` | 5 min |

`sudo python3 firmware/tools/decksight.py test touch-timing` measures touch noise
(spikes per 1000 reports) at 80, 89 and 90 Hz while you slide a finger slowly
(`--touch-set linerate` and `harmonic` are the line-rate checks).
`sudo python3 firmware/tools/decksight.py test picture` shows grey and colour
ramps at a fixed low brightness and lets you rate panel settings blind with the
controller (A good, X bad); it needs a test build with panel writes (E29, E33 or E34).

`sudo python3 firmware/tools/decksight.py panel-read` reads the panel's documented status
and ID registers through the bridge (`allowed` lists them).

## Going back

- **Stock bridge firmware** (uses your newest stock backup in `~/decksight-bridge/`):

  ```sh
  sudo python3 firmware/tools/decksight.py restore
  cp Gamescope/DeckSight.lua ~/.config/gamescope/scripts/DeckSight.lua
  ```

  Once it says `Done`, put DeckSight Brightness Control back (tick it in the
  DeckSight release installer), then `sudo systemctl poweroff`. The stock firmware doesn't fix the colour fault.

- **If a write fails part-way:** don't reboot. The old firmware keeps running
  until power-off, so run the same command again.

- **If the screen stays dark after a reboot** (for example, power was lost
  mid-write): from SSH or an external display,
  `sudo python3 firmware/tools/decksight.py restore --recovery`. As a last resort,
  `sudo python3 firmware/tools/decksight.py bios-restore-request` and reboot: the BIOS
  re-flashes the stock bridge firmware itself (only while the bridge isn't
  starting).

## What gets flashed

```text
 AMD APU ──eDP (2 lanes)──▶ Analogix ANX7580 bridge ──MIPI DSI──▶ DeckSight OLED
 (Steam Deck main board)    (Steam Deck main board)               (Chipone ICNA3512)
                                 │      ▲
                    own SPI flash│      │ I2C
                                 ▼      │
                         32 KB firmware  EC: powers the bridge and
                         for its 8051    sends the panel's settings
```

- The bridge has a small 8051 microcontroller that runs its own 32 KB firmware
  from its own flash. Only that firmware is rewritten (bridge flash
  `0x1000-0x8FFF`), through the EC's bridge mailbox; every chunk is read back.
  The BIOS, the EC firmware and the panel aren't touched.
- The image, `firmware/decksight-fix-v3.6.bin`, is the stock Analogix firmware
  (v1.06.04, the copy your BIOS carries) plus about 9 KB of new code and data, a
  few redirects into it, a new version byte (`0xC4`) and CRC. The stock firmware
  isn't distributed here; see [Build it yourself](#build-it-yourself).
- What the new code does: puts the panel to sleep before the bridge's video
  output resets and wakes it once the new video is stable (display off, sleep
  in; sleep out, DeckSight's init with the panel's dimming off, video,
  brightness, display on); does the same itself after every power-up instead of
  the EC's stock start-up; turns the driver's brightness level (DPCD
  `0x320`) into the panel's brightness command; tells the driver the link can
  run at 5.4 Gbps; serves its name at DPCD `0x380`.
- Diagnostic tools, idle unless a tool turns them on (a sleep turns them off):
  panel register reads and writes (including the oscillator trim), raw
  brightness levels, and the DSC and panel-scaler tests. See
  [TESTS.md](TESTS.md).

### How it's flashed: the EC mailbox

Linux can't reach the bridge directly: only the EC (the Deck's embedded
controller) is wired to it, over I2C. The EC's firmware has a small **mailbox**
for this. The BIOS uses it to update the bridge firmware, and `decksight.py`
uses the same mailbox with the same steps as the BIOS's flash driver
(`ANX7580OCMflash`).

- **The mailbox** is a few bytes of EC memory that are mapped at physical
  address `0xFE700BA4`. The tool reaches them through `/dev/mem`, which is why
  it needs `sudo`. One command is one bridge register read or write: put the
  register page in `0xBA5`, the register in `0xBA6`, the value in `0xBA7`, and
  the command in `0xBA4` (`0x81` read a byte, `0x82` write a byte, `0x83` read 4
  bytes). The EC does the I2C transfer, then clears the busy bit (`0x80`) in
  `0xBA4`. Read results appear at `0xBAB`.
- **The EC only runs the mailbox when the display is idle** (its display state
  at `0xFD2` is `0x16` or `0x19`, panel on). The tool checks this first. It
  also refuses to start if another tool is using the mailbox.
- **The bridge's flash controller** (register page `0x01`) handles the SPI
  flash for it. The controller sets the address, length and data, then runs a
  command: read 32 bytes, program 32 bytes, erase a 4 KB sector, write the
  flash's status register, or send a raw SPI command (write enable).

The steps of a write:

1. Check the image: size, CRC, reset vector, and for `install` its SHA-256.
2. Pause the bridge's own microcontroller, as the BIOS does before flashing.
   The picture stays on, and the old firmware stays loaded until power-off.
3. Clear the flash's write protection.
4. Erase the eight 4 KB sectors at `0x1000-0x8FFF`, then program the image 32
   bytes at a time. Each 32-byte chunk is read back and compared.
5. Turn write protection back on, read the whole 32 KB back and compare it
   again, then let the microcontroller run.

It doesn't change the bridge's running state. The new firmware starts at the
next full power-off, which is why a restart isn't enough. Each mailbox command
is one EC round trip, and a full write takes about 70,000 of them, which is why
it takes several minutes.

Every write to the bridge goes through an allow-list: only the flash controller
registers this sequence uses, and only the values it uses. Flash addresses
outside `0x1000-0x8FFF` are refused, so the rest of the bridge flash can't be
touched. `--simulate` runs the same code against a simulated bridge and flash.

**If the bridge firmware is broken**, the EC waits for the bridge (display
state `0x04`/`0x05`) and stops running the mailbox. `restore --recovery` sets
the state back to `0x16` so the mailbox works again. This was checked against
the real r04 EC code in an emulator, and the tool only does it from those two
states. `bios-restore-request` sets extended CMOS byte `0xF9` to 1 instead, and
at the next boot the BIOS writes the stock firmware through the same mailbox.
The BIOS only does this when the bridge isn't reporting ready.

Technical details: [BRIDGE-REFERENCE.md](BRIDGE-REFERENCE.md) (the bridge) and
[PANEL-REFERENCE.md](PANEL-REFERENCE.md) (the panel); everything tried for DSC is in
[DSC-INVESTIGATION.md](DSC-INVESTIGATION.md). The full test log and the
research tools are kept in the `research-archive` git tag.

## Build it yourself

The image in this folder:

- name `DeckSight Fix v3.6`, version header `01 06 c4`, CRC `0x996e2abf`
- SHA-256 `3e08948422da147db1ee180c3d777e4895662e6d11f2511d0276d86315b36c80`
  (`install` checks it before writing anything)

`firmware/tools/bios/ocm_patch.py` makes the same bytes from your own stock
backup (`decksight.py backup` while the stock firmware is on the bridge); every
changed byte is listed by `--audit`:

```sh
python3 firmware/tools/bios/ocm_patch.py STOCK_BACKUP.bin decksight-fix-v3.6-rebuilt.bin \
    --version-build 0xC4 --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --bridge-start --advertise-hbr2 --panel-probe --panel-reads \
    --no-panel-dimming --brightness-max 0x09E8 --brightness-min 0x0005 \
    --panel-writes --panel-diag \
    --brightness-raw --panel-tests --name "DeckSight Fix v3.6"
sha256sum decksight-fix-v3.6-rebuilt.bin firmware/decksight-fix-v3.6.bin
```

`decksight.py install --build` does the same build and check for you.

Fix v3.6 is Fix v3.3 with a wider brightness range, tuned on the Deck by eye
(`test brightness-search`): top `0x09E8` (was `0x0900`; the panel gets no
brighter above it) and bottom `0x0005` (was `0x0280`; it gets no dimmer below
it), and every diagnostic built in, idle until a tool uses it: panel writes
and their timing (`--panel-writes --panel-diag`), raw brightness levels
(`--brightness-raw`) and the DSC and scaler tests (`--panel-tests`). Fix v3.3 is kept in this folder (`decksight-fix-v3.3.bin`, build `0xFC`,
SHA-256 `bddff5b0...`; the same command without `--brightness-max`, with
`--version-build 0xFC` and its own name) in case you want the old maximum back:
`sudo python3 firmware/tools/decksight.py write firmware/decksight-fix-v3.3.bin`.
Older releases (Fix v1 to v3.2) are in the `research-archive` git tag.

## Withdrawn: Fix v3.5

Fix v3.5 (build `0xFE`, 2026-12-13) was Fix v3.3 plus a panel oscillator trim
(group F register `CE` = `06`) and a 40-90 Hz Game Mode script. It has been
removed from this repository, with `Gamescope/DeckSight-90hz.lua`. Its problems:

- **Green screen at low brightness.** Below about 16% brightness greys turned
  green/blue, blacks lifted and banding showed, in Game Mode and Desktop Mode.
  Every trim value that helped touch caused it; the panel's own value (`00`)
  doesn't.
- **90 Hz touch can't be fixed safely.** The trim only made the touch noise
  quieter. The cause, found later, is the panel's line rate at 90 Hz (about
  176 kHz), which no display setting can move out of the touch controller's
  band.

If you installed it, run `sudo python3 firmware/tools/decksight.py install`:
that flashes Fix v3.6 and replaces the 90 Hz script with the 85 Hz one. A full
power-off afterwards also clears the trim from the panel.

## For developers

- `firmware/tools/decksight.py`: the command above; the code is in `firmware/tools/decksight_lib/`.
- `firmware/tools/bios/ocm_patch.py`: builds bridge firmware images (`--help` lists the
  patches); `decksight_panel.py` holds the panel's start-up sequence it uses.
- Tests: `python3 -m unittest discover -s firmware/tools/tests`. The firmware tests run
  the patched images in an 8051 emulator (about 45 minutes); the EC-recovery
  test needs the r04 `.fd` in `bios/`.
