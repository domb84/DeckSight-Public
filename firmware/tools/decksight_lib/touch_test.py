"""Touch-vs-blanking-timing test (Desktop Mode, no Game Mode needed, no second
screen needed - everything is drawn on the Deck's own OLED panel).

Cycles the eDP panel through a list of named h/v blanking timings (direct DRM
modesets on a spare console, like refresh.py's main test), 20 s each (or
until skipped), drawing a paint trail under your finger so jitter/phantom
touches are obvious by eye, plus a row of tap-test buttons and a drag/scroll
zone, since scrolling was reported as the most faulty gesture. Press B to
skip to the next timing early (for a black screen, or just to move on).
Always reverts to the known-good 80 Hz timing between candidates and at the
end, including on a crash (a watchdog process restores the desktop VT).

Candidates: the known-good 80 Hz and known-broken 90 Hz controls, then a
sweep of 81-86 Hz that keeps BOTH the known-good vertical timing (3/14/61,
untouched - shrinking that is what caused the black screens in the first
sweep) AND the known-good horizontal front-porch/sync (48/32, also
untouched) exactly as they are at 80 Hz, trimming only the horizontal back
porch by the minimum needed to reach the pixel-clock ceiling at each rate.
This is informed by the AYN Odin 2 Portal's ICNA3512 panel driver (the same
panel IC), whose own 60-144 Hz mode table never touches horizontal timing at
all and only shrinks vertical blanking - the opposite axis from the first
sweep here. Its clock budget is ~355 MHz at 120 Hz vs this bridge's ~200 MHz
ceiling, so its exact numbers don't transfer, but the axis priority does:
87 Hz+ would need to cut into the horizontal sync pulse itself (not just
back porch) to fit under the clock ceiling, which is new, untested territory
- capped at 86 Hz here until the lower rates are mapped.
"""

import ctypes
import fcntl
import glob
import math
import os
import struct
import subprocess
import sys
import time

WINDOW_SECONDS = 20
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT = 0
ABS_MT_SLOT, ABS_MT_TRACKING_ID = 0x2F, 0x39
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x35, 0x36
QUIT_KEYS = (1, 16, 116)                       # Esc, Q, power - NOT B (that skips, see SKIP_KEYS)
SKIP_KEYS = (305,)                             # B button
TOUCH_DEVICE_NAME = "FTS3528:00 2808:1015"
DOT_RADIUS = 4
DOT_RGB = (255, 60, 220)

N_BUTTONS = 5
BUTTON_COLS = (24, 260)                        # native-framebuffer column band for the button strip
SCROLL_COLS = (300, 780)                       # native-framebuffer column band for the scroll/drag zone
BUTTON_OFF_RGB, BUTTON_ON_RGB = (60, 60, 90), (40, 220, 90)
BUTTON_GAP = 10
TICK_SPACING = 60
TICK_RGB = (70, 130, 200)
TAP_MAX_MOVE, TAP_MAX_SECONDS = 60, 0.6

