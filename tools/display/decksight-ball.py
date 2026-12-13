#!/usr/bin/env python3
"""A bouncing ball for testing refresh rates in Game mode.

Add this file to Steam as a non-Steam game (Desktop mode: Steam > Games >
Add a Non-Steam Game to My Library > Browse, pick this file), start it in
Game mode, and pick the refresh rate in the Quick Access menu (Performance).

On screen:
  - a ball bouncing at a constant speed: steady motion = every frame shown
  - a row of 90 boxes, one lit per frame: a gap or a jump = a missed frame
  - top left, large digits: measured refresh rate (Hz), then missed frames
    in the last 10 seconds. Green = none missed, red = some.

Quit: B or Start on the controller, Escape on a keyboard, or the Steam menu.
A summary (per-second rate and misses) is saved to
~/decksight-dsc/ball-<date>-<time>.txt.

Uses only the system SDL2 library (no Python packages needed).
"""

import ctypes
import datetime
import math
import os
import struct
import sys

SDL_INIT_VIDEO, SDL_INIT_GAMECONTROLLER = 0x20, 0x2000
SDL_WINDOW_FULLSCREEN_DESKTOP = 0x1001
SDL_RENDERER_ACCELERATED, SDL_RENDERER_PRESENTVSYNC = 0x2, 0x4
SDL_QUIT, SDL_KEYDOWN = 0x100, 0x300
SDL_CONTROLLERBUTTONDOWN, SDL_CONTROLLERDEVICEADDED = 0x651, 0x653
SDLK_ESCAPE, SDLK_q = 27, ord("q")
BUTTON_B, BUTTON_START = 1, 6
BOXES = 90
WINDOW_S = 10.0                      # "missed in the last N seconds"

# 7-segment digits: segments a b c d e f g
SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd",
            "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g", " ": ""}


class Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("w", ctypes.c_int), ("h", ctypes.c_int)]


def load_sdl():
    for name in ("libSDL2-2.0.so.0", "libSDL2-2.0.so", "libSDL2.so"):
        try:
            sdl = ctypes.CDLL(name)
            break
        except OSError:
            continue
    else:
        sys.exit("SDL2 not found")
    sdl.SDL_CreateWindow.restype = ctypes.c_void_p
    sdl.SDL_CreateWindow.argtypes = [ctypes.c_char_p] + [ctypes.c_int] * 4 + [ctypes.c_uint32]
    sdl.SDL_CreateRenderer.restype = ctypes.c_void_p
    sdl.SDL_CreateRenderer.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
    sdl.SDL_SetRenderDrawColor.argtypes = [ctypes.c_void_p] + [ctypes.c_uint8] * 4
    sdl.SDL_RenderClear.argtypes = [ctypes.c_void_p]
    sdl.SDL_RenderFillRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(Rect)]
    sdl.SDL_RenderFillRects.argtypes = [ctypes.c_void_p, ctypes.POINTER(Rect), ctypes.c_int]
    sdl.SDL_RenderPresent.argtypes = [ctypes.c_void_p]
    sdl.SDL_GetRendererOutputSize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                              ctypes.POINTER(ctypes.c_int)]
    sdl.SDL_GetPerformanceCounter.restype = ctypes.c_uint64
    sdl.SDL_GetPerformanceFrequency.restype = ctypes.c_uint64
    sdl.SDL_GetError.restype = ctypes.c_char_p
    sdl.SDL_GameControllerOpen.restype = ctypes.c_void_p
    sdl.SDL_SetHint.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    sdl.SDL_DestroyRenderer.argtypes = [ctypes.c_void_p]
    sdl.SDL_DestroyWindow.argtypes = [ctypes.c_void_p]
    return sdl


