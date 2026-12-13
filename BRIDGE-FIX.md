# DeckSight colour, brightness and 90 Hz fix: Fix v3.3

Fix v3.3 is new firmware for the display bridge chip in your Steam Deck, plus an
updated Game Mode script. It:

- **Fixes the green/colour cast and static** by starting the OLED panel the way
  Valve's OLED Deck does. When the driver turns the panel off (before a
  refresh-rate change or sleep), the bridge puts the panel to sleep first. When
  the new video is stable, it wakes the panel with DeckSight's settings. Each
  change gets one clean start, with no extra blink.
- **Keeps native brightness control** from Fix v2. The graphics driver sends
  brightness changes to the bridge, as on Valve's OLED Deck, so
  **DeckSight Brightness Control is removed**.
- **Runs the link from the Deck's processor to the bridge twice as fast**
  (2 lanes x 5.4 Gbps instead of 2.7), so 80 Hz gets full 8-bit colour and
  there's room for 81-90 Hz.
- **Adds 81-90 Hz to Game Mode** with an updated `DeckSight.lua`.
- **New in v3.1: a built-in panel reader.** `tools/decksight-panel-read.py`
  can read the panel's documented status and ID registers without flashing a
  test build. It does nothing until you ask, and the reads happen while the
  panel is asleep, before it wakes.
- **New in v3.2: a clean picture after sleep.** After the Deck wakes from
  sleep, the bridge has been off, and the Deck's own start-up ran the panel
  the stock way, so the colour fault could come back (about 2 wakes in 4 on
  v3.1). Now the bridge drops that start-up and starts the panel itself, the
  same proven way it does for refresh-rate changes. The picture takes about
  0.3 s to come back after a wake. Refresh-rate changes are the same as in
  v3.1.
- **New in v3.3: instant brightness changes.** The panel's own dimming (a slow
  fade between levels) is turned off, so brightness, HDR highlights and
  Steam's adaptive brightness change at once instead of lagging behind the
  picture.
- **New in v3.3: the firmware has its name built in.** `sudo python3
  tools/decksight-brightness.py status` shows `bridge firmware: DeckSight Fix
  v3.3 (build 0xfc)` instead of only a hex code.

It doesn't change the BIOS.

## How much testing it has had

All testing was on **one Deck**. This is a community fix with no warranty.

- **Panel start-up (the `0xE9` design Fix v3 is built on):** 140 of 140
  refresh-rate changes had the right colours, with no double flash. Game Mode
  to Desktop Mode switches were all good. Without a fix, about 1 change in 20
  stayed bad, so 140 good changes in a row would happen by luck about 1 time
  in 1,100.
- **Fix v3 itself (`0xEB`):** the boot logo and Game Mode were normal, and the
  driver confirmed the faster link at every boot. 40 of 40 refresh changes at
  40-80 Hz were good, and then 40 of 40 at 40-90 Hz with the new script.
- **Fix v3.1 (`0xF8`):** 10 of 10 screen off/on cycles right after a read
  were good, and three read runs gave correct results. Its wake is exactly
  Fix v3's in the emulator. It hasn't had Fix v3's longer testing yet: if
  anything looks wrong, go back to Fix v3 (`firmware/decksight-fix-v3.bin`,
  same steps).
- **Fix v3.2 (`0xF9`):** 20 of 20 wakes from sleep had the right colours
  (v3.1 had the fault on about 2 wakes in 4, so 20 good in a row by luck is
  about 2 in 100). The bridge did the start-up on every wake. 10 of 10
  refresh changes at 40-90 Hz were good, and so were Game Mode to Desktop
  Mode switches. If anything looks wrong, go back to Fix v3.1
  (`firmware/decksight-fix-v3.1.bin`, same steps).
