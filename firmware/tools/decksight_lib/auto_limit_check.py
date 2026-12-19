"""`test auto-limit-check`: scripted test of auto-limit on E38 at 85 Hz (--hz 60 for 60). It shows every picture and
sets every level itself; the slider doesn't matter and is put back at the end.

The Deck can't see bars, so that is your one job: PRESS A (or any button but B) WHEN BARS APPEAR.
The light drops at once and the test goes on by itself. B stops everything.

  1. Find: for a screen that is 100, 85, 70, 60, 50 and 33% white, raise the level in 5% steps of
     light, 6 s each, until you press. That measures where the bars really start. About 6 min.
  2. Check: auto-limit itself at a 100% slider, with white boxes from 10% to 70% bouncing round
     the screen, full white and quick black-to-white jumps. No picture stays longer than 30 s.
     There should be no bars at all. About 4 min.

  sudo python3 firmware/tools/decksight.py test auto-limit-check           # both
  sudo python3 firmware/tools/decksight.py test auto-limit-check --find    # only part 1
  sudo python3 firmware/tools/decksight.py test auto-limit-check --check   # only part 2
  sudo python3 firmware/tools/decksight.py test auto-limit-check --jumps   # sudden white, three ways
  sudo python3 firmware/tools/decksight.py test auto-limit-check --greys   # full screens at a fixed level
  sudo python3 firmware/tools/decksight.py test auto-limit-check --max     # the highest top that is always safe
  sudo python3 firmware/tools/decksight.py test auto-limit-check --fade    # the panel's own fading, off and on
  sudo python3 firmware/tools/decksight.py test auto-limit-check --drawn   # pictures drawn darker, then --greys
"""

import argparse
import json
import os
import select
import sys
import time

from . import abm_stats, auto_limit as al, auto_limit_speed as sp, brightness, brightness_power as bp
from . import features, refresh as rs, version

FIND_WHITE = (100, 85, 70, 60, 50, 33)
STEP, STEP_SECONDS, REST_SECONDS, REST_LEVEL = 1.05, 6.0, 2.0, 0x0700
FIND_CAP = 1.5                      # never push past this times what auto-limit allows
MARGIN = 0.9                        # what auto-limit may use of the lowest measured edge
# (name, % white, seconds): boxes bounce round the screen; "jumps" swaps black and white every 2 s
CHECK = (("10% box", 10, 15), ("26% box", 26, 30), ("33% box", 33, 30), ("50% box", 50, 30), ("70% box", 70, 30),
         ("full white", 100, 20), ("jumps, black and white", "jumps", 20), ("26% box again, warm", 26, 30))
JUMP_SECONDS = 2.0
GOT_IT = "GOT IT: BARS NOTED.  SHORT PAUSE.  B = STOP"


def picture(percent, label):
    if percent == 100:
        scene = {"background": (255, 255, 255), "items": []}
    elif percent == 0:
        scene = {"background": (0, 0, 0), "items": []}
    else:
        scene = abm_stats.window(percent)
    colour = (0, 0, 0) if percent == 100 else (110, 110, 110)
    return {**scene, "items": [*scene["items"], ("text", label, 2, colour, 20, 10)]}


class Screen:
    """Paints the hidden buffer, then lets the flipper thread show it."""

    def __init__(self, display, flipper):
        self.d, self.flipper = display, flipper

    def prepare(self, scene):
        back = 1 - self.d.screen.front
        features.paint(self.d.screen.bufs[back]["canvas"], scene)
        return back

    def show(self, buffer):
        if self.flipper.error:
            raise self.flipper.error
        self.flipper.want = buffer


    def bounce(self, percent, colour=None):
        """A function to call often: draws the box's next place whenever the last one is on screen."""
        from . import bounce_test as bt
        w, h = bt.box_size(percent)
        colour = colour or bt.WHITE
        at = bt.place(0, w, h)
        self.show(self.prepare({"background": bt.BLACK, "items": [("rect", *at, w, h, colour)]}))
        drawn = {self.flipper.want: at}

        def step(t):
            if self.flipper.error:
                raise self.flipper.error
            if self.d.screen.front != self.flipper.want:
                return                              # the last frame isn't up yet
            back, new = 1 - self.d.screen.front, bt.place(t, w, h)
            canvas = self.d.screen.bufs[back]["canvas"]
            if back in drawn:
                bt.move(canvas, drawn[back], new, w, h, colour)
            else:                                   # this buffer still holds the previous picture
                features.paint(canvas, {"background": bt.BLACK, "items": [("rect", *new, w, h, colour)]})
            drawn[back] = new
            self.flipper.want = back
        return step


