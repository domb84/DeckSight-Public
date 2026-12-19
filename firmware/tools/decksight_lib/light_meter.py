"""Measure the panel's real brightness with a phone camera and a screen of known brightness.

The menu's "Measure brightness" test (Game Mode or Desktop Mode, no root) shows a white
square at 10 brightness levels, top to bottom, plus full white once. A Pixel Tablet showing
plain white sits next to the Deck in EVERY photo, and each photo is measured as the Deck's
square against the tablet. Whatever the phone does to a photo (exposure, Apple's RAW
processing) it does to both, so it cancels: plain photos, no exposure lock needed.

  python3 firmware/tools/decksight.py light-meter PHOTO...            (all the photos, in the order taken)
  python3 firmware/tools/decksight.py light-meter --check PHOTO...    (a few photos: does the ratio hold?)

Set 1: the tablet at full brightness (slider all the way up, about 500 nits) for the Deck's
bright levels. Set 2: the tablet at its minimum (slider all the way down) for the dim ones.
Neither needs judging: both are the slider's ends. Set 2 repeats three of set 1's levels,
which measures how bright the tablet is at its minimum, so that needn't be known.

The ratios are exact; the absolute nits are only as good as the tablet's figure (Pixel
Tablet: 443-523 measured by reviewers, so about +-10%; --reference-nits to change).
Needs LibRaw's dcraw_emu (SteamOS has it); nothing to install, no root.
Results: ~/decksight-suite/<time>-light-meter.txt and .csv.
"""
import argparse
import array
import math
import os
import subprocess
import sys
import time

REFERENCE_NITS = 500                # Pixel Tablet, full brightness (Google: 500 typical; reviews 443-523)
SETS = (                            # (the tablet's slider, the Deck's levels); set 2 repeats three of set 1's
    ("all the way up", (1.0, 0.5, 0.25, 0.125, 0.0625)),
    ("all the way down", (0.25, 0.125, 0.0625, 0.03125, 0.0156, 0.0078, 0.0039, 0.002)),
)
FULL_WHITE = 1.0                    # full-screen white once (set 1): does a big white area come out dimmer?
MIN_SIGNAL = 0.0003                 # a reading below this share of full scale is too dark to trust
BACKGROUND_FACTOR = 5               # the square must be this many times brighter than the black screen
                                    # around it (glow + lens flare from the tablet), which is subtracted
CLIP_SHARE = 0.001                  # more than this share of a box's pixels at full scale = clipped
BANDING_LIMIT = 0.08                # spread of 16-row bands (relative): the shutter caught PWM flicker
EDGE_LIMIT = 0.90                   # wider box / measuring box below this: the box is off the screen (moved)
AGREE_LIMIT = 0.10                  # repeated levels disagreeing by more than this get a warning
CURVE_FROM = 0x0040                 # the curve fit leaves out the bottom levels (the panel's floor)
ASKED_FROM = 2.0                    # ...and the asked-vs-measured fit anything under 2 nits (asked or measured)
RESULTS = os.path.expanduser("~/decksight-suite")


class LightMeterError(Exception):
    pass


# --- the plan (shared by the menu test and the analysis) ---------------------------

BACKLIGHT_MAX = "/sys/class/backlight/amdgpu_bl0/max_brightness"
R04_MAXIMUM = 496000                # the driver's maximum (millinits) from r04's EDID: Fix v3.6, E35-E37
E38_MAXIMUM = 520000                # ...from E38's EDID (peak 520): E38's measured table (53 E0, top 0x0B80)
E39_MAXIMUM = 488000                # ...from E39's EDID (peak 488): the same measured curve, top 0x0A6A


def read_maximum(path=BACKLIGHT_MAX):
    try:
        with open(path) as f:
            return int(f.read())
    except (OSError, ValueError):
        return R04_MAXIMUM


MAXIMUM = read_maximum()            # the driver's brightness scale on this Deck (millinits, from the EDID)


def driver_value(fraction):
    """The brightness setting (sysfs, millinits) for a fraction of the maximum: at least 1."""
    return max(1, round(fraction * MAXIMUM))


