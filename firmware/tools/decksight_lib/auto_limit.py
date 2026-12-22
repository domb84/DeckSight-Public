"""`test auto-limit`: bright highlights with full white held at the safe level (prototype).

The Deck's display engine measures every frame's average brightness (abm_stats.py). This
reads it about 240 times a second. When the brightness slider is in its top third, it lets
the panel go brighter, as far as the picture allows:

    light <= LIMIT x average picture brightness ^ SHAPE      (nits; SHAPE is -0.67)

Measured on E38 at 85 Hz, 2026-12-19 (`test auto-limit-check`): bars start at about
507 x white^-0.68: 507 nits at full white, 646 at 70%, 717 at 60%, about 800 at 50% and 1080
at 33%. Those were 6 s steps. Held
longer (`test bounce`, 60 Hz, about 1110 nits): 26% white lasted 2 min 22 s without bars, 27% gave
bars after 28 s moving and about 10 s still, 33% after 1-2 s. The limit goes through
what held: full level at 26% white, 571 nits at 70% (45 s), and stays about 10% under what failed
at 33-100%. It also holds full
white below what E38 does by itself at 100% on the slider, which gives bars.

Below 70% on the slider the driver keeps control and nothing is sent. Down is immediate, up is
gradual. If the statistics can't be read, it sends SAFE.

DROPPED (2026-12-19): it reacts 16-24 ms after a white frame starts, and that moment of overload already
starts the bars (`test auto-limit-check --jumps`; firmware/BRIGHTNESS-INVESTIGATION.md section 7.3).
E39's fixed top replaced it. Kept for reference and for the tests that use its parts.

PROTOTYPE: it runs in the foreground. Ctrl-C or SIGTERM gives the level back to the driver;
kill -9 can't, so the last level stays until the slider moves. A released service needs a
time limit in the bridge for that.

  sudo python3 firmware/tools/decksight.py test auto-limit --watch   # measure only, any firmware
  sudo python3 firmware/tools/decksight.py test auto-limit           # needs E38 (53 E0)
"""

import argparse
import json
import os
import signal
import sys
import time

from . import abm_stats, brightness, brightness_power as bp, features, refresh as rs, version
from .brightness_power import ocm_patch

E38_NAME = "DeckSight E38 brightness"
HBM1_NAMES = (E38_NAME, "DeckSight E39 brightness", "DeckSight Fix v3.7", "DeckSight E40", "DeckSight E41", "DeckSight E42", "DeckSight Fix v3.8")     # 53 E0 and raw levels: the bar tests run on these
DRIVER_TOP = ocm_patch.DBV_HBM1_SAFE     # what E38 sends at 100% on the slider
TOP = 0x0FFF                    # the light is flat above about 0x1000
# Light at each level: MEASURED_LIGHT, then the phone's 10% box readings (2026-12-18) x 419/370,
# like its own provisional points. Only the ratios matter here.
LIGHT = ocm_patch.MEASURED_LIGHT + ((0x0D00, 781.0), (0x0DBB, 838.0), (0x0E00, 872.0),
                                    (0x0F00, 1008.0), (0x0FFF, 1110.0))
LIMIT, SHAPE = 450.0, -0.67     # the most light for full white, and how it grows for less white
BOOST_FROM = 0.7                # slider position (of the driver's maximum) where the boost starts
RISE_PER_SECOND = 1.0           # the light may grow by this fraction per second
HOLD = 0.25                     # seconds after a picture that needed the limit before brightening again
POLL = 1 / 240                  # well above the refresh rate, so no frame is missed (alternating frames)
AUX_EVERY = 0.1                 # look for a new driver level
BAD_READS = 3                   # this many bad statistics reads in a row: back to the driver
BACKLIGHT = "/sys/class/backlight/amdgpu_bl0"
PIXELS = features.SW * features.SH


def light(level):
    return ocm_patch.measured_light(level, LIGHT)


def level_for(nits):
    return ocm_patch.measured_level(nits, LIGHT)


SAFE = level_for(LIMIT)         # fine for any picture


def wanted_light(fraction):
    """The light the slider asks for: the bridge's straight line up to BOOST_FROM, then up to the top."""
    if fraction <= BOOST_FROM:
        return fraction * light(DRIVER_TOP)
    t = min(1.0, (fraction - BOOST_FROM) / (1 - BOOST_FROM))
    start = BOOST_FROM * light(DRIVER_TOP)
    return start + t * (light(TOP) - start)


def allowed_light(mean, limit=LIMIT):
    """The most light for a picture whose average is `mean` (0-1). The average of the 0-1023 luma is
    used as it is, which overstates the light of mid greys: the careful side."""
    return min(light(TOP), limit * mean ** SHAPE) if mean > 0.01 else light(TOP)


class Limiter:
    """Decides the level; no hardware here."""

    def __init__(self, limit=LIMIT):
        self.limit, self.now, self.bad, self.hold = limit, None, 0, HOLD

    def step(self, fraction, mean, dt):
        """The panel level to send, or None to leave the driver in charge. mean None = a bad read."""
        if fraction is None or fraction <= BOOST_FROM:
            self.now = None
            return None
        self.bad = self.bad + 1 if mean is None else 0
        if self.bad >= BAD_READS:
            self.now, self.hold = min(wanted_light(fraction), self.limit), HOLD
            return level_for(self.now)
        wanted = wanted_light(fraction)
        if mean is None:
            return None if self.now is None else level_for(self.now)
        allowed = allowed_light(mean, self.limit)
        target = min(wanted, allowed)
        start = self.now if self.now is not None else min(target, self.limit)
        self.hold = HOLD if allowed <= start else max(0.0, self.hold - dt)
        rise = RISE_PER_SECOND * dt if self.hold == 0 else 0.0
        self.now = min(target, start * (1 + rise))
        return min(TOP, level_for(self.now))