def send(levels, level):
    levels.send(al.ocm_patch.RAW_MARK << 24 | level)


def got_it(screen, levels, pressed, seconds=REST_SECONDS, sleep=time.sleep, clock=time.monotonic):
    """Show that the press counted, and cool down in the dark. More presses are ignored; B still stops."""
    send(levels, REST_LEVEL)
    screen.show(screen.prepare(picture(0, GOT_IT)))
    end = clock() + seconds
    while clock() < end:
        pressed()
        sleep(0.02)


def watts():
    try:
        return bp.battery_watts()
    except (OSError, ValueError):
        return None


def find_steps(percent):
    """The levels to try for a screen `percent` white: from what auto-limit allows, 5% more light each."""
    share, out = percent / 100, []
    light = first = al.allowed_light(share)
    while light <= first * FIND_CAP:
        level = al.level_for(light)
        out.append(level)
        if level >= al.TOP:
            break
        light = min(light * STEP, al.light(al.TOP))
    return out


def find(screen, levels, regs, pressed, rows, sleep=time.sleep, clock=time.monotonic):
    for percent in FIND_WHITE:
        send(levels, REST_LEVEL)
        screen.show(screen.prepare(picture(percent, f"FIND: {percent}% WHITE.  PRESS A WHEN BARS APPEAR.  B = STOP")))
        end = clock() + REST_SECONDS
        while clock() < end:                        # cool down; presses here are ignored
            pressed()
            sleep(0.02)
        row = {"white": percent, "good": None, "bars": None, "after": None, "watts": None,
               "first": find_steps(percent)[0], "mean": al.picture_mean(regs)}
        rows.append(row)
        for level in find_steps(percent):
            send(levels, level)
            start = clock()
            while clock() - start < STEP_SECONDS:
                if pressed():
                    send(levels, REST_LEVEL)
                    row["bars"], row["after"] = level, round(clock() - start, 1)
                    got_it(screen, levels, pressed, 2.0, sleep, clock)
                    break
                sleep(0.02)
            if row["bars"]:
                break
            row["good"], row["watts"] = level, watts()


def check(screen, service, pressed, rows, clock=time.monotonic):
    for name, percent, seconds in CHECK:
        jumps = percent == "jumps"
        label = f"CHECK: {name.upper()}.  PRESS A IF BARS APPEAR.  B = STOP"
        if jumps:                                   # both buffers painted first, so jumps are instant
            white = screen.prepare(picture(100, label))
            screen.show(white)
            end = clock() + 0.5
            while clock() < end:
                service.tick()
            black = screen.prepare(picture(0, label))
        elif percent == 100:
            screen.show(screen.prepare(picture(percent, label)))
        else:
            step = screen.bounce(percent)
        service.last = clock()
        row = {"name": name, "bars": [], "levels": None, "mean": None, "watts": None}
        rows.append(row)
        start, seen, next_watts = clock(), [], clock() + seconds - 1
        while clock() - start < seconds:
            if jumps:
                screen.show(black if int((clock() - start) / JUMP_SECONDS) % 2 == 0 else white)
            elif percent != 100:
                step(clock() - start)
            service.tick()
            if service.sent is not None and clock() - start > 2:
                seen.append(service.sent)
            if service.reads and service.reads[-1][1] is not None:
                row["mean"] = service.reads[-1][1]
            if clock() >= next_watts:
                row["watts"], next_watts = watts(), clock() + 60
            if pressed():
                row["bars"].append({"after": round(clock() - start, 1), "level": service.sent, "mean": row["mean"]})
                break
        row["levels"] = [min(seen), max(seen)] if seen else None
        service.reads.clear()
        if row["bars"]:
            got_it(screen, service.levels, pressed, REST_SECONDS, time.sleep, clock)
            service.limiter, service.sent = al.Limiter(), None


