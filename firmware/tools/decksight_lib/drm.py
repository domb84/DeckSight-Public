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

import ctypes
import glob
import os
import re
import struct
import sys
import termios


# Mode timings are taken from the gamescope DeckSight.lua that is actually
# installed, so modesets match Game Mode exactly (see load_lua).
H_ACTIVE, V_ACTIVE = 1080, 1920
SIZES = {"1080x1920": (1080, 1920), "720x1280": (720, 1280)}
BRIDGE_H_BLANK = 161             # the EC table's HFP 136 + HSYNC 1 + HBP 24: the bridge's DSI line
BRIDGE_LIMIT_KHZ = 200000      # 199.6 MHz worked (90 Hz); 210.6 MHz garbled the panel (2026-12-05)
EDID_H_TIMINGS, EDID_V_TIMINGS = (32, 8, 100), (8, 2, 26)   # KWin's 143.18 MHz mode
H_FP, H_SYNC, H_BP = 48, 32, 80
V_FP, V_SYNC, V_BP = 3, 14, 19     # 1956 lines, as DeckSight-85hz.lua: the panel's low-brightness PWM
                                    # pattern is built for 1956; the old 3, 14, 61 (1998) shows ~10 bars
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def default_lua():
    user = os.environ.get("SUDO_USER") or os.environ.get("USER", "deck")
    installed = os.path.expanduser(f"~{user}/.config/gamescope/scripts/DeckSight.lua")
    return installed if os.path.exists(installed) else os.path.join(REPO, "Gamescope", "DeckSight-85hz.lua")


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


# Gamescope's DeckSight-85hz.lua: 81-85 Hz shorten only the horizontal back porch
GAMESCOPE_H_BP = {81: 73, 82: 58, 83: 43, 84: 29, 85: 15}


def make_mode(hz, v_timing=None, gamescope=False):
    """v_timing: (front porch, sync, back porch) instead of V_FP, V_SYNC, V_BP.
    gamescope: above 80 Hz, the 85 Hz script's shorter horizontal back porch."""
    v_fp, v_sync, v_bp = v_timing or (V_FP, V_SYNC, V_BP)
    h_bp = GAMESCOPE_H_BP.get(hz, H_BP) if gamescope else H_BP
    ht = H_ACTIVE + H_FP + H_SYNC + h_bp
    vt = V_ACTIVE + v_fp + v_sync + v_bp
    m = ModeInfo()
    m.clock = round(ht * vt * hz / 1000)          # kHz
    m.hdisplay, m.hsync_start = H_ACTIVE, H_ACTIVE + H_FP
    m.hsync_end, m.htotal = H_ACTIVE + H_FP + H_SYNC, ht
    m.vdisplay, m.vsync_start = V_ACTIVE, V_ACTIVE + v_fp
    m.vsync_end, m.vtotal = V_ACTIVE + v_fp + v_sync, vt
    m.vrefresh = hz
    m.flags = DRM_MODE_FLAG_PHSYNC | DRM_MODE_FLAG_PVSYNC
    m.type = DRM_MODE_TYPE_USERDEF
    m.name = f"{H_ACTIVE}x{V_ACTIVE}".encode()
    return m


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


def active_vt():
    return int(open("/sys/class/tty/tty0/active").read().strip().replace("tty", ""))


BRIGHTNESS_SERVICE = "decksight-brightnessctrl.service"
DESKTOP_SETTLE_SECONDS = 5


def load_tool(name):
    """A script from tools/ as a module (their names are not importable)."""
    import importlib
    return importlib.import_module("." + {"decksight-bridge-flash": "bridge", "decksight-brightness": "brightness",
                                          "decksight-panel-read": "panel_read"}[name], __package__)
