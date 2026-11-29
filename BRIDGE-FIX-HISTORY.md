# How we got to Fix v1

Fix v1 is our fourth bridge firmware fix, called **fix4** in the technical
notes. It uses build byte `0xDE`. To install it, follow
[BRIDGE-FIX.md](BRIDGE-FIX.md). All hardware tests were on one Deck.

## 1. Finding the trigger

After a refresh-rate change or wake, the OLED sometimes showed the wrong
colours (cross-feed, often a green cast) or static. Without a fix, 8 of 162
mode changes that started with a good picture went bad (about 5%).

- Turning the display off and on **at the same resolution and refresh rate**
  also caused the fault, so a timing change wasn't needed.
- Restarting only the DSI video between the bridge and panel could both cause
  and clear the fault. This could happen without restarting the Deck's video
  output.
- Burst mode and a 60 Hz bridge setting didn't prevent it.

The stock bridge firmware resets its DSI output when video restarts, but a mode
change doesn't set the panel up again. At boot and wake, the EC sets up the
panel without resetting DSI. **Our likely explanation** is that the panel can
come up in a bad state when its DSI link restarts. We haven't proved what goes
wrong inside the panel.

## 2. Finding a restart that worked

| Method | New panel set-up | DSI reset | Bad results from a good start |
|---|---|---|---|
| Mode change | No | Yes | 8/162 |
| Software video restart with DSI reset | No | Yes | 2/54 |
| EC set-up after wake | Yes | No | 3/20 |
| **Software panel restart with DSI reset** | **Yes** | **Yes** | **0/201** (known results) |

Only doing both worked reliably. A Linux service proved the idea, and then we
moved the restart into the bridge.

Valve's OLED Deck bridge firmware was a useful guide. It can turn its panel off
and set it up again, and it turns the display on **after** video starts. We
studied it through static analysis and emulation, not on an OLED Deck. Fix v1
doesn't contain Valve's firmware, which is made for different panels.

## 3. Making bridge flashing possible

We worked out how the BIOS flashes the bridge and built a tool that does it
from Linux through the EC. In order, we:

1. Read the bridge firmware. It matched the copy in the BIOS exactly.
2. Wrote the stock firmware back, powered off and on, and verified it.
3. Flashed an image with only its version byte and checksum changed (`0xD5`).
   It ran, so the bridge accepts images we build.
4. Added backup, verification and recovery options. We later rebuilt the stock
   firmware byte for byte from generated assembly.

## 4. fix1 to fix4

| Version | Build | What changed | Result on the Deck |
|---|---|---|---|
| fix1 | `0xD7` | First panel restart in the bridge | Ran, but its chosen registers didn't hold values, so the fix never started |
| fix2 | `0xD8` | Moved its data to working registers | 40/40 switches OK. The long restart showed black, then static |
| fix3 | `0xD9` | Turned the display on after video started and shortened the waits | 37 OK, 3 cleared and 0 left bad. No static |
| **fix4 = Fix v1** | **`0xDE`** | Shortened three waits | **38 OK, 2 cleared and 0 left bad** |

"Cleared" means the fault appeared briefly before the restart fixed it. Sleep
and wake worked with fix2, fix3 and fix4.

While looking for working registers after fix1, a test write to `0x01:0x80`
stopped the bridge responding until the Deck was powered off and on. The tool
no longer tests that range. **Never write to page 1 registers `0x80`–`0x8F`.**

### What changed in fix4

fix4 differs from fix3 by three wait values, plus the version byte and
checksum. One bridge timer tick is about 1.13 ms.

| | fix3 | fix4 |
|---|---|---|
| Wait before the restart | 250 ticks | 100 ticks |
| Wait after display-off | 64 ticks | 20 ticks |
| Wait after sleep-in | 150 ticks | 108 ticks |
| Screen black (emulated) | 380 ms | **282 ms** |
| Stable video to display-on (emulated) | 662 ms | **396 ms** |

The emulated times don't include any black screen before the bridge reports
stable video. We didn't measure the blink on the Deck. fix4 still leaves 124 ms
between sleep-in and sleep-out, above the required 120 ms. We didn't shorten
the sleep-out or display-on waits.

**fix4 test:** in 40 random refresh-rate switches (40–80 Hz), 38 were OK, 2
cleared and none stayed bad. The bridge counted 41 restarts: 40 for the
switches and, most likely, one for returning to the desktop. Several sleep/wake
cycles were fine, but we didn't record how many. We didn't do a separate test
of repeated cold boots. Zero bad results in 40 doesn't rule out a rare failure,
and we can't say whether fix4 is more reliable than fix3.

## 5. Trying to prevent the fault

We also tried to avoid the need for a blink:

| Image | What it tried | Result |
|---|---|---|
| `0xDA` | Longer DSI stop-wait | Built, never flashed |
| `0xDB` | Non-continuous DSI clock | Built, never flashed. **Not recommended** after the `0xDC` result |
| `0xDC` | Burst mode, stop-wait, cleaner DSI reset and non-continuous clock | **No picture on the OLED.** It was replaced by flashing `0xDD` |
| `0xDD` | Same as `0xDC`, but with the normal continuous clock | Picture returned, but with the restart off, a fault appeared on the second switch |

Apart from the version and checksum, only the clock setting differed between
`0xDC` and `0xDD`. So the non-continuous clock caused the blank screen in that
combination, but we don't know why. `0xDD` didn't prevent the fault. Its nine
results were 1 OK, 2 cross-feed and 6 static, but a bad state can persist. That
makes it **one new fault**, not eight, and doesn't show whether `0xDD` was worse
than stock.

**Don't flash these experimental images.** Fix v1 doesn't use any of their changes.

## What's next

Fix v1 repairs the fault but doesn't prevent it. Possible next steps are to
keep the screen black for the whole restart or put the panel to sleep before
the DSI reset. Neither has been built. Seamless switching is a separate
problem, because the video would have to keep running.

## Technical details

- **Fix v1 SHA-256:** `c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc`
- **Build options:** `--version-build 0xDE --panel-restart --fast-restart`
- **fix3:** use `--version-build 0xD9 --panel-restart`. It still builds to
  `fc2896e35b158d2612f7420c30c37f4e4366cdd777371c8f16190ac70e1a771f`.
- **More detail:** [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md) covers the code and
  flashing method. [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md) has the full
  investigation, and [FIRMWARE-FIX.md](FIRMWARE-FIX.md) covers the unflashed BIOS
  approach and Valve comparison.
