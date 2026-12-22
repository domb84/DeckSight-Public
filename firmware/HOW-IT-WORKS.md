# DeckSight bridge fix: how it works

What the bridge fix changes, how `decksight.py` writes it, and how to build
the same image yourself. Installing it: [README.md](README.md).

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
- The image, `firmware/decksight-fix-v3.8.bin`, is the stock Analogix firmware
  (v1.06.04, the copy your BIOS carries) plus about 9 KB of new code and data, a
  few redirects into it, a new version byte (`0xCE`) and CRC. The stock firmware
  isn't distributed here; see [Build it yourself](#build-it-yourself).
- What the new code does: puts the panel to sleep before the bridge's video
  output resets and wakes it once the new video is stable (display off, sleep
  in; sleep out, DeckSight's init with the panel's dimming off, video,
  brightness, display on); does the same itself after every power-up instead of
  the EC's stock start-up; turns the driver's brightness level (DPCD
  `0x320`) into the panel's brightness command; tells the driver the link can
  run at 5.4 Gbps; serves its own EDID (refresh rates, colours, brightness) and its
  name at DPCD `0x380`.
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
[DSC-INVESTIGATION.md](DSC-INVESTIGATION.md), and for brightness in
[BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md), and for power use in
[POWER-REFERENCE.md](POWER-REFERENCE.md). The full test log and the
research tools are kept in the `research-archive` git tag.

## Build it yourself

The image in this folder:

- name `DeckSight Fix v3.8`, version header `01 06 ce`, CRC `0x3eeb3a90`
- SHA-256 `5fbcab5ad624db373b8400623fb41ec1dfdf8f289d706b97236b6ae8a32aa0cf`
  (`install` checks it before writing anything)

`firmware/tools/bios/ocm_patch.py` makes the same bytes from your own stock
backup (`decksight.py backup` while the stock firmware is on the bridge); every
changed byte is listed by `--audit`:

```sh
python3 firmware/tools/bios/ocm_patch.py STOCK_BACKUP.bin decksight-fix-v3.8-rebuilt.bin \
    --version-build 0xCE --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --bridge-start --advertise-hbr2 --panel-probe --panel-reads \
    --no-panel-dimming --brightness-max 0x0B6B --brightness-min 0x0005 \
    --panel-writes --panel-diag \
    --brightness-raw --panel-tests --hbm1 --brightness-measured \
    --own-edid --edid-modes 60,85,75,72,50,48 \
    --edid-colour measured --edid-peak 520 --elvss-offset 8B \
    --hardening --wake-fixes --name "DeckSight Fix v3.8"
sha256sum decksight-fix-v3.8-rebuilt.bin firmware/decksight-fix-v3.8.bin
```

`decksight.py install --build` does the same build and check for you.

### What Fix v3.8 adds to Fix v3.7

- `--elvss-offset 8B`: every wake sends the panel a slightly lower ELVSS voltage (the fifth byte of
  `51`), so full white takes about 0.7 W less at the same light, or goes brighter for the same load;
- `--brightness-max 0x0B6B` and `--edid-peak 520`: the new top, still about 3% of light under where
  full white gives rolling bars (`0x0BC0` with `8B`);
- `--hardening`: fixes from a code review (2026-12-22): host lists can't make the bridge send an
  over-long packet or overwrite its own state, brightness 0 sends the lowest level, and the
  5.4 Gbps link caps are also written before the driver reads them;
- `--wake-fixes`: a screen-off right after video starts (or after the EC's own start-up) now puts an
  awake panel to sleep; a skipped sleep is retried while the screen is off; the backup wakes only
  wake the panel once video is stable.

It was tested as builds E40 to E42 (`0xCB`-`0xCD`); Fix v3.8 is E42 under another name. The power
and brightness measurements: [POWER-REFERENCE.md](POWER-REFERENCE.md).

### What Fix v3.7 added to Fix v3.6

- `--hbm1`: the panel's brighter HBM1 range (`53 E0` instead of `53 61`), with the top at
  `0x0A6A`, just under where a sudden white screen gives rolling bars;
- `--brightness-measured`: the light follows the backlight level evenly, using camera measurements;
- `--own-edid` and the `--edid-...` options: the bridge serves its own EDID, with the Game
  Mode script's exact refresh rates, the measured colours and the new peak.

It was tested as build E39 (`0xC9`), which has the same code under another name. The
measurements behind it: [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md).

### Older versions

- **Fix v3.7** (`decksight-fix-v3.7.bin`, build `0xCA`, SHA-256 `edfa7c50...`): top `0x0A6A`, EDID
  peak 488, no ELVSS offset, hardening or wake fixes. Same command as above without
  `--elvss-offset`, `--hardening` and `--wake-fixes`, with `--brightness-max 0x0A6A`,
  `--edid-peak 488`, its build and its name.
- **Fix v3.6** (`decksight-fix-v3.6.bin`, build `0xC4`, SHA-256 `3e089484...`): Fix v3.3 with top
  `0x09E8` and bottom `0x0005`, and every diagnostic built in, idle until a tool uses it: panel
  writes and their timing (`--panel-writes --panel-diag`), raw brightness levels
  (`--brightness-raw`) and the DSC and scaler tests (`--panel-tests`). Same command as above without
  `--hbm1`, `--brightness-measured` and the EDID options, with `--brightness-max 0x09E8`, its
  build and its name.
- **Fix v3.3** (`decksight-fix-v3.3.bin`, build `0xFC`, SHA-256 `bddff5b0...`): r04's brightness range.
- Fix v1 to v3.2 are in the `research-archive` git tag.

Either one goes on with `sudo python3 firmware/tools/decksight.py write FILE`.
