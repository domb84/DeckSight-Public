#!/usr/bin/env python3
"""Drive refresh-rate modesets on the DeckSight panel from Desktop mode.

KWin can only use the EDID's single 60 Hz mode, and the debugfs EDID override
does not take effect on this amdgpu eDP panel. So this tool switches to a spare
text console (KWin gives up the display while its VT is inactive), takes DRM
master itself and does what gamescope does in Game Mode: full modesets with
custom 1080x1920 timings (DeckSight.lua blanking) at different refresh rates.

The screen shows colour bars (red, green, blue, white, grey), so the
cross-feed (red->yellow, green->cyan, blue->magenta) is obvious. After each
modeset, label the result with a keyboard or controller; the eDP/amdgpu snapshot is logged in greencast_repro.py's format:

  Enter / A            ok
  C / Up / Y           cross-feed (colour cast)
  S / Down / X         static
  Esc / Q / B / power  quit

With --cleared, for use while decksight-panel-service.py is running:
  F / Left             a fault appeared but cleared by itself (final picture ok)

The test console (VT5, its login prompt stopped for the run) shows this legend
and a status line per modeset on any other connected screen, e.g. an external
monitor, and receives the keyboard.

Always returns to the desktop VT on exit, including crashes (a watchdog process
switches back if this one dies).

  sudo ./drm_modecycle.py -n 40
  sudo ./greencast_repro.py summary ~/decksight-greencast/<file>.jsonl
"""

import argparse
import ctypes
import fcntl
import glob
import importlib.util
import json
import mmap
import os
import random
import re
import select
import struct
import subprocess
import sys
import termios
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import greencast_repro as repro  # noqa: E402

# Mode timings are taken from the gamescope DeckSight.lua that is actually
# installed, so modesets match Game Mode exactly (see load_lua).
H_ACTIVE, V_ACTIVE = 1080, 1920
SIZES = {"1080x1920": (1080, 1920), "720x1280": (720, 1280)}
BRIDGE_H_BLANK = 161             # the EC table's HFP 136 + HSYNC 1 + HBP 24: the bridge's DSI line
SCALER_REQUEST = 0x33E           # E15 (decksight-panel-probe.py): bit 3 = 720x1280 output
SCALER_720, SCALER_COMMANDS, SCALER_DSC = 0x08, 0x04, 0x02
SCALER_TEST_BITS = 0x08 | 0x30 | 0x40 | 0x80   # 720, a 42 parameter, 48 02, 2A/2B: anything not normal
DSC_OFF_SECONDS = 8               # E19: wait this long for the bridge to switch DSC off before the desktop's mode
DSC_BUILDS, DSC_BITS = (0xF5, 0xF6), 0x3E   # E21/E22: request bit 1 = the bridge's DSC encoder, bit 2 = one slice,
                                  # bit 3 = the bridge's own colour bars, (E22) bits 4-5 = the DSI timing (E16, 0xf0, drops the link)
BARS = 0x08
DSC_H_BLANK = 3 * (47 + 1 + 8)    # E18/E19's 3:1 table is 360 + 47/1/8: the GPU sends 3x its line (1080 + 168 = 1248 = 3 x 416)
BRIDGE_LIMIT_KHZ = 200000      # 199.6 MHz worked (90 Hz); 210.6 MHz garbled the panel (2026-12-05)
EDID_H_TIMINGS, EDID_V_TIMINGS = (32, 8, 100), (8, 2, 26)   # KWin's 143.18 MHz mode
H_FP, H_SYNC, H_BP = 48, 32, 80
V_FP, V_SYNC, V_BP = 3, 14, 61
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def default_lua():
    user = os.environ.get("SUDO_USER") or os.environ.get("USER", "deck")
    installed = os.path.expanduser(f"~{user}/.config/gamescope/scripts/DeckSight.lua")
    return installed if os.path.exists(installed) else os.path.join(REPO, "Gamescope", "DeckSight.lua")


def load_lua(path):
    """Porch timings and refresh list from DeckSight.lua's modegen."""
    global H_FP, H_SYNC, H_BP, V_FP, V_SYNC, V_BP
    src = open(path).read()
    h = re.search(r"set_h_timings\(\s*mode\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", src)
    v = re.search(r"set_v_timings\(\s*mode\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", src)
    r = re.search(r"deckSight_refresh_rates\s*=\s*\{([^}]*)\}", src)
    if not (h and v and r):
        sys.exit(f"could not find set_h_timings/set_v_timings/deckSight_refresh_rates in {path}")
    H_FP, H_SYNC, H_BP = map(int, h.groups())
    V_FP, V_SYNC, V_BP = map(int, v.groups())
    code = re.sub(r"--[^\n]*", "", r.group(1))
    return [int(x) for x in re.findall(r"\d+", code)]

DRM_MODE_CONNECTOR_eDP = 14
DRM_MODE_FLAG_PHSYNC, DRM_MODE_FLAG_PVSYNC = 1 << 0, 1 << 2
DRM_MODE_TYPE_USERDEF = 1 << 5


# ---------------------------------------------------------------------------
# libdrm bindings (only what's needed)
# ---------------------------------------------------------------------------

u32, u16, c_int = ctypes.c_uint32, ctypes.c_uint16, ctypes.c_int
P = ctypes.POINTER


class ModeInfo(ctypes.Structure):
    _fields_ = [("clock", u32), ("hdisplay", u16), ("hsync_start", u16), ("hsync_end", u16),
                ("htotal", u16), ("hskew", u16), ("vdisplay", u16), ("vsync_start", u16),
                ("vsync_end", u16), ("vtotal", u16), ("vscan", u16), ("vrefresh", u32),
                ("flags", u32), ("type", u32), ("name", ctypes.c_char * 32)]


