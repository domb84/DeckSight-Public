"""An HDR10 video and its SDR twin, played full screen: the HDR path that games and players use.

The chart: grey patches at 50 to 1000 nits and a 0-1000 nit ramp, labelled. The HDR clip is
HEVC 10-bit, BT.2020, PQ, with mastering metadata (1000 nits). The SDR clip is the same chart
in sRGB with white at 203 nits (the usual HDR reference white), so everything above 203 nits
is flat white in SDR and should keep getting brighter in HDR.

ffplay's Vulkan renderer (libplacebo) asks for an HDR10 swapchain, which Gamescope's WSI
layer offers in Game Mode once HDR is on. In Desktop Mode it plays as a Wayland window and
tells KWin the video is PQ, so KDE's EDR (or KDE HDR, if it is on) brightens the highlights.
No root.

  python3 firmware/tools/decksight.py test hdr-video      Desktop Mode (KDE); the Game Mode menu has it too
  python3 -m decksight_lib.hdr_video [--make-only] [--json FILE]

Buttons: A switches HDR / SDR, B finishes (keyboard: Enter, Esc).
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time

W, H = 1920, 1080
PATCHES = (50, 100, 203, 300, 400, 600, 800, 1000)
RAMP_TOP = 1000
SDR_WHITE = 203
CACHE = os.path.expanduser("~/.cache/decksight/hdr-video")
VERSION = 4                                   # bump when the chart changes
FPS, SECONDS = 60, 4                          # the balls go across and back once per loop
BALL = 72
BALLS = ((1000, 492), (SDR_WHITE, 584))      # (nits, y): the bright one above, SDR white below


def pq(nits):
    """SMPTE ST 2084 encoding, 0..1."""
    y = max(0.0, nits) / 10000.0
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    yp = y ** m1
    return ((c1 + c2 * yp) / (1 + c3 * yp)) ** m2


def srgb(nits):
    """sRGB encoding with SDR white = SDR_WHITE nits, clipped above it."""
    v = min(1.0, max(0.0, nits / SDR_WHITE))
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def layout():
    """[(kind, x, y, w, h, nits or text)] for the chart, in pixels."""
    items = []
    gap, left = 24, 80
    pw = (W - 2 * left - gap * (len(PATCHES) - 1)) / len(PATCHES)
    for i, n in enumerate(PATCHES):
        x = left + i * (pw + gap)
        items.append(("patch", x, 150, pw, 260, n))
        items.append(("label", x + pw / 2, 422, 0, 0, f"{n} nits"))
    items.append(("ramp", left, 700, W - 2 * left, 110, None))
    for n in (100, 203, 400, 600, 1000):
        x = left + (W - 2 * left) * pq(n) / pq(RAMP_TOP)
        items.append(("tick", x, 685, 2, 140, n))
        items.append(("label", x, 830, 0, 0, f"{n}"))
    items.append(("label", W / 2, 885, 0, 0, "Moving balls: top 1000 nits, bottom 203 nits (SDR white). "
                                            "In SDR they match; in HDR the top one is brighter."))
    items.append(("label", W / 2, 960, 0, 0, "A  switch HDR / SDR        B  finish"))
    return items


def text_mask(items, title):
    """An 8-bit mask (bytes, W*H) of all text, drawn with cairo/Pango."""
    import cairo
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
    surface = cairo.ImageSurface(cairo.FORMAT_A8, W, H)
    cr = cairo.Context(surface)

    def put(x, y, text, size, centre=True, bold=False):
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription.from_string(
            f"Noto Sans, sans-serif {'Bold' if bold else ''} {size}px"))
        layout.set_text(text, -1)
        tw, _ = layout.get_pixel_size()
        cr.move_to(x - tw / 2 if centre else x, y)
        PangoCairo.show_layout(cr, layout)

    put(80, 50, title, 52, centre=False, bold=True)
    for kind, x, y, _, _, value in items:
        if kind == "label":
            put(x, y, value, 30)
    surface.flush()
    stride, data = surface.get_stride(), bytes(surface.get_data())
    return b"".join(data[r * stride:r * stride + W] for r in range(H))


def frame(hdr):
    """One gray16le frame (bytes)."""
    enc = pq if hdr else srgb
    items = layout()
    rows = [bytearray(W * 2) for _ in range(H)]

    def level(nits):
        return int(round(enc(nits) * 65535))

    def fill(x, y, w, h, value_at):
        x0, x1 = max(0, int(x)), min(W, int(x + w))
        for r in range(max(0, int(y)), min(H, int(y + h))):
            row = rows[r]
            for c in range(x0, x1):
                v = value_at(c)
                row[2 * c], row[2 * c + 1] = v & 0xFF, v >> 8

    dark = level(0.5)
    for row in rows:
        row[:] = bytes([dark & 0xFF, dark >> 8]) * W
    for kind, x, y, w, h, value in items:
        if kind == "patch":
            v = level(value)
            fill(x, y, w, h, lambda c, v=v: v)
        elif kind == "ramp":
            top = pq(RAMP_TOP)
            cache = {}

            def ramp(c, x=x, w=w):
                if c not in cache:                    # even steps in PQ, so the ramp looks even
                    p = (c - x) / w * top
                    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
                    e = p ** (1 / m2)
                    nits = 10000 * (max(e - c1, 0) / (c2 - c3 * e)) ** (1 / m1)
                    cache[c] = level(nits)
                return cache[c]
            fill(x, y, w, h, ramp)
        elif kind == "tick":
            v = level(SDR_WHITE if value == SDR_WHITE else 60)
            fill(x - 1, y, w, h, lambda c, v=v: v)
    title = ("HDR video · HDR10 (PQ), mastered to 1000 nits" if hdr else
             "SDR video · sRGB, white = 203 nits")
    mask = text_mask(items, title)
    white = level(SDR_WHITE)
    for r in range(H):
        base = r * W
        line = mask[base:base + W]
        if not any(line):
            continue
        row = rows[r]
        for c, a in enumerate(line):
            if a > 96:
                row[2 * c], row[2 * c + 1] = white & 0xFF, white >> 8
    return b"".join(rows)


def ball(nits, hdr):
    """A BALL x BALL disc at this brightness, gray + alpha 16-bit (ya16le), soft 1-pixel edge."""
    v = int(round((pq if hdr else srgb)(nits) * 65535))
    out = bytearray()
    r = BALL / 2
    for y in range(BALL):
        for x in range(BALL):
            d = ((x + 0.5 - r) ** 2 + (y + 0.5 - r) ** 2) ** 0.5
            a = int(65535 * min(1.0, max(0.0, r - d)))
            out += bytes([v & 0xFF, v >> 8, a & 0xFF, a >> 8])
    return bytes(out)


def make(hdr, path):
    raw = path + ".raw"
    with open(raw, "wb") as f:
        f.write(frame(hdr))
    sprites = []
    for i, (nits, _) in enumerate(BALLS):
        sprites.append(f"{path}.ball{i}.raw")
        with open(sprites[-1], "wb") as f:
            f.write(ball(nits, hdr))
    if hdr:
        colour = ["-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                  "-x265-params", "hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:"
                  "colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
                  "WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error"]
    else:
        colour = ["-color_primaries", "bt709", "-color_trc", "iec61966-2-1", "-colorspace", "bt709",
                  "-x265-params", "colorprim=bt709:transfer=iec61966-2-1:colormatrix=bt709:log-level=error"]
    matrix = "bt2020" if hdr else "bt709"
    conv = f"scale=out_range=tv:out_color_matrix={matrix}"
    swing = f"abs(mod(t,{SECONDS})/{SECONDS / 2}-1)"           # 1 -> 0 -> 1 over one loop
    graph = (f"[0:v]{conv},format=yuv420p10le[bg];"
             f"[1:v]{conv},format=yuva420p10le[b0];[2:v]{conv},format=yuva420p10le[b1];"
             f"[bg][b0]overlay=x='(W-w)*{swing}':y={BALLS[0][1]}:format=yuv420p10[o0];"
             f"[o0][b1]overlay=x='(W-w)*(1-{swing})':y={BALLS[1][1]}:format=yuv420p10,format=yuv420p10le")
    looped = ["-f", "rawvideo", "-r", str(FPS), "-stream_loop", "-1"]
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           *looped, "-pix_fmt", "gray16le", "-s", f"{W}x{H}", "-i", raw,
           *looped, "-pix_fmt", "ya16le", "-s", f"{BALL}x{BALL}", "-i", sprites[0],
           *looped, "-pix_fmt", "ya16le", "-s", f"{BALL}x{BALL}", "-i", sprites[1],
           "-t", str(SECONDS), "-filter_complex", graph,
           "-c:v", "libx265", "-preset", "fast", "-crf", "8", *colour, "-color_range", "tv", path]
    try:
        subprocess.run(cmd, check=True)
    finally:
        for f in (raw, *sprites):
            os.remove(f)


def clips():
    """(hdr path, sdr path), made once and cached."""
    os.makedirs(CACHE, exist_ok=True)
    paths = (os.path.join(CACHE, f"chart-v{VERSION}-hdr.mp4"), os.path.join(CACHE, f"chart-v{VERSION}-sdr.mp4"))
    for hdr, path in zip((True, False), paths):
        if not os.path.exists(path):
            make(hdr, path)
    return paths


STATUS = os.path.join(CACHE, "status.txt")
STATUS_COLOUR = {"hdr": "0x949494", "sdr": "0xC0C0C0"}    # about 203 nits in each: the chart's own text level


def font_file():
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}", "Noto Sans"], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 and os.path.exists(out.stdout.strip()) else None
    except (OSError, subprocess.SubprocessError):
        return None


def write_status(text):
    """The line under the chart; ffplay re-reads the file every frame."""
    os.makedirs(CACHE, exist_ok=True)
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, STATUS)


class Configured:
    """Steam's own brightness setting, worked out from the backlight. In SDR they are
    the same; in HDR Steam shows 3x the setting, unless that hits the top."""
    BOOST = 3.0

    def __init__(self, start):
        self.level = start                 # 0-1 of the maximum, as Steam's setting writes it in SDR

    def update(self, mode, reading):
        capped = mode == "hdr" and reading >= 0.99
        if mode == "sdr":
            self.level = reading
        elif not capped and self.level is not None and abs(reading - self.level) > 0.02:
            self.level = reading / self.BOOST
        elif self.level is None:
            self.level = reading
        boost = reading / self.level if mode == "hdr" and self.level else 1.0
        return self.level, boost, capped

    @staticmethod
    def text(mode, level, reading, boost, capped):
        from decksight_lib.menu import steam_pct, pct
        s = f"Brightness {steam_pct(level)} · {pct(round(reading, 2))} backlight"
        if mode == "hdr":
            s += " · boost hit the top" if capped else f" · HDR boost ×{boost:.1f}"
        return s


def game_mode():
    return bool(os.environ.get("GAMESCOPE_WAYLAND_DISPLAY"))


class KdeBrightness:
    """KDE's own brightness slider, read with kscreen-doctor every few seconds (Desktop Mode)."""
    EVERY = 3.0

    def __init__(self):
        self.value, self.next = None, 0.0

    def get(self, now):
        if now >= self.next:
            self.next = now + self.EVERY
            try:
                from decksight_lib import kde
                self.value = kde.slider(kde.Kde().describe())
            except Exception:
                self.value = None
        return self.value

    @staticmethod
    def text(slider, reading):
        from decksight_lib.menu import pct
        return (f"KDE brightness {slider}% · " if slider is not None else "") + f"{pct(round(reading, 2))} backlight"