def run(a, mc, display, inputs, aux, regs, result, writer=None):
    from .brightness_steps import read_keys
    fast = features.Display(rs, mc, display.fd, display.crtc, display.conn_id, a.flip_text,
                            picture(0, "PRESS A WHEN BARS APPEAR.  B = STOP"), a.hz, None, True)
    flipper, fading = sp.Flipper(fast), None

    def pressed():
        """True if any button but B was pressed; B (or leaving the console) stops the test."""
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        if flipper.error:
            raise flipper.error
        ready, _, _ = select.select(inputs.watch(), [], [], 0)
        keys = read_keys(mc, inputs, ready) if ready else []
        if "quit" in keys:
            raise rs.Quit()
        return bool(keys)

    try:
        regs.enable()
        levels = bp.Levels(aux)
        time.sleep(3)                               # the bridge restarts the panel after a mode change
        if not sp.level_taken(aux, levels):
            raise OSError(0, "the bridge isn't taking levels. Flashed since the last full shutdown? Shut down fully first")
        inputs.flush()
        flipper.start()
        screen = Screen(fast, flipper)
        if a.max:
            max_white(screen, levels, pressed, result.setdefault("max", []), floor=a.low, ceiling=a.high,
                      down_from=a.down_from)
            return
        if a.fade:
            fading = Fading(writer, fast, a.hz, levels, aux, regs)
            fade(screen, fading, levels, regs, pressed, result.setdefault("fade", []))
            return
        if a.drawn:
            drawn(screen, levels, pressed, result.setdefault("drawn", []))
            greys(screen, levels, pressed, result.setdefault("greys", []))
            return
        if a.greys:
            greys(screen, levels, pressed, result.setdefault("greys", []))
            return
        if a.jumps:
            jumps(screen, levels, regs, pressed, result.setdefault("jumps", []))
            return
        if not a.check:
            find(screen, levels, regs, pressed, result.setdefault("find", []))
        if not a.find:
            check(screen, sp.Service(regs, levels, aux), pressed, result.setdefault("check", []))
    finally:
        flipper.done = True
        if flipper.is_alive():
            flipper.join(1)
        if fading:
            try:
                fading.restore()
            except Exception as error:              # never in the way of the first error
                print(f"couldn't put the fading setting back ({error}): shut the Deck down fully to clear it")
        fast.destroy()


# Each trial goes from a 26% box to full white. First run, 2026-12-19: bars every time the service
# reacted to the jump (16-24 ms too bright), from 1110, 800 and even 600 nits, with or without a deep dip
# (6 of 6, seen after 0.4-0.7 s); none when the level came down before the jump (0 of 2).
# "darker white" leaves the panel at the top and draws the full white as a grey of the same light,
# as a compositor could do within the frame. (name, light before the jump, how the light comes down)
JUMPS = (("dimmed before the jump", 1110.0, "before"), ("as the service does it", 1110.0, "react"),
         ("panel at the top, darker white", 1110.0, "draw"))
JUMP_TURNS, BOX_HOLD, WHITE_HOLD = 3, 3.0, 6.0
GAMMA = 2.2                         # the panel measures 2.2-2.36, so the grey is LIMIT or a little less


def grey(nits=al.LIMIT, peak=al.light(al.TOP)):
    """The grey that gives `nits` at a panel level whose white is `peak` nits."""
    return int(255 * (nits / peak) ** (1 / GAMMA))


def jumps(screen, levels, regs, pressed, rows, clock=time.monotonic, sleep=time.sleep):
    def wait(seconds):
        start = clock()
        while clock() - start < seconds:
            if pressed():
                return True
            sleep(0.004)
        return False

    text = "PRESS A IF BARS APPEAR.  B = STOP"
    for turn in range(JUMP_TURNS):
        for name, before, how in JUMPS:
            send(levels, al.SAFE)
            screen.show(screen.prepare(picture(26, text)))
            sleep(0.1)
            scene = picture(100, text)
            if how == "draw":
                scene["background"] = (grey(),) * 3
            white = screen.prepare(scene)
            send(levels, al.level_for(before))
            row = {"name": name, "turn": turn + 1, "bars": None, "react_ms": None}
            rows.append(row)
            if wait(BOX_HOLD):
                row["bars"] = "box"
                got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
                continue
            if how == "before":
                send(levels, al.SAFE)
                sleep(0.1)
            screen.show(white)
            start = clock()
            if how == "react":
                while clock() - start < 0.2 and (al.picture_mean(regs) or 0) < sp.BRIGHT:
                    sleep(0.001)
                send(levels, al.SAFE)
                row["react_ms"] = round((clock() - start) * 1000, 1)
            if wait(WHITE_HOLD):
                row["bars"] = round(clock() - start, 1)
                got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
    send(levels, al.SAFE)