class Res(ctypes.Structure):
    _fields_ = [("count_fbs", c_int), ("fbs", P(u32)), ("count_crtcs", c_int), ("crtcs", P(u32)),
                ("count_connectors", c_int), ("connectors", P(u32)),
                ("count_encoders", c_int), ("encoders", P(u32)),
                ("min_width", u32), ("max_width", u32), ("min_height", u32), ("max_height", u32)]


class Connector(ctypes.Structure):
    _fields_ = [("connector_id", u32), ("encoder_id", u32), ("connector_type", u32),
                ("connector_type_id", u32), ("connection", c_int), ("mmWidth", u32),
                ("mmHeight", u32), ("subpixel", c_int), ("count_modes", c_int),
                ("modes", P(ModeInfo)), ("count_props", c_int), ("props", P(u32)),
                ("prop_values", P(ctypes.c_uint64)), ("count_encoders", c_int),
                ("encoders", P(u32))]


class Encoder(ctypes.Structure):
    _fields_ = [("encoder_id", u32), ("encoder_type", u32), ("crtc_id", u32),
                ("possible_crtcs", u32), ("possible_clones", u32)]


class Crtc(ctypes.Structure):
    _fields_ = [("crtc_id", u32), ("buffer_id", u32), ("x", u32), ("y", u32), ("width", u32),
                ("height", u32), ("mode_valid", c_int), ("mode", ModeInfo), ("gamma_size", c_int)]


drm = ctypes.CDLL("libdrm.so.2", use_errno=True)
drm.drmModeGetResources.restype = P(Res)
drm.drmModeGetConnector.restype = P(Connector)
drm.drmModeGetEncoder.restype = P(Encoder)
drm.drmModeGetCrtc.restype = P(Crtc)
drm.drmModeSetCrtc.argtypes = [c_int, u32, u32, u32, u32, P(u32), c_int, P(ModeInfo)]


def _ioc(nr, size):  # _IOWR('d', nr, size)
    return (3 << 30) | (size << 16) | (ord("d") << 8) | nr


DRM_IOCTL_MODE_CREATE_DUMB = _ioc(0xB2, 32)
DRM_IOCTL_MODE_MAP_DUMB = _ioc(0xB3, 16)
DRM_IOCTL_MODE_DESTROY_DUMB = _ioc(0xB4, 4)


def make_mode(hz):
    ht = H_ACTIVE + H_FP + H_SYNC + H_BP
    vt = V_ACTIVE + V_FP + V_SYNC + V_BP
    m = ModeInfo()
    m.clock = round(ht * vt * hz / 1000)          # kHz
    m.hdisplay, m.hsync_start = H_ACTIVE, H_ACTIVE + H_FP
    m.hsync_end, m.htotal = H_ACTIVE + H_FP + H_SYNC, ht
    m.vdisplay, m.vsync_start = V_ACTIVE, V_ACTIVE + V_FP
    m.vsync_end, m.vtotal = V_ACTIVE + V_FP + V_SYNC, vt
    m.vrefresh = hz
    m.flags = DRM_MODE_FLAG_PHSYNC | DRM_MODE_FLAG_PVSYNC
    m.type = DRM_MODE_TYPE_USERDEF
    m.name = f"{H_ACTIVE}x{V_ACTIVE}".encode()
    return m


def transition_rates(current, target, rates, max_step):
    """Return supported rates from current to target in bounded increments."""
    if current is None or max_step is None:
        return [target]

    path = []
    cursor = current
    while cursor != target:
        if target > cursor:
            candidates = [rate for rate in rates if cursor < rate <= min(target, cursor + max_step)]
            next_rate = max(candidates)
        else:
            candidates = [rate for rate in rates if max(target, cursor - max_step) <= rate < cursor]
            next_rate = min(candidates)
        path.append(next_rate)
        cursor = next_rate
    return path


def find_edp(fd):
    res = drm.drmModeGetResources(fd)
    if not res:
        sys.exit("drmModeGetResources failed")
    r = res.contents
    crtcs = [r.crtcs[i] for i in range(r.count_crtcs)]
    for i in range(r.count_connectors):
        c = drm.drmModeGetConnector(fd, r.connectors[i])
        if not c:
            continue
        cc = c.contents
        if cc.connector_type != DRM_MODE_CONNECTOR_eDP:
            continue
        crtc_id = 0
        if cc.encoder_id:
            enc = drm.drmModeGetEncoder(fd, cc.encoder_id)
            crtc_id = enc.contents.crtc_id if enc else 0
        if not crtc_id:  # pick the first CRTC any of its encoders can drive
            for k in range(cc.count_encoders):
                enc = drm.drmModeGetEncoder(fd, cc.encoders[k])
                if enc:
                    for idx, cid in enumerate(crtcs):
                        if enc.contents.possible_crtcs & (1 << idx):
                            crtc_id = cid
                            break
                if crtc_id:
                    break
        native = [cc.modes[k] for k in range(cc.count_modes)]
        return cc.connector_id, crtc_id, native
    sys.exit("no eDP connector found")


