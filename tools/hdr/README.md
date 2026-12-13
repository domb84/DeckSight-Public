# Desktop Mode HDR tools (parked)

This work is **parked**. Desktop Mode HDR video can use EDR now, but these tools
are still experimental. Valve's OLED EDIDs list only gamma, with no PQ or
BT.2020 support, so with KDE 6.7.3 that Deck should also use EDR in Desktop
Mode (not checked on a real one). The full record is in
[../../BRIDGE-FIRMWARE.md](../../BRIDGE-FIRMWARE.md).

## What works (one Deck, Fix v2)

- **EDR starts for PQ video from `ffplay`:** at 40% brightness, KDE raised the
  screen's brightness value from 198,401 to 496,000, then lowered it after the
  video. By eye, 203 nits roughly matched white and brighter patches were
  brighter than white.
- **Brave didn't start EDR** in our first test, which used clips that didn't
  state their peak brightness. The clips now state their peak, but Brave hasn't
  been tested with them. Floorp showed the PQ test clips without converting
  them.
- **Panel data:** the colorimeter readings in `ICC/DeckSight.icc` give a
  picture gamma of about 2.36, not 2.2. Light output at each brightness setting
  hasn't been measured, so Fix v2 keeps its straight-line brightness table.
  `ocm_patch.py --brightness-gamma` is an untested experiment, and in our tests
  2.2 looked too strong.

## The tools

| File | What it does |
|---|---|
| `edr_check.py` | Plays a PQ clip with `ffplay`, records the screen's brightness value and restores your brightness settings. No `sudo` |
| `make_test_media.py` | Makes the test page and clips in `~/Downloads/decksight-hdr-test` (needs `ffmpeg`) |
| `hdr_test.py` | **Experiment.** Turns on KDE's HDR mode with a gamma 2.2 profile (`prepare`, `status`, `try`, `stop`, `undo`). It makes KWin treat every screen as HDR-capable, which **switches off EDR** until `undo` and a restart. Not tested on the Deck |
| `make_profile.py` | Makes the ICC profile `hdr_test.py` uses (EDID primaries, 496 nits and gamma 2.2: none of these are measured) |
| `test_hdr.py` | Offline tests: `python3 tools/hdr/test_hdr.py` |

The profile and clip code use only the Python standard library. The clip test
and `make_test_media.py` need `ffmpeg`, and the lcms2 test needs `liblcms2`.