# (name, hz, (h_fp, h_sync, h_bp), (v_fp, v_sync, v_bp))
# Kept small on purpose: the known-good control, the known-bad control, the highest Hz confirmed
# working so far, then just the new candidate(s) being tried. Once a new one is confirmed
# working, move IT into the anchor slot and drop the rest. Recipe so far, found by testing: keep
# both axes' front-porch/sync exactly as 80 Hz has them (every black screen so far came from
# cutting a sync pulse or going to a zero back porch, never from the back porch size itself or
# from raising the clock), and spend the higher refresh rate's extra clock on shrinking back
# porch - horizontal first (clean up to its floor), then vertical (also clean, once its back
# porch stayed above 0).
CANDIDATES = [
    ("control: known-good 80Hz", 80, (48, 32, 80), (3, 14, 61)),
    # 90Hz's original known-broken control (8/16/16, 3/14/43 - bad touch) is dropped from here;
    # it's already recorded in TOUCH-TIMING-RESULTS.md and doesn't need re-testing.
    # 89Hz confirmed: zero v back porch was the real fault, not clock level (201.834MHz worked
    # fine) - so the ceiling is higher than the 200MHz kept to before. Anchor, not the old 88Hz.
    ("sweep: 89Hz (v back = 18, not 0)", 89, (48, 32, 0), (3, 14, 18)),
    # 90Hz has now failed on touch (not a black screen) by two different routes: raising the
    # clock to 204.1MHz with h untouched, and trimming h sync (32->19) at the SAME clock as the
    # working 89Hz - and that same h-sync cut was confirmed FINE at 89Hz, isolating the cause to
    # the 90Hz rate itself, not the sync cut. See TOUCH-TIMING-RESULTS.md for the full table.
    # Vertical turns out fragile: any change there (sync cut, or even just front porch 3->1)
    # corrupted the picture, same as a too-small back porch - so (3, 14, 18) is the only proven
    # vertical shape and shouldn't be touched again. Horizontal tolerates changes fine
    # (picture-wise): sync cut, front-porch cut, and raising the clock all displayed cleanly up
    # to 204.1MHz - but every route to exactly 90Hz still gave bad touch regardless of which part
    # of horizontal absorbed it. Mapping whether that's a sharp cliff at 90 or gradual: same safe
    # v (3,14,18), same safe clock as the working 89Hz (~201.8MHz), h front porch stepped down
    # from the working 48 towards 90Hz's 35 in stages.
    # 89.3/89.6/89.9Hz (recorded in TOUCH-TIMING-RESULTS.md): touch degraded GRADUALLY as h
    # front porch shrank towards 90Hz's value, not a sharp cliff right at 90 - consistent with
    # blanking TIME being the real driver. But that conflicts with the clock-raised 90Hz
    # candidate, which had even MORE blanking (80px, more than 89.3Hz's 76px) and was still bad
    # - so rate, clock, and blanking have all been moving together and none is isolated yet.
    # Both the 85Hz probes (tight blanking at a low clock; generous blanking at 90Hz's elevated
    # clock) and the 91Hz probe (past 90, still bad touch) are done - all recorded in
    # TOUCH-TIMING-RESULTS.md. Confirmed: neither blanking time nor raw clock frequency, on their
    # own, cause bad touch - it's specifically the refresh rate value, in a band spanning at least
    # ~89.6-91Hz, that does. 89Hz/89.3Hz remain the highest confirmed-clean rates.
    # Tested: adding a real back porch at 90Hz (209.3MHz) didn't help - it CORRUPTED the picture
    # (the first 90Hz candidate to do that, rather than just give bad touch). See
    # TOUCH-TIMING-RESULTS.md. Nothing queued - researching whether this refresh-rate-band touch
    # issue is a known problem on other bridges/panels before deciding the next move.
    # E29 (2026-12-13): the panel-side lead. 90Hz back in as the known-bad control, by the route
    # that keeps the working 89Hz's clock (201.82MHz) and vertical: h sync 32->19. Bad touch on
    # Fix v3.3; run it once per `decksight.py panel-write select ...` preset.
    ("E29 check: 90Hz (h sync 19; bad touch on Fix v3.3)", 90, (48, 19, 0), (3, 14, 18)),
]


