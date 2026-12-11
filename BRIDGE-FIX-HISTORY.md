# How we got to Fix v1, v2 and v3

**Fix v1** (build `0xDE`, called **fix4** in the technical notes) fixes the
colour fault by restarting the panel. **Fix v2** (build `0xE3`) adds native
brightness and makes the restart follow the driver's panel signal. To install
either one, follow [BRIDGE-FIX.md](BRIDGE-FIX.md). All hardware tests were on one Deck.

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

**Don't flash these experimental images.** Neither Fix v1 nor Fix v2 uses their changes.

## 6. Fix v2: native brightness

### Replacing the brightness service

The LCD Deck uses a PWM signal to control its backlight. An OLED has no
backlight, so `decksight-brightnessctrl` checked Linux's brightness setting
five times a second and sent it to the panel through the EC.

On Valve's OLED Deck, the bridge tells the AMD driver that it's an OLED. The
driver sends brightness levels over AUX, and the bridge turns them into the
panel's brightness command. We found this in Valve's bridge firmware and ran
that code in an emulator. We used the same method, but not Valve's code or
brightness levels, which are for different panels.

### Making the registers writable

A test on Fix v1 showed that we could read the brightness registers, but a
write to the first one failed. Stock sets up two "floating DPCD zones". Valve
sets up the same two and six more, and two of those cover the brightness
registers. Setting those two **temporarily, without flashing**, made all the
test writes work. Our first two brightness images didn't set them up, so they
were replaced before anyone flashed them.

### Test builds

| Build | What changed from the previous build | Result on the Deck |
|---|---|---|
| `0xDF`, `0xE0` | First brightness builds, without the two zones | **Never flashed. Don't use them** |
| `0xE1` | The bridge sets brightness, but doesn't tell the driver | Four manual levels worked. At 30%, 10/10 refresh changes were OK, with no brightness changes or flashes. It woke brighter, as expected, because nothing resent the level |
| `0xE2` | Told the driver that this is an OLED | The driver switched to native brightness (`max_brightness` went from 65535 to 496000) and Game Mode worked. **Every switch to Desktop Mode left the screen black until the Deck slept and woke** |
| **`0xE3` = Fix v2** | Follows the driver's panel signal | **The user reports that the black screen is fixed** |

### The black screen

A read-only recording on `0xE2` showed that, when Desktop Mode started, the
driver turned the panel signal (DPCD `0x32F`) **on, off about 50 ms later, then
on again about half a second after that**. Our restart ran for the first video
signal while it was going away. The second arrived during the cooldown, when
new video was ignored, so nothing set the panel up for it. The display-on
command was probably lost, but the recording couldn't show that. Fix v1's
restart has the same weakness, although this exact sequence was only recorded
on `0xE2`.

Fix v2 doesn't start a restart while the signal is off. If the signal turns off
during or after a restart, it waits for the next video signal. If no new video
is reported, it uses a backup restart.

Replaying the recording in an emulator reproduced the missed restart with
`0xE2`. **It also found a bug in our first version of the fix.** Its backup
restart could run too soon and then ignore late video. We fixed that before
building the `0xE3` image. `0xE3` recovered at every video arrival time we
tested. We didn't record it on the Deck, so its new steps haven't been observed
on hardware.

### Fix v2 testing

After `0xE3` was flashed, the user reported that the black screen was fixed. The
system log up to 22:28 shows one Game Mode to Desktop Mode switch, with no sleep
or amdgpu errors after it. **A 20-change refresh test ended after two changes**:
one was OK and the other wasn't rated. Both this run and an earlier short one on
`0xE2` included `g` keypresses, which the test ignores. We don't know what they
meant, so we haven't counted them as results. Repeated mode switches, sleep/wake,
cold boots, idle screen-off and long-term use still need testing on Fix v2.

## 7. Fix v3: one start, a faster link and 90 Hz

Fix v2 repaired a bad panel start with a second one. Valve's OLED Deck
firmware showed another way: put the panel to sleep **before** the bridge
resets its video output, reset only the output's power bit, and wake the panel
once when the new video is stable. Builds `0xE6` to `0xE8` tried this in steps
in the emulator. `0xE9` kept only Valve's design and dropped v2's second
start. On the Deck, 140 of 140 refresh changes had the right colours with no
double flash, and Game/Desktop switches were all good.

`0xEA` let the bridge own the panel start-up at power-up, as on the OLED Deck.
It was dropped before testing, because it adds about 0.2-0.3 seconds of black
to every boot, wake and switch, and `0xE9` showed no faults there.