def digit_rects(text, x, y, size):
    """7-segment rectangles for text; size = digit height."""
    w, t = size // 2, max(2, size // 9)
    half = size // 2
    rects = []
    for ch in text:
        segs = SEGMENTS.get(ch, "")
        for s in segs:
            rects.append({"a": (x, y, w, t), "b": (x + w - t, y, t, half), "c": (x + w - t, y + half, t, half),
                          "d": (x, y + size - t, w, t), "e": (x, y + half, t, half), "f": (x, y, t, half),
                          "g": (x, y + half - t // 2, w, t)}[s])
        x += w + size // 4
    return rects


class Stats:
    """Frame intervals -> measured rate and missed frames."""

    def __init__(self):
        self.times, self.missed_at, self.seconds = [], [], []
        self.second_start, self.second_frames, self.second_missed = None, 0, 0

    def frame(self, now):
        if self.times:
            interval = now - self.times[-1]
            nominal = self.nominal()
            if nominal and interval > 1.5 * nominal:
                missed = round(interval / nominal) - 1
                self.missed_at += [now] * missed
                self.second_missed += missed
        self.times.append(now)
        self.times = self.times[-240:]
        if self.second_start is None:
            self.second_start = now
        self.second_frames += 1
        if now - self.second_start >= 1.0:
            self.seconds.append((self.second_frames / (now - self.second_start), self.second_missed))
            self.second_start, self.second_frames, self.second_missed = now, 0, 0
        self.missed_at = [t for t in self.missed_at if now - t <= WINDOW_S]

    def nominal(self):
        """Median frame interval over the last frames (robust to misses)."""
        if len(self.times) < 10:
            return None
        intervals = sorted(b - a for a, b in zip(self.times, self.times[1:]))
        return intervals[len(intervals) // 2]

    def rate(self):
        n = self.nominal()
        return 1 / n if n else 0.0


def main(argv=None):
    args = argv if argv is not None else sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    frames_limit = int(args[args.index("--frames") + 1]) if "--frames" in args else None
    sdl = load_sdl()
    sdl.SDL_SetHint(b"SDL_RENDER_VSYNC", b"1")
    if sdl.SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0:
        sys.exit(f"SDL_Init: {sdl.SDL_GetError().decode()}")
    window = sdl.SDL_CreateWindow(b"DeckSight ball test", 0, 0, 1920, 1080, SDL_WINDOW_FULLSCREEN_DESKTOP)
    if not window:
        sys.exit(f"SDL_CreateWindow: {sdl.SDL_GetError().decode()}")
    renderer = sdl.SDL_CreateRenderer(window, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC) \
        or sdl.SDL_CreateRenderer(window, -1, 0)
    if not renderer:
        sys.exit(f"SDL_CreateRenderer: {sdl.SDL_GetError().decode()}")
    for i in range(sdl.SDL_NumJoysticks()):
        if sdl.SDL_IsGameController(i):
            sdl.SDL_GameControllerOpen(i)
    width, height = ctypes.c_int(), ctypes.c_int()
    freq = sdl.SDL_GetPerformanceFrequency()
    event = (ctypes.c_ubyte * 64)()
    stats = Stats()
    start = sdl.SDL_GetPerformanceCounter() / freq
    x, y, vx, vy = 200.0, 200.0, 900.0, 640.0           # pixels per second
    last, frame, running = start, 0, True
    while running:
        while sdl.SDL_PollEvent(event):
            kind = struct.unpack_from("<I", event)[0]
            if kind == SDL_QUIT:
                running = False
            elif kind == SDL_KEYDOWN and struct.unpack_from("<i", event, 20)[0] in (SDLK_ESCAPE, SDLK_q):
                running = False
            elif kind == SDL_CONTROLLERBUTTONDOWN and event[12] in (BUTTON_B, BUTTON_START):
                running = False
            elif kind == SDL_CONTROLLERDEVICEADDED:
                sdl.SDL_GameControllerOpen(struct.unpack_from("<i", event, 8)[0])
        now = sdl.SDL_GetPerformanceCounter() / freq
        dt, last = min(now - last, 0.1), now
        sdl.SDL_GetRendererOutputSize(renderer, ctypes.byref(width), ctypes.byref(height))
        w, h = width.value, height.value
        radius = max(20, h // 14)
        x, y = x + vx * dt, y + vy * dt
        if x < radius or x > w - radius:
            vx, x = -vx, min(max(x, radius), w - radius)
        if y < radius or y > h - radius:
            vy, y = -vy, min(max(y, radius), h - radius)

        sdl.SDL_SetRenderDrawColor(renderer, 24, 24, 28, 255)
        sdl.SDL_RenderClear(renderer)
        # frame ticker: one box per frame along the bottom
        box = max(4, w // (BOXES + 10))
        top = h - box * 3
        sdl.SDL_SetRenderDrawColor(renderer, 60, 60, 70, 255)
        outline = (Rect * BOXES)(*[Rect(box * 5 + i * box, top, box - 2, box) for i in range(BOXES)])
        sdl.SDL_RenderFillRects(renderer, outline, BOXES)
        sdl.SDL_SetRenderDrawColor(renderer, 255, 210, 0, 255)
        lit = Rect(box * 5 + (frame % BOXES) * box, top, box - 2, box)
        sdl.SDL_RenderFillRect(renderer, ctypes.byref(lit))
        # ball: horizontal spans of a circle
        spans = []
        for dy in range(-radius, radius + 1, 2):
            half = int(math.sqrt(max(radius * radius - dy * dy, 0)))
            spans.append(Rect(int(x) - half, int(y) + dy, 2 * half, 2))
        sdl.SDL_SetRenderDrawColor(renderer, 240, 240, 240, 255)
        sdl.SDL_RenderFillRects(renderer, (Rect * len(spans))(*spans), len(spans))
        # rate and misses
        missed = len(stats.missed_at)
        size = h // 8
        rects = digit_rects(f"{stats.rate():3.0f}", size // 2, size // 2, size) + \
            digit_rects(f"{min(missed, 999):3d}", size // 2, size // 2 + size * 3 // 2, size)
        if missed:
            sdl.SDL_SetRenderDrawColor(renderer, 255, 60, 60, 255)
        else:
            sdl.SDL_SetRenderDrawColor(renderer, 60, 230, 90, 255)
        sdl.SDL_RenderFillRects(renderer, (Rect * len(rects))(*[Rect(*r) for r in rects]), len(rects))
        sdl.SDL_RenderPresent(renderer)

        stats.frame(sdl.SDL_GetPerformanceCounter() / freq)
        frame += 1
        if frames_limit and frame >= frames_limit:
            running = False

    elapsed = sdl.SDL_GetPerformanceCounter() / freq - start
    sdl.SDL_DestroyRenderer(renderer)
    sdl.SDL_DestroyWindow(window)
    sdl.SDL_Quit()
    total_missed = sum(m for _, m in stats.seconds)
    lines = [f"decksight-ball {datetime.datetime.now().isoformat(timespec='seconds')}",
             f"ran {elapsed:.1f} s, {frame} frames, size {width.value}x{height.value}",
             f"missed frames: {total_missed} in {len(stats.seconds)} whole seconds",
             "per second (rate Hz, missed):"]
    lines += [f"  {i + 1:4d}  {r:6.2f}  {m}" for i, (r, m) in enumerate(stats.seconds)]
    folder = os.path.expanduser("~/decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, datetime.datetime.now().strftime("ball-%Y%m%d-%H%M%S.txt"))
    with open(path, "x") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:3]) + f"\nsaved to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