# --touch-set blanking90 (2026-12-13): with the panel's oscillator trim (CE 06) the 90 Hz noise
# dropped ~20x, so blanking can be re-measured with the noise line. Only 90 Hz shapes that
# showed a normal picture in the earlier sweeps (TOUCH-TIMING-RESULTS.md "90 Hz attempts"),
# none above the proven 204.1 MHz.
BLANKING90 = [                    # no 80 Hz control: it read 0 spikes in every run
    ("90Hz A: reference (h sync 19)", 90, (48, 19, 0), (3, 14, 18)),
    ("90Hz B: h front porch 35", 90, (35, 32, 0), (3, 14, 18)),
    ("90Hz C: 80 Hz's h, clock 204.1", 90, (48, 32, 0), (3, 14, 18)),
]
# Dropped after the first run (2026-12-13): D (8/16/16, 3/14/43, 1980 lines) 71.5 and E (8/16/24,
# 3/14/29, 1966 lines) 77.3 spikes per 1000, ~25x worse than A-C with the trim.
# --touch-set linerate (2026-12-17): is it the LINE rate, not the refresh rate? The touch chip's
# drive clock is 50-400 kHz, typ. 150 (FT3519T datasheet). The bad band, 89.6-91 Hz x 1955 lines,
# is a line rate of 175-178 kHz; clean 89.3 Hz is 174.6. Every earlier probe away from 90 Hz kept
# ~1955 lines (<= 166 kHz), so a 176 kHz line rate at another refresh rate was never tried. If
# this theory is right, the two 176 kHz rows go bad and the two 85 Hz controls stay clean.
LINERATE = [
    ("85Hz control: Game Mode's shape (166 kHz lines)", 85, (48, 32, 15), (3, 14, 19)),
    ("85Hz control: short h, 1956 lines (166 kHz)", 85, (8, 16, 16), (3, 14, 19)),
    ("85Hz, 2070 lines = 90Hz's 176 kHz line rate", 85, (8, 16, 16), (3, 14, 133)),
    ("80Hz, 2199 lines = 90Hz's 176 kHz line rate", 80, (8, 16, 16), (3, 14, 262)),
]
# --touch-set harmonic (2026-12-17): linerate confirmed 176 kHz lines break touch at any refresh
# rate. Game Mode goes down to 40 Hz, and 45 Hz x 1956 lines = 88 kHz, exactly half: the panel's
# line switching has a 2x harmonic at 176 kHz. Game Mode's vertical (3/14/19) at 40-50 Hz.
HARMONIC = [
    ("40Hz control (78 kHz lines)", 40, (48, 32, 80), (3, 14, 19)),
    ("45Hz = 88 kHz lines, half of 176", 45, (48, 32, 80), (3, 14, 19)),
    ("50Hz control (98 kHz lines)", 50, (48, 32, 80), (3, 14, 19)),
]
SETS = {"default": CANDIDATES, "blanking90": BLANKING90, "linerate": LINERATE, "harmonic": HARMONIC}

