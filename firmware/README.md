# DeckSight bridge fix (Fix v3.8)

Fix v3.8 is new firmware for the display bridge chip in your Steam Deck (the
chip between the processor and the DeckSight OLED), plus an updated Game Mode
script.

## What's new in Fix v3.8

- **Brighter:** up to about 520 nits (Fix v3.7: about 484).
- **Less power:** the panel runs one of its voltages a little lower, using about 0.7 W less on a full
  white screen at the same brightness.
- **Sleep and wake bugs fixed:** the panel is now always put to sleep cleanly when the screen turns off,
  even during quick mode changes, so the green cast can't come back that way.
- **Link speed fixed:** the faster 5.4 Gbps link to the bridge is now set before the system reads it,
  every time.
- **Safer flashing:** a shutdown or sleep from the menus now waits for a flash to finish.

## What it does

It:

- **fixes the green/colour cast and static.** The bridge restarts the panel
  cleanly at every refresh change, sleep and wake, and Game Mode/Desktop switch.
- **gives native brightness control.** The driver sends brightness straight to
  the bridge, so DeckSight Brightness Control isn't needed (and must not run).
  Changes are instant, and KDE's HDR highlights and Steam's adaptive brightness work.
- **goes brighter and dimmer.** About 520 nits at most (r04: about 324, Fix v3.6:
  about 420) and under 1 nit at the bottom. The light rises evenly with the
  backlight level, so the middle of the slider is much brighter than on Fix v3.6.
- **adds refresh rates and accurate colours to Desktop Mode (KDE).** The EDID, the
  data that tells the system what the screen can do, now lives in the bridge's
  firmware and replaces the BIOS's copy. KDE gets:
  - **48, 50, 60, 72, 75 and 85 Hz** (the BIOS's EDID only has 60 Hz), with the same
    timings as Game Mode. Pick one in System Settings > Display Configuration.
  - **the panel's measured colours.** To use them, set the colour profile there to
    **Built-in**; no ICC file is needed.
  - **the new peak brightness**, for HDR.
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
- **Maximum brightness is about 520 nits** (an estimate, good to about 10%).
  A little above that, a sudden white screen breaks into rolling bars, most likely
  because the panel's power supply runs out
  ([BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md)).
  If you see rolling bars, lower the brightness a little.
- **8-bit colour to the panel.** The link from the bridge to the panel carries 8
  bits per colour; 10-bit would need DSC (below).
- **No DSC, so no 120 Hz.** The bridge's compression engine faulted in every
  test ([DSC-INVESTIGATION.md](DSC-INVESTIGATION.md)).
- A SteamOS update could change how the driver handles brightness. If the
  slider stops working, check `max_brightness` in `status`.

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
3. flashes `firmware/decksight-fix-v3.8.bin` (about 6 minutes);
4. installs the 40-85 Hz Game Mode script, keeping your old one as
   `DeckSight.lua.before-fix-v3`;
5. adds the DeckSight Tests menu to Steam (you can skip this);
6. turns on KDE's HDR mode, if you choose it (experimental, off by default).

A progress bar shows the time left while it reads, writes and checks the firmware.
**Don't hold the power button until you see `Done`** (a shutdown or sleep from the menus waits for it). If the write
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

- `bridge firmware: DeckSight Fix v3.8 (build 0xce)`
- `link caps ... advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4`
- `max_brightness 520000` (65535 means native brightness isn't working)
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

- **If the screen stays dark after a reboot** (for example, power was lost during a write): from
  SSH or an external display, run `sudo python3 firmware/tools/decksight.py restore --recovery`
  (or `write --recovery FILE`). Tested for real on 2026-12-22. Last resort:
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
- Unit tests: `python3 firmware/tools/tests/run_all.py` runs them all in parallel (add a module or
  `module.Class` to run fewer). The EC-recovery test needs the r04 `.fd` in `bios/`.
