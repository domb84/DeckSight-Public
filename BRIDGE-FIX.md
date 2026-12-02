# DeckSight colour and brightness fix: Fix v2

Fix v2 is new firmware for the display bridge chip in your Steam Deck. It:

- **Fixes the green/colour cast and static** by restarting the OLED panel after
  each refresh-rate change, wake or boot. You'll see a short black blink.
- **Adds native brightness control.** The graphics driver sends brightness
  changes to the bridge, as on Valve's OLED Deck, so you no longer need
  `decksight-brightnessctrl`. Your brightness is sent before the screen turns
  back on after each blink.
- **Waits for the driver** to turn the panel on before restarting it.

It doesn't change the BIOS.

## How much testing it has had

All testing was on **one Deck**. This is a community fix with no warranty.

- **Fix v2 is new.** After it was flashed, the user reported that it fixed a
  black screen when switching from Game Mode to Desktop Mode (seen in a v2 test
  build). The system log shows one such switch, with no display errors. Its
  refresh-rate test stopped early: one change was OK and the next wasn't rated.
- **Earlier v2 test builds:** brightness stayed at 30% with no flashes in 10
  refresh-rate changes, and all 10 pictures were clean. In a later build, the
  driver switched to native brightness and Game Mode worked.
- **Fix v1 has had more testing:** all 40 refresh-rate changes ended with a clean
  picture, and the blink cleared a brief fault in two of them. Several
  sleep/wake cycles were fine. Without a fix, about 1 change in 20 stayed bad.
- **Not fully tested on v2:** repeated mode switches, sleep/wake, cold boots,
  the screen turning off when idle, and long-term use.

