# DeckSight bridge firmware

`decksight-fix-v3.3.bin` is **Fix v3.3**, the current firmware and the
reference build for the display bridge (ANX7580 OCM, 32 KB, flashed at
bridge-flash offset 0x1000): Fix v3.2 (Fix v3 plus a built-in panel reader,
and the bridge starts the panel itself after every power-up) with the panel's
dimming off, so brightness changes are instant, and its name
(`DeckSight Fix v3.3`) served at DPCD 0x380. See
[BRIDGE-FIX.md](../BRIDGE-FIX.md) for what it does and how much it has been
tested.

- Version header `01 06 fc`, CRC `0x16e9d080`
- SHA-256 `bddff5b083c2cf97ee5ca0a99b70e0b4494900f9ca4b5668cb0f2a71e8635bb8`

Kept as fallbacks (flash with `write firmware/<file>`):

- `decksight-fix-v3.2.bin` is **Fix v3.2** (`01 06 f9`, CRC `0x7d96b0e6`,
  SHA-256 `c3dc08888d1131b2cf4563fb6ecd9aa3313b64da9f1e8d3312c41a0201f93448`)

- `decksight-fix-v3.1.bin` is **Fix v3.1** (`01 06 f8`, CRC `0x40a71278`,
  SHA-256 `26ed338b3ea2eda93332d9f8b80e0f5ab2cde71c64d893d3782b132092918a6a`)
- `decksight-fix-v3.bin` is **Fix v3** (`01 06 eb`, CRC `0x7c2d64b5`,
  SHA-256 `198f13183f2cdb9c84331cf9dc4c5f156d96a58a5c97d1687a2809b4b74d2a8f`)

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
python3 tools/bios/ocm_patch.py STOCK_BACKUP.bin decksight-fix-v3.3-rebuilt.bin \
    --version-build 0xFC --panel-restart --fast-restart \
    --native-brightness --advertise-oled --follow-panel-enable \
    --bridge-start --advertise-hbr2 --panel-probe --panel-reads \
    --no-panel-dimming --name "DeckSight Fix v3.3"
sha256sum decksight-fix-v3.3-rebuilt.bin firmware/decksight-fix-v3.3.bin
```

Replace `STOCK_BACKUP.bin` with the path of your backup from
`~/decksight-bridge/`. `install-v3 --build` does the same build and check
for you. `tools/test_bridge_flash.py` checks that the build matches this file.

Only for a Steam Deck LCD with the DeckSight OLED and the DeckSight r04 BIOS.
No warranty.