While looking at compression (DSC), the link from the APU to the bridge turned
out to be the first limit: the EC tells the driver it is 2 lanes x 2.7 Gbps, so
80 Hz only had room for 6-bit colour. A test with amdgpu's debug settings
showed the link trains at 5.4 Gbps, with 0 errors in 10 minutes of video.
`0xEB` (`0xE9` plus `--advertise-hbr2`) puts the 5.4 Gbps capability back
after the EC writes 2.7, at every power-up. The driver then uses 5.4 Gbps from
boot.

With the faster link, the next limit is the bridge's pixel clock, at about
200 MHz: 85 Hz at 210.6 MHz showed a doubled picture. Shorter blanking fits
90 Hz into 199.6 MHz, and 40 of 40 refresh changes at 40-90 Hz were good.
`0xEB` and the 40-90 Hz Game Mode script were released together as Fix v3.

## 8. Fix v3.1 to v3.3: reads, wakes and instant brightness

- **Fix v3.1 (`0xF8`)** added a panel reader: the panel's documented status
  and ID registers can be read without a test build. Reading inside the wake
  brought the colour fault back (`0xF7`), so v3.1 reads while the panel is
  still asleep. It confirmed the panel's driver chip is an ICNA3512.
- **Fix v3.2 (`0xF9`)** fixed wakes from sleep. The bridge is off during
  sleep, and the EC's stock start-up then ran the panel; about 2 wakes in 4 on
  v3.1 had the fault. This is `0xEA`'s idea from above: at the first video
  start after a power-up, the bridge drops the EC's start-up and does its
  own. 20 of 20 wakes were good, and the picture is back about 0.3 s after a
  wake.
- **Fix v3.3 (`0xFC`)** turns off the panel's own dimming. The start-up sent
  `53 69`, and bit 3 makes the panel fade slowly to each new level, so HDR
  highlights and brightness changes lagged the picture. With `53 61` changes
  are instant. The firmware also serves its name (`DeckSight Fix v3.3`) at
  DPCD `0x380`, so the tools show a name instead of a build byte. A feature
  test (`decksight-refresh-suite.py --feature-test`) checks the dimming, the
  light sensor, and SDR against HDR. Steam's adaptive brightness works too,
  once the setting is turned off and on. v3.3 is the reference build: later
  builds are compared against it.

## What's next

- **720p:** the panel can be told to scale, but every 720p input or panel
  scaling setting tried so far gave a black screen. Parked.
- **Compression (DSC)** between the bridge and the panel, which would also be
  needed for 120 Hz and above at full resolution. The first test build
  (`0xFB`, branch `dsc-e27`) gave a black screen. Parked.

Fix v2 repairs the colour fault but doesn't prevent it. In all three changes in
the `0xE2` recording, the panel signal turned off about 0.1-0.15 seconds
**before** the connection dropped. That might be enough warning to put the
panel to sleep before the DSI reset, as Valve's firmware appears to do. The
next steps are to measure the timing more precisely and test that separately.
Seamless switching is a different problem, because the video would have to keep
running.

## Technical details

- **Fix v3 SHA-256:** `198f13183f2cdb9c84331cf9dc4c5f156d96a58a5c97d1687a2809b4b74d2a8f`
- **Fix v3 build options:** `--version-build 0xEB --panel-restart --fast-restart
  --native-brightness --advertise-oled --follow-panel-enable --valve-only
  --advertise-hbr2`
- **Fix v2 SHA-256:** `0eadeed18b6580e17e10044a25d5e09e54909f96ae6c6e108c170c0505f51998`
- **Fix v2 build options:** `--version-build 0xE3 --panel-restart --fast-restart
  --native-brightness --advertise-oled --follow-panel-enable`
- **Fix v1 SHA-256:** `c4cd7ba27c5ce8fd19131a23525ccf396271832b3dbf03ae9687a56de0db54dc`
- **Fix v1 build options:** `--version-build 0xDE --panel-restart --fast-restart`
- **fix3:** use `--version-build 0xD9 --panel-restart`. It still builds to
  `fc2896e35b158d2612f7420c30c37f4e4366cdd777371c8f16190ac70e1a771f`.
- **More detail:** [BRIDGE-FIRMWARE.md](BRIDGE-FIRMWARE.md) covers the code and
  flashing method. [GREEN-CAST-FINDINGS.md](GREEN-CAST-FINDINGS.md) has the full
  investigation, and [FIRMWARE-FIX.md](FIRMWARE-FIX.md) covers the unflashed BIOS
  approach and Valve comparison.