class DumbFB:
    """XRGB8888 colour bars: red, green, blue, white, 50% grey (top to bottom)."""

    BANDS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (128, 128, 128)]

    def __init__(self, fd, w, h, marks=False):
        """marks: also a white frame (8 px) on all four edges and a centre cross,
        so a cropped, shifted or scaled picture shows (the 720x1280 test)."""
        self.fd = fd
        req = bytearray(struct.pack("<IIIIIIQ", h, w, 32, 0, 0, 0, 0))
        fcntl.ioctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, req)
        _, _, _, _, self.handle, pitch, size = struct.unpack("<IIIIIIQ", req)
        fb = u32()
        if drm.drmModeAddFB(fd, w, h, 24, 32, pitch, self.handle, ctypes.byref(fb)):
            raise OSError(ctypes.get_errno(), "drmModeAddFB failed")
        self.fb_id = fb.value
        mreq = bytearray(struct.pack("<IIQ", self.handle, 0, 0))
        fcntl.ioctl(fd, DRM_IOCTL_MODE_MAP_DUMB, mreq)
        offset = struct.unpack("<IIQ", mreq)[2]
        buf = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_WRITE | mmap.PROT_READ, offset=offset)
        band_h = h // len(self.BANDS)
        for y in range(h):
            r, g, b = self.BANDS[min(y // band_h, len(self.BANDS) - 1)]
            if y % band_h == 0:
                row = bytes([b, g, r, 0]) * w + bytes(pitch - 4 * w)
            line = row
            if marks:
                white, edge = b"\xff\xff\xff\x00", 8
                if y < edge or y >= h - edge or abs(y - h // 2) < 4:
                    line = white * w + bytes(pitch - 4 * w)
                else:
                    line = bytearray(row)
                    for x0 in (0, w - edge, w // 2 - 4):
                        line[4 * x0:4 * (x0 + 8)] = white * 8
                    line = bytes(line)
            buf[y * pitch:(y + 1) * pitch] = line
        buf.close()

    def destroy(self):
        drm.drmModeRmFB(self.fd, self.fb_id)
        fcntl.ioctl(self.fd, DRM_IOCTL_MODE_DESTROY_DUMB, bytearray(struct.pack("<I", self.handle)))


# ---------------------------------------------------------------------------
# Input (keyboard / controller via evdev, plus stdin if it is a terminal)
# ---------------------------------------------------------------------------

EV_KEY, EV_ABS, ABS_HAT0X, ABS_HAT0Y = 1, 3, 16, 17
KEY_POWER = 116
KEYMAP = {
    28: "ok", 96: "ok", 304: "ok",                                   # Enter, KP Enter, A
    46: "cross-feed", 103: "cross-feed", 544: "cross-feed", 308: "cross-feed",  # C, Up, dpad up, Y (BTN_Y = 308)
    31: "static", 108: "static", 545: "static", 307: "static",       # S, Down, dpad down, X (BTN_X = 307)
    1: None, 16: None, 305: None, KEY_POWER: None,                    # Esc, Q, B button, power -> quit
}
CLEARED_KEYS = (33, 105, 546)                                        # F, Left, dpad left
GOOD_LABELS = ("ok", "timeout", "cleared")                           # final picture not bad
STDIN_MAP = {"": "ok", "c": "cross-feed", "s": "static", "q": None}
EVENT = struct.Struct("llHHi")


def has_key(dev, code):
    try:
        words = open(f"/sys/class/input/{dev}/device/capabilities/key").read().split()
    except OSError:
        return False
    bits = 64 if struct.calcsize("l") == 8 else 32
    idx = len(words) - 1 - code // bits
    return idx >= 0 and int(words[idx], 16) >> (code % bits) & 1


SKIP_NAMES = ("mouse", "cecd", "dp-", "hdmi", "video bus")


def open_inputs():
    """Keyboards, gamepads and the power button, read straight from evdev so no
    console process can take the keys. Display CEC 'remotes' and mice are
    skipped: they come and go on console switches."""
    fds = {}
    for path in sorted(glob.glob("/dev/input/event*")):
        dev = os.path.basename(path)
        try:
            name = open(f"/sys/class/input/{dev}/device/name").read().strip()
        except OSError:
            continue
        if any(k in name.lower() for k in SKIP_NAMES):
            continue
        if has_key(dev, 28) or has_key(dev, 304) or has_key(dev, KEY_POWER):
            try:
                fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = name
            except OSError:
                pass
    return fds


class Console:
    """The VT we switch to (its login prompt masked for the run). Output only:
    shows the legend and status on any screen fbcon drives, e.g. an external
    monitor. Echo is off so keypresses don't clutter it."""

    LEGEND = ("DeckSight refresh-rate modeset test  (Deck panel shows colour bars)\r\n"
              "  Enter/A = ok     C/Up/Y = cross-feed     S/Down/X = static\r\n"
              "  QUIT: Esc / Q / B-button / POWER BUTTON / Ctrl+Alt+F1 (desktop is restored)\r\n\r\n")

    def __init__(self, vt):
        self.fd = os.open(f"/dev/tty{vt}", os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.saved = termios.tcgetattr(self.fd)
        raw = termios.tcgetattr(self.fd)
        raw[3] &= ~(termios.ICANON | termios.ECHO)
        raw[6][termios.VMIN], raw[6][termios.VTIME] = 0, 0
        termios.tcsetattr(self.fd, termios.TCSANOW, raw)
        self.write("\x1b[2J\x1b[H\x1b[?25l" + self.LEGEND)

    def write(self, text):
        try:
            os.write(self.fd, text.replace("\n", "\r\n").encode())
        except OSError:
            pass

    def drain(self):
        try:
            while os.read(self.fd, 256):
                pass
        except OSError:
            pass

    def close(self):
        self.write("\x1b[?25h\ndone, returning to the desktop\n")
        try:
            termios.tcsetattr(self.fd, termios.TCSANOW, self.saved)
        finally:
            os.close(self.fd)


def read_events(inputs, fd):
    """Non-blocking read; forget devices that were unplugged or revoked."""
    try:
        return os.read(fd, EVENT.size * 64)
    except BlockingIOError:
        return b""
    except OSError:
        print(f"   input device gone: {inputs.pop(fd, fd)}")
        try:
            os.close(fd)
        except OSError:
            pass
        return b""


class VTChanged(Exception):
    pass


def wait_label(inputs, timeout, vt=None, console=None):
    for fd in list(inputs):  # drop presses made while the modeset ran
        while read_events(inputs, fd):
            pass
    if console:
        console.drain()
    watch = list(inputs) + ([sys.stdin.fileno()] if sys.stdin.isatty() else [])
    deadline = time.time() + timeout
    while time.time() < deadline:
        if vt is not None and active_vt() != vt:
            raise VTChanged()      # e.g. Ctrl+Alt+F1: user wants the desktop back
        ready, _, _ = select.select(watch, [], [], min(0.5, max(0.0, deadline - time.time())))
        for fd in ready:
            if fd == sys.stdin.fileno():
                ans = sys.stdin.readline().strip().lower()
                if ans in STDIN_MAP:
                    return STDIN_MAP[ans]
                continue
            data = read_events(inputs, fd)
            if fd not in inputs:
                watch.remove(fd)
            for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                _, _, typ, code, val = EVENT.unpack_from(data, off)
                if typ == EV_KEY and val == 1 and code in KEYMAP:
                    return KEYMAP[code]
                if (typ == EV_ABS and code == ABS_HAT0X and val == -1
                        and KEYMAP.get(CLEARED_KEYS[0]) == "cleared"):
                    return "cleared"
                if typ == EV_ABS and code == ABS_HAT0Y and val in (-1, 1):
                    return "cross-feed" if val < 0 else "static"
    return "timeout"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def active_vt():
    return int(open("/sys/class/tty/tty0/active").read().strip().replace("tty", ""))


BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"
DESKTOP_SETTLE_SECONDS = 5


def load_tool(name):
    """A script from tools/ as a module (their names are not importable)."""
    sys.dont_write_bytecode = True
    path = os.path.join(REPO, "tools", name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def host_reset(anx, dsi, action="video"):
    """Restart DSI video, or the panel too, with a host reset. Returns an error or None."""
    try:
        dsi.restart(action, anx.write_anx_register32,
                    lambda slave, register: anx.read_anx_register(slave, register, width=4),
                    time.sleep, None, True)
        return None
    except (dsi.RestartError, OSError, TimeoutError) as error:
        return str(error)


def read_bridge(anx):
    """Bridge video-path and DSI timing registers for the mode now on screen."""
    try:
        values = {name: anx.read_anx_register(address >> 8, address & 0xFF)
                  for name, address in anx.VIDEO_PATH_CONFIG + anx.VIDEO_PATH_LIVE}
        for name, register in (("DSI_HLINE", anx.DSI_VID_HLINE_TIME),
                               ("DSI_VFP", anx.DSI_VID_VFP_LINES),
                               ("DSI_VID_MODE", anx.DSI_VID_MODE_CFG)):
            values[name] = anx.read_anx_register(anx.MIPI_PORT0_SLAVE, register, width=4)
        return values
    except (OSError, TimeoutError) as error:
        return {"error": str(error)}


def bridge_report(captures):
    """Which registers moved between modesets, and their values per capture."""
    good = [c for c in captures if "error" not in c[2]]
    print(f"bridge: {len(good)} of {len(captures)} captures read successfully")
    if not good:
        return
    moved = [name for name in good[0][2] if len({c[2][name] for c in good}) > 1]
    print("bridge registers that never changed: "
          + ", ".join(name for name in good[0][2] if name not in moved))
    print("bridge registers that changed: " + (", ".join(moved) or "none"))
    for hz, label, values in good:
        print(f"  {hz:3d} Hz {label:10} " + " ".join(f"{name}={values[name]:x}" for name in moved))


def main():
    global H_FP, H_SYNC, H_BP, V_FP, V_SYNC, V_BP

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=30, help="modesets")
    ap.add_argument("--lua", default=default_lua(),
                    help="gamescope script to take timings and rates from (default: installed one)")
    ap.add_argument("--h-timings", type=int, nargs=3, metavar=("FP", "SYNC", "BP"),
                    help="override horizontal front porch, sync, and back porch")
    ap.add_argument("--v-timings", type=int, nargs=3, metavar=("FP", "SYNC", "BP"),
                    help="override vertical front porch, sync, and back porch")
    ap.add_argument("--rates", type=int, nargs="+",
                    help="subset of refresh rates (default: every rate the script offers)")
    ap.add_argument("--settle", type=float, default=1.5, help="seconds after modeset before snapshot")
    ap.add_argument("--max-rate-step", type=int,
                    help="ramp to each target in supported steps no larger than this many Hz")
    ap.add_argument("--step-settle", type=float, default=1.0,
                    help="seconds to wait after each intermediate ramp step (default: 1.0)")
    ap.add_argument("--seed", type=int,
                    help="random seed for reproducible target-rate sequences")
    ap.add_argument("--vt", type=int, default=5,
                    help="spare VT to switch to (must be one fbcon draws on: 4-6 on SteamOS)")
    ap.add_argument("--label-timeout", type=float, default=120, help="seconds to wait for a label")
    ap.add_argument("--stop-on-bad", action="store_true")
    ap.add_argument("--cleared", action="store_true",
                    help="add one input (F / Left) for a fault that cleared before you labelled it; "
                         "it counts as a good final picture")
    ap.add_argument("--same-mode", action="store_true",
                    help="keep one timing (the EDID's 60 Hz mode) and turn the eDP output off and "
                         "on each time, to test restarts without a timing change")
    ap.add_argument("--off-seconds", type=float, default=1.0,
                    help="with --same-mode: how long the output stays off (default: 1.0)")
    ap.add_argument("--host-reset", choices=("on-bad", "always"),
                    help="EXPERIMENTAL: restart the bridge's DSI video with a host reset (see "
                         "tools/decksight-dsi-restart.py). on-bad: after a bad label, then ask "
                         "again; always: after every mode change, before you label it")
    ap.add_argument("--restart", choices=("video", "panel"), default="video",
                    help="with --host-reset: restart only DSI video (default), or also send the "
                         "EC's panel-off and init commands (the OLED goes dark briefly)")
    ap.add_argument("--bridge", action="store_true",
                    help="after each label, read the bridge's video-path registers (pauses the "
                         "brightness daemon) and report which ones follow the refresh rate")
    ap.add_argument("--link-check", action="store_true",
                    help="while each mode is active, run the read-only tools/decksight-link-check.py "
                         "(saved to ~/decksight-dsc/, labelled with the rate) before asking for a label")
    ap.add_argument("--link-check-extra", action="store_true",
                    help="like --link-check, and pass --extra (also the bridge's DSC block and PLL page)")
    ap.add_argument("--allow-over-limit", action="store_true",
                    help=f"allow modes above the bridge's ~{BRIDGE_LIMIT_KHZ // 1000} MHz pixel clock "
                         "(they can leave the panel green or black until a sleep and wake)")
    ap.add_argument("--size", choices=tuple(SIZES), default="1080x1920",
                    help="720x1280: the E15 upscaler test. Needs `decksight-panel-probe.py request --size 720 ...` "
                         "first; puts the bridge back to full size (48 03, scaler off) before the desktop returns")
    ap.add_argument("--dsc", action="store_true",
                    help="E21 DSC test: 1248-pixel lines (1080 + 168, 3x the bridge's 3:1 table) at 60 Hz unless "
                         "--rates says otherwise, output off first so the panel sleeps and wakes. Needs "
                         "`decksight-panel-probe.py request --dsc on` first; switches DSC off again (and the "
                         "output off and on) before the desktop returns")
    ap.add_argument("--bars", action="store_true",
                    help="E21 with --dsc: the bridge's own colour bars WITHOUT DSC (request --bars on, --dsc off): "
                         "keeps the desktop's line length (the bridge ignores the picture anyway)")
    ap.add_argument("--dry-run", action="store_true", help="show connector, modes and plan only")
    ap.add_argument("--log")
    a = ap.parse_args()

    if a.cleared:
        KEYMAP.update(dict.fromkeys(CLEARED_KEYS, "cleared"))
        STDIN_MAP["f"] = "cleared"
        Console.LEGEND = Console.LEGEND.replace(
            "  QUIT:", "  F/Left = fault appeared but cleared\r\n  QUIT:")
    global H_ACTIVE, V_ACTIVE
    H_ACTIVE, V_ACTIVE = SIZES[a.size]
    small = a.size != "1080x1920"
    if a.same_mode and small:
        ap.error("--same-mode uses the EDID's 1080x1920 mode; don't combine it with --size")
    if a.bars and not a.dsc:
        ap.error("--bars goes with --dsc (it is the E21 bars test without compression)")
    if a.dsc and (small or a.same_mode):
        ap.error("--dsc sets its own line length at full size; don't combine it with --size or --same-mode")
    if a.same_mode and (a.rates or a.h_timings or a.v_timings or a.max_rate_step):
        ap.error("--same-mode sets its own timing; don't combine it with rate or timing options")
    if a.link_check_extra:
        a.link_check = True              # --link-check-extra implies --link-check
    if a.restart != "video" and not a.host_reset:
        ap.error("--restart panel needs --host-reset on-bad or always")
    if a.off_seconds < 0:
        ap.error("--off-seconds must not be negative")
    lua_rates = load_lua(a.lua)
    if a.same_mode:
        a.rates, a.h_timings, a.v_timings = [60], EDID_H_TIMINGS, EDID_V_TIMINGS
    if a.h_timings is not None:
        H_FP, H_SYNC, H_BP = a.h_timings
    if a.v_timings is not None:
        V_FP, V_SYNC, V_BP = a.v_timings
    if small and a.h_timings is None:
        # keep the script's front porch and sync; the back porch makes the line as long as the
        # bridge's DSI line (720 + 161 = 881), like the 1080 modes (1240 vs 1241)
        H_BP = BRIDGE_H_BLANK - H_FP - H_SYNC
    if a.bars and a.h_timings is None:   # bars without DSC: the EC table's line (1080 + 161), as the desktop
        H_BP = BRIDGE_H_BLANK - H_FP - H_SYNC
    elif a.dsc:
        if a.h_timings is None:          # the script's front porch and sync; the back porch makes 168
            H_BP = DSC_H_BLANK - H_FP - H_SYNC
        if H_FP + H_SYNC + H_BP != DSC_H_BLANK:
            ap.error(f"--dsc needs horizontal blanking {DSC_H_BLANK} (FP + SYNC + BP), not {H_FP + H_SYNC + H_BP}")
    if (small or a.dsc) and not a.rates:
        a.rates = [60]                   # a test: one plain rate unless asked for more
    a.rates = a.rates or lua_rates
    a.rates = sorted(set(a.rates))
    if any(value < 1 for value in (H_FP, H_SYNC, H_BP, V_FP, V_SYNC, V_BP)):
        ap.error("timing values must be at least 1")
    if a.max_rate_step is not None and a.max_rate_step < 1:
        ap.error("--max-rate-step must be at least 1")
    if a.step_settle < 0:
        ap.error("--step-settle must not be negative")
    if a.seed is not None:
        random.seed(a.seed)
    reexec = os.environ.get("DECKSIGHT_INHIBITED")  # second pass under systemd-inhibit
    if not reexec and a.same_mode:
        print(f"same mode: output off {a.off_seconds:g} s, then on again with identical timing "
              f"H {H_FP}/{H_SYNC}/{H_BP}  V {V_FP}/{V_SYNC}/{V_BP} at 60 Hz")
    elif not reexec:
        print(f"timings from {a.lua}: H {H_FP}/{H_SYNC}/{H_BP}  V {V_FP}/{V_SYNC}/{V_BP}; "
              f"rates {min(a.rates)}-{max(a.rates)} Hz ({len(a.rates)} modes)")
    for hz in sorted({min(a.rates), 60, max(a.rates)} & set(a.rates)) if not reexec else []:
        m = make_mode(hz)
        print(f"  {hz:3d} Hz: {m.clock / 1000:.2f} MHz  {m.hdisplay} {m.hsync_start} {m.hsync_end} {m.htotal}"
              f"  {m.vdisplay} {m.vsync_start} {m.vsync_end} {m.vtotal}")
    over = [hz for hz in a.rates if make_mode(hz).clock > BRIDGE_LIMIT_KHZ]
    if over and not a.allow_over_limit:
        sys.exit(f"refusing: {', '.join(f'{hz} Hz' for hz in over)} would need more than "
                 f"{BRIDGE_LIMIT_KHZ / 1000:g} MHz, over the bridge's pixel-clock limit. On 2026-12-05 "
                 "85 Hz at 210.6 MHz left the panel green, then black until a sleep and wake. Use "
                 "shorter blanking (e.g. --h-timings 8 16 16 --v-timings 3 14 43), or "
                 "--allow-over-limit if you really mean it.")
    if a.dry_run:
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        conn, crtc, native = find_edp(fd)
        print(f"eDP connector {conn} on CRTC {crtc}; kernel modes: "
              + ", ".join(f"{m.name.decode()}@{m.vrefresh} {m.clock}kHz" for m in native))
        os.close(fd)
        return
    if os.getuid() != 0:
        sys.exit("run as root (sudo)")
    scaler_aux = None
    dsc_off_pending = False
    try:                                 # an E15 panel test asked for? (DPCD 0x33E, AUX-readable)
        brightness = load_tool("decksight-brightness")
        scaler_aux = brightness.Aux(brightness.find_aux())
        request = scaler_aux.read(SCALER_REQUEST, 1)[0]
    except Exception:
        scaler_aux, request = None, 0
    if a.dsc:
        try:
            flash = load_tool("decksight-bridge-flash")
            mailbox = flash.Mailbox()
            try:
                flash.preflight(mailbox)         # EC idle, no other bridge users
                build = mailbox.read8(0x01, 0x99)
            finally:
                mailbox.close()
        except Exception as error:
            sys.exit(f"--dsc: could not read the bridge firmware build ({error})")
        wanted = BARS if a.bars else SCALER_DSC
        if build not in DSC_BUILDS or scaler_aux is None or not request & wanted or a.bars and request & SCALER_DSC:
            sys.exit("--dsc needs the E21/E22 bridge firmware (build 0xf5/0xf6) and the request first, e.g.\n"
                     "  sudo python3 tools/decksight-panel-probe.py request --dsc on --read\n"
                     "(--bars: request --bars on --dsc off --read)\n"
                     f"(build {build:#04x}, DPCD {SCALER_REQUEST:#x} = {request:#04x})")
    elif scaler_aux is not None and not (small or request & SCALER_COMMANDS and request & SCALER_TEST_BITS):
        scaler_aux.close()
        scaler_aux = None                # nothing to put back afterwards
    if small:
        if scaler_aux is None or not request & SCALER_720:
            sys.exit("--size 720x1280 needs the E15 bridge firmware and the 720 request first, e.g.\n"
                     "  sudo python3 tools/decksight-panel-probe.py request --size 720 --gram on --scaler 12 --read\n"
                     f"(DPCD {SCALER_REQUEST:#x} is {request:#04x}: no 720x1280 asked for)")
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        # Suspending while we hold DRM master hung the Deck on resume. Block sleep and
        # let logind ignore the power key, which this tool then uses as "quit".
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=drm_modecycle",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:"
                                      "handle-lid-switch", sys.executable, *sys.argv])

    dev = repro.aux_device()
    path, log = repro.open_log(a.log)
    klog = repro.KernelLog()
    inputs = open_inputs()
    print("label/quit input from: " + (", ".join(sorted(set(inputs.values()))) or "none found"))
    orig_vt = active_vt()
    # Watchdog: if this process dies for any reason, go back to the desktop VT.
    gettys = [f"getty@tty{a.vt}.service", f"autovt@tty{a.vt}.service"]
    unmask = "systemctl unmask --runtime " + " ".join(gettys)
    anx = load_tool("decksight-anx-status") if a.bridge or a.host_reset else None
    dsi = load_tool("decksight-dsi-restart") if a.host_reset else None
    resets = {}                      # "before -> after": count
    captures = []
    # The EC mailbox has one owner at a time. The watchdog restarts the daemon
    # too, so it comes back even if this process is killed.
    paused = bool(anx) and anx.brightness_controller_active()
    resume = (f"; sleep {DESKTOP_SETTLE_SECONDS}; systemctl start {BRIGHTNESS_SERVICE}"
              if paused else "")
    subprocess.Popen(["sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; "
                                  f"{unmask} >/dev/null 2>&1; chvt {orig_vt}{resume}"],
                     start_new_session=True)
    if paused:
        subprocess.run(["systemctl", "stop", BRIGHTNESS_SERVICE], check=True)
        time.sleep(0.2)
    # Stop systemd-logind from starting a login prompt on the test VT (it grabbed the
    # keyboard last time). --runtime masks live in /run and vanish on reboot anyway.
    subprocess.run(["systemctl", "mask", "--runtime", *gettys], capture_output=True)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)
    print(f"switching VT {orig_vt} -> {a.vt}; the desktop comes back when this finishes")
    subprocess.run(["chvt", str(a.vt)], check=True)
    time.sleep(1.5)
    subprocess.run(["systemctl", "stop", *gettys], capture_output=True)  # in case one raced us

    fd = fb = saved = console = current = None
    counts = {}
    vt_changed = False
    try:
        console = Console(a.vt)
        fd = os.open("/dev/dri/card0", os.O_RDWR)
        if drm.drmSetMaster(fd):
            raise OSError(ctypes.get_errno(), "drmSetMaster failed (is KWin still active on this VT?)")
        conn_id, crtc_id, _ = find_edp(fd)
        saved_p = drm.drmModeGetCrtc(fd, crtc_id)
        saved = saved_p.contents if saved_p else None
        fb = DumbFB(fd, H_ACTIVE, V_ACTIVE, marks=small)
        conn = u32(conn_id)
        current = previous = None
        for i in range(1, a.n + 1):
            hz = random.choice([r for r in a.rates if r != current] or a.rates)
            before = repro.snapshot(dev)
            t0 = time.time()
            transition = transition_rates(current, hz, a.rates, a.max_rate_step)
            if a.same_mode or small or a.dsc:
                # Setting an identical mode again can be skipped by the kernel,
                # so turn the output off first. Nothing else changes. For --size
                # 720x1280 too: a mode change alone doesn't make the driver switch
                # the panel off (E14 on the Deck), and the bridge only applies its
                # size and panel commands at a sleep and wake.
                if drm.drmModeSetCrtc(fd, crtc_id, 0, 0, 0, None, 0, None):
                    raise OSError(ctypes.get_errno(), "could not turn the eDP output off")
                time.sleep(a.off_seconds)
            for rate_index, rate in enumerate(transition):
                mode = make_mode(rate)
                rc = drm.drmModeSetCrtc(
                    fd, crtc_id, fb.fb_id, 0, 0, ctypes.byref(conn), 1, ctypes.byref(mode)
                )
                if rc:
                    msg = f"[{i}/{a.n}] {rate} Hz rejected by the kernel: {os.strerror(ctypes.get_errno())}"
                    print(msg)
                    console.write(msg + "\n")
                    break
                if rate_index < len(transition) - 1:
                    time.sleep(a.step_settle)
            else:
                mode = make_mode(hz)
                previous, current = current, hz
                time.sleep(a.settle)
                after = repro.snapshot(dev)
                kmsgs = klog.new()
                status = f"[{i}/{a.n}] {hz} Hz ({mode.clock / 1000:.2f} MHz)  " \
                         f"{repro.brief(after['decoded'])}"
                if len(transition) > 1:
                    status += "  via " + "->".join(map(str, transition)) + " Hz"
                print(status)
                if a.link_check:
                    console.write(f"   running the link check at {hz} Hz...\n")
                    check = subprocess.run(
                        [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                      "decksight-link-check.py"), "--label", f"{hz}hz"]
                        + (["--extra"] if a.link_check_extra else []),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    check_file = [line for line in check.stdout.splitlines() if line.startswith("saved to")]
                    print(check.stdout, end="")
                    console.write(f"   link check: {check_file[0] if check_file else 'FAILED, see the terminal'}\n")
                reset_error = None
                if a.host_reset == "always":
                    reset_error = host_reset(anx, dsi, a.restart)
                    time.sleep(0.3)
                if reset_error:
                    print(f"{a.restart} restart failed, stopping: {reset_error}")
                    break
                console.write(status + "\n   label? ")
                label = wait_label(inputs, a.label_timeout, a.vt, console)
                console.write(f"{label or 'quit'}\n")
                if label is None:
                    break
                counts[label] = counts.get(label, 0) + 1
                after_reset = None
                if a.host_reset == "on-bad" and label not in GOOD_LABELS:
                    reset_error = host_reset(anx, dsi, a.restart)
                    if not reset_error:
                        time.sleep(0.3)
                        console.write(f"   {a.restart} restart done. Label it again? ")
                        after_reset = wait_label(inputs, a.label_timeout, a.vt, console) or "quit"
                        console.write(f"{after_reset}\n")
                        print(f"   {a.restart} restart: {label} -> {after_reset}")
                        key = f"{label} -> {after_reset}"
                        resets[key] = resets.get(key, 0) + 1
                # Read after labelling, so the reads cannot affect the result
                # being judged; the mode under test is still active.
                bridge = read_bridge(anx) if a.bridge else None
                if a.bridge:
                    captures.append((hz, label, bridge))
                log.write(json.dumps({"time": t0, "kind": "trigger", "iteration": i,
                                      "trigger": "drm-same-mode" if a.same_mode else "drm-refresh",
                                      "off_seconds": a.off_seconds if a.same_mode else None,
                                      "requested_hz": hz, "previous_hz": previous, "clock_khz": mode.clock, "label": label,
                                      "transition_hz": transition, "step_settle_seconds": a.step_settle,
                                      "random_seed": a.seed,
                                      "timings": {"h": [H_FP, H_SYNC, H_BP], "v": [V_FP, V_SYNC, V_BP],
                                                  "lua": a.lua},
                                      "host_reset": a.host_reset,
                                      "restart": a.restart if a.host_reset else None, "after_reset": after_reset,
                                      "reset_error": reset_error,
                                      "before": before, "after": after, "bridge": bridge,
                                      "kernel": kmsgs}) + "\n")
                log.flush()
                if reset_error:
                    print(f"{a.restart} restart failed, stopping: {reset_error}")
                    break
                if after_reset == "quit":
                    break
                # With on-bad, only stop if the reset did not clear the fault.
                if (after_reset or label) not in GOOD_LABELS and a.stop_on_bad:
                    break
                continue
    except VTChanged:
        vt_changed = True
        print("console switched away (e.g. Ctrl+Alt+F1): stopping")
    finally:
        if console is not None:
            console.close()
        if scaler_aux is not None and a.dsc:
            # E16: DSC off at the restore's wake (the bridge goes back to the EC's table)
            try:
                request = scaler_aux.read(SCALER_REQUEST, 1)[0]
                scaler_aux.write(SCALER_REQUEST, bytes([request & ~DSC_BITS & 0xFF]))
                print(f"bridge request {request:#04x} -> {request & ~DSC_BITS & 0xFF:#04x}: DSC and bars off at the next wake")
                dsc_off_pending = True
            except OSError as error:
                print(f"could not switch DSC off ({error}): suspend and resume to reset the bridge and panel")
        elif scaler_aux is not None:
            # full size, 48 03 and the scaler off at the restore's wake; DSC as it was
            try:
                request = scaler_aux.read(SCALER_REQUEST, 1)[0]
                scaler_aux.write(SCALER_REQUEST, bytes([request & SCALER_DSC | SCALER_COMMANDS]))
                print(f"bridge request {request:#04x} -> {request & SCALER_DSC | SCALER_COMMANDS:#04x}: "
                      "full size, 48 03, 42 00 at the next wake")
            except OSError as error:
                print(f"could not put the bridge request back ({error}): suspend and resume to reset the "
                      "bridge and panel")
        if fd is not None:
            if dsc_off_pending and fb is not None:
                # E19: E17/E18 stayed in DSC after the restore: the bridge's DSC table doesn't take
                # the desktop's line as a stable picture, so no wake (and no switch back) came. Do
                # the switch-back wake still sending the 1248-pixel DSC line, then the desktop's mode.
                drm.drmModeSetCrtc(fd, crtc_id, 0, 0, 0, None, 0, None)
                time.sleep(a.off_seconds)
                back = make_mode(current or a.rates[0])
                drm.drmModeSetCrtc(fd, crtc_id, fb.fb_id, 0, 0, ctypes.byref(u32(conn_id)), 1, ctypes.byref(back))
                deadline = time.time() + DSC_OFF_SECONDS
                status, seen = None, []
                while time.time() < deadline:
                    time.sleep(0.25)
                    try:
                        status = scaler_aux.read(SCALER_REQUEST + 1, 1)[0]
                    except OSError:
                        status = None
                    if not seen or seen[-1][1] != status:
                        seen.append((round(time.time() - deadline + DSC_OFF_SECONDS, 1), status))
                    if status is not None and not status & DSC_BITS:
                        break
                print("bridge status while switching DSC (and bars) off: " + ", ".join(
                    f"{t} s {'AUX error' if v is None else f'{v:#04x}'}" for t, v in seen))
                if status is not None and not status & DSC_BITS:
                    print(f"bridge DSC and bars off (status {status:#04x}); now the desktop's mode")
                else:
                    print(f"the bridge still runs DSC after {DSC_OFF_SECONDS} s (status "
                          f"{'unknown' if status is None else f'{status:#04x}'}): if the desktop stays "
                          "black, suspend and wake the Deck")
            if saved is not None and saved.mode_valid:
                if scaler_aux is not None:       # off first, so the restore is a sleep and wake too
                    drm.drmModeSetCrtc(fd, crtc_id, 0, 0, 0, None, 0, None)
                    time.sleep(a.off_seconds)
                drm.drmModeSetCrtc(fd, crtc_id, saved.buffer_id, saved.x, saved.y,
                                   ctypes.byref(u32(conn_id)), 1, ctypes.byref(saved.mode))
            if fb is not None:
                fb.destroy()
            drm.drmDropMaster(fd)
            os.close(fd)
        subprocess.run(["systemctl", "unmask", "--runtime", *gettys], capture_output=True)
        if vt_changed:
            # KWin's VT became active while we still held DRM master, so it may not have
            # taken the display back; switching away and back makes it re-acquire.
            subprocess.run(["chvt", str(a.vt)])
            time.sleep(0.5)
        subprocess.run(["chvt", str(orig_vt)])
        if paused:
            # On start the daemon can send the panel a DCS brightness command. Keep
            # that clear of KWin's modeset (precaution: a display went black once, cause unknown).
            time.sleep(DESKTOP_SETTLE_SECONDS)
            subprocess.run(["systemctl", "start", BRIGHTNESS_SERVICE], check=False)
    if captures:
        bridge_report(captures)
    if a.host_reset:
        print(f"{a.restart} restart ({a.host_reset}): {resets or 'none needed or recorded'}"
              if a.host_reset == "on-bad" else
              f"{a.restart} restart (always): ran before each label; the results below are "
              "after it")
    print(f"results: {counts}\nlogged to {path}\nsummary: ./greencast_repro.py summary {path}")


if __name__ == "__main__":
    main()
