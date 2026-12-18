# DeckSight tests

Two ways to run them:

- **Game Mode menu** ("DeckSight Tests" in Steam): the tests that need no root.
- **Konsole in Desktop Mode** (`firmware/tools/decksight.py`): everything else.

Fix v3.6 runs every test. Results go to `~/decksight-suite/`. B (or Esc / Q)
stops any test and puts the screen and brightness back.

## Game Mode menu

Add it to Steam once (no sudo, Steam running), then start "DeckSight Tests" in
Game Mode:

```sh
python3 firmware/tools/decksight.py menu --add-to-steam
python3 firmware/tools/decksight.py menu --remove        # remove the copied tools again
```

Brightness shows two ways: the backlight level and Steam's slider ("45% in
Steam"). Steam squares its slider, so 50% in Steam is 25% backlight.

| Test | What it does |
| --- | --- |
| Sleep and wake ×20 | You sleep and wake with the power button and mark each wake good, colour cast or static. |
| Refresh rates 40–85 Hz | You change the rate in Steam's Performance menu; it reads the panel's real rate and you rate the picture. |
| Adaptive brightness | Follows the light sensor and brightness while you cover the sensor. Needs Adaptive Brightness on and Brightness at 100% in Steam. |
| Low-brightness bars | White and grey at low brightness. Look for faint horizontal bars. |
| HDR vs SDR | A moving HDR10 video and its SDR twin; A switches. HDR highlights should get brighter. Needs HDR on, Adaptive Brightness off and Brightness at 57% in Steam or less. |
| Brightness by hand | White screen; D-pad up/down steps the brightness. Check each step changes. |
| Battery power per level | Battery draw on white at five levels. Unplug the charger. |
| Touch log | Draws your touches and counts jumps and flickers while you slide a finger. |
| Last results | The menu's saved results, newest first. |

## Konsole tests

### Install check

**status**: shows the running firmware and checks brightness, the eDP link and the wake settings. Read-only.

```sh
sudo python3 firmware/tools/decksight.py status
```

### Release tests

**dimming**: checks the panel's own dimming is off: the brightness jumps between
low and full, and each jump should be instant, not a fade.

```sh
sudo python3 firmware/tools/decksight.py test dimming
```

**hdr-video**: the menu's HDR vs SDR test, in a KDE window. Needs Allow EDR on in Display Configuration.

```sh
python3 firmware/tools/decksight.py test hdr-video
```

**wake**: the Deck sleeps and wakes itself N times; you mark each wake.

```sh
sudo python3 firmware/tools/decksight.py test wake 20
```

**refresh**: switches through the 40–85 Hz Game Mode rates and checks the link and frame timing.

```sh
sudo python3 firmware/tools/decksight.py test refresh
sudo python3 firmware/tools/decksight.py test refresh --quick --rates 60 85
```

**adaptive**: logs in the background while you use adaptive brightness in Game Mode; the report reads the log.

```sh
sudo python3 firmware/tools/decksight.py test adaptive --minutes 10
sudo python3 firmware/tools/decksight.py test adaptive-report
```

### Picture tests

**picture**: you rate panel settings or frame timings by eye (A good / X bad), on ramps or plain white.

```sh
sudo python3 firmware/tools/decksight.py test picture --settings baseline wr-dc --brightness 10
sudo python3 firmware/tools/decksight.py test picture --white --brightness 20 --settings baseline --vtiming 3,14,19
```

### Brightness tests

**brightness-steps**: steps from the slider's bottom to the panel's maximum, for your eye or a light meter.

```sh
sudo python3 firmware/tools/decksight.py test brightness-steps --white
sudo python3 firmware/tools/decksight.py test brightness-steps --window 10
```

**brightness-power**: battery power on full white at each level. Unplug the charger.

```sh
sudo python3 firmware/tools/decksight.py test brightness-power --seconds 15
```

**brightness-search**: finds where the panel stops getting brighter (or dimmer,
with `--floor`). If the screen pulses, press X; if it stays steady, press A.

```sh
sudo python3 firmware/tools/decksight.py test brightness-search
sudo python3 firmware/tools/decksight.py test brightness-search --floor
```

**brightness-floor**: tests every raw panel level, one at a time, from 0x0040
down to 0x0000. You say whether each one is dimmer than the last, or has bars, flicker or a colour cast.

```sh
sudo python3 firmware/tools/decksight.py test brightness-floor
sudo python3 firmware/tools/decksight.py test brightness-floor --from 0x0100 --to 0x0040
```

### Touch tests

**touch-timing**: cycles screen timings while you drag a finger, and counts touch spikes for each.

```sh
sudo python3 firmware/tools/decksight.py test touch-timing
sudo python3 firmware/tools/decksight.py test touch-timing --touch-set linerate
```

**touch-diag**: logs the eDP link and panel registers while you switch to Game Mode and back.

```sh
sudo python3 firmware/tools/decksight.py test touch-diag
```

**touch-chip**: reads the touch chip's registers, or changes its noise mode or scan rate until the next sleep.

```sh
sudo python3 firmware/tools/decksight.py touch-chip read
sudo python3 firmware/tools/decksight.py touch-chip noise-mode on
```

### Panel tools

**panel-read**: the bridge reads the panel's registers at the next screen off/on, then `results` shows them.

```sh
sudo python3 firmware/tools/decksight.py panel-read request --preset ids
sudo python3 firmware/tools/decksight.py panel-read results
```

**panel-write**: extra panel register writes the bridge sends at every wake, until the next sleep.

```sh
sudo python3 firmware/tools/decksight.py panel-write presets
sudo python3 firmware/tools/decksight.py panel-write try osc-126
```

**panel-test**: the built-in DSC and 720p scaler tests. If the screen stays wrong, sleep and wake the Deck.

```sh
sudo python3 firmware/tools/decksight.py panel-test mode dsc
sudo python3 firmware/tools/decksight.py panel-test status
```