If you'd rather use the version with more testing, see
[Use Fix v1 instead](#use-fix-v1-instead).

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

## Flash Fix v2

> **Already using Fix v1 or another custom image?** Skip step 2. In step 3, set
> `BACKUP` to your original stock backup instead of using the `ls` line.

**1. Go to the repository, remove the old panel service and turn off the old
brightness service.**

```
cd ~/Dev/DeckSight-Public
sudo bash tools/install-panel-service.sh uninstall
sudo systemctl disable --now decksight-brightnessctrl
```

Fix v1 and v2 do the panel restart in the bridge, so `decksight-panel` isn't
needed. `uninstall` is safe even if it was never installed, and doesn't touch
the brightness service. It's also fine if the brightness service isn't
installed. From now on, the brightness slider won't work until Fix v2 is
running.

**Keep both services off while you use Fix v2.** The old brightness service
would also try to control the panel. **Installing DeckSight Brightness Control
again with `install.sh` turns that service back on**, so turn it off again
afterwards. Turn off `brightness-wrangler` too, if you use it.

**2. Back up your bridge firmware** (about 80 seconds).

```
sudo python3 tools/decksight-bridge-flash.py dump
```

It should say `version header 01 06 04` and `valid`. If not, **stop**. Copy the
backup from `~/decksight-bridge/` to another device and keep it safe.

**3. Build Fix v2 from your backup.**

```
BACKUP=$(ls -t ~/decksight-bridge/bridge-flash-01000-09000-2*.bin | head -1)
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v2.bin \
    --version-build 0xE3 --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable
```

The SHA-256 must be exactly:

```
0eadeed18b6580e17e10044a25d5e09e54909f96ae6c6e108c170c0505f51998
```

If it's different or you see an error, **stop and don't flash**. `is not the
stock v1.06.04 image` means you didn't use a supported stock backup.

**4. Flash it** (about 8 minutes, including another backup).

```
sudo python3 tools/decksight-bridge-flash.py write ~/decksight-bridge/decksight-fix-v2.bin
```

Type `FLASH` when asked. The screen may freeze or go dark. **Don't turn off the
Deck or let it sleep until you see `Done`.** If you see `WRITE FAILED`, **don't
reboot**. Run the same command again.

**5. Shut down fully.** A restart isn't enough.

```
sudo systemctl poweroff
```

Wait 10 seconds, then turn the Deck on.

## Check that it worked

```
cd ~/Dev/DeckSight-Public
sudo python3 tools/decksight-bridge-check.py
sudo python3 tools/decksight-brightness.py status
sudo python3 tools/decksight-bridge-flash.py fix-status
```

You should see:

- `0x01:0x99 = 0xe3`, and `f2` at the end of the ready bytes
- capabilities (`0x317`) is `13`
- **`max_brightness 496000`** (it was 65535). If it's still 65535, the driver
  isn't using native brightness. Go back to Fix v1 and turn the old brightness
  service on again.
- `switch` is `on`, and `restarts` is at least 1

Now check these:

1. The brightness slider works in Desktop Mode and Game Mode.
2. After a refresh-rate change, the picture is clean and the brightness stays
   the same.
3. The picture comes back when you switch between Game Mode and Desktop Mode,
   and after sleep.

## Use Fix v1 instead

Fix v1 fixes the colour fault but still needs the old brightness service. It
can also miss a panel restart if the video turns on, off and on again quickly.
That's the likely cause of the black screen in a v2 test build, but it hasn't
been seen with v1.

Follow the same steps, but in step 3 use this build command:

```
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v1.bin \
    --version-build 0xDE --panel-restart --fast-restart
```

Its SHA-256 must be:

```
c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc
```

In step 4, flash `decksight-fix-v1.bin`. **Before step 5**, set the brightness
service to start again:

```
sudo systemctl enable decksight-brightnessctrl
```

Then shut down fully and turn the Deck on. To check Fix v1, run:

```
cd ~/Dev/DeckSight-Public
sudo systemctl stop decksight-brightnessctrl
sudo python3 tools/decksight-bridge-check.py
sudo python3 tools/decksight-bridge-flash.py fix-status
sudo systemctl start decksight-brightnessctrl
```

`0x01:0x99` should be `0xde`, the ready bytes should end in `f2`, and `restarts`
should be at least 1.

## Going back

- **Back to the stock bridge firmware** (uses your newest stock backup from
  step 2):

  ```
  cd ~/Dev/DeckSight-Public
  sudo systemctl disable --now decksight-brightnessctrl
  sudo python3 tools/decksight-bridge-flash.py restore
  ```

  **Once it says `Done`**, set the old brightness service to start again (stock
  firmware and Fix v1 both need it), then shut down:

  ```
  sudo systemctl enable decksight-brightnessctrl
  sudo systemctl poweroff
  ```

  Then power on. Stock firmware doesn't fix the colour fault, so to use the old
  software fix again, install the panel service and set it to start at boot:
  `sudo bash tools/install-panel-service.sh install` then
  `sudo bash tools/install-panel-service.sh enable`.

- **Back to Fix v1:** follow [Use Fix v1 instead](#use-fix-v1-instead), using your
  original stock backup. Remember to turn the brightness service back on.

- **Switch the fix off until the next power-off**, e.g. to compare:
  `sudo python3 tools/decksight-bridge-flash.py fix-off` (`fix-on` turns it
  back on). On Fix v1, stop `decksight-brightnessctrl` first. On Fix v2, you can
  instead pause brightness changes with `sudo python3
  tools/decksight-brightness.py off` (`on` turns them back on). These two share
  one switch, so use only one at a time.

- **If a write fails part-way:** don't reboot. The old firmware keeps running
  from the bridge's memory until power-off, so run the same command again.

- **If the internal screen stays dark after a reboot** (for example, power was
  lost mid-write): use the external display or SSH and run

  ```
  cd ~/Dev/DeckSight-Public
  sudo systemctl disable --now decksight-brightnessctrl
  sudo python3 tools/decksight-bridge-flash.py restore --recovery
  ```

  **Once it says `Done`**, run:

  ```
  sudo systemctl enable decksight-brightnessctrl
  sudo systemctl poweroff
  ```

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
  and data (mostly the brightness table), four 3-byte redirects into it, a changed version byte and a new CRC.
  Every changed byte is listed by `--audit` when you build it. The new code:
  - notices each time the bridge reports "video stable" (refresh-rate change,
    wake, boot);
  - at boot/wake, waits until the EC has finished its own panel start-up;
  - then runs a shorter version of the panel restart that DeckSight's panel service used to run
    from Linux: display off, sleep in, re-send DeckSight's panel init, reset the
    bridge's DSI transmitter around the switch to video, and turn the display
    on once video is flowing. You see this as a short black blink (about
    0.3 seconds).
  - at start-up, lets the driver use the AMD brightness registers (DPCD
    `0x300`-`0x33F`) and tells it that this is an OLED with brightness control
  - turns the driver's brightness level into the panel's brightness command,
    within the old service's range (`0x280`-`0x900`), and sends it when the
    panel link is ready. In a restart, it goes out just before display-on.
  - won't start a panel restart while the driver has the panel turned off. If
    that happens around a restart, it waits for the next video signal.
  - The bridge reports version **1.6.E3** (stock is 1.6.04), and keeps a few
    status counters you can read with `fix-status`.

The stock firmware image isn't distributed here: you build the new image from
**a backup of your own bridge**, and the builder refuses unless the backup is
exactly the stock v1.06.04 image.

## Known limitations

- Fix v2 **corrects** the colour fault but doesn't prevent it, so you may
  briefly see wrong colours before the blink.
- In the emulator, the screen is black for about 0.28 seconds, and the restart
  finishes about 0.4 seconds after the bridge reports stable video. The whole
  switch can take longer. The driver adds its own OLED power delays (100-150 ms
  in mainline Linux), and their effect on the blink hasn't been measured.
- If the panel is turned back on but the bridge reports no new video for about
  1.1 seconds, it uses a backup restart. `fix-status` shows `panel switched
  back on, but no new video event was seen` if that was the latest restart.
- A video restart during the roughly 0.5-second cooldown is still ignored if
  the driver didn't turn the panel off. If the picture stays bad, change the
  refresh rate or put the Deck to sleep and wake it.
- Brightness levels are estimates because the panel's light output hasn't been
  measured. At boot and wake, the screen may briefly be brighter before your
  setting is applied.
- Native brightness doesn't stop the Game Mode pop-up from the Brightness Bar
  Decky plugin. The plugin shows it for every change, including automatic ones.
- A SteamOS update could change how the driver handles brightness. If the
  slider stops working, check `max_brightness` as above.

## More detail

- [BRIDGE-FIX-HISTORY.md](BRIDGE-FIX-HISTORY.md): how we got to Fix v1 and v2,
  including what didn't work.
- [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md): technical details and test log.
- [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md): how we traced the fault.
- Tools: `tools/decksight-bridge-flash.py` (backup, flash and restore),
  `tools/decksight-brightness.py` (brightness checks and recorder) and
  `tools/bios/ocm_patch.py` (image builder). Their tests are in
  `tools/test_bridge_flash.py`, `tools/test_brightness.py` and `tools/bios/test_ocm_*.py`.
