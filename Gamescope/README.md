# DeckSight.lua

Newer versions of gamescope on the Steam Deck allow custom display scripts to be used and are automatically picked up.

## Usage
Create directory and move DeckSight.lua to `~/.config/gamescope/scripts/`

Current DeckSight.lua features:
- modesetting for incrimental framerate limits and colorimetry. 
- Provides Gamescope HDR support.

## Which script to use

- `DeckSight-90hz.lua` (40-90 Hz) is for the bridge fix ([firmware/README.md](../firmware/README.md));
  `decksight.py install` installs it as `~/.config/gamescope/scripts/DeckSight.lua`.
  Above 80 Hz it needs the fix's faster eDP link (2 x 5.4 Gbps), and it uses short
  blanking to keep 90 Hz under the bridge's pixel-clock limit of about 200 MHz.
- `DeckSight.lua` (40-80 Hz) is the original script, for the stock bridge
  firmware. DeckSight's `install.sh` installs this one, so running `install.sh`
  again on a Deck with the bridge fix sets Game Mode back to 40-80 Hz: copy
  `DeckSight-90hz.lua` over it afterwards (see firmware/README.md).

Gamescope reads the script when Game Mode starts, so restart Game Mode (or the
Deck) after changing it.
