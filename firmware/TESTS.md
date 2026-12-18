# DeckSight tests

Every test and diagnostic tool in `firmware/tools/decksight.py`, with what it
does and how to run it.

**Where to run them:** all of them start in **Desktop Mode** from a terminal
(Konsole). Most take over the screen on a spare console and give the desktop
back at the end. Two of them (`adaptive`, `touch-diag`) start a logger and then
ask you to use **Game Mode**.

**External monitor:** none of the tests need one. Everything is drawn on the
Deck's own screen. You only need an external display (or SSH) to recover from a
failed firmware write: `decksight.py restore --recovery`.

**Firmware:** Fix v3.6 runs every test and tool here; nothing needs a special
test build. Its diagnostic features (panel reads and writes, raw brightness
levels, the DSC and scaler tests) sit idle until a tool turns them on, and a
sleep turns them off again. Older firmware runs fewer of them; each entry says
which. `status` tells you which firmware is running.

Results are saved in `~/decksight-suite/`. Press B (or Esc / Q / power) to stop
any test early; the screen and brightness are put back.

## Game Mode menu (no root)

**menu**: a controller menu, added to Steam as "DeckSight Tests", for the tests
that need no root: sleep and wake (you use the power button), refresh rates (you
change the rate in Steam's Performance menu; it reads the panel's real rate from
the display mode), adaptive brightness, low-brightness bars, HDR vs SDR (a moving
HDR10 test video, the format films and most games use, and its SDR twin; A
switches; from 203 nits up SDR is flat white while HDR keeps getting brighter,
up to about 800 nits where Game Mode's HDR tops out; turn on HDR in Steam's
Display settings first), brightness by hand (D-pad up/down), battery
power per level and a touch log. Turn off Adaptive Brightness for the brightness
tests: it fights them, and the test warns when it does. It never touches the bridge.

Brightness is shown two ways: the backlight level, and the same level as Steam's
Brightness slider shows it ("63% in Steam"). Steam squares its slider, so 50% on
the slider is 25% backlight. Two tests check Steam's settings before they start,
and start by themselves once they are right (X starts anyway):

- **HDR vs SDR** waits for Brightness 57% in Steam or less (HDR triples the
  backlight; from higher up it hits the top) and Adaptive Brightness off. The
  video shows Steam's brightness, the backlight and the HDR boost as it plays.
  If the menu ends up in front of the video, it reopens the video; Y does it by
  hand. Each run logs its events to `~/decksight-suite/hdr-video-events-*.log`.
- **Adaptive brightness** waits for Adaptive Brightness on. Set Brightness to
  100% in Steam: adaptive brightness leaves low settings alone.

The Adaptive Brightness switch is read from Steam's saved settings
(`~/.local/share/Steam/config/config.vdf`). The tests that need the bridge are listed
in it with their `sudo` command for Desktop Mode. Results are saved as
`~/decksight-suite/<time>-menu-<test>.txt`. The installer's "DeckSight Tests"
option adds it; or by hand (no sudo, Steam running):

    python3 firmware/tools/decksight.py menu --add-to-steam
    python3 firmware/tools/decksight.py menu            # run it in Desktop Mode (keyboard works too)

`--add-to-steam` copies the tools to `~/.local/share/decksight/tools`, so the
shortcut keeps working if you delete the download. `menu --remove` takes that
away again (remove the shortcut itself in Steam).

## What's on the screen

| Picture | Used by | What to look for |
| --- | --- | --- |
| Colour bars (red, green, blue, white, grey) | refresh, wake | A yellow/cyan/magenta cast = cross-feed. Snow = static |
| Bouncing ball + row of frame boxes | refresh | The ball should glide; a gap or jump in the boxes = a dropped frame |
| Grey and colour ramps | picture | Greys turning blue, steps in the ramps |
| Plain white (`--white`) | picture, brightness-steps, brightness-search | Faint bars across the screen at low brightness; light meter readings |
| White box on black (`--window N`) | brightness-steps, brightness-search | Same, on N% of the screen (the panel limits full-screen white more) |
| Paint trail + tap buttons + scroll strip | touch-timing | Jitter, jumps or touches you didn't make |

## Checking the install

**status**: read-only. Shows the firmware name and build, and checks that the
brightness, the eDP link and the wake settings agree.

    sudo python3 firmware/tools/decksight.py status

## Release tests

**features**: dimming off, the light sensor, SDR vs HDR, and KDE's EDR. Asks you
yes/no questions on screen (A yes, X no). Run `test media` once first for the
HDR clips.

    python3 firmware/tools/decksight.py test media
    sudo python3 firmware/tools/decksight.py test features
    sudo python3 firmware/tools/decksight.py test features dimming hdr

**wake**: the Deck sleeps and wakes itself N times (default 20) and shows colour
bars after each wake. You mark each one as OK, cross-feed or static.

    sudo python3 firmware/tools/decksight.py test wake 20

**refresh**: switches between Game Mode's refresh rates (40-85 Hz), using the
installed Gamescope script's timings. It checks the link and frame timing by
itself. Press a key when you see a problem (Y cast, X static, left stutter).

    sudo python3 firmware/tools/decksight.py test refresh
    sudo python3 firmware/tools/decksight.py test refresh --quick --rates 60 85

**adaptive**: starts a background log, then you switch to **Game Mode** and use
Steam's adaptive brightness (toggle it, move the slider, cover the sensor).
Back in Desktop Mode, `adaptive-report` reads the log.

    sudo python3 firmware/tools/decksight.py test adaptive --minutes 10
    sudo python3 firmware/tools/decksight.py test adaptive-report

## Picture tests