# How bright may a full screen be drawn at a fixed panel level, coming straight from a 26% box?
# (the level's white in nits, the full screens to try, in nits). 450 nits at 1110 gave bars 3 of 3.
# 2026-12-19: 1110 gave bars at 240; 800 was clean at 400 and 630 at 460 (3 jumps each), no edge found.
GREYS = ((900.0, (300, 330, 360, 390)), (1000.0, (270, 300, 330, 360)))
GREY_REPEATS = 2                    # the brightest clean one of each level is shown this many times more


def greys(screen, levels, pressed, rows, clock=time.monotonic, sleep=time.sleep):
    def trial(peak, nits, again):
        def wait(seconds):
            start = clock()
            while clock() - start < seconds:
                if pressed():
                    return round(clock() - start, 1)
                sleep(0.004)
            return None
        text = f"PANEL {peak:.0f}, FULL SCREEN {nits}.  PRESS A IF BARS APPEAR.  B = STOP"
        send(levels, REST_LEVEL)                    # the box starts from a low level, like a fresh picture
        screen.show(screen.prepare(picture(26, text)))
        sleep(0.3)
        scene = picture(100, text)
        scene["background"] = (grey(nits, peak),) * 3
        full = screen.prepare(scene)
        send(levels, al.level_for(peak))
        row = {"peak": peak, "nits": nits, "again": again, "bars": None}
        rows.append(row)
        if wait(BOX_HOLD) is not None:
            row["bars"] = "box"
        else:
            screen.show(full)
            row["bars"] = wait(WHITE_HOLD)
        if row["bars"] is not None:
            got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
        return row["bars"] is None

    good = {}
    for peak, tries in GREYS:
        for nits in tries:
            if not trial(peak, nits, False):
                break
            good[peak] = nits
    for _ in range(GREY_REPEATS):
        for peak, nits in good.items():
            trial(peak, nits, True)
    send(levels, al.SAFE)


# The rule a compositor effect would use: the panel stays at DRAWN_PEAK and a picture whose average would
# pass DRAWN_AVERAGE nits is drawn darker. Boxes bounce; "swaps" alternates the 26% box and full white.
DRAWN_PEAK, DRAWN_AVERAGE = 800.0, 360.0
DRAWN = ((26, 15), (33, 20), (45, 20), (60, 20), (80, 20), (100, 15), ("swaps", 20), (45, 20))


def drawn_grey(percent):
    return grey(min(DRAWN_PEAK, DRAWN_AVERAGE / (percent / 100)), DRAWN_PEAK)


def drawn(screen, levels, pressed, rows, clock=time.monotonic, sleep=time.sleep):
    screen.show(screen.prepare(picture(0, "PRESS A IF BARS APPEAR.  B = STOP")))
    sleep(0.1)
    send(levels, al.level_for(DRAWN_PEAK))
    for what, seconds in DRAWN:
        sleep(0.05)                                 # let the last flip finish before painting
        label = "PRESS A IF BARS APPEAR.  B = STOP"
        step = None
        if what == "swaps" or what == 100:
            full = picture(100, label)
            full["background"] = (drawn_grey(100),) * 3
            pictures = [screen.prepare(full)]
            screen.show(pictures[0])
            sleep(0.1)
            if what == "swaps":
                pictures.append(screen.prepare(picture(26, label)))
        else:
            step = screen.bounce(what, (drawn_grey(what),) * 3)
        row = {"what": what, "seconds": seconds, "bars": None}
        rows.append(row)
        start = clock()
        while clock() - start < seconds:
            if step:
                step(clock() - start)
            elif what == "swaps":
                screen.show(pictures[int((clock() - start) / JUMP_SECONDS) % 2])
            if pressed():
                row["bars"] = round(clock() - start, 1)
                got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
                send(levels, al.level_for(DRAWN_PEAK))
                break
            sleep(0.002)
    send(levels, al.SAFE)


# Does the panel's own fading (register 53 bit 3) avoid the bars? Same trials with it off and on.
FADE_ROUNDS = (False, True) * 3
FADE_WAYS = ("slider at 100%, picture jumps to white", "light lowered after the jump", "full white, light jumps up to 95%")
FADE_OFF, FADE_ON, SLIDER_95 = 0xE0, 0xE8, 0x0B28


