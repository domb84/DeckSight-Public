"""Make the HDR test page and its 10-bit PQ / BT.2020 clips (needs ffmpeg).

  python3 firmware/tools/decksight.py test media [FOLDER]

The default folder is ~/Downloads/decksight-hdr-test, which the Brave Flatpak
can read. Open index.html from there.
"""
import argparse
import os
import subprocess
import sys
import tempfile
from array import array



def mul(m, v):
    return [sum(m[r][k] * v[k] for k in range(3)) for r in range(3)]


def matmul(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]


def inverse(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


def xy_to_xyz(x, y):
    return [x / y, 1.0, (1 - x - y) / y]


def rgb_to_xyz(primaries, white):
    columns = [xy_to_xyz(*p) for p in primaries]
    m = [[columns[c][r] for c in range(3)] for r in range(3)]
    scale = mul(inverse(m), xy_to_xyz(*white))
    return [[m[r][c] * scale[c] for c in range(3)] for r in range(3)]


WIDTH, HEIGHT, SECONDS = 1280, 320, 4
LEVELS = (50, 100, 203, 300, 400, 496, 700, 1000)
# Fits in KWin's EDR headroom at 40% (203 x 2.36 = 480 nits), so KWin doesn't
# compress it: 203 nits should match normal white.
EXACT_LEVELS = (50, 100, 150, 203, 250, 300, 350, 400)
REFERENCE = 203                     # HDR reference white (BT.2408)
COLOURS = (("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255)),
           ("skin", (224, 172, 140)), ("grey", (128, 128, 128)), ("white", (255, 255, 255)))
D65 = (0.3127, 0.3290)
BT709 = rgb_to_xyz(((0.64, 0.33), (0.30, 0.60), (0.15, 0.06)), D65)
BT2020 = rgb_to_xyz(((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)), D65)


def pq(nits):
    y = (max(nits, 0) / 10000) ** (2610 / 16384)
    return ((3424 / 4096 + 18.8515625 * y) / (1 + 18.6875 * y)) ** 78.84375


def srgb_to_linear(value):
    value /= 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def ycbcr(nits_rgb):
    """10-bit limited-range BT.2020 (non-constant luminance) codes."""
    r, g, b = (pq(v) for v in nits_rgb)
    y = 0.2627 * r + 0.6780 * g + 0.0593 * b
    return (round(64 + 876 * y), round(512 + 896 * (b - y) / 1.8814), round(512 + 896 * (r - y) / 1.4746))


def srgb_patch(colour):
    """An sRGB colour as HDR, with sRGB white at 203 nits."""
    linear = [srgb_to_linear(v) * REFERENCE for v in colour]
    return ycbcr(mul(matmul(inverse(BT2020), BT709), linear))


def frame(columns):
    """One yuv420p10le frame of equal-width (even) vertical bands."""
    edges = [round(i * WIDTH / len(columns) / 2) * 2 for i in range(len(columns) + 1)]

    def plane(index, divide):
        row = array("H")
        for code, left, right in zip(columns, edges, edges[1:]):
            row.extend([code[index]] * ((right - left) // divide))
        if sys.byteorder == "big":
            row.byteswap()
        return row.tobytes() * (HEIGHT // divide)
    return plane(0, 1) + plane(1, 2) + plane(2, 2)


# name: (frame, peak nits). The peak MUST be stored in the clip: without it,
# KWin 6.7.3 assumes 10,000 nits and squeezes 1,000 nits below normal white.
CLIPS = {
    "exact.mp4": (lambda: frame([ycbcr((n, n, n)) for n in EXACT_LEVELS]), 400),
    "levels.mp4": (lambda: frame([ycbcr((n, n, n)) for n in LEVELS]), 1000),
    "colours.mp4": (lambda: frame([srgb_patch(c) for _, c in COLOURS]), REFERENCE),
    "ramp.mp4": (lambda: frame([ycbcr([1000 * (i / 639) ** 2.2] * 3) for i in range(640)]), 1000),
}


def encode(data, path, peak):
    with tempfile.NamedTemporaryFile(suffix=".yuv") as raw:
        raw.write(data)
        raw.flush()
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-s", f"{WIDTH}x{HEIGHT}", "-r", "30",
            "-color_range", "tv", "-i", raw.name,
            "-vf", f"loop=loop={30 * SECONDS - 1}:size=1:start=0,setparams=range=tv:color_primaries=bt2020:"
                   "color_trc=smpte2084:colorspace=bt2020nc",
            "-c:v", "libsvtav1", "-crf", "1", "-preset", "8", "-pix_fmt", "yuv420p10le",
            "-svtav1-params", "mastering-display=G(0.17,0.797)B(0.131,0.046)R(0.708,0.292)WP(0.3127,0.329)"
                              f"L({peak},0.0001):content-light={peak},{peak}",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-color_range", "tv", "-movflags", "+faststart", path], check=True)


def page():
    cells = "".join(f"<span>{n} nits</span>" for n in LEVELS)
    exact = "".join(f"<span>{n} nits</span>" for n in EXACT_LEVELS)
    swatches = "".join(f'<span style="background:rgb{colour}"></span>' for _, colour in COLOURS)
    names = "".join(f"<span>{name}</span>" for name, _ in COLOURS)
    video = '<video src="{}" autoplay loop muted playsinline></video>'
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>DeckSight HDR test</title>
<style>
body {{ margin: 0; padding: 12px; background: #222; color: #eee; font: 16px sans-serif; }}
h2 {{ margin: 18px 0 6px; font-size: 18px; }} p {{ margin: 6px 0; }}
video {{ display: block; width: 100%; aspect-ratio: {WIDTH}/{HEIGHT}; }}
.row {{ display: flex; }} .row span {{ flex: 1; text-align: center; }}
.white {{ background: rgb(255,255,255); height: 60px; }}
.swatches span {{ height: 110px; }}
.yes {{ color: #7f7; }} .no {{ color: #fa7; }}
</style>
<h2>What the browser thinks</h2><div id="info"></div>
<h2>1. Highlights</h2>
<p>The white bar is ordinary white. At 40% brightness or lower, the 203-nit patch should match it and
each patch to its right should be brighter.</p>
<div class="white"></div>{video.format("exact.mp4")}<div class="row">{exact}</div>
<p>Up to 1000 nits. The screen can't show this whole range, so KDE or the browser compresses it and
203 nits may look darker than white. The brightest patches should still be brighter than white.</p>
<div class="white"></div>{video.format("levels.mp4")}<div class="row">{cells}</div>
<h2>2. Colours</h2>
<p>Top: ordinary (SDR) colours. Bottom: the same colours in an HDR video. Each pair should match closely.</p>
<div class="row swatches">{swatches}</div>{video.format("colours.mp4")}<div class="row">{names}</div>
<h2>3. Grey ramp (0-1000 nits)</h2>
<p>It should get brighter from left to right, with no colour tint. Some banding is expected (8-bit link),
and the right-hand end may be one flat brightness.</p>
{video.format("ramp.mp4")}
<script>
const checks = [["Screen reports HDR", "(dynamic-range: high)"], ["Video can use HDR", "(video-dynamic-range: high)"],
                ["Colours beyond sRGB (P3)", "(color-gamut: p3)"], ["BT.2020 colours", "(color-gamut: rec2020)"]];
function update() {{
  document.getElementById("info").innerHTML = checks.map(([name, query]) => {{
    const yes = matchMedia(query).matches;
    return `<p>${{name}}: <b class="${{yes ? "yes" : "no"}}">${{yes ? "yes" : "no"}}</b></p>`;
  }}).join("") + [...document.querySelectorAll("video")].map(v => v.error ?
    `<p class="no">Can't play ${{v.getAttribute("src")}}: ${{v.error.message}}</p>` : "").join("");
}}
checks.forEach(([, query]) => matchMedia(query).addEventListener("change", update));
document.querySelectorAll("video").forEach(v => v.addEventListener("error", update));
update();
</script>
</html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py test media", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", default=os.path.expanduser("~/Downloads/decksight-hdr-test"))
    folder = parser.parse_args(argv).folder
    os.makedirs(folder, exist_ok=True)
    for name, (make, peak) in CLIPS.items():
        encode(make(), os.path.join(folder, name), peak)
        print("made", name)
    with open(os.path.join(folder, "index.html"), "w") as f:
        f.write(page())
    print(f"Open file://{os.path.join(os.path.abspath(folder), 'index.html')}")