- **Fix v3.3 (`0xFC`, the reference build):** Fix v3.2 with the panel's
  dimming off and the name. The feature test
  (`tools/display/decksight-refresh-suite.py --feature-test`) passed: the
  panel reads back dimming off, brightness jumps were instant, the bridge
  followed every brightness change from the light-sensor test, and HDR
  highlights got brighter (KDE's EDR 2.07x). Steam's adaptive brightness
  followed the light in Game Mode (the bridge followed 200 of 208 changes).
  Then plenty of everyday use with no problems. If anything looks wrong, go
  back to Fix v3.2 (`firmware/decksight-fix-v3.2.bin`, same steps).
- **The faster link** ran for 10 minutes with video playing, with 0 errors.
- **90 Hz in Game Mode:** a frame-timing test (`tools/display/decksight-ball.py`)
  ran at a steady 90 Hz with no missed frames.
- **Not fully tested yet:** long play sessions at 90 Hz, the screen turning off when idle, long-term use and other Decks.

If you'd rather use an older version, see [Use an older version](#use-an-older-version).

**Only for:** a Steam Deck **LCD** with the **DeckSight OLED** and **DeckSight r04
BIOS**, running **SteamOS**. Don't use it on a stock Deck, an OLED Deck or with
another panel mod. Native brightness needs the AMD driver's OLED brightness
support. It's been tested on Valve's 7.2.7 kernel.

## Before you start

- Plug in the charger and allow about 20 minutes.
- Have a USB-C display or SSH access ready, in case the Deck's screen goes
  dark. Read [Going back](#going-back) first.
- In Desktop Mode, open Konsole. You need this repository and your `sudo`
  password. If the repository is somewhere else, change the path in step 1.

## Install Fix v3.3

**One command** (about 10 minutes):

```
cd ~/Dev/DeckSight-Public
sudo python3 tools/decksight-bridge-flash.py install-v3
```

It shows what it will do and asks you to type `FLASH`. Then it:

1. removes DeckSight Brightness Control, the old panel service
   (`decksight-panel`) and `brightness-wrangler`, if they're installed;
2. reads the bridge firmware and saves a copy in `~/decksight-bridge/` (on the
   stock firmware this is your stock backup: copy it to another device and
   keep it safe), then flashes `firmware/decksight-fix-v3.3.bin`. The image's
   SHA-256 is checked first. If the bridge already has Fix v3.3, it isn't
   written again;
3. installs the 40-90 Hz Game Mode script. Your current
   `~/.config/gamescope/scripts/DeckSight.lua` is kept as
   `DeckSight.lua.before-fix-v3`.

**Don't turn off the Deck or let it sleep until you see `Done`.** If the write
fails, **don't reboot**. Run the same command again. Then **shut down fully**
(`sudo systemctl poweroff`). A restart isn't enough. Wait 10 seconds and turn
the Deck on.

Options:

- `--no-backup` doesn't save the copy in step 2. The firmware is still read,
  to compare. Use it only if you already have a stock backup. It warns you if
  `~/decksight-bridge/` has none, because [Going back](#going-back) needs one.
- `--build` builds the image on your Deck from your stock backup instead of
  using the copy in the repository. It must give the same SHA-256, and the
  tool refuses to flash it if it doesn't.
- `--simulate` checks the image and runs the write on a simulated bridge. It
  changes nothing.

**Don't install DeckSight Brightness Control again.** It would also try to
control the panel. When you run DeckSight's `install.sh` again (for example, for
a BIOS update), **untick "DeckSight Brightness Control"**.

### Step by step instead

These are the same steps the command does. Fix v2 and v1 use them too.

> **Already using Fix v1, v2 or another custom image?** Skip step 2. In step 3,
> set `BACKUP` to your original stock backup instead of using the `ls` line.
> Or skip step 3 and flash `firmware/decksight-fix-v3.3.bin` in step 4.

**1. Go to the repository and remove the old services.**

```
cd ~/Dev/DeckSight-Public
sudo bash tools/install-panel-service.sh uninstall
sudo systemctl disable --now decksight-brightnessctrl
sudo rm -f /etc/systemd/system/decksight-brightnessctrl.service /var/local/bin/decksight-brightnessctrl
sudo systemctl daemon-reload
```

This removes the old panel service (`decksight-panel`) and DeckSight
Brightness Control. Fix v3 does both jobs in the bridge. Each line is safe even
if that service was never installed. If `disable` says the unit doesn't
exist, that's fine. From now on, the brightness slider won't work until Fix v3
is running.

**Don't install DeckSight Brightness Control again.** It would also try to
control the panel. When you run DeckSight's `install.sh` again (for example, for
a BIOS update), **untick "DeckSight Brightness Control"**. Turn off
`brightness-wrangler` too, if you use it.

**2. Back up your bridge firmware** (about 80 seconds).

```
sudo python3 tools/decksight-bridge-flash.py dump
```

It should say `version header 01 06 04` and `valid`. If not, **stop**. Copy the
backup from `~/decksight-bridge/` to another device and keep it safe.

**3. Build Fix v3.3 from your backup.**

```
BACKUP=$(ls -t ~/decksight-bridge/bridge-flash-01000-09000-2*.bin | head -1)
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v3.3.bin \
    --version-build 0xFC --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --bridge-start --advertise-hbr2 --panel-probe --panel-reads \
    --no-panel-dimming --name "DeckSight Fix v3.3"
```

The SHA-256 must be exactly:

```
bddff5b083c2cf97ee5ca0a99b70e0b4494900f9ca4b5668cb0f2a71e8635bb8
```

If it's different or you see an error, **stop and don't flash**. `is not the
stock v1.06.04 image` means you didn't use a supported stock backup.

`firmware/decksight-fix-v3.3.bin` in the repository is this same file.

**4. Flash it** (about 8 minutes, including another backup).

```
sudo python3 tools/decksight-bridge-flash.py write ~/decksight-bridge/decksight-fix-v3.3.bin
```

Type `FLASH` when asked. The screen may freeze or go dark. **Don't turn off the
Deck or let it sleep until you see `Done`.** If you see `WRITE FAILED`, **don't
reboot**. Run the same command again.

**5. Install the 40-90 Hz Game Mode script.** This keeps a copy of your current
script first.

```
mkdir -p ~/.config/gamescope/scripts
cp -n ~/.config/gamescope/scripts/DeckSight.lua ~/.config/gamescope/scripts/DeckSight.lua.before-fix-v3
cp Gamescope/DeckSight.lua ~/.config/gamescope/scripts/DeckSight.lua
```

DeckSight's `install.sh` installs this same script if you tick "Gamescope
Script".

**6. Shut down fully.** A restart isn't enough.

```
sudo systemctl poweroff
```

Wait 10 seconds, then turn the Deck on.

## Check that it worked

```
cd ~/Dev/DeckSight-Public
sudo python3 tools/decksight-bridge-check.py
sudo python3 tools/decksight-brightness.py status
```

You should see:

- `bridge firmware: DeckSight Fix v3.3 (build 0xfc)` at the top of `status`
- `0x01:0x99 = 0xfc` (`0xf9` on Fix v3.2, `0xf8` on Fix v3.1, `0xeb` on Fix v3), and `f2` at the end of the ready bytes
- capabilities (`0x317`) is `13`
- **`max_brightness 496000`** (it was 65535). If it's still 65535, the driver
  isn't using native brightness. See [Going back](#going-back).
- the `link caps` line says `advertised 2 lanes x 5.4 Gbps; in use 2 x 5.4;
  put back 2 times`
- the `wake test` line says `bridge start-ups 1` and `release 0x15 (FIFOs
  empty: the EC's packets were dropped)`

Now check these:

1. The brightness slider works in Desktop Mode and Game Mode.
2. In Game Mode, the refresh-rate slider (Quick Access menu, Performance)
   goes up to 90. After each change the picture is clean and the brightness
   stays the same.
3. The picture comes back when you switch between Game Mode and Desktop Mode,
   and after sleep.

**Optional feature test** (Desktop Mode, about 3 minutes; it takes over the
screen and shows its buttons): `sudo python3
tools/display/decksight-refresh-suite.py --feature-test` checks the dimming,
the light sensor and brightness, and SDR against HDR.

**Steam's adaptive brightness** works with Fix v3.3. If it's switched on but
the brightness never follows the room, turn it off and back on in Steam's
Settings > Display and move the brightness slider once.

**Optional 90 Hz test:** in Desktop Mode, open Steam, choose Games > Add a
Non-Steam Game to My Library > Browse, and pick
`tools/display/decksight-ball.py` (set the file type to all files). Start it in
Game Mode and set the refresh rate to 90. The large top number should say 90 and
the lower number should stay at 0, both in green. B or Start quits. A log is
saved in `~/decksight-dsc/`.

## Use an older version

**Fix v3.2** (`0xF9`) is v3.3 with the panel's slow dimming left on and no
name. Flash `firmware/decksight-fix-v3.2.bin` in step 4 (SHA-256
`c3dc08888d1131b2cf4563fb6ecd9aa3313b64da9f1e8d3312c41a0201f93448`; build it
with step 3's command without `--no-panel-dimming --name ...` and with
`--version-build 0xF9`).

**Fix v3.1** (`0xF8`) is v3.2 without the bridge's own start-up after a
power-up, so the colour fault can come back after sleep. Flash
`firmware/decksight-fix-v3.1.bin` in step 4 (SHA-256
`26ed338b3ea2eda93332d9f8b80e0f5ab2cde71c64d893d3782b132092918a6a`; build it
with step 3's command with `--valve-only` instead of `--bridge-start`,
without `--no-panel-dimming --name ...`, and with `--version-build 0xF8`).

**Fix v3** (`0xEB`) is v3.1 without the panel reader. Flash
`firmware/decksight-fix-v3.bin` in step 4 (SHA-256
`198f13183f2cdb9c84331cf9dc4c5f156d96a58a5c97d1687a2809b4b74d2a8f`; build it
with step 3's command with `--valve-only` instead of `--bridge-start`,
without `--panel-probe --panel-reads --no-panel-dimming --name ...`, and with
`--version-build 0xEB`).
Everything else is the same.

**Fix v2** has native brightness too, but it corrects the colour fault with a
second start (a short black blink) instead of starting the panel once. It uses
the slower link and stops at 80 Hz. **Fix v1** also needs DeckSight Brightness
Control.

Follow the same steps, but in step 3 use one of these build commands:

```
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v2.bin \
    --version-build 0xE3 --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable
```

SHA-256 `0eadeed18b6580e17e10044a25d5e09e54909f96ae6c6e108c170c0505f51998`.

```
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v1.bin \
    --version-build 0xDE --panel-restart --fast-restart
```

SHA-256 `c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc`.

In step 4, flash that file. In step 5, use the 40-80 Hz script instead:

```
cp Gamescope/DeckSight-80hz.lua ~/.config/gamescope/scripts/DeckSight.lua
```

For **Fix v1**, also put DeckSight Brightness Control back before step 6 (see
[Going back](#going-back)). On Fix v1 the ready bytes end in `f2` and
`0x01:0x99` is `0xde`. On Fix v2 it is `0xe3`, and you check
`max_brightness 496000` as above.

## Going back

- **Putting DeckSight Brightness Control back** (the stock firmware and Fix v1
  both need it):

  ```
  cd ~/Dev/DeckSight-Public
  sudo install -m 755 -T decksight-brightnessctrl/decksight-brightnessctrl /var/local/bin/decksight-brightnessctrl
  sudo install -m 644 -T decksight-brightnessctrl/decksight-brightnessctrl.service /etc/systemd/system/decksight-brightnessctrl.service
  sudo systemctl daemon-reload
  sudo systemctl enable decksight-brightnessctrl
  ```

  DeckSight's `install.sh` does the same if you tick "DeckSight Brightness
  Control". `enable` without `--now` starts it at the next boot, after the new
  firmware is running.

- **Back to the stock bridge firmware** (uses your newest stock backup from
  step 2):

  ```
  cd ~/Dev/DeckSight-Public
  sudo python3 tools/decksight-bridge-flash.py restore
  cp Gamescope/DeckSight-80hz.lua ~/.config/gamescope/scripts/DeckSight.lua
  ```

  **Once it says `Done`**, put DeckSight Brightness Control back (above), then
  shut down with `sudo systemctl poweroff` and power on. Stock firmware doesn't
  fix the colour fault, so to use the old software fix again, install the panel
  service and set it to start at boot: `sudo bash
  tools/install-panel-service.sh install` then `sudo bash
  tools/install-panel-service.sh enable`.

- **Back to an older version:** follow [Use an older version](#use-an-older-version),
  using your original stock backup.

- **Switch the fix off until the next power-off**, e.g. to compare:
  `sudo python3 tools/decksight-bridge-flash.py fix-off` (`fix-on` turns it
  back on). You can instead pause brightness changes with `sudo python3
  tools/decksight-brightness.py off` (`on` turns them back on). These two share
  one switch, so use only one at a time.

- **If a write fails part-way:** don't reboot. The old firmware keeps running
  from the bridge's memory until power-off, so run the same command again.

- **If the internal screen stays dark after a reboot** (for example, power was
  lost mid-write): use the external display or SSH and run

  ```
  cd ~/Dev/DeckSight-Public
  sudo python3 tools/decksight-bridge-flash.py restore --recovery
  ```

  **Once it says `Done`**, put DeckSight Brightness Control back (above) and
  shut down with `sudo systemctl poweroff`.

  As a last resort, `sudo python3 tools/decksight-bridge-flash.py
  bios-restore-request` followed by a reboot asks the BIOS to re-flash the
  stock bridge firmware itself (this only works while the bridge isn't
  starting).

## What gets flashed, hardware-wise

```
 AMD APU ──eDP (2 lanes)──▶ Analogix ANX75xx bridge ──MIPI DSI──▶ DeckSight OLED panel
 (Steam Deck main board)    (Steam Deck main board)               (Chipone ICNA35xx driver)
                                 │      ▲
                    own SPI flash│      │ I2C
                                 ▼      │
                         32 KB firmware  EC (ITE IT5570): powers the bridge,
                         for its 8051    sends DeckSight's panel settings and
                         microcontroller start-up commands at boot/wake
```

- The Steam Deck LCD already has this **eDP-to-MIPI bridge** on its main board;
  the DeckSight panel plugs in after it. The bridge has a small built-in
  **8051 microcontroller** ("OCM") that runs its own **32 KB firmware**, kept in
  the bridge's own SPI flash. At power-up the bridge loads it into its own
  memory and runs it. (The image carries a CRC, which the bridge's boot ROM
  appears to check; the tools always write a correct one.)
- **Only that firmware is rewritten**: bridge flash offsets `0x1000–0x8FFF`. The
  tool talks to the bridge through the EC's bridge mailbox (the same path the
  DeckSight brightness control uses), erases those 32 KB, writes the new image
  and reads every chunk back.
- **Not touched:** the Steam Deck BIOS, the EC firmware, the panel, and the
  first 4 KB of the bridge's flash (empty on the Deck we checked).
- **What the new firmware is:** the bridge's stock Analogix firmware
  (v1.06.04, the same image your BIOS carries), plus about 3 KB of new code
  and data (mostly the brightness table), a few 3-byte redirects into it, a
  changed version byte and a new CRC. Every changed byte is listed by
  `--audit` when you build it. The new code:
  - when the driver turns the panel off (before a refresh-rate change or
    sleep): display off, then sleep in, as Linux and Valve's OLED Deck do;
  - when video starts again, resets the bridge's DSI output gently (power bit
    only), as Valve's OLED Deck firmware does;
  - when the video is stable: sleep out, DeckSight's panel init, video,
    brightness, display on;
  - if the panel is still asleep 0.5 seconds after the driver turned it on,
    wakes it again;
  - at boot, wake from suspend and Game Mode/Desktop Mode switches the bridge
    loses power. At the first video start after that, it drops the EC's stock
    panel start-up and starts the panel itself, the same way (since v3.2);
  - lets the driver use the AMD brightness registers (DPCD `0x300`-`0x33F`),
    tells it that this is an OLED with brightness control, and turns the
    driver's level into the panel's brightness command within the old
    service's range (`0x280`-`0x900`);
  - tells the driver the link can run at 2 lanes x 5.4 Gbps. The EC writes
    2.7 Gbps at each bridge power-up, and the bridge puts 5.4 back within
    about a millisecond, before the driver reads it;
  - turns off the panel's own dimming (the `53` command sends `61` instead
    of `69`), so brightness changes are instant;
  - serves its name, `DeckSight Fix v3.3`, at DPCD `0x380`;
  - reports version **1.6.FC** (stock is 1.6.04), and keeps status counters
    you can read with `tools/decksight-brightness.py status`.

The stock firmware image isn't distributed here: you build the new image from
**a backup of your own bridge**, and the builder refuses unless the backup is
exactly the stock v1.06.04 image.

## Known limitations

- 90 Hz is about the limit at 1080 x 1920. The bridge handles about 200 million
  pixels a second, and 90 Hz with the script's short blanking uses 199.6
  million. Higher rates would need bridge changes that haven't been made.
- The bridge starts the panel once and doesn't repair a bad start with a
  second one (Fix v2 did). No bad start has been seen since v3.2; if one ever
  shows, a refresh-rate change or sleep and wake clears it.
- Brightness levels are estimates because the panel's light output hasn't been
  measured. At boot and wake, the screen may briefly be brighter before your
  setting is applied.
- Native brightness doesn't stop the Game Mode pop-up from the Brightness Bar
  Decky plugin. The plugin shows it for every change, including automatic ones.
- A SteamOS update could change how the driver handles brightness. If the
  slider stops working, check `max_brightness` as above.

## More detail

- [BRIDGE-FIX-HISTORY.md](BRIDGE-FIX-HISTORY.md): how we got to Fix v1, v2 and
  v3, including what didn't work.
- [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md): technical details and test log.
- [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md): how we traced the fault.
- Tools: `tools/decksight-bridge-flash.py` (backup, flash and restore),
  `tools/decksight-brightness.py` (brightness and status checks),
  `tools/decksight-link-check.py` (eDP and DSI link report),
  `tools/display/decksight-ball.py` (Game Mode frame-timing test) and
  `tools/bios/ocm_patch.py` (image builder). Their tests are in
  `tools/test_bridge_flash.py`, `tools/test_brightness.py`,
  `tools/test_link_check.py` and `tools/bios/test_ocm_*.py`.