class Fading:
    """Switches the panel's fading: the value is sent at a panel start-up, so the screen blinks."""

    def __init__(self, writer, display, hz, levels, aux, regs):
        self.writer, self.d, self.hz = writer, display, hz
        self.levels, self.aux, self.regs = levels, aux, regs

    def blink(self):
        import ctypes
        from .brightness_steps import OFF_SECONDS, WAKE_SETTLE
        d = self.d
        time.sleep(0.1)                             # no flip may be pending
        d.mc.drm.drmModeSetCrtc(d.fd, d.crtc, 0, 0, 0, None, 0, None)
        time.sleep(OFF_SECONDS)
        mode = d.mc.make_mode(self.hz, None, True)
        if d.mc.drm.drmModeSetCrtc(d.fd, d.crtc, d.screen.bufs[d.screen.front]["fb"], 0, 0,
                                   ctypes.byref(ctypes.c_uint32(d.conn_id)), 1, ctypes.byref(mode)):
            raise OSError(ctypes.get_errno(), f"the kernel refused {self.hz} Hz")
        time.sleep(WAKE_SETTLE)

    def set(self, on):
        """True if the panel start-up really sent the value."""
        from . import panel_write
        before = panel_write.sent_count(self.writer)
        panel_write.send_list(self.writer, [(0, 0x53, (FADE_ON if on else FADE_OFF,))])
        self.blink()
        self.regs.enable()                          # the restart may have cleared the statistics
        if not sp.level_taken(self.aux, self.levels):
            raise OSError(0, "the bridge stopped taking levels after the panel restart")
        return (panel_write.sent_count(self.writer) - before) % 256 > 0

    def restore(self):
        from . import panel_write
        panel_write.send_list(self.writer, [])      # the firmware's own 53 E0 at every start-up from now on
        self.blink()


def fade(screen, fading, levels, regs, pressed, rows, clock=time.monotonic, sleep=time.sleep):
    def wait(seconds):
        start = clock()
        while clock() - start < seconds:
            if pressed():
                return round(clock() - start, 1)
            sleep(0.004)
        return None

    text = "PRESS A IF BARS APPEAR.  B = STOP"
    for turn, on in enumerate(FADE_ROUNDS):
        word = "ON" if on else "OFF"
        screen.show(screen.prepare(picture(0, f"ROUND {turn + 1} OF {len(FADE_ROUNDS)}: FADING {word}.  SCREEN BLINKS")))
        sent = fading.set(on)
        screen.show(screen.prepare(picture(26, f"FADING {word}: LOOK AT THE STEPS, DON'T PRESS.  B = STOP")))
        for level in (0x0200, REST_LEVEL) * 2:      # easy to see whether it fades
            send(levels, level)
            end = clock() + 1.0
            while clock() < end:
                pressed()
                sleep(0.01)
        for way in FADE_WAYS:
            up = way == FADE_WAYS[2]
            send(levels, REST_LEVEL)
            screen.show(screen.prepare(picture(100 if up else 26, text)))
            sleep(0.5)                              # a fade needs time to arrive
            row = {"fading": on, "sent": sent, "way": way, "bars": None}
            rows.append(row)
            if up:
                wait(1.0)
                send(levels, SLIDER_95)
            else:
                white = screen.prepare(picture(100, text))
                send(levels, al.DRIVER_TOP if way == FADE_WAYS[0] else al.TOP)
                if wait(BOX_HOLD) is not None:
                    row["bars"] = "box"
                    got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
                    continue
                screen.show(white)
                if way == FADE_WAYS[1]:
                    start = clock()
                    while clock() - start < 0.2 and (al.picture_mean(regs) or 0) < sp.BRIGHT:
                        sleep(0.001)
                    send(levels, al.SAFE)
            row["bars"] = wait(WHITE_HOLD)
            if row["bars"] is not None:
                got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
    send(levels, al.SAFE)


# The highest level that is safe for ANY picture when nothing lowers it: a fixed top for the firmware.
# Fix v3.6's top is the known good end; 0x0B28 gave bars 6 of 6 when the light jumped up to it (--fade).
MAX_GOOD, MAX_BAD = 0x09E8, SLIDER_95
MAX_FINE = 8                        # levels; about 4 nits
MAX_BACK = 16                       # how far to step down when a long run shows bars
MAX_RUNS, MAX_MARGIN = 2, 0.97      # clean long runs needed in a row; light left for the released top


DOWN_RUNS = 3                       # --down-from: clean 20 s runs in a row that a level needs
NARROW = 32                         # a range this small is searched level by level, with 10 s runs