def report_rate(times):
    """The touch chip's report rate while a finger was down: the median gap
    between reports (gaps over 50 ms are lifts, left out), and the spread."""
    gaps = sorted(b - a for a, b in zip(times, times[1:]) if 0 < b - a < 0.05)
    if len(gaps) < 20:
        return f"touch reports: {len(times)} (too few to measure a rate: hold a finger down for a few seconds)"
    median = gaps[len(gaps) // 2]
    low, high = gaps[len(gaps) // 10], gaps[len(gaps) * 9 // 10]
    return (f"touch reports: {len(times)}, rate {1 / median:.1f}/s (median gap {median * 1000:.2f} ms; "
            f"10-90%: {low * 1000:.2f}-{high * 1000:.2f} ms)")


SPIKE_PX = 15          # a report this far off the line through its neighbours is a misread
SHORT_CONTACT_S = 0.08 # contacts shorter than this are flickers (a real tap lasts longer)


def touch_noise(frames):
    """Misread counts from the reports of one window. frames: [(t, {slot: (x, y)})]
    in framebuffer pixels, one per report while touched. Per contact (a slot seen
    in consecutive reports): jitter = each point's distance from the midpoint of
    its neighbours (smooth moves give ~0, so it works while drawing or holding);
    spikes = runs of jitter over SPIKE_PX (one per misread); flickers = contacts under SHORT_CONTACT_S;
    extra = reports with more than one contact (only meaningful with one finger)."""
    contacts, open_ = [], {}
    for t, points in frames:
        for slot in list(open_):
            if slot not in points:
                contacts.append(open_.pop(slot))
        for slot, xy in points.items():
            open_.setdefault(slot, []).append((t, xy))
    contacts += open_.values()
    jitter, spikes = [], 0
    for c in contacts:
        over = False
        for (_, a), (_, b), (_, d) in zip(c, c[1:], c[2:]):
            j = math.hypot(b[0] - (a[0] + d[0]) / 2, b[1] - (a[1] + d[1]) / 2)
            jitter.append(j)
            spikes += j > SPIKE_PX and not over      # one bad report upsets its neighbours too: count runs
            over = j > SPIKE_PX
    flickers = sum(1 for c in contacts if c[-1][0] - c[0][0] < SHORT_CONTACT_S)
    extra = sum(1 for _, points in frames if len(points) > 1)
    if len(jitter) < 20:
        return "noise: too few reports (hold or slide one finger for most of the window)"
    jitter.sort()
    per_k = spikes * 1000 / len(jitter)
    return (f"noise: {len(contacts)} contacts, {flickers} flickers (<{SHORT_CONTACT_S * 1000:.0f} ms), "
            f"{extra} reports with 2+ contacts; jitter median {jitter[len(jitter) // 2]:.1f} px, "
            f"95% {jitter[len(jitter) * 95 // 100]:.1f} px; spikes >{SPIKE_PX} px: {spikes} ({per_k:.1f} per 1000)")


class Skip(Exception):
    pass


def build_mode(mc, hz, h, v):
    h_fp, h_sync, h_bp = h
    v_fp, v_sync, v_bp = v
    ht = mc.H_ACTIVE + h_fp + h_sync + h_bp
    vt = mc.V_ACTIVE + v_fp + v_sync + v_bp
    m = mc.ModeInfo()
    m.clock = round(ht * vt * hz / 1000)
    m.hdisplay, m.hsync_start = mc.H_ACTIVE, mc.H_ACTIVE + h_fp
    m.hsync_end, m.htotal = mc.H_ACTIVE + h_fp + h_sync, ht
    m.vdisplay, m.vsync_start = mc.V_ACTIVE, mc.V_ACTIVE + v_fp
    m.vsync_end, m.vtotal = mc.V_ACTIVE + v_fp + v_sync, vt
    m.vrefresh = round(hz)          # ctypes u32 field - the real rate is clock/htotal/vtotal, this is cosmetic
    m.flags = mc.DRM_MODE_FLAG_PHSYNC | mc.DRM_MODE_FLAG_PVSYNC
    m.type = mc.DRM_MODE_TYPE_USERDEF
    m.name = f"{mc.H_ACTIVE}x{mc.V_ACTIVE}".encode()
    return m


def find_touch_device():
    for path in sorted(glob.glob("/dev/input/event*")):
        dev = os.path.basename(path)
        try:
            name = open(f"/sys/class/input/{dev}/device/name").read().strip()
        except OSError:
            continue
        if name == TOUCH_DEVICE_NAME:
            return path
    raise RuntimeError(f"touchscreen ({TOUCH_DEVICE_NAME}) not found under /dev/input")


def get_absinfo(fd, code):
    EVIOCGABS = (2 << 30) | (24 << 16) | (ord("E") << 8) | (0x40 + code)
    buf = bytearray(24)
    fcntl.ioctl(fd, EVIOCGABS, buf, True)
    value, minimum, maximum, fuzz, flat, resolution = struct.unpack("<iiiiii", buf)
    return maximum


class TouchInput:
    """Raw multitouch (protocol B) positions, mapped to framebuffer pixels, by slot
    (so callers can tell a continuing drag from a new touch, and notice a release)."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.fd = os.open(find_touch_device(), os.O_RDONLY | os.O_NONBLOCK)
        self.xmax = get_absinfo(self.fd, ABS_MT_POSITION_X) or 1
        self.ymax = get_absinfo(self.fd, ABS_MT_POSITION_Y) or 1
        self.swap = self.xmax > self.ymax          # device reports landscape, panel buffer is portrait
        self.slot = 0
        self.raw = {}             # slot -> [x, y]
        self.reports = []         # kernel times of SYN_REPORTs while a finger is down
        self.frames = []          # (kernel time, {slot: (fx, fy)}) per SYN_REPORT while touched

    def close(self):
        os.close(self.fd)

    def map_point(self, x, y):
        if self.swap:
            x, y = y, x
            xmax, ymax = self.ymax, self.xmax
        else:
            xmax, ymax = self.xmax, self.ymax
        fx = min(self.w - 1, max(0, round(x / xmax * (self.w - 1))))
        fy = min(self.h - 1, max(0, round(y / ymax * (self.h - 1))))
        return fx, fy

    def poll(self, event_struct):
        """{slot: (fx, fy)} of currently-down touches (framebuffer coords)."""
        try:
            data = os.read(self.fd, event_struct.size * 64)
        except (BlockingIOError, OSError):
            data = b""
        size = event_struct.size
        for off in range(0, len(data) - size + 1, size):
            sec, usec, typ, code, val = event_struct.unpack_from(data, off)
            if typ == EV_SYN and code == SYN_REPORT and self.raw:
                self.reports.append(sec + usec / 1e6)       # kernel time of each report while touched
                self.frames.append((sec + usec / 1e6,
                                    {slot: self.map_point(x, y) for slot, (x, y) in self.raw.items()}))
            if typ != EV_ABS:
                continue
            if code == ABS_MT_SLOT:
                self.slot = val
            elif code == ABS_MT_TRACKING_ID:
                if val == -1:
                    self.raw.pop(self.slot, None)
                else:
                    self.raw.setdefault(self.slot, [0, 0])
            elif code == ABS_MT_POSITION_X:
                self.raw.setdefault(self.slot, [0, 0])[0] = val
            elif code == ABS_MT_POSITION_Y:
                self.raw.setdefault(self.slot, [0, 0])[1] = val
        return {slot: self.map_point(x, y) for slot, (x, y) in self.raw.items()}


def fill_rect(mem, pitch, x0, x1, y0, y1, rgb):
    from .refresh import pixel
    x0, x1, y0, y1 = max(0, x0), max(x0, x1), max(0, y0), max(y0, y1)
    line = pixel(rgb) * (x1 - x0)
    for row in range(y0, y1):
        at = row * pitch + 4 * x0
        mem[at:at + 4 * (x1 - x0)] = line


def plot_dot(mem, pitch, w, h, x, y, rgb):
    fill_rect(mem, pitch, max(0, x - DOT_RADIUS), min(w, x + DOT_RADIUS + 1),
              max(0, y - DOT_RADIUS), min(h, y + DOT_RADIUS + 1), rgb)


def clear_black(canvas):
    from .refresh import pixel
    pad = bytes(canvas.pitch - 4 * canvas.w)
    black = pixel((0, 0, 0)) * canvas.w + pad
    for y in range(canvas.h):
        canvas.buf[y * canvas.pitch:(y + 1) * canvas.pitch] = black


def button_rect(h, idx):
    x0, x1 = BUTTON_COLS
    band = h // N_BUTTONS
    y0, y1 = idx * band + BUTTON_GAP, (idx + 1) * band - BUTTON_GAP
    return x0, x1, y0, y1


def button_index(h, fy):
    band = h // N_BUTTONS
    return min(N_BUTTONS - 1, max(0, fy // band))


def in_band(cols, fx):
    return cols[0] <= fx <= cols[1]


def draw_buttons(mem, pitch, h, pressed):
    for idx in range(N_BUTTONS):
        x0, x1, y0, y1 = button_rect(h, idx)
        fill_rect(mem, pitch, x0, x1, y0, y1, BUTTON_ON_RGB if pressed.get(idx) else BUTTON_OFF_RGB)


def draw_scroll_zone(mem, pitch, h, offset):
    x0, x1 = SCROLL_COLS
    fill_rect(mem, pitch, x0, x1, 0, h, (20, 20, 30))
    start = -(offset % TICK_SPACING)
    y = start
    while y < h:
        if 0 <= y < h:
            fill_rect(mem, pitch, x0, x1, int(y), min(h, int(y) + 4), TICK_RGB)
        y += TICK_SPACING


def run(rs, a):
    from . import drm as mc
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-touch-test",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])

    vt = a.vt
    CANDIDATES = SETS[getattr(a, "touch_set", None) or "default"]
    print(f"{len(CANDIDATES)} timings, {WINDOW_SECONDS} s each "
          f"(about {len(CANDIDATES) * WINDOW_SECONDS / 60:.1f} min), all shown on the Deck's own panel - "
          "no second screen needed. Touch/scroll/draw/tap buttons during each window; press B to skip a "
          "timing early (e.g. a black screen). Esc/Q/power stops the whole test.")
    orig_vt = mc.active_vt()
    gettys = [f"getty@tty{vt}.service", f"autovt@tty{vt}.service"]
    subprocess.Popen(["sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; "
                                  f"systemctl unmask --runtime {' '.join(gettys)} >/dev/null 2>&1; chvt {orig_vt}"],
                     start_new_session=True)
    subprocess.run(["systemctl", "mask", "--runtime", *gettys], capture_output=True)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)
    subprocess.run(["chvt", str(vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)

    class Legend(mc.Console):
        LEGEND = ("DeckSight touch/blanking timing test (see the Deck's own screen for details)\r\n"
                  "  SKIP timing: B button      STOP: Esc / Q / power / Ctrl+Alt+F1\r\n\r\n")

    fd = screen = saved = console = touch = conn_id = crtc_id = None
    results = []
    mailbox = None
    if getattr(a, "read_timing", False):
        from . import bridge as flash
        mailbox = flash.Mailbox()
        flash.preflight(mailbox)
    inputs = mc.open_inputs()
    try:
        console = Legend(vt)
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        if mc.drm.drmSetMaster(fd):
            raise OSError(ctypes.get_errno(), "drmSetMaster failed (is KWin still active on this console?)")
        conn_id, crtc_id, _ = mc.find_edp(fd)
        saved_p = mc.drm.drmModeGetCrtc(fd, crtc_id)
        saved = saved_p.contents if saved_p else None
        screen = rs.Screen(mc, fd, mc.H_ACTIVE, mc.V_ACTIVE, a.flip_text)
        touch = TouchInput(mc.H_ACTIVE, mc.V_ACTIVE)
        print("touch input from: " + TOUCH_DEVICE_NAME)
        connc = ctypes.c_uint32(conn_id)
        for i, (name, hz, h, v) in enumerate(CANDIDATES, 1):
            results.append(f"[{i}/{len(CANDIDATES)}] {name} ({hz} Hz)")
            canvas = screen.bufs[0]["canvas"]
            mem, pitch, w, cv_h = screen.bufs[0]["mem"], canvas.pitch, canvas.w, canvas.h
            clear_black(canvas)
            mode = build_mode(mc, hz, h, v)
            h_fp, h_sync, h_bp = h
            v_fp, v_sync, v_bp = v
            canvas.text(f"[{i}/{len(CANDIDATES)}] {name}", 2, (255, 255, 255), 20, 20)
            canvas.text(f"{hz}Hz {mode.htotal}x{mode.vtotal} {mode.clock / 1000:.1f}MHz", 2,
                       (200, 200, 200), 20, 60)
            canvas.text(f"H {h_fp}/{h_sync}/{h_bp}  V {v_fp}/{v_sync}/{v_bp}", 2, (200, 200, 200), 20, 100)
            canvas.text("B = skip", 2, (255, 200, 60), 20, 140)
            draw_buttons(mem, pitch, cv_h, {})
            draw_scroll_zone(mem, pitch, cv_h, 0)
            rc = mc.drm.drmModeSetCrtc(fd, crtc_id, screen.bufs[0]["fb"], 0, 0, ctypes.byref(connc), 1,
                                       ctypes.byref(mode))
            status = f"[{i}/{len(CANDIDATES)}] {name}: {hz} Hz h={h} v={v} clock={mode.clock / 1000:.1f} MHz"
            if rc:
                status += f"  -- REJECTED by the kernel: {os.strerror(ctypes.get_errno())}"
                print(status)
                console.write(status + "\n")
                time.sleep(2)
                continue
            print(status)
            console.write(status + "\n")
            touch.reports = []
            touch.frames = []
            taps = [0] * N_BUTTONS
            downs = [0] * N_BUTTONS       # raw touch-downs seen on this button, incl. mid-hold retracks
            pressed = {}                 # button idx -> True, for the highlight
            press_start = {}             # slot -> (t, fx, fy, idx)
            scroll_last = {}             # slot -> last fy, for drag delta
            scroll_offset = 0
            prev_touches = {}
            last_shown_taps = last_shown_downs = last_shown_offset = None
            end = time.time() + WINDOW_SECONDS
            try:
                while time.time() < end:
                    if mc.active_vt() != vt:
                        raise mc.VTChanged()
                    touches = touch.poll(mc.EVENT)
                    now = time.time()
                    for slot, (fx, fy) in touches.items():
                        plot_dot(mem, pitch, w, cv_h, fx, fy, DOT_RGB)
                        if slot not in prev_touches:
                            if in_band(BUTTON_COLS, fx):
                                idx = button_index(cv_h, fy)
                                press_start[slot] = (now, fx, fy, idx)
                                downs[idx] += 1               # every touch-down, even a mid-hold retrack
                                pressed[idx] = True
                                draw_buttons(mem, pitch, cv_h, pressed)
                            elif in_band(SCROLL_COLS, fx):
                                scroll_last[slot] = fy
                        elif slot in scroll_last:
                            scroll_offset += fy - scroll_last[slot]
                            scroll_last[slot] = fy
                            draw_scroll_zone(mem, pitch, cv_h, scroll_offset)
                    for slot in list(prev_touches):
                        if slot in touches:
                            continue
                        scroll_last.pop(slot, None)
                        if slot in press_start:
                            t0, sx, sy, idx = press_start.pop(slot)
                            lx, ly = prev_touches[slot]
                            if math.hypot(lx - sx, ly - sy) < TAP_MAX_MOVE and now - t0 < TAP_MAX_SECONDS:
                                taps[idx] += 1
                            pressed.pop(idx, None)
                            draw_buttons(mem, pitch, cv_h, pressed)
                    prev_touches = touches
                    if taps != last_shown_taps:
                        canvas.screen_rect(20, 180, 500, 32, (0, 0, 0))
                        canvas.text("taps: " + " ".join(str(t) for t in taps), 2, (255, 255, 255), 20, 180)
                        last_shown_taps = list(taps)
                    if downs != last_shown_downs:
                        canvas.screen_rect(20, 220, 500, 32, (0, 0, 0))
                        canvas.text("downs: " + " ".join(str(t) for t in downs), 2, (255, 180, 180), 20, 220)
                        last_shown_downs = list(downs)
                    if scroll_offset != last_shown_offset:
                        canvas.screen_rect(20, 260, 500, 32, (0, 0, 0))
                        canvas.text(f"scroll: {scroll_offset:+d}", 2, (255, 255, 255), 20, 260)
                        last_shown_offset = scroll_offset
                    for keyfd in list(inputs):
                        data = mc.read_events(inputs, keyfd)
                        size = mc.EVENT.size
                        for off in range(0, len(data) - size + 1, size):
                            _, _, typ, code, val = mc.EVENT.unpack_from(data, off)
                            if typ == EV_KEY and val == 1:
                                if code in QUIT_KEYS:
                                    raise rs.Quit()
                                if code in SKIP_KEYS:
                                    raise Skip()
                    time.sleep(0.02)
            except Skip:
                print("   skipped")
            if mailbox is not None:
                try:
                    for line in read_timing(mailbox):
                        print("   timing " + line)
                        results.append("   timing " + line)
                except (OSError, TimeoutError) as error:
                    print(f"   timing read failed: {error}")
            rate = report_rate(touch.reports)
            print("   " + rate)
            console.write("   " + rate + "\n")
            noise = touch_noise(touch.frames)
            print("   " + noise)
            console.write("   " + noise + "\n")
            results += ["   " + rate, "   " + noise]
    except rs.Quit:
        print("stopped with a key")
    except mc.VTChanged:
        print("console switched away")
    finally:
        if touch is not None:
            touch.close()
        if console is not None:
            console.close()
        if fd is not None:
            if saved is not None and saved.mode_valid and crtc_id is not None and conn_id is not None:
                mc.drm.drmModeSetCrtc(fd, crtc_id, saved.buffer_id, saved.x, saved.y,
                                      ctypes.byref(ctypes.c_uint32(conn_id)), 1, ctypes.byref(saved.mode))
            if screen is not None:
                screen.destroy()
            mc.drm.drmDropMaster(fd)
            os.close(fd)
        for keyfd in list(inputs):
            try:
                os.close(keyfd)
            except OSError:
                pass
        if mailbox is not None:
            mailbox.close()
        save_results(rs, results)
    return 0


# --read-timing: the bridge's measured input timing (BRIDGE-REFERENCE.md: HSTART..VTOTAL_DBG; which
# bytes are which is what this is for) and the received video M/N. Read-only, through the EC mailbox.
TIMING_READS = ((0x20, range(0x48, 0x84, 4)), (0x22, range(0x90, 0xA8, 4)))


def read_timing(mailbox):
    out = []
    for slave, registers in TIMING_READS:
        out.append(f"{slave:#04x}: " + " ".join(f"{r:02x}={mailbox.read32(slave, r).hex()}" for r in registers))
    return out


def save_results(rs, results):
    """The terminal lines, also saved: the console may not come back to show them."""
    if not results:
        return
    try:
        folder, _, summary_path = rs.output_paths("-touch-timing")
        with open(summary_path, "w") as f:
            f.write(f"DeckSight touch-timing test, {time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
                    f"command: {' '.join(sys.argv)}\n" + "\n".join(results) + "\n")
        rs.chown(folder, summary_path)
        print(f"saved to {summary_path}")
    except OSError as error:
        print(f"couldn't save the results: {error}")
