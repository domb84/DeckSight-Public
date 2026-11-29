# DeckSight colour fix: Fix v1

Fix v1 is new firmware for the display bridge chip in your Steam Deck. It fixes
the DeckSight green/colour cast and static by restarting the OLED panel after
each refresh-rate change, wake or boot. You'll see a short black blink. It
doesn't change the BIOS or need a background service.

**Test results (one Deck):** all 40 refresh-rate switches ended with a clean
picture. Two showed the fault briefly before the blink cleared it. Several
sleep/wake cycles were fine too. Without a fix, about 1 switch in 20 stayed
bad. Long-term use hasn't been tested. This is a community fix with no warranty.

**Only for:** a Steam Deck **LCD** with the **DeckSight OLED** and **DeckSight r04
BIOS**. Don't use it on a stock Deck, an OLED Deck or with another panel mod.

## Before you start

- Plug in the charger and allow about 20 minutes.
- Have a USB-C display or SSH access ready, in case the Deck's screen goes
  dark. Read [Going back](#going-back) first.
- In Desktop Mode, open Konsole. You need this repository and your `sudo`
  password. If the repository is somewhere else, change the path in step 1.

## Flash Fix v1

> **Already on fix3 or another custom image?** Skip step 2. In step 3, set
> `BACKUP` to your original stock backup instead of using the `ls` line.

**1. Go to the repository and stop the DeckSight services.**

```
cd ~/Dev/DeckSight-Public
sudo bash tools/install-panel-service.sh disable
sudo systemctl stop decksight-brightnessctrl
```

If the second line says `not installed; run install first`, that's fine. **Don't
install it.**

**2. Back up your bridge firmware** (about 80 seconds).

```
sudo python3 tools/decksight-bridge-flash.py dump
```

It should say `version header 01 06 04` and `valid`. If not, **stop**. Copy the
backup from `~/decksight-bridge/` to another device and keep it safe.

**3. Build Fix v1 from your backup.**

```
BACKUP=$(ls -t ~/decksight-bridge/bridge-flash-01000-09000-2*.bin | head -1)
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-fix-v1.bin \
    --version-build 0xDE --panel-restart --fast-restart
```

The SHA-256 must be exactly:

```
c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc
```

If it's different or you see an error, **stop and don't flash**. `is not the
stock v1.06.04 image` means you didn't use a supported stock backup.

**4. Flash it** (about 8 minutes, including another backup).

```
sudo python3 tools/decksight-bridge-flash.py write ~/decksight-bridge/decksight-fix-v1.bin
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
sudo systemctl stop decksight-brightnessctrl
sudo python3 tools/decksight-bridge-check.py
sudo python3 tools/decksight-bridge-flash.py fix-status
sudo systemctl start decksight-brightnessctrl
```

You should see:

- `0x01:0x99 = 0xde`
- `f2` at the end of the ready bytes
- `switch` is `on`, and `restarts` is at least 1

Now change the refresh rate. After a short blink, the picture should be clean.
Keep the old panel service disabled. You can remove it with
`sudo bash tools/install-panel-service.sh uninstall`.

## Going back

- **Back to the stock bridge firmware** (uses your newest stock backup from
  step 2):

  ```
  sudo systemctl stop decksight-brightnessctrl
  sudo python3 tools/decksight-bridge-flash.py restore
  sudo systemctl poweroff
  ```

  Then power on. To use the old panel service again:
  `sudo bash tools/install-panel-service.sh enable`.

- **Switch the fix off until the next power-off**, e.g. to compare:
  `sudo python3 tools/decksight-bridge-flash.py fix-off` (`fix-on` turns it
  back on). Stop `decksight-brightnessctrl` first, as above.

- **If a write fails part-way:** don't reboot. The old firmware keeps running
  from the bridge's memory until power-off, so run the same command again.

- **If the internal screen stays dark after a reboot** (for example, power was
  lost mid-write): use the external display or SSH and run

  ```
  sudo python3 tools/decksight-bridge-flash.py restore --recovery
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
  (v1.06.04, the same image your BIOS carries), plus about 620 bytes of new
  code, three 3-byte redirects into it, a changed version byte and a new CRC.
  Every changed byte is listed by `--audit` when you build it. The new code:
  - notices each time the bridge reports "video stable" (refresh-rate change,
    wake, boot);
  - at boot/wake, waits until the EC has finished its own panel start-up;
  - then runs a shorter version of the panel restart that DeckSight's panel service used to run
    from Linux: display off, sleep in, re-send DeckSight's panel init, reset the
    bridge's DSI transmitter around the switch to video, and turn the display
    on once video is flowing. You see this as a short black blink (about
    0.3 seconds).
  - The bridge reports version **1.6.DE** (stock is 1.6.04), and keeps a few
    status counters you can read with `fix-status`.

The stock firmware image isn't distributed here: you build the new image from
**a backup of your own bridge**, and the builder refuses unless the backup is
exactly the stock v1.06.04 image.

## Known limitations

- Fix v1 **corrects** the fault but doesn't prevent it, so you may briefly see
  wrong colours before the blink.
- In the emulator, the screen is black for about 0.28 seconds, and the restart
  finishes about 0.4 seconds after the bridge reports stable video. The whole
  switch can take longer.
- The fix ignores another video restart during its own restart or the roughly
  0.5 seconds afterwards. If the picture stays bad, change the refresh rate again.
- After a blink, the panel may use its default brightness. Moving the
  brightness slider restores your setting.
- Moving the slider during a refresh-rate change could rarely interfere with
  the restart.
- It has been tested on one Deck. Long-term use and repeated cold boots haven't
  been tested.

## More detail

- [BRIDGE-FIX-HISTORY.md](BRIDGE-FIX-HISTORY.md): how we got to Fix v1,
  including what didn't work.
- [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md): technical details and test log.
- [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md): how we traced the fault.
- Tools: `tools/decksight-bridge-flash.py` (backup, flash and restore) and
  `tools/bios/ocm_patch.py` (image builder). Their tests are in
  `tools/test_bridge_flash.py` and `tools/bios/test_ocm_*.py`.
