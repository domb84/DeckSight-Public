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
  (2 x 5.4 Gbps); Fix v3.7 is the current one. `decksight.py install` installs
  this script. It also uses the panel's own 1956-line frame, which removes the
  faint bars on white screens at low brightness.

There is no 90 Hz script any more (`DeckSight-90hz.lua` was removed on
2026-12-17). At 90 Hz the touchscreen is unreliable, and that can't be fixed
from the display side: the panel draws its lines at about 176 kHz at 90 Hz,
which lands in the touch controller's sensing band. The only firmware that
cleaned it up (Fix v3.5, a panel oscillator trim) turned the screen green at
low brightness, so it was withdrawn too. Details:
[firmware/TOUCH-TIMING-RESULTS.md](../firmware/TOUCH-TIMING-RESULTS.md).

Gamescope reads the script when Game Mode starts, so restart Game Mode (or the
Deck) after changing it.