def max_white(screen, levels, pressed, rows, clock=time.monotonic, sleep=time.sleep, floor=MAX_GOOD, ceiling=MAX_BAD,
              down_from=None):
    def wait(seconds):
        start = clock()
        while clock() - start < seconds:
            if pressed():
                return True
            sleep(0.004)
        return False

    def show(percent, level, what):
        sleep(0.05)                                 # let the last flip finish before painting
        label = f"{what}: {level:#06x}, ABOUT {al.light(level):.0f} NITS.  PRESS A IF BARS APPEAR.  B = STOP"
        screen.show(screen.prepare(picture(percent, label)))

    def short(level):
        """Every sudden way to full white, 12 s: from black, from a bright box, and the light jumping up."""
        show(0, level, "SEARCH")
        send(levels, level)
        for percent, seconds in ((0, 1.0), (100, 3.0), (26, 1.0), (100, 3.0)):
            show(percent, level, "SEARCH")
            if wait(seconds):
                return False
        send(levels, REST_LEVEL)
        if wait(1.0):
            return False
        send(levels, level)
        return not wait(3.0)

    def long(level):
        """45 s: black and white swaps, then white, then swaps again while warm. Narrow range: 10 s; --down-from: 20 s."""
        swap = ((0, 1.0), (100, 2.0))
        shows = (swap * 3 + ((100, 8.0),) + swap if down_from else
                 swap * 2 + ((100, 4.0),) if narrow else swap * 5 + ((100, 15.0),) + swap * 5)
        show(0, level, "LONG RUN")
        send(levels, level)
        for percent, seconds in shows:
            show(percent, level, "LONG RUN")
            if wait(seconds):
                return False
        return True

    def trial(kind, level):
        row = {"kind": kind.__name__, "level": level, "bars": None}
        rows.append(row)
        row["bars"] = not kind(level)
        if row["bars"]:
            got_it(screen, levels, pressed, REST_SECONDS, sleep, clock)
        return not row["bars"]

    good, bad, narrow = floor, ceiling, ceiling - floor <= NARROW
    if down_from:                                   # no search: one level down at every failure
        good = bad = down_from
    while bad - good > (1 if narrow else MAX_FINE):
        level = (good + bad) // 2
        if narrow:                                  # short trials can't tell such close levels apart
            passed = trial(long, level) and trial(long, level)
        else:                                       # bars must show twice, so one wrong press doesn't decide
            passed = trial(short, level) or (trial(short, level) and trial(short, level))
        if passed:
            good = level
        else:
            bad = level
    clean, runs, back = 0, DOWN_RUNS if down_from else MAX_RUNS, 1 if down_from else 4 if narrow else MAX_BACK
    while clean < runs:
        if trial(long, good):
            clean += 1
        elif good == floor:
            break                                   # nothing left to try
        else:
            good, clean = max(floor, good - back), 0
    send(levels, REST_LEVEL)


def level_text(level):
    return "-" if level is None else f"{level:#06x} {al.light(level):5.0f}"


