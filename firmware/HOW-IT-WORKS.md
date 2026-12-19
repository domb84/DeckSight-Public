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
[DSC-INVESTIGATION.md](DSC-INVESTIGATION.md), and for brightness in
[BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md). The full test log and the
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

### Test build E39 (brighter)

E39 is a test build, not a release: `install` still writes Fix v3.6, and there is no
E39 image in this folder. It goes to about 484 nits (Fix v3.6: about 419). It adds:

- `--hbm1`: the panel's brighter HBM1 range (`53 E0` instead of `53 61`), with the top at
  `0x0A6A`, just under where a sudden white screen gives rolling bars;
- `--brightness-measured`: the light follows the slider evenly, using camera measurements;
- `--own-edid` and the `--edid-...` options: the bridge serves its own EDID, with the Game
  Mode script's exact refresh rates, the measured colours and the new peak.

The measurements behind it: [BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md).

```sh
python3 firmware/tools/bios/ocm_patch.py STOCK_BACKUP.bin decksight-e39.bin \
    --version-build 0xC9 --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --bridge-start --advertise-hbr2 --panel-probe --panel-reads \
    --no-panel-dimming --brightness-max 0x0A6A --brightness-min 0x0005 \
    --panel-writes --panel-diag \
    --brightness-raw --panel-tests --hbm1 --brightness-measured \
    --own-edid --edid-name "DeckSight E39" --edid-modes 60,85,75,72,50,48 \
    --edid-colour measured --edid-peak 488 --name "DeckSight E39 brightness"
sha256sum decksight-e39.bin
sudo python3 firmware/tools/decksight.py write decksight-e39.bin
```

The SHA-256 must be `60dbd98b1fc31aaff16270a656eebf20181767c829b6e58f80d8703339d07229`.
Then shut down fully. To go back, run `decksight.py install`.