**picture (low-brightness bars)**: fills the screen with white at a low
brightness so you can see the faint horizontal bars. These come from a frame of
the wrong length (1998 lines); a 1956-line frame removes them. `--vtiming` sets
the frame length, so you can compare the two: 3,14,61 shows the bars and
3,14,19 should not. Rate each one with A good / X bad.
Needs Fix v3.6, or a test build with panel writes (E29, E33, E34).

    sudo python3 firmware/tools/decksight.py test picture --white --brightness 20 --settings baseline --vtiming 3,14,61
    sudo python3 firmware/tools/decksight.py test picture --white --brightness 20 --settings baseline --vtiming 3,14,19 --hz 85

**picture (panel settings)**: the same test on grey and colour ramps. It
compares panel register settings blind, in a shuffled order, for greys turning
blue or banding. `ce-XX` tries an oscillator trim value. Same firmware
requirement.

    sudo python3 firmware/tools/decksight.py test picture
    sudo python3 firmware/tools/decksight.py test picture --settings baseline wr-dc --brightness 10
    sudo python3 firmware/tools/decksight.py test picture --settings baseline ce-06 --brightness 10

## Brightness tests

**brightness-steps**: steps through the brightness from the slider's bottom to
the panel's maximum, so you can judge it by eye or with a light meter. X compares
with the old top (0x0900). Needs Fix v3.6 (or E32-E34).

    sudo python3 firmware/tools/decksight.py test brightness-steps --white
    sudo python3 firmware/tools/decksight.py test brightness-steps --window 10

**brightness-power**: measures the whole Deck's battery power on full white at
each brightness level. Unplug the charger first. Needs Fix v3.6 (or E32-E34).

    sudo python3 firmware/tools/decksight.py test brightness-power --seconds 15

**brightness-search**: finds the exact level where the panel stops getting
brighter, by halving the range each time. No meter needed: the white screen
switches by itself, about once a second, between the level being tried and full
brightness. If it pulses, press X (too low); if it stays steady, press A (already
at the top). Y pauses the pulsing. The first try should pulse clearly; the
second should be steady. Needs Fix v3.6 (or E35).

    sudo python3 firmware/tools/decksight.py test brightness-search
    sudo python3 firmware/tools/decksight.py test brightness-search --blink 0.5       # faster pulsing
    sudo python3 firmware/tools/decksight.py test brightness-search --floor           # the bottom: where it stops getting dimmer

**brightness-floor**: steps *down* from the slider's bottom (0x0280, never
tested lower) one level at a time. You rate each one: A fine, or the D-pad for
bars, flicker, colour cast or too dark. Y switches between a test pattern,
plain white and mid grey; X compares with 0x0280. It reports the lowest level
that was fine all the way down, as a candidate new bottom. Try it in a dim room
too. Needs Fix v3.6 (or E35).

    sudo python3 firmware/tools/decksight.py test brightness-floor
    sudo python3 firmware/tools/decksight.py test brightness-floor --levels 0x280 0x200 0x180 0x100 0x80 0x40

## Touch tests

**touch-timing**: cycles the screen through different timings, 20 seconds each,
while you drag a finger slowly over the paint trail. It counts touch spikes per
1000 reports for each timing. `--touch-set` picks the timings: `linerate` and
`harmonic` are the checks that found the line-rate cause.

    sudo python3 firmware/tools/decksight.py test touch-timing
    sudo python3 firmware/tools/decksight.py test touch-timing --touch-set linerate

**touch-diag**: starts a background log of the eDP link and the panel
registers, then you switch to **Game Mode** and back. No terminal is needed in
Game Mode.

    sudo python3 firmware/tools/decksight.py test touch-diag

**touch-chip**: reads the touchscreen chip's registers. It can also turn its
noise mode on or off or change its scan rate. These changes are temporary: a
sleep or shutdown resets them.

    sudo python3 firmware/tools/decksight.py touch-chip read
    sudo python3 firmware/tools/decksight.py touch-chip noise-mode on

## Panel tools

**panel-read**: asks the bridge to read the panel's documented registers at the
next screen off/on or refresh change, then shows the results. Fix v3.1 and later;
`--skip` (reading past 32 bytes) needs Fix v3.6 or E34. Don't request reads
before every wake: one request at a time.

    sudo python3 firmware/tools/decksight.py panel-read request --preset ids
    sudo python3 firmware/tools/decksight.py panel-read results

**panel-write**: picks extra panel register writes that the bridge sends at
every wake, until the next sleep. This includes the oscillator trim (the
`osc-*` experiments). Nothing is stored in the panel. Needs Fix v3.6 (or E29,
E33, E34).

    sudo python3 firmware/tools/decksight.py panel-write presets
    sudo python3 firmware/tools/decksight.py panel-write try osc-126
    sudo python3 firmware/tools/decksight.py panel-write select off

**panel-test**: the DSC test and the panel's upscaler (720p) test, built into
Fix v3.6 but idle. Pick a mode, send a request, then change the refresh rate
or turn the screen off and on to apply it. `status` shows the results. Both
tests turned the screen black or barred before: if it stays wrong, sleep and
wake the Deck. The DSC mode also has the bridge's own colour bars (`--bars`), a
test picture that doesn't depend on the computer's video.

    sudo python3 firmware/tools/decksight.py panel-test mode dsc
    sudo python3 firmware/tools/decksight.py panel-test dsc --on --timing 2 --read
    sudo python3 firmware/tools/decksight.py panel-test status
    sudo python3 firmware/tools/decksight.py panel-test dsc                 # off again
    sudo python3 firmware/tools/decksight.py panel-test mode reads          # back to normal
