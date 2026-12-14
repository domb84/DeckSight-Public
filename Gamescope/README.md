# DeckSight.lua

Newer versions of gamescope on the Steam Deck allow custom display scripts to be used and are automatically picked up.

## Usage
Create directory and move DeckSight.lua to `~/.config/gamescope/scripts/`

Current DeckSight.lua features:
- modesetting for incrimental framerate limits and colorimetry. 
- Provides Gamescope HDR support.

## Which script to use

DeckSight's `install.sh` asks which one to install (Gamescope Script), and always
installs it as `~/.config/gamescope/scripts/DeckSight.lua`, so only one script
registers the display.

- `DeckSight.lua` (40-80 Hz): the original script. Works with any bridge firmware,
  including stock. The installer's default.
- `DeckSight-85hz.lua` (40-85 Hz): needs the bridge fix, Fix v3 or later
  ([firmware/README.md](../firmware/README.md)), for its faster eDP link
  (2 x 5.4 Gbps). `decksight.py install` installs this one.
- `DeckSight-90hz.lua` (40-90 Hz): **not recommended, not offered by the installer.**
  Touch above about 89.6 Hz is only clean with Fix v3.5's panel oscillator trim, and
  that trim turns the screen green at low brightness, so Fix v3.5 is withdrawn
  (`firmware/TOUCH-TIMING-RESULTS.md`). Kept for reference.

Gamescope reads the script when Game Mode starts, so restart Game Mode (or the
Deck) after changing it.