def panel_level(value):
    """The panel level the bridge's table sends for a driver value: E38's or E39's measured table when
    the driver's maximum is theirs, otherwise Fix v3.6's (also E35-E37: same table)."""
    return _table()[min(value, MAXIMUM) >> 9]


_TABLES = {}


def _table():
    measured = MAXIMUM if MAXIMUM in (E38_MAXIMUM, E39_MAXIMUM) else None
    if measured not in _TABLES:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.join(here, "bios") not in sys.path:
            sys.path.insert(0, os.path.join(here, "bios"))
        import ocm_patch
        from . import bridge
        _TABLES[measured] = ocm_patch.brightness_table(
            (ocm_patch.MEASURED, measured // 1000) if measured else None,
            top={E38_MAXIMUM: ocm_patch.DBV_HBM1_SAFE, E39_MAXIMUM: ocm_patch.DBV_E39_TOP}[measured] if measured else bridge.FIX_V3_OPTIONS["brightness_max"],
            bottom=bridge.FIX_V3_OPTIONS["brightness_min"])
    return _TABLES[measured]


class Shot:
    def __init__(self, number, set_, fraction, patch):
        self.number, self.set, self.fraction, self.patch = number, set_, fraction, patch
        self.value = driver_value(fraction)

    @property
    def level(self):
        return panel_level(self.value)

    @property
    def key(self):
        return (self.fraction, self.patch)

    def label(self):
        what = "full white" if self.patch == "full" else "square"
        bottom = "  (bottom)" if self.level == _table()[0] else ""
        return f"{self.fraction * 100:.3g}% {what}{bottom}"


def plan(sets=len(SETS)):
    """The shots in order; photo n is shot n."""
    shots = []
    for index, (_, fractions) in enumerate(SETS[:sets], 1):
        for fraction in fractions:
            shots.append(Shot(len(shots) + 1, index, fraction, "square"))
        if index == 1:
            shots.append(Shot(len(shots) + 1, index, FULL_WHITE, "full"))
    return shots


# --- reading a photo ----------------------------------------------------------------

def parse_ppm(data):
    """(width, height, channels, array('H')) from a 16-bit binary PPM/PGM."""
    fields, pos = [], 0
    while len(fields) < 4:
        while data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            pos = data.index(b"\n", pos) + 1
            continue
        end = pos
        while not data[end:end + 1].isspace():
            end += 1
        fields.append(data[pos:end])
        pos = end
    pos += 1                                        # one whitespace byte after maxval
    magic, w, h, maxval = fields[0], int(fields[1]), int(fields[2]), int(fields[3])
    channels = {b"P6": 3, b"P5": 1}.get(magic)
    if channels is None or maxval != 65535:
        raise LightMeterError(f"unexpected image from dcraw_emu ({magic!r}, max {maxval})")
    pixels = array.array("H")
    pixels.frombytes(data[pos:pos + w * h * channels * 2])
    if sys.byteorder == "little":
        pixels.byteswap()
    if len(pixels) != w * h * channels:
        raise LightMeterError("dcraw_emu's image is short")
    return w, h, channels, pixels


def decode(path, xyz):
    """Linear 16-bit, half size. xyz: CIE XYZ (daylight balance, the camera's matrix), so the
    middle channel is luminance; else the camera's raw channels unscaled (for clipping)."""
    args = ["dcraw_emu", "-4", "-h", "-c", "0", "-Z", "-"]     # -c 0: the same scale for every photo
    args += ["-o", "5"] if xyz else ["-o", "0", "-r", "1", "1", "1", "1"]
    try:
        out = subprocess.run(args + [path], capture_output=True, check=True, timeout=300).stdout
    except FileNotFoundError:
        raise LightMeterError("dcraw_emu not found (it comes with LibRaw; SteamOS has it)")
    except subprocess.CalledProcessError as e:
        raise LightMeterError(f"{path}: dcraw_emu can't read it ({e.stderr.decode(errors='replace').strip()})")
    return parse_ppm(out)


SHARES = (0.5, 0.2, 0.08, 0.03, 0.01, 0.004)  # brightness bars, as shares of the photo's brightest


def bright_areas(w, h, channels, pixels, share, channel=1):
    """Every bright area (at least 0.3% of the photo) at `share` of the photo's brightest,
    largest first, as boxes (x0, y0, x1, y1). Small spots (lamps in the glass) are left out."""
    step = max(1, min(w, h) // 200)
    cols, rows = (w + step - 1) // step, (h + step - 1) // step
    grid = [[pixels[(y * w + x) * channels + channel] for x in range(0, w, step)] for y in range(0, h, step)]
    values = sorted(v for row in grid for v in row)
    top = values[int(len(values) * 0.999)]
    if top <= 0:
        raise LightMeterError("the photo is black")
    bright = [[v >= top * share for v in row] for row in grid]
    seen, areas = set(), []
    for gy in range(rows):
        for gx in range(cols):
            if not bright[gy][gx] or (gx, gy) in seen:
                continue
            area, todo = [], [(gx, gy)]
            seen.add((gx, gy))
            while todo:
                cx, cy = todo.pop()
                area.append((cx, cy))
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < cols and 0 <= ny < rows and bright[ny][nx] and (nx, ny) not in seen:
                        seen.add((nx, ny))
                        todo.append((nx, ny))
            if len(area) * step * step >= 0.003 * w * h:
                areas.append(area)
    areas.sort(key=len, reverse=True)
    return [(min(x for x, _ in a) * step, min(y for _, y in a) * step,
             max(x for x, _ in a) * step + step, max(y for _, y in a) * step + step) for a in areas]


def regions(w, h, channels, pixels, count=2, channel=1):
    """The `count` largest bright areas, largest first (lowering the bar until enough show)."""
    found = []
    for share in SHARES:
        found = bright_areas(w, h, channels, pixels, share, channel)[:count]
        if len(found) == count:
            return found
    raise LightMeterError(f"found {len(found)} bright area(s), expected {count}: the Deck's square and the "
                          "tablet must both be in the photo, and the brightest things in it")


def size(box):
    return box[2] - box[0], box[3] - box[1]


def centre(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def similar(box, like, slack):
    (w, h), (lw, lh) = size(box), size(like)
    return 1 / slack <= w / lw <= slack and 1 / slack <= h / lh <= slack


def track(w, h, channels, pixels, square1, tablet1):
    """The tablet and the square in this photo, from where they were in photo 1: the camera may
    have moved (or zoomed) since. The tablet is the area of the tablet's size; the square is
    where it sits from the tablet, scaled with it, or the bright area found there.
    Returns (square, tablet, whether the square was seen or only placed)."""
    tablet = None
    for share in SHARES:
        areas = bright_areas(w, h, channels, pixels, share)
        tablet = next((a for a in areas if similar(a, tablet1, 1.4)), None)
        if tablet:
            break
    if tablet is None:
        raise LightMeterError("the tablet isn't in this photo (or it's much bigger or smaller than in photo 1)")
    k = size(tablet)[0] / size(tablet1)[0]
    (sx, sy), (tx, ty), (tx1, ty1) = centre(square1), centre(tablet), centre(tablet1)
    cx, cy = tx + (sx - tx1) * k, ty + (sy - ty1) * k
    sw, sh = size(square1)[0] * k, size(square1)[1] * k
    placed = (int(cx - sw / 2), int(cy - sh / 2), int(cx + sw / 2), int(cy + sh / 2))
    for share in SHARES:
        for a in bright_areas(w, h, channels, pixels, share):
            ax, ay = centre(a)
            if abs(ax - cx) < sw / 2 and abs(ay - cy) < sh / 2 and similar(a, placed, 1.5):
                return a, tablet, True
    return placed, tablet, False


def inner(box, keep):
    """The middle `keep` (0-1) of a box, each way."""
    x0, y0, x1, y1 = box
    dx, dy = int((x1 - x0) * (1 - keep) / 2), int((y1 - y0) * (1 - keep) / 2)
    return x0 + dx, y0 + dy, x1 - dx, y1 - dy


def box_mean(w, channels, pixels, box, channel):
    """(mean over the box, row-to-row spread relative to the mean)."""
    x0, y0, x1, y1 = box
    rows = []
    for y in range(y0, y1):
        start = (y * w + x0) * channels + channel
        row = pixels[start:start + (x1 - x0) * channels:channels]
        rows.append(sum(row) / len(row))
    mean = sum(rows) / len(rows)
    if mean <= 0:
        return 0.0, 0.0
    # spread of 16-row bands: smooths noise, keeps the slow stripes a rolling shutter makes of PWM
    bands = [sum(rows[i:i + 16]) / len(rows[i:i + 16]) for i in range(0, len(rows), 16)]
    return mean, (max(bands) - min(bands)) / mean


def clipped_share(w, channels, pixels, box):
    x0, y0, x1, y1 = box
    hits = total = 0
    for y in range(y0, y1):
        start = (y * w + x0) * channels
        row = pixels[start:start + (x1 - x0) * channels]
        hits += sum(1 for v in row if v >= 65000)
        total += len(row)
    return hits / max(1, total)


class Reading:
    """One screen in one photo: the mean of its middle half, and what could be wrong with it."""

    def __init__(self, y, spread=0.0, clipped=False, edge=1.0, background=0.0):
        self.y, self.spread, self.clipped, self.edge = y, spread, clipped, edge
        self.background = background

    @property
    def net(self):
        """The screen's own light: the reading less the black screen next to it."""
        return max(0.0, self.y - self.background)

    @property
    def dark(self):
        return self.signal < MIN_SIGNAL or self.y < BACKGROUND_FACTOR * self.background

    @property
    def signal(self):
        return self.y / 65535

    @property
    def usable(self):
        return not self.clipped and not self.dark and self.edge >= EDGE_LIMIT

    def problem(self):
        if self.clipped:
            return "clipped"
        if self.dark:
            return "too dark"
        if self.edge < EDGE_LIMIT:
            return "moved?"
        if self.spread > BANDING_LIMIT:
            return f"stripes {self.spread * 100:.0f}%"
        return ""


class Photo:
    def __init__(self, path, deck, tablet):
        self.path, self.deck, self.tablet = path, deck, tablet

    @property
    def usable(self):
        return self.deck.usable and self.tablet.usable

    @property
    def ratio(self):
        return self.deck.net / self.tablet.y

    def problem(self):
        out = [f"square {self.deck.problem()}" if self.deck.problem() else "",
               f"tablet {self.tablet.problem()}" if self.tablet.problem() else ""]
        return ", ".join(p for p in out if p)


def find_screens(path):
    """(the Deck's square box, the tablet's box) from photo 1, where both are bright: the
    tablet is the larger area."""
    w, h, ch, xyz = decode(path, xyz=True)
    tablet, square = regions(w, h, ch, xyz, 2)
    return square, tablet


def background(w, h, channels, pixels, square):
    """The darkest of four boxes beside the square, a square's width away: the Deck's black
    screen plus lens flare, which the camera adds to the square too."""
    x0, y0, x1, y1 = square
    sw, sh = x1 - x0, y1 - y0
    found = []
    for dx, dy in ((-1.5, 0), (1.5, 0), (0, -1.5), (0, 1.5)):
        box = (int(x0 + (dx + 0.25) * sw), int(y0 + (dy + 0.25) * sh),
               int(x1 + (dx - 0.25) * sw), int(y1 + (dy - 0.25) * sh))
        if box[0] >= 0 and box[1] >= 0 and box[2] <= w and box[3] <= h and box[2] > box[0] and box[3] > box[1]:
            found.append(box_mean(w, channels, pixels, box, 1)[0])
    return min(found) if found else 0.0


def read_photo(path, square1, tablet1, full=False):
    """Both screens in this photo (found again: the camera may have moved), measured in their
    middle half. The black screen next to the square is subtracted from it (not in the
    full-white photo, where there is none)."""
    w, h, ch, xyz = decode(path, xyz=True)
    rw, rh, rch, raw = decode(path, xyz=False)
    square, tablet, seen = track(w, h, ch, xyz, square1, tablet1)
    out = []
    for box in (square, tablet):
        y, spread = box_mean(w, ch, xyz, inner(box, 0.5), 1)
        wide, _ = box_mean(w, ch, xyz, inner(box, 0.8), 1)
        clipped = clipped_share(rw, rch, raw, inner(box, 0.5)) > CLIP_SHARE
        bg = background(w, h, ch, xyz, box) if box is square and not full else 0.0
        out.append(Reading(y, spread, clipped, wide / y if y > 0 else 0.0, bg))
    return Photo(path, *out)


# --- the analysis --------------------------------------------------------------------

def nits_table(shots, photos, reference_nits):
    """(nits of every photo or None, {key: best nits}, tablet nits per set, notes).

    Set 1: nits = (square / tablet) x the tablet's nits. Set 2: the tablet at its minimum,
    measured from the levels both sets photographed."""
    ratios = {}
    for shot, ph in zip(shots, photos):
        if ph.usable:
            ratios.setdefault(shot.set, {})[shot.key] = ph.ratio
    if 1 not in ratios or not ratios[1]:
        raise LightMeterError("set 1 has no usable photo")
    tablet_nits, notes = {1: reference_nits}, []
    for s in range(2, max(sh.set for sh in shots) + 1):
        shared = [k for k in ratios.get(s, {}) if k in ratios[s - 1]]
        if not shared:
            raise LightMeterError(f"set {s} can't be joined: none of its repeated levels read well in both sets")
        # the same Deck light: square/tablet went up by this much because the tablet went down
        steps = sorted(ratios[s - 1][k] / ratios[s][k] for k in shared)
        step = steps[len(steps) // 2]
        tablet_nits[s] = tablet_nits[s - 1] * step
        spread = steps[-1] / steps[0] - 1
        notes.append(f"set {s}: the tablet at its minimum = {tablet_nits[s]:.2f} nits, from {len(shared)} "
                     f"repeated level(s) agreeing within {spread * 100:.1f}%")
        if spread > AGREE_LIMIT:
            notes.append(f"  warning: set {s}'s repeated levels disagree by more than {AGREE_LIMIT * 100:.0f}% "
                         "(did the tablet or the camera move, or the tablet's brightness change mid-set?)")
    each, best = [], {}
    for shot, ph in zip(shots, photos):
        nits = ph.ratio * tablet_nits[shot.set] if ph.usable else None
        each.append(nits)
        if nits is not None and (shot.key not in best or shot.set < best[shot.key][1]):
            best[shot.key] = (nits, shot.set)         # set 1 first: its tablet figure is the direct one
    return each, {k: v[0] for k, v in best.items()}, tablet_nits, notes


def fit_exponent(points):
    """Least-squares slope of log(nits) on log(panel level): light ~ level ** slope."""
    pts = [(math.log(level), math.log(nits)) for level, nits in points if level > 0 and nits > 0]
    if len(pts) < 3:
        return None
    mx, my = sum(x for x, _ in pts) / len(pts), sum(y for _, y in pts) / len(pts)
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    return sum((x - mx) * (y - my) for x, y in pts) / sxx if sxx else None


def analyse(shots, photos, reference_nits):
    each, best, tablet_nits, notes = nits_table(shots, photos, reference_nits)
    lines = [f"tablet: {reference_nits:g} nits at full brightness (set 1)", "",
             "photo  set  shot                  panel level   asked     nits     note"]
    rows = []
    for shot, ph, nits in zip(shots, photos, each):
        lines.append(f"{shot.number:5}  {shot.set:3}  {shot.label():<21} {shot.level:#06x}  {shot.value / 1000:7.2f}  "
                     + (f"{nits:9.2f}" if nits is not None else "        -") + f"   {ph.problem()}".rstrip())
        rows.append((shot, ph, nits))
    lines.append("")
    if (1.0, "square") in best:
        peak = best[(1.0, "square")]
        lines.append(f"PEAK (white square, 10% of the screen, top level): {peak:.0f} nits")
        if (FULL_WHITE, "full") in best:
            lines.append(f"FULL WHITE at the top: {best[(FULL_WHITE, 'full')]:.0f} nits "
                         f"({best[(FULL_WHITE, 'full')] / peak * 100:.0f}% of the square)")
    else:
        lines.append("PEAK: the top level wasn't read: see its note")
    squares = sorted(((s.level, best[s.key]) for s in shots if s.patch == "square" and s.key in best), reverse=True)
    if squares:
        lines.append(f"BOTTOM read: panel level {squares[-1][0]:#06x}: {squares[-1][1]:.3f} nits")
    exponent = fit_exponent([(level, nits) for level, nits in squares if level >= CURVE_FROM])
    if exponent:
        lines.append(f"CURVE: from panel level {CURVE_FROM:#06x} up, light follows level ^ {exponent:.2f} "
                     "(1.00 = a straight line, as the bridge's table assumes)")
    asked = [(s.value / 1000, best[s.key]) for s in shots
             if s.patch == "square" and s.key in best and min(s.value / 1000, best[s.key]) >= ASKED_FROM]
    exponent = fit_exponent(asked)
    if exponent and asked:
        top_asked, top_nits = max(asked)
        lines.append(f"ASKED vs MEASURED: from {ASKED_FROM:g} nits up (asked and measured), light follows asked ^ {exponent:.2f}; "
                     f"the top gives {top_nits / top_asked * 100:.0f}% of the {top_asked:.0f} nits asked "
                     "(1.00 and about 100% = the driver's millinits are real ones, E38's aim)")
    lines += [""] + notes
    return lines, rows


def write_csv(path, rows):
    with open(path, "w") as f:
        f.write("photo,set,patch,fraction,driver_value,panel_level,square,tablet,ratio,usable,nits,file\n")
        for shot, ph, nits in rows:
            f.write(f"{shot.number},{shot.set},{shot.patch},{shot.fraction},{shot.value},{shot.level},"
                    f"{ph.deck.y:.2f},{ph.tablet.y:.2f},{ph.ratio:.6f},{int(ph.usable)},"
                    f"{'' if nits is None else f'{nits:.4f}'},{os.path.basename(ph.path)}\n")


def check(paths):
    """`--check`: the square/tablet ratio of each photo against the first. Photos of the same
    Deck level should match whatever exposure the phone picked."""
    square, tablet = find_screens(paths[0])
    lines = ["photo                      square   tablet    ratio   vs first  note"]
    first = None
    for path in paths:
        ph = read_photo(path, square, tablet)
        first = first or ph.ratio
        lines.append(f"{os.path.basename(path)[:25]:<25} {ph.deck.signal * 100:6.2f}%  {ph.tablet.signal * 100:6.2f}%  "
                     f"{ph.ratio:7.4f}  {ph.ratio / first:7.3f}x  {ph.problem()}".rstrip())
    lines += ["", "Photos of the same Deck level should match in 'vs first' (within a few %)."]
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py light-meter", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("photos", nargs="+", metavar="PHOTO", help="RAW photos (DNG) in the order taken")
    ap.add_argument("--check", action="store_true",
                    help="each photo's square/tablet ratio against the first (a quick test of the method)")
    ap.add_argument("--reference-nits", type=float, default=REFERENCE_NITS,
                    help=f"the tablet's brightness at full (default {REFERENCE_NITS}: Pixel Tablet)")
    a = ap.parse_args(argv)
    photos = a.photos
    try:
        if a.check:
            print("\n".join(check(photos)))
            return 0
        counts = {len(plan(n)): n for n in range(1, len(SETS) + 1)}
        if len(photos) not in counts:
            sys.exit(f"error: {len(photos)} photos; the test takes " +
                     " or ".join(f"{c} ({n} set{'s' if n > 1 else ''})" for c, n in counts.items()) +
                     ". Delete extra or missed shots and try again.")
        shots = plan(counts[len(photos)])
        print(f"reading {len(photos)} photos (dcraw_emu)...", flush=True)
        square, tablet = find_screens(photos[0])
        readings = []
        for shot, path in zip(shots, photos):
            ph = read_photo(path, square, tablet, shot.patch == "full")
            readings.append(ph)
            print(f"  {shot.number:3}/{len(photos)} {os.path.basename(path)}: {shot.label()}  square/tablet "
                  f"{ph.ratio:.4f}  {ph.problem()}".rstrip(), flush=True)
        lines, rows = analyse(shots, readings, a.reference_nits)
    except LightMeterError as e:
        sys.exit(f"error: {e}")
    os.makedirs(RESULTS, exist_ok=True)
    stem = os.path.join(RESULTS, time.strftime("%Y%m%d-%H%M%S") + "-light-meter")
    with open(stem + ".txt", "w") as f:
        f.write("\n".join(lines) + "\n")
    write_csv(stem + ".csv", rows)
    print("\n" + "\n".join(lines))
    print(f"\nsaved to {stem}.txt and .csv")
    return 0
