# DeckSight bridge fix (Fix v3.6)

Fix v3.6 is new firmware for the display bridge chip in your Steam Deck (the
chip between the processor and the DeckSight OLED), plus an updated Game Mode
script. It:

- **fixes the green/colour cast and static.** The bridge restarts the panel
  cleanly at every refresh change, sleep and wake, and Game Mode/Desktop switch.
- **gives native brightness control.** The driver sends brightness straight to
  the bridge, so DeckSight Brightness Control isn't needed (and must not run).
  Changes are instant, and KDE's HDR highlights and Steam's adaptive brightness work.
- **goes brighter and dimmer.** The panel level now runs from `0x0005` to
  `0x09E8` (r04: `0x0280` to `0x0900`), the full range the panel responds to.
- **adds 81-85 Hz to Game Mode.** The link to the bridge runs twice as fast
  (2 lanes x 5.4 Gbps), which also gives 80 Hz full 8-bit colour.
- **removes the faint bars on white screens at low brightness.** The 40-85 Hz
  Game Mode script now uses the panel's own frame length.
- **adds Game Mode test tools.** "DeckSight Tests" in Steam is a controller menu
  of screen tests, added by either installer ([TESTS.md](TESTS.md)).

The BIOS isn't changed.

**Only for** a Steam Deck **LCD** with the **DeckSight OLED** and the
**DeckSight r04 BIOS**, running SteamOS. It's a community fix with no warranty,
tested on one Deck.

## Known limitations

- **85 Hz is the limit.** Above about 89 Hz the touchscreen gets phantom
  touches, and no display setting fixes it
  ([TOUCH-TIMING-RESULTS.md](TOUCH-TIMING-RESULTS.md)).
- **Maximum brightness is about 420 nits.** The firmware keeps the panel in its
  HBM3 range, so levels above `0x09E8` change nothing. The brighter HBM1 range
  reaches about 1000 nits in a small window, but full white breaks into rolling
  bars above about 500 nits, most likely because the panel's power supply runs out
  ([BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md)). Test build E39,
  below, goes as far as the supply allows.
- **8-bit colour to the panel.** The link from the bridge to the panel carries 8
  bits per colour; 10-bit would need DSC (below).
- **No DSC, so no 120 Hz.** The bridge's compression engine faulted in every
  test ([DSC-INVESTIGATION.md](DSC-INVESTIGATION.md)).
- A SteamOS update could change how the driver handles brightness. If the
  slider stops working, check `max_brightness` in `status`.

## Test build: E39 (about 484 nits)

E39 is Fix v3.6 with a higher maximum: about 484 nits instead of 420 (r04: about
324; all estimates). The light also follows the slider evenly, so the middle of the
slider is much brighter. The very bottom has fewer dark steps. It runs well on one Deck so far, but
hasn't been through long gaming sessions, so `install` still gives you Fix v3.6. To
try it, build it yourself: [HOW-IT-WORKS.md](HOW-IT-WORKS.md#test-build-e39-brighter).

## Install

Plug in the charger and allow about 15 minutes. Have SSH or a USB-C display
ready in case the screen goes dark. In Desktop Mode, download this repository,
open Konsole in its folder and run:

```sh
sudo python3 firmware/tools/decksight.py install
```

It asks a few questions, shows what it will do and asks you to type `FLASH`. Then it:

1. removes the old brightness and panel services, if installed;
2. saves a backup of the bridge firmware in `~/decksight-bridge/` (you can skip
   this). The first one is your **stock backup**: copy it somewhere safe;
3. flashes `firmware/decksight-fix-v3.6.bin` (about 8 minutes);
4. installs the 40-85 Hz Game Mode script, keeping your old one as
   `DeckSight.lua.before-fix-v3`;
5. adds the DeckSight Tests menu to Steam (you can skip this);
6. turns on KDE's HDR mode, if you choose it (experimental, off by default).

**Don't turn the Deck off or let it sleep until you see `Done`.** If the write
fails, **don't reboot**: run the same command again. Then shut down fully
(`sudo systemctl poweroff`; a restart isn't enough) and turn the Deck on.

Options: `--build` builds the image from your stock backup, `--simulate`
changes nothing, `--no-backup` skips the backup without asking.

**If you run DeckSight's `install.sh` again**, untick "DeckSight Brightness
Control" and choose the 40-85 Hz Game Mode script.

## Check that it worked

```sh
sudo python3 firmware/tools/decksight.py status
```

You should see:

- `bridge firmware: DeckSight Fix v3.6 (build 0xc4)`
- `link caps ... advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4`
- `max_brightness 496000` (65535 means native brightness isn't working)
- `AUX and the bridge agree.` at the end

Then check by eye: the brightness slider works in both modes, Game Mode goes to
85 Hz with a clean picture, and the picture comes back after mode switches and sleep.

If Steam's adaptive brightness doesn't follow the room, turn it off and on again
in Settings > Display.

## Going back

- **Stock bridge firmware:**

  ```sh
  sudo python3 firmware/tools/decksight.py restore
  cp Gamescope/DeckSight.lua ~/.config/gamescope/scripts/DeckSight.lua
  ```

  `restore` picks your newest backup that matches the stock firmware's SHA-256,
  and writes nothing if none does. Afterwards, reinstall DeckSight Brightness
  Control and run `sudo systemctl poweroff`.

- **If a write fails part-way:** don't reboot; run the same command again.

- **If the screen stays dark after a reboot:** from SSH or an external display, run
  `sudo python3 firmware/tools/decksight.py restore --recovery`. Last resort:
  `sudo python3 firmware/tools/decksight.py bios-restore-request` and reboot,
  and the BIOS re-flashes the stock firmware itself.

## How it works

What gets flashed, how, and how to build it yourself: [HOW-IT-WORKS.md](HOW-IT-WORKS.md).

## Withdrawn: Fix v3.5

Fix v3.5 added a panel oscillator trim and a 90 Hz script. It turned greys green
at low brightness and didn't fix 90 Hz touch, so it was removed. If you
installed it, run `sudo python3 firmware/tools/decksight.py install` and power off fully.

## For developers

- `firmware/tools/decksight.py`: the command above; code in `firmware/tools/decksight_lib/`.
- `firmware/tools/bios/ocm_patch.py`: builds bridge firmware images (`--help` lists the patches).
- Unit tests: `python3 -m unittest discover -s firmware/tools/tests` (the firmware
  tests take about 45 minutes; the EC-recovery test needs the r04 `.fd` in `bios/`).
