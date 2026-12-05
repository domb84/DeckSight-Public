# DeckSight.lua

Newer versions of gamescope on the Steam Deck allow custom display scripts to be used and are automatically picked up.

## Usage
Create directory and move DeckSight.lua to `~/.config/gamescope/scripts/`

Current DeckSight.lua features:
- modesetting for incrimental framerate limits and colorimetry. 
- Provides Gamescope HDR support.

## Which script to use

- `DeckSight.lua` (40-90 Hz) is for bridge **Fix v3** ([BRIDGE-FIX.md](../BRIDGE-FIX.md)).
  Above 80 Hz it needs Fix v3's faster eDP link (2 x 5.4 Gbps), and it uses short
  blanking to keep 90 Hz under the bridge's pixel-clock limit of about 200 MHz.
- `DeckSight-80hz.lua` (40-80 Hz) is the original script, for the stock bridge
  firmware or Fix v1/v2. To use it, copy it to
  `~/.config/gamescope/scripts/DeckSight.lua`.

Gamescope reads the script when Game Mode starts, so restart Game Mode (or the
Deck) after changing it.