def play(path, log, font=None, mode="hdr"):
    env = dict(os.environ)
    if game_mode():                                      # Gamescope's HDR layer needs X11 + the WSI layer
        env.setdefault("SDL_VIDEO_DRIVER", "x11")
        env.setdefault("ENABLE_GAMESCOPE_WSI", "1")
    else:                                                # KDE: Wayland, so ffplay can tell KWin the video is PQ
        env["SDL_VIDEODRIVER"] = "wayland"
    vf = []
    if font and os.path.exists(STATUS):
        vf = ["-vf", f"drawtext=fontfile={font}:textfile={STATUS}:reload=1:expansion=none:fontsize=26:"
                     f"fontcolor={STATUS_COLOUR[mode]}:x=(w-tw)/2:y=1022"]
    return subprocess.Popen(["ffplay", "-hide_banner", "-loglevel", "verbose", "-enable_vulkan", "-fs",
                             "-loop", "0", "-an", "-window_title", "DeckSight HDR video"] + vf + [path],
                            env=env, stdout=log, stderr=log)


def run(report, start_level=None):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from decksight_lib.menu import Buttons
    hdr_path, sdr_path = clips()
    report.update({"switches": 0, "shown": []})
    log_path = os.path.expanduser("~/decksight-suite/hdr-video-player.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    events_path = os.path.expanduser(time.strftime("~/decksight-suite/hdr-video-events-%Y%m%d-%H%M%S.log"))
    events = open(events_path, "w", buffering=1)         # line-buffered: survives the app being closed
    t0 = time.monotonic()

    def event(text):
        events.write(f"{time.monotonic() - t0:8.2f} s  {text}\n")

    reopen = []                                          # the menu sends SIGUSR1 if the video lost focus
    signal.signal(signal.SIGUSR1, lambda *_: reopen.append(1))
    report["events_log"] = events_path
    buttons = Buttons()
    event(f"buttons from: {', '.join(buttons.fds.values()) or 'none'}")
    mode, proc, next_read = "hdr", None, 0.0
    configured = Configured(start_level)
    kde_brightness = None if game_mode() else KdeBrightness()
    report["session"] = "Game Mode" if game_mode() else "Desktop Mode"
    first = backlight()
    if first:
        reading = first[0] / first[1]
        configured.level = start_level if start_level is not None else reading
        write_status(Configured.text("sdr", configured.level, reading, 1.0, False) if kde_brightness is None
                     else KdeBrightness.text(kde_brightness.get(time.monotonic()), reading))
    font = font_file()
    event(f"status line font: {font or 'none (no status line)'}")
    try:
        with open(log_path, "w") as log:
            while True:
                if proc is None:
                    proc = play(hdr_path if mode == "hdr" else sdr_path, log, font, mode)
                    report["shown"].append(mode)
                    event(f"started ffplay pid {proc.pid}: {mode}")
                    time.sleep(0.3)
                for b in buttons.poll(time.monotonic()):
                    event(f"button {b}")
                    if b == "B":
                        return report
                    if b == "A":
                        stop(proc, event)
                        proc, mode = None, "sdr" if mode == "hdr" else "hdr"
                        report["switches"] += 1
                if reopen and proc is not None:
                    reopen.clear()
                    event("menu says the video lost focus: reopening it")
                    report["reopened"] = report.get("reopened", 0) + 1
                    stop(proc, event)
                    proc = None
                    continue
                now = time.monotonic()
                if now >= next_read:                          # Steam's HDR boost, as the driver sees it
                    next_read = now + 1.0
                    level = backlight()
                    if level:
                        seen = report.setdefault("backlight_" + mode, [])
                        if not seen or seen[-1] != level[0]:
                            seen.append(level[0])
                        report["backlight_max"] = level[1]
                        reading = level[0] / level[1]
                        if kde_brightness is not None:
                            slider = kde_brightness.get(now)
                            write_status(KdeBrightness.text(slider, reading))
                            if slider is not None:
                                kde_seen = report.setdefault("kde_brightness_" + mode, [])
                                if not kde_seen or kde_seen[-1] != slider:
                                    kde_seen.append(slider)
                        else:
                            conf, boost, capped = configured.update(mode, reading)
                            write_status(Configured.text(mode, conf, reading, boost, capped))
                            steam = report.setdefault("steam_" + mode, [])
                            if not steam or steam[-1] != round(conf, 3):
                                steam.append(round(conf, 3))
                if proc is not None and proc.poll() == 0:          # closed with Esc / q in its window
                    event("ffplay closed by you (Esc / q)")
                    proc = None
                    return report
                if proc is not None and proc.poll() is not None:
                    event(f"ffplay exited by itself, code {proc.returncode}")
                    report["error"] = f"ffplay stopped (code {proc.returncode}); see {log_path}"
                    return report
                time.sleep(0.02)
    finally:
        buttons.close()
        if proc is not None:
            stop(proc, event)
        event("end")
        events.close()
        report["player_log"] = player_summary(log_path)


def stop(proc, event=lambda text: None):
    """Stops a player; kills it if it doesn't stop within 3 s."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        event(f"ffplay pid {proc.pid} ignored the stop: killing it")
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            event(f"ffplay pid {proc.pid} still alive after kill")
            return
    event(f"ffplay pid {proc.pid} stopped, code {proc.returncode}")


def backlight():
    """(brightness, max) of the first backlight device, or None. No root."""
    import glob
    for d in sorted(glob.glob("/sys/class/backlight/*")):
        try:
            with open(f"{d}/brightness") as f, open(f"{d}/max_brightness") as g:
                return int(f.read()), int(g.read())
        except (OSError, ValueError):
            continue
    return None


def player_summary(path):
    """The lines of the player's log that say which swapchain / colour space it got."""
    try:
        with open(path, errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    keys = ("swapchain", "colorspace", "color space", "hdr", "pq", "format:")
    return [l.strip()[:160] for l in lines if any(k in l.lower() for k in keys)][:20]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="hdr_video", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--make-only", action="store_true", help="make the two clips and print their paths")
    parser.add_argument("--json", metavar="FILE", help="write what was shown here")
    parser.add_argument("--start-level", type=float, help="Steam's brightness setting at the start, 0-1 of the maximum")
    a = parser.parse_args(argv)
    if a.make_only:
        print("\n".join(clips()))
        return 0
    report = {}
    try:
        run(report, a.start_level)
    except Exception as e:
        report["error"] = f"{type(e).__name__}: {e}"
    if a.json:
        with open(a.json, "w") as f:
            json.dump(report, f, indent=1)
    print(json.dumps(report, indent=1))
    return 1 if "error" in report else 0


def desktop_main(argv=None):
    """`decksight.py test hdr-video`: the same test in Desktop Mode, from Konsole."""
    parser = argparse.ArgumentParser(prog="decksight.py test hdr-video", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    if os.getuid() == 0:
        sys.exit("run it without sudo: it plays in your KDE session as you")
    if game_mode():
        sys.exit("in Game Mode, use DeckSight Tests (HDR vs SDR) instead")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from decksight_lib import kde
    try:
        state = kde.hdr_state(kde.Kde())
    except Exception as e:                     # not fatal: the video still plays
        state = f"unknown ({e})"
    print(f"KDE HDR: {state}" + {"incapable": " (EDR brightens PQ highlights; Allow EDR must be on)",
                                  "disabled": " (turn on HDR in Display Configuration for real HDR)",
                                  "enabled": ""}.get(state, ""))
    print("Making the clips if needed, then playing full screen. A (or Enter) switches HDR / SDR, "
          "B (or Esc) finishes.")
    report = {"kde_hdr": state}
    try:
        run(report)
    except Exception as e:
        report["error"] = f"{type(e).__name__}: {e}"
    answer = ""
    if report.get("shown"):
        try:
            answer = input("\nIn the HDR video, did the 300 to 1000 nit patches get brighter than in SDR? "
                           "[y/n] ").strip().lower()[:1]
        except EOFError:
            pass
    lines = [time.strftime("%Y-%m-%d %H:%M:%S"), "DeckSight HDR video (Desktop Mode)", f"KDE HDR: {state}",
             "your answer: " + {"y": "brighter in HDR", "n": "no brighter"}.get(answer, "none"),
             "shown: " + " → ".join(report.get("shown", [])), f"switches: {report.get('switches', 0)}"]
    top = report.get("backlight_max")
    for mode in ("sdr", "hdr"):
        if report.get("kde_brightness_" + mode):
            lines.append(f"KDE brightness during {mode.upper()}: "
                         + ", ".join(f"{v}%" for v in report["kde_brightness_" + mode][:6]))
        if top and report.get("backlight_" + mode):
            lines.append(f"backlight during {mode.upper()}: "
                         + ", ".join(f"{100 * v / top:.0f}%" for v in report["backlight_" + mode][:6]))
    if report.get("error"):
        lines.append("error: " + report["error"])
    lines += ["player: " + l for l in report.get("player_log", [])[:10]]
    folder = os.path.expanduser("~/decksight-suite")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("%Y%m%d-%H%M%S-hdr-video.txt"))
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines[3:9]) + f"\n\nsaved to {path}")
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