def picture_mean(regs):
    """The frame's average luma, 0-1, or None if the statistics aren't running."""
    count = regs.read(regs.base + abm_stats.REGS["LS_PIXEL_COUNT"])
    total = (count >> 24) << 32 | regs.read(regs.base + abm_stats.REGS["LS_SUM_OF_LUMA"])
    if count & 0xFFFFFF != PIXELS or total > PIXELS * 1023:
        return None
    return total / PIXELS / 1023


class Panel:
    """The driver's level and ours share DPCD 0x320; ours carries RAW_MARK in the top byte."""

    def __init__(self, aux, backlight):
        self.aux, self.backlight, self.levels = aux, backlight, bp.Levels(aux)
        self.driver = self.sysfs = self.sent = None
        self.on = False

    def poll(self):
        """Read the driver's level; a fresh one means ours was replaced (slider, wake, mode change)."""
        block = self.aux.read(bp.LEVEL, 16)
        self.on = block[0x0F] == 1                      # DPCD 0x32F
        value = int.from_bytes(block[:4], "little")
        now = self.backlight()
        if value >> 24 != ocm_patch.RAW_MARK:
            self.driver, self.sent = value, None
        elif now != self.sysfs or self.driver is None:
            self.driver = now                           # overwritten before we could read it
        self.sysfs = now

    def send(self, level):
        if self.on and level != self.sent:
            self.levels.send(ocm_patch.RAW_MARK << 24 | level)
            self.sent = level

    def release(self):
        if self.sent is not None and self.driver is not None:
            self.levels.send(self.driver)
            self.sent = None


def loop(a, regs, panel, maximum, log, stop, clock=time.monotonic, sleep=time.sleep, out=print):
    limiter = Limiter(a.limit)
    last, next_aux, next_line, next_enable = clock(), 0.0, 0.0, 0.0
    while not stop():
        t = clock()
        dt, last = min(t - last, 0.25), t
        mean = picture_mean(regs)
        if mean is None and t >= next_enable:           # reset by sleep or a mode change
            regs.enable()
            next_enable = t + 0.5
        try:
            if t >= next_aux:
                panel.poll()
                next_aux = t + AUX_EVERY
            fraction = panel.driver / maximum if panel.driver is not None else None
            level = limiter.step(fraction, mean, dt)
            if not a.watch:
                if level is None:
                    panel.release()
                elif panel.sent is None or level < panel.sent or level >= panel.sent + 8 or level == TOP:
                    panel.send(level)
        except (OSError, brightness.BrightnessError) as error:   # the link is down during mode changes
            level, panel.on, next_aux = None, False, t + 0.5
            fraction = None
            log.append({"t": round(t, 3), "error": str(error)})
        if t >= next_line:
            next_line = t + 1.0
            row = {"t": round(t, 3), "slider": fraction, "mean": mean, "level": level}
            log.append(row)
            out(f"slider {'  -' if fraction is None else f'{fraction:4.0%}'}   picture "
                f"{'  -' if mean is None else f'{mean:4.0%}'}   level "
                f"{'driver' if level is None else f'{level:#06x}'}"
                f"{'' if level is None else f' (about {light(level):.0f} nits)'}"
                f"{'   [not sent]' if a.watch else ''}", flush=True)
        sleep(max(0.0, POLL - (clock() - t)))


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="decksight.py test auto-limit", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", action="store_true", help="measure and print only; nothing goes to the bridge")
    ap.add_argument("--limit", type=float, default=LIMIT,
                    help=f"nits allowed for full white (default {LIMIT:.0f}; lower = safer, at most 500)")
    a = ap.parse_args(argv)
    if not 200 <= a.limit <= 500:
        ap.error("--limit must be 200-500")
    return a


def main(argv=None):
    a = parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    aux = brightness.Aux(brightness.find_aux())
    name = version.parse_name(aux.read(version.NAME_DPCD, version.NAME_SIZE))
    if not a.watch and name != E38_NAME:
        sys.exit(f"this needs E38 (the bridge runs {name or 'unnamed firmware'}). Use --watch to only measure.")
    folder = BACKLIGHT
    with open(folder + "/max_brightness") as f:
        maximum = int(f.read())

    def sysfs():
        with open(folder + "/brightness") as f:
            return int(f.read())

    regs = abm_stats.Regs(abm_stats.find_regs(), 0, write=True)
    panel, log, stopping = Panel(aux, sysfs), [], []
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: stopping.append(1))
    print(f"{name}: " + ("measuring only" if a.watch else "automatic limit on") + ". Ctrl-C stops.")
    try:
        regs.enable()
        loop(a, regs, panel, maximum, log, lambda: bool(stopping))
    finally:
        try:
            for attempt in range(5):
                try:
                    panel.release()
                    break
                except (OSError, brightness.BrightnessError) as error:
                    if attempt == 4:
                        print(f"couldn't give the level back ({error}): move the brightness slider")
                    time.sleep(0.2)
        finally:
            regs.restore()
            regs.close()
            aux.close()
    folder, log_path, summary_path = rs.output_paths("-auto-limit")
    with open(log_path, "w") as f:
        f.write("".join(json.dumps(row) + "\n" for row in log))
    rs.chown(folder, log_path)
    print(f"\nstopped; the driver has the brightness again (on E38 keep the slider at 65% or below without this). Log: {log_path}")
    return 0
