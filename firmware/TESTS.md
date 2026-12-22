# DeckSight tests

Two ways to run them:

- **Game Mode menu** ("DeckSight Tests" in Steam): the tests that need no root.
- **Konsole in Desktop Mode** (`firmware/tools/decksight.py`): everything else.

Fix v3.7 and v3.8 run every test. Fix v3.6 runs all but `auto-limit-check`, `bounce`, `elvss` and `auto-limit`. Results go to `~/decksight-suite/`. B (or Esc / Q)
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
| Measure brightness | A white square at 10 levels plus full white, photographed in RAW next to a Pixel Tablet (14 photos). Then run `light-meter` on the photos (below). |
| Touch log | Draws your touches and counts jumps and flickers while you slide a finger. |
| Last results | The menu's saved results, newest first. |

**light-meter**: reads the Measure brightness photos (DNG, in the order taken) and
gives the real nits at each level, the peak and the curve. Each photo is measured
as the Deck's square against the tablet beside it, so the iPhone's own exposure
and RAW processing cancel out: plain photos, no settings. Set 1 has the tablet's
slider all the way up (500 nits; `--reference-nits` to change), set 2 all the way
down. No sudo; uses SteamOS's own LibRaw. `--check` compares a few photos.
The ASKED vs MEASURED line shows whether the slider's nits are real: Fix v3.6
measured ^2.2 (50% asks 248 nits, gives 65); about ^1.0 is the aim of Fix v3.7.

```sh
python3 firmware/tools/decksight.py light-meter ~/Pictures/decksight/*.DNG
python3 firmware/tools/decksight.py light-meter --check IMG_0001.DNG IMG_0002.DNG
```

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
Y cycles the panel settings, ending with AYN's two brightness registers (BC Control 2,
PWM HBM area) plus 53 E0: does anything get brighter above 0x0A00?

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

**auto-limit-check**: finds where the rolling bars start. It shows the pictures and sets
the brightness itself; press A when you see bars, B to stop. Very bright, and some modes flash
black and white. Without an option it runs `--find` and `--check`.

| Option | What it does |
| --- | --- |
| `--max` | The highest level that's safe for any picture (3-5 min). `--from`/`--to` narrow the range; `--down-from` steps down one level at a time. |
| `--find` | Raises the light on six sizes of white box until you see bars. |
| `--jumps`, `--fade`, `--greys` | Sudden white: with the light lowered before or after, with the panel's fading off and on, and drawn darker. |
| `--check`, `--drawn` | The two dropped ideas for dimming by picture content. |

```sh
sudo python3 firmware/tools/decksight.py test auto-limit-check --max
sudo python3 firmware/tools/decksight.py test auto-limit-check --max --down-from 0x0A9D
```

**elvss**: does a smaller ELVSS (the pixels' negative supply) give the same light for less load? It
compares no offset with `84` and `88` in three parts: light (needs a light meter app, with the phone kept
still), colours by eye, and where the bars start. Very bright, and part 3 flashes black and white.
`--light`, `--colours` and `--edge` run one part. `--gain` decides whether the saving is real: it compares the
light of no offset and `88`, each just below its own bar edge. `--power` compares battery power at the same light instead, with the
charger unplugged. `--sizes` tries a smaller (`86`) and a bigger (`8A`) offset against `88`;
`--sizes-light` does only its light readings. `--limit` goes on from `8A` one step at a time, at fixed levels,
until something looks wrong. `--power-all` compares the battery power of
`8A`, `8B` and `8C`. `--manual` hands you the controls: brightness,
offset (`8A` to `8E`) and picture. `--high` checks `8C`, `8D` and `8E` on dim pictures, then how far up full white holds. A full shutdown always clears the setting.

```sh
sudo python3 firmware/tools/decksight.py test elvss
sudo python3 firmware/tools/decksight.py test elvss --power
```

**bounce**: a white box moving round the screen at a fixed level, to see how long it holds.

```sh
sudo python3 firmware/tools/decksight.py test bounce --window 26 --minutes 5
```

**abm-stats**: can the display engine measure each frame's brightness? `--enable` switches its
statistics on for the test and puts the old values back.

```sh
sudo python3 firmware/tools/decksight.py test abm-stats --enable
```

**auto-limit**, **auto-limit-speed**: a dropped prototype that dims by picture content, and how fast
it reacts. Kept for reference; it can't prevent the bars
([BRIGHTNESS-INVESTIGATION.md](BRIGHTNESS-INVESTIGATION.md) §7.3). `--watch` only measures.

```sh
sudo python3 firmware/tools/decksight.py test auto-limit --watch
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
