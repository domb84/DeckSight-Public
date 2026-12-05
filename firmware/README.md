# DeckSight bridge firmware

`decksight-fix-v3.bin` is **Fix v3**, the firmware for the display bridge
(ANX7580 OCM, 32 KB, flashed at bridge-flash offset 0x1000). See
[BRIDGE-FIX.md](../BRIDGE-FIX.md) for what it does and how much it has been
tested.

- Version header `01 06 eb`, CRC `0x7c2d64b5`
- SHA-256 `198f13183f2cdb9c84331cf9dc4c5f156d96a58a5c97d1687a2809b4b74d2a8f`

Install it with:

```
sudo python3 tools/decksight-bridge-flash.py install-v3
```

The tool checks the SHA-256 before it writes anything.

## Where it comes from

It is the stock bridge firmware v1.06.04 (by Analogix, shipped in the Steam
Deck LCD BIOS), patched by `tools/bios/ocm_patch.py`. You can build the same
bytes from your own stock backup:

```
python3 tools/bios/ocm_patch.py STOCK_BACKUP.bin decksight-fix-v3-rebuilt.bin \
    --version-build 0xEB --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --valve-only --advertise-hbr2
sha256sum decksight-fix-v3-rebuilt.bin firmware/decksight-fix-v3.bin
```

Replace `STOCK_BACKUP.bin` with the path of your backup from
`~/decksight-bridge/`. `install-v3 --build` does the same build and check
for you. `tools/test_bridge_flash.py` checks that the build matches this file.

Only for a Steam Deck LCD with the DeckSight OLED and the DeckSight r04 BIOS.
No warranty.
