# Fixing the DeckSight colour shift with new bridge firmware

This puts a fix for the DeckSight green/colour cast (and the occasional
static) into the firmware of the display bridge chip inside your Steam Deck.
After a refresh-rate change, wake or boot, the bridge re-initialises the OLED
panel itself, the way Valve's OLED Steam Deck does. No background service is
needed afterwards, and the BIOS is not touched.

**Status:** tested on one Deck. 40 out of 40 refresh-rate switches ended with a
clean picture (3 of them showed the fault for a moment before it cleared);
sleep/wake was fine. Without it, about 1 switch in 20 stayed bad. Treat it as
a community fix with no warranty: read "Going back" before you start.

## Who it is for

- A **Steam Deck LCD with the DeckSight OLED panel**, running the **DeckSight
  r04 BIOS**. (The fix replays r04's own panel start-up commands, so it is not
  for a stock Deck or other panel mods.)
- SteamOS in Desktop Mode, a terminal (Konsole), and your `sudo` password.
- This repository on the Deck (the examples use `~/Dev/DeckSight-Public`).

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
  - then runs the panel restart that DeckSight's panel service used to run
    from Linux: display off, sleep in, re-send DeckSight's panel init, reset the
    bridge's DSI transmitter around the switch to video, and turn the display
    on once video is flowing. You see this as a short black blink (about half
    a second).
  - The bridge reports version **1.6.D9** (stock is 1.6.04), and keeps a few
    status counters you can read with `fix-status`.

The stock firmware image isn't distributed here: you build the new image from
**a backup of your own bridge**, and the builder refuses unless the backup is
exactly the stock v1.06.04 image.

## Before you start

- **Plug in the charger.** Flashing takes about 7 minutes and must not be
  interrupted by sleep, shutdown or a flat battery (the tool blocks sleep and
  shutdown while it writes).
- **Have a way in without the internal screen**, in case you need to undo
  it: an external display on USB-C, or SSH from another computer.
- Allow about 20 minutes.

## Steps

Run everything from the repository folder:

```
cd ~/Dev/DeckSight-Public
```

**1. Turn off the old DeckSight panel service** (if you installed it; it would
restart the panel a second time). If it prints `not installed; run install
first`, you never had it: that's fine, **don't** install it, just go to step 2.

```
sudo bash tools/install-panel-service.sh disable
```

**2. Stop the brightness service** (it shares the EC mailbox with the tool):

```
sudo systemctl stop decksight-brightnessctrl
```

**3. Back up your bridge firmware** (read-only, about 80 seconds):

```
sudo python3 tools/decksight-bridge-flash.py dump
```

It should end with `version header 01 06 04` and `valid`. The backup is saved
in `~/decksight-bridge/`. **Copy it somewhere off the Deck too.** It is your
way back to stock.

**4. Build the fixed firmware from your backup** (no sudo needed):

```
BACKUP=$(ls -t ~/decksight-bridge/bridge-flash-01000-09000-2*.bin | head -1)
python3 tools/bios/ocm_patch.py "$BACKUP" ~/decksight-bridge/decksight-bridge-fix3.bin \
    --version-build 0xD9 --panel-restart --audit
```

The `SHA-256` line it prints should be
`fc2896e35b158d2612f7420c30c37f4e4366cdd777371c8f16190ac70e1a771f`.
If it says the base "is not the stock v1.06.04 image", **stop**: your bridge
has different firmware and this fix hasn't been checked against it.

**5. Flash it:**

```
sudo python3 tools/decksight-bridge-flash.py write ~/decksight-bridge/decksight-bridge-fix3.bin
```

It takes another backup (about 80 seconds), shows a summary and asks you to
type `FLASH`. Then it erases, writes and verifies (about 6 minutes). The internal screen may
freeze or go dark while it works; that's expected. Don't press the power
button until it prints **Done**.

**6. Shut down completely, then power on** (the bridge loads its firmware at
power-up):

```
sudo systemctl poweroff
```

Wait about 10 seconds and switch the Deck on. Expect a short blink soon
after the panel lights up: that is the bridge's first restart.

## Check that it worked

```
cd ~/Dev/DeckSight-Public
sudo systemctl stop decksight-brightnessctrl
sudo python3 tools/decksight-bridge-check.py
sudo python3 tools/decksight-bridge-flash.py fix-status
sudo systemctl start decksight-brightnessctrl
```

- `bridge-check`: `0x01:0x99 = 0xd9` and `f2` in the ready bytes.
- `fix-status`: `restarts` at least 1. It goes up by one after each refresh-rate
  change, wake or boot.

Leave the old panel service disabled; you can remove it later with
`sudo bash tools/install-panel-service.sh uninstall`.

## Going back

- **Back to the stock bridge firmware** (uses your newest stock backup from
  step 3):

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

## Known limitations

- The fix **corrects** a bad start rather than preventing it: now and then you
  may see the colour cast for a fraction of a second before the blink clears
  it.
- After a blink the panel briefly uses the brightness from the init commands;
  touching the brightness slider puts yours back.
- Moving the brightness slider at the exact moment of a refresh-rate change
  could, rarely, collide with the restart (same as with the old panel
  service).
- Tested on one Deck. Game Mode over long periods hasn't been tested yet.

## More detail

- [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md): how the bridge, its flash and the
  EC work, the flashing protocol, the patch, and the hardware test log.
- [FIRMWARE-FIX.md](FIRMWARE-FIX.md) and
  [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md): how the fault was traced.
- Source: `tools/decksight-bridge-flash.py` (backup/flash/restore),
  `tools/bios/ocm_patch.py` (image builder), `tools/bios/asm8051.py`
  (assembler), with tests in `tools/test_bridge_flash.py` and
  `tools/bios/test_ocm_patch.py`.