def summarise(result):
    lines = []
    if result.get("find"):
        lines += ["1. Where bars start (light in estimated nits)",
                  f"   {'white':>6}{'auto-limit uses':>18}{'last good':>14}{'bars at':>14}{'after s':>9}{'Deck W':>8}"]
        edges, failed = [], False
        for r in result["find"]:
            lines.append(f"   {r['white']:>5}%{level_text(r['first']):>18}{level_text(r['good']):>14}"
                         f"{level_text(r['bars']):>14}{r['after'] if r['after'] is not None else '-':>9}"
                         f"{'-' if r['watts'] is None else format(r['watts'], '.1f'):>8}")
            if r["bars"] and not r["good"]:
                failed = True
            elif r["good"]:                         # as full-white nits, so every size compares
                edges.append((al.light(r["good"]) * (r["mean"] or r["white"] / 100) ** -al.SHAPE, bool(r["bars"])))
        if any(bars for _, bars in edges):
            lowest = min(nits for nits, bars in edges if bars)
            lines.append(f"   lowest edge, as full white: {lowest:.0f} nits; suggested limit {lowest * MARGIN:.0f} "
                         f"(auto-limit uses {al.LIMIT:.0f})")
        if failed:
            lines.append("   RESULT: bars at a level auto-limit uses. Its limits must come down.")
        lines.append("")
    if result.get("check"):
        lines += ["2. auto-limit at a 100% slider", f"   {'picture':<26}{'average':>8}{'level':>17}{'Deck W':>8}   bars"]
        for r in result["check"]:
            span = "-" if r["levels"] is None else (f"{r['levels'][0]:#06x}" if r["levels"][0] == r["levels"][1]
                                                    else f"{r['levels'][0]:#06x}-{r['levels'][1]:#06x}")
            bars = "none" if not r["bars"] else f"YES after {r['bars'][0]['after']} s at {r['bars'][0]['level'] or 0:#06x}"
            lines.append(f"   {r['name']:<26}{'-' if r['mean'] is None else format(r['mean'], '.0%'):>8}{span:>17}"
                         f"{'-' if r['watts'] is None else format(r['watts'], '.1f'):>8}   {bars}")
        done, bad = len(result["check"]), sum(bool(r["bars"]) for r in result["check"])
        lines.append("   RESULT: " + (f"bars in {bad} of {done} pictures" if bad else
                                      f"no bars reported in {done} of {len(CHECK)} pictures"))
    if result.get("jumps"):
        lines += ["3. From a 26% box to full white", f"   {'how the light came down':<32}{'bars':>8}   seen after (s)"]
        for name, _, _ in JUMPS:
            got = [r for r in result["jumps"] if r["name"] == name]
            if got:
                bad = [r["bars"] for r in got if r["bars"] is not None]
                lines.append(f"   {name:<32}{f'{len(bad)} of {len(got)}':>8}   {', '.join(map(str, bad)) or '-'}")
        ms = [r["react_ms"] for r in result["jumps"] if r["react_ms"] is not None]
        if ms:
            lines.append(f"   time too bright before the lower level was sent: up to {max(ms):.0f} ms")
    if result.get("max"):
        rows = [r for r in result["max"] if r["bars"] is not None]      # a trial stopped with B doesn't count
        lines += ["7. Full white, highest level that is always safe",
                  f"   {'level':<8}{'nits':>6}   {'short trials with bars':<26}long runs with bars"]
        for level in sorted({r["level"] for r in rows}, reverse=True):
            cells = []
            for kind in ("short", "long"):
                got = [r["bars"] for r in rows if r["level"] == level and r["kind"] == kind]
                cells.append(f"{sum(got)} of {len(got)}" if got else "-")
            lines.append(f"   {level:#06x}{al.light(level):>8.0f}   {cells[0]:<26}{cells[1]}")
        held, level = 0, rows[-1]["level"] if rows else None
        for r in reversed(rows):                    # clean long runs in a row at the last level
            if r["kind"] != "long" or r["bars"] or r["level"] != level:
                break
            held += 1
        if held >= MAX_RUNS:
            top = al.level_for(al.light(level) * MAX_MARGIN)
            lines.append(f"   RESULT: {level:#06x} (about {al.light(level):.0f} nits) held {held} long runs. "
                         f"With a 3% margin: {top:#06x} (about {al.light(top):.0f} nits)")
        else:
            lines.append("   RESULT: not finished, no level is proven yet")
        lines.append("")
    if result.get("fade"):
        lines += ["6. The panel's own fading, off and on (times with bars)", f"   {'':<42}{'off':>8}{'on':>8}"]
        for way in FADE_WAYS:
            cells = []
            for on in (False, True):
                got = [r["bars"] for r in result["fade"] if r["way"] == way and r["fading"] == on]
                cells.append(f"{sum(b is not None for b in got)} of {len(got)}" if got else "-")
            lines.append(f"   {way:<42}{cells[0]:>8}{cells[1]:>8}")
        if not all(r["sent"] for r in result["fade"]):
            lines.append("   WARNING: the setting wasn't sent at every restart, so some rounds may not count")
        lines.append("")
    if result.get("drawn"):
        lines += [f"5. Panel fixed at {DRAWN_PEAK:.0f} nits, pictures held to {DRAWN_AVERAGE:.0f} on average by drawing them darker",
                  f"   {'white area':<12}{'drawn at':>10}   bars"]
        for r in result["drawn"]:
            share = 100 if r["what"] == "swaps" else r["what"]
            name = "swaps 26/100" if r["what"] == "swaps" else f"{r['what']}%"
            bars = f"none in {r['seconds']} s" if r["bars"] is None else f"YES after {r['bars']} s"
            lines.append(f"   {name:<12}{min(DRAWN_PEAK, DRAWN_AVERAGE / share * 100):>10.0f}   {bars}")
        lines.append("")
    if result.get("greys"):
        lines += ["4. From a 26% box to a full screen, panel level fixed (estimated nits)",
                  f"   {'panel white':>11}{'full screen, no bars':>22}{'bars at':>9}{'repeats with bars':>19}"]
        for peak, _ in GREYS:
            got = [r for r in result["greys"] if r["peak"] == peak]
            first, again = [r for r in got if not r["again"]], [r for r in got if r["again"]]
            good = [r["nits"] for r in first if r["bars"] is None]
            bad = [f"{r['nits']}{' box' if r['bars'] == 'box' else ''}" for r in first if r["bars"] is not None]
            if got:
                lines.append(f"   {peak:>11.0f}{max(good) if good else '-':>22}{bad[0] if bad else '-':>9}"
                             f"{f'{sum(r["bars"] is not None for r in again)} of {len(again)}':>19}")
    return lines or ["nothing was measured"]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py test auto-limit-check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    only = ap.add_mutually_exclusive_group()
    only.add_argument("--find", action="store_true", help="only part 1: where the bars start (about 6 min)")
    only.add_argument("--check", action="store_true", help="only part 2: auto-limit itself (about 4 min)")
    only.add_argument("--jumps", action="store_true", help="only whether sudden white causes the bars (about 2-5 min)")
    only.add_argument("--greys", action="store_true", help="only how bright a full screen may be drawn at two "
                                                           "fixed panel levels (about 2 min)")
    only.add_argument("--drawn", action="store_true", help="bright pictures drawn darker at a fixed 800-nit level, "
                                                           "then --greys (about 4 min)")
    only.add_argument("--fade", action="store_true", help="only whether the panel's own fading avoids the bars, "
                                                          "off against on (about 4 min)")
    only.add_argument("--max", action="store_true", help="only the highest level that is safe for any picture "
                                                         "(about 3-5 min)")
    ap.add_argument("--from", dest="low", type=lambda s: int(s, 0), default=MAX_GOOD,
                    help=f"with --max: a level known to be good (default {MAX_GOOD:#06x})")
    ap.add_argument("--to", dest="high", type=lambda s: int(s, 0), default=MAX_BAD,
                    help=f"with --max: a level known to give bars (default {MAX_BAD:#06x}); a range of {NARROW} "
                         "levels or fewer is searched to the exact level with 10 s runs")
    ap.add_argument("--down-from", type=lambda s: int(s, 0), metavar="LEVEL",
                    help=f"with --max: 20 s runs from this level, one level down at every failure, until {DOWN_RUNS} "
                         "in a row are clean")
    ap.add_argument("--hz", type=int, default=sp.HZ, choices=(60, 85), help="refresh rate (default 85)")
    ap.add_argument("--flip-text", action="store_true", help="turn the text 180 degrees")
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if not MAX_GOOD <= a.low < a.high <= MAX_BAD:
        ap.error(f"--from and --to must be {MAX_GOOD:#06x}-{MAX_BAD:#06x}, the lower one first")
    if a.down_from is not None and not a.low <= a.down_from <= a.high:
        ap.error(f"--down-from must be {a.low:#06x}-{a.high:#06x}")
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-auto-limit-check",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    name = version.parse_name(aux.read(version.NAME_DPCD, version.NAME_SIZE))
    if name not in al.HBM1_NAMES:
        sys.exit(f"this needs E38 or E39 (the bridge runs {name or 'unnamed firmware'})")
    print("PRESS A (or any button but B) WHEN BARS APPEAR. B stops. It gets very bright.")
    mc.load_lua(mc.default_lua())
    regs, result, stopped, writer = abm_stats.Regs(abm_stats.find_regs(), 0, write=True), {}, None, None
    try:
        if a.fade:
            from . import panel_write
            writer = panel_write.Bridge()
            panel_write.set_when(writer, "init")
        _, stopped = bp.console_phase(a, mc, aux, features.Backlight(), repro.Session(False),
                                      lambda display, inputs, levels: run(a, mc, display, inputs, aux, regs, result, writer),
                                      title="DeckSight auto-limit check: press A when bars appear")
    finally:
        if writer:
            writer.close()
        regs.restore()
        regs.close()
        aux.close()
    folder, log_path, summary_path = rs.output_paths("-auto-limit-check")
    lines = [f"firmware: {name}, {a.hz} Hz"] + summarise(result) + ([f"stopped: {stopped}"] if stopped else [])
    with open(log_path, "w") as f:
        f.write(json.dumps(result) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines) + f"\n\nsaved to {summary_path}")
    return 0
